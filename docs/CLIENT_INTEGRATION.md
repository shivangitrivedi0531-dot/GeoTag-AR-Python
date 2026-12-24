# Client Integration Guide — GeoTag AR Python FastAPI Backend

This guide defines the production contract for integrating **native Android (ARCore)**, **native iOS (ARKit / App Clip)**, and **React Native** clients with the Python FastAPI backend (`/api/v1`).

> **Experimental modules disabled by default:** `GEOTAG_SERVER_VIO=false`, `GEOTAG_EXPERIMENTAL_DEPTH=false`, and `GEOTAG_ENABLE_MOBILE_HARNESS=false`. Custom XFeat server-side SLAM has been halted; all production 6DoF world tracking runs on-device via ARCore or ARKit.

---

## 1. Explicit `tracking_source` Contract (Zero Fabrication)

Every session, tracking update, anchor, and capture carries `tracking_source` plus derived `is_verified_6dof`:

| `tracking_source` | `is_verified_6dof` | When to Use |
|---|---|---|
| `"arcore"` | `true` | Native Android ARCore world tracking |
| `"arkit"` | `true` | Native iOS ARKit (full app or App Clip) world tracking |
| `"webxr"` | `true` | Android Chrome WebXR `immersive-ar` *(capture policy still pending device verification)* |
| `"8thwall"` | `true` | Self-hosted 8th Wall XR Engine Binary *(only with legal sign-off)* |
| `"server-vio"` | `false` | Halted experimental server-side prototype (disabled by default) |
| `"3dof-orientation"` | `false` | Orientation-only fallback (**backend refuses to mark `state="tracking"`**) |
| `"unknown"` | `false` | Legacy/omitted client field |

## 2. Coordinate, Orientation & Marker Scale Conventions
- Right-handed, gravity-aligned **Y-up** coordinate system in **meters** (matches ARCore and ARKit natively — no handedness flip).
- Placed anchors remain strictly upright: `rotation = [0, 0, 0]` (marker billboards around the vertical **Y-axis only**).
- Unified AR marker texture: `GET /api/v1/markers/{icon_id}.png` (`512×768` RGBA PNG, aspect `1 : 1.5`).
  - Green pin center pixel: `(256, 728)` → normalized texture anchor UV `(0.5, 728 / 768 ≈ 0.9479)` aligned to the native anchor's local `(0, 0, 0)`.
  - Base local quad width: `ICON_QUAD_LOCAL_WIDTH = 0.96` so backend-computed `scale` yields the intended `~22%` viewport width across `0.4–15.0 m`.
- Catalog thumbnails: `GET /api/v1/markers/{icon_id}.png?variant=raw` (`160×160` RGBA PNG).
- GPS coordinates are always device coordinates at capture time (`coordinate_source = "device-gps"`), **never** ray-projected distant coordinates.

---

## 3. Minimal React Native Native Bridge Contracts

Build one lightweight local React Native bridge (`GeoTagARModule` + `GeoTagARView`) using first-party platform APIs only (no ViroReact, no TinyVIO, no paid SDKs).

### 3.1 `GeoTagARModule` (Capability Probe)

```ts
export interface NativeARCapabilities {
  platform: 'android' | 'ios';
  hasCamera: boolean;
  hasARCoreOrARKit: boolean;
  trackingSource: 'arcore' | 'arkit' | 'unknown';
  supportsDepth: boolean;
  supportsLiDARMesh: boolean;
  reason?: string | null;
}

export interface GeoTagARModuleSpec {
  probeCapabilities(): Promise<NativeARCapabilities>;
  clearMarkerCache(): Promise<void>;
}
```

### 3.2 `GeoTagARView` Props

| Prop | Type | Description |
|---|---|---|
| `active` | `boolean` | Starts/stops native AR session. Setting `false` clears all native anchors. |
| `focusEnabled` | `boolean` | Enables `~4 Hz` reticle raycast sampling (`onFocusSample`). |
| `focusPoint` | `{ x: number; y: number }` | Normalized `[0..1]` reticle coordinate (default `{ x: 0.5, y: 0.45 }`). |
| `markerBaseUrl` | `string` | FastAPI base URL (e.g., `https://api.example.com/api/v1`) for `/markers/{icon_id}.png`. |

### 3.3 `GeoTagARView` Imperative Commands

```ts
export interface NativeHitSample {
  type: 'plane' | 'feature-point' | 'estimated-surface';
  position: [number, number, number]; // Right-handed Y-up meters, world frame
  rotation: [0, 0, 0];
  distance_meters: number;
  acquired_at_ms: number;
}

export interface NativeIntrinsics {
  fx: number;
  fy: number;
  cx: number;
  cy: number;
  viewport_width: number;
  viewport_height: number;
  source: 'calibrated';
}

export interface GeoTagARViewCommands {
  placeAnchor(
    anchorId: string,
    markerUrl: string,
    position: [number, number, number],
    scale: [number, number, number]
  ): Promise<{ nativeAnchorCreated: boolean }>;

  repositionAnchor(
    anchorId: string,
    position: [number, number, number],
    scale: [number, number, number]
  ): Promise<{ nativeAnchorUpdated: boolean }>;

  removeAnchor(anchorId: string): Promise<void>;
  clearAllAnchors(): Promise<void>;

  captureCompositeFrame(options?: {
    format?: 'jpeg' | 'png';
    quality?: number; // 0.0..1.0 (default 0.92)
  }): Promise<{
    localUri: string; // file:// path (HUD & reticle excluded)
    width: number;
    height: number;
    mimeType: 'image/jpeg' | 'image/png';
    capturedAtMs: number;
  }>;
}
```

### 3.4 `GeoTagARView` Events

| Event | Cadence | Payload |
|---|---|---|
| `onTrackingChanged` | **State/reason change only** (never 60 Hz) | `{ state, reason, confidence, tracking_source, updated_at_iso }` |
| `onFocusSample` | **Throttled `~4 Hz`** while aiming | `{ screen_point: { x, y, space: 'normalized' }, hit: NativeHitSample \| null, intrinsics: NativeIntrinsics }` |
| `onSessionError` | On native error | `{ code: GeoTagARErrorCode, message: string, recoverable: boolean }` |

---

## 4. Standard REST Lifecycle

See [`docs/openapi.json`](./openapi.json) for the exported production OpenAPI 3.1 schema (experimental endpoints excluded). Interactive Swagger UI is served at `/docs`.

1. **Capabilities Check:** `POST /api/v1/capabilities/evaluate`
   - Android native: `{ "platform": "android", "has_camera": true, "has_arcore_or_arkit": true }`
   - iOS native: `{ "platform": "ios", "has_camera": true, "has_arcore_or_arkit": true }`
   - Web (optional explicit WebXR probe): `{ "platform": "web", "is_secure_context": true, "has_webgl2": true, "has_wasm": true, "has_camera": true, "has_imu": true, "has_webxr_ar": false }` → returns `supported: false` accurately for iOS Safari.
2. **Load Asset Catalog (once per screen):** `GET /api/v1/catalog` (8 categories, 64 subcategories, 358 assets).
3. **Start Session (Session-Only):** `POST /api/v1/sessions`
   ```json
   {
     "platform": "android",
     "tracking_source": "arcore",
     "initial_icon_id": "agriculture-farm-survey/land-survey-assets/farm-plot",
     "intrinsics": {
       "fx": 1420.0,
       "fy": 1420.0,
       "cx": 540.0,
       "cy": 960.0,
       "viewport_width": 1080,
       "viewport_height": 1920,
       "source": "calibrated"
     }
   }
   ```
4. **Sync Tracking State (on state/reason change only):**
   `POST /api/v1/sessions/{session_id}/tracking`
   ```json
   { "state": "tracking", "reason": "none", "confidence": 3, "tracking_source": "arcore" }
   ```
   *(Backend applies confidence-3, 8-frame drop hysteresis.)*
5. **Focus-First Hit Check (`~4 Hz` while aiming):**
   `POST /api/v1/sessions/{session_id}/focus`
   - Backend enforces `[0.4, 15.0] m` range, `<= 1500 ms` freshness, EMA smoothing (`alpha=0.35`, snap `0.35 m`).
   - Enable `Apply Asset` only when `focus_state === "ready"`.
6. **Place / Move / Remove Anchors:**
   - Place: `POST /api/v1/sessions/{session_id}/anchors` (`use_focused_hit: true`, duplicate guard `< 0.08 m / 1500 ms`), then call `ref.placeAnchor(...)`. If native creation fails, roll back via `DELETE /api/v1/sessions/{session_id}/anchors/{anchor_id}`.
   - Reposition: `PATCH /api/v1/sessions/{session_id}/anchors/{anchor_id}` (preserves scale), then call `ref.repositionAnchor(...)`.
   - Remove one: `DELETE /api/v1/sessions/{session_id}/anchors/{anchor_id}`, then call `ref.removeAnchor(...)`.
   - Clear all: `DELETE /api/v1/sessions/{session_id}/anchors`, then call `ref.clearAllAnchors()`.
7. **Composite Capture + Fresh GPS + Permanent Stamp:**
   `POST /api/v1/captures` (`multipart/form-data`)
   - `image`: clean composite native AR frame (HUD/reticle excluded)
   - `session_id` (and/or explicit `anchors_json` for per-capture isolation)
   - `gps_json`: `{ "latitude": ..., "longitude": ..., "accuracy_meters": ..., "timestamp_ms": ... }` (`maximumAge = 0` fresh fix; backend enforces `<= 100 m` accuracy, `<= 60 s` age, `<= 30 s` skew)
   - `timezone`: IANA zone (e.g., `Asia/Kolkata`)
   - `tracking_source`: `"arcore"` | `"arkit"` | `"webxr"`
   - `require_location=true`, `require_stamp=true`, `geocode=true`
   - Returns permanently stamped `image_uri`, `placed_anchors`, `assets`, `location_stamp`, separated local/UTC timestamps, and `is_verified_6dof`.
8. **Stop Session (Clears ALL Placed Assets):**
   Call `ref.clearAllAnchors()`, set `active={false}`, and call `DELETE /api/v1/sessions/{session_id}`.

---

## 5. Platform Implementation Notes

- **Android (ARCore — Kotlin):**
  - Dependency: `com.google.ar:core` (`minSdk 24`, `arm64-v8a` primary).
  - Use `PlaneFindingMode.HORIZONTAL_AND_VERTICAL`, `DepthMode.AUTOMATIC` (if supported), `FocusMode.AUTO`.
  - Hit-test priority: `Plane` (`"plane"`) → `DepthPoint` (`"estimated-surface"`) → `FeaturePoint` (`"feature-point"`).
  - Render Python's `512×768` PNG on a Y-billboarded OpenGL ES quad anchored to ARCore `Anchor`.
  - Capture composite view bitmap via `PixelCopy.request(...)`.
  - Permissions: `CAMERA`, `ACCESS_FINE_LOCATION`, `<meta-data android:name="com.google.ar.core" android:value="optional" />`.
- **iOS (ARKit — Swift):**
  - Built-in frameworks: `ARKit`, `RealityKit` (or `SceneKit`), `CoreLocation` (`iOS 15.1+`).
  - Use `ARWorldTrackingConfiguration` (`planeDetection = [.horizontal, .vertical]`, `sceneReconstruction = .mesh` on LiDAR devices, `isAutoFocusEnabled = true`).
  - Hit-test priority: `.existingPlaneGeometry` (`"plane"`) → `.estimatedPlane` (`"estimated-surface"`).
  - Capture composite frame via `arView.snapshot(saveToHDR: false)`.
  - Permissions: `NSCameraUsageDescription`, `NSLocationWhenInUseUsageDescription`.
  - Build requirement: compiling Swift/ARKit requires **macOS + Xcode** (company Mac or cloud CI such as EAS Build / Codemagic / GitHub Actions `macos-latest`), installed to physical iPhone via **TestFlight** or Ad-Hoc IPA and pointed at your Windows/staging HTTPS FastAPI URL.

## 6. Error Envelope
All errors return:
```json
{
  "error": {
    "name": "GeoTagARError",
    "code": "NO_SURFACE_FOUND",
    "message": "Focus reticle does not have a fresh, reliable placement point yet.",
    "recoverable": true
  }
}
```
The complete set of 21 `GeoTagARErrorCode` values is defined in `src/geotag_ar/core/errors.py` and mirrored in `docs/openapi.json`.

## 7. Pure-Browser Status (Unresolved Requirement)
Pure-browser support remains an active requirement and is **not** removed:
- **Android Chrome WebXR `immersive-ar`:** Pending physical device verification of `/harness/mobile/webxr_spike.html` to confirm whether Chrome permits composite camera + marker `toBlob()` export via `camera-access`.
- **iPhone Safari (pure web):** **Unresolved** without (1) an **iOS App Clip** launching native ARKit from Safari QR/Smart App Banner, (2) legal sign-off on self-hosted `8th Wall XR Engine Binary`, or (3) paid SDK approval (`Zappar` / `Blippar`).
