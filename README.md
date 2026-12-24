# GeoTag AR — Python FastAPI Backend & Cross-Platform AR Module

Self-contained Python 3.14 **FastAPI** backend and **WebAR module** (official 8th Wall SLAM + Three.js `0.172.0` + `XRExtras`), plus standalone native testing clients for **Android (ARCore)** and **iOS (ARKit)**, serving all **358 original engineering assets** across **8 categories** and **64 subcategories**.

> **Self-contained & relocatable:** Everything needed to run the WebAR module and Python REST APIs lives inside this project folder with zero dependencies on external scratch directories or the legacy TypeScript project.

---

## Architecture

- **Python FastAPI Backend (`src/geotag_ar/`):** Single source of truth for asset catalog (`358` icons), unified `512×768` marker rendering, placement rules, session-only lifecycle, strict GPS validation (`maximumAge = 0`, never fabricates coordinates), pluggable reverse geocoding (Nominatim dev + LRU cache), and permanent Pillow photo stamping.
- **Integrated WebAR Module (`web/` — served at `/ar` and `/stage2`):**
  - Official **8th Wall** (`@8thwall/engine-binary@1.0.0`, self-hosted unmodified in `web/vendor/8thwall/`) + **Three.js `0.172.0`** (`XR8.GlTextureRenderer`, `XR8.Threejs`, `XR8.XrController`) + **XRExtras**.
  - On-demand `512×768` marker loading via `THREE.TextureLoader`, upright Y-axis billboarding (`group.lookAt`), **+25%** uniform world-space asset scaling (`× 1.25`) pinned at bottom pin center `(256, 728)`.
  - Optional subcategory (`All Subcategories` default), instant case-insensitive partial asset search, mobile-safe dropdown layout, multiple independent assets, **Move**, **Remove**, **Clear**, and automatic **Capture** (fresh GPS + reverse geocoding + permanent bottom-strip stamping).
  - Automatic SHA-256 content-hash cache-busting + strict `no-store` headers on HTML/CSS/JS.
- **Standalone Native Testing Clients (`clients/`):**
  - **Android (`clients/android/`):** Kotlin + Google ARCore (`1.58.0`) + OpenGL ES 2.0 + `PixelCopy` + fresh `LocationManager` GPS.
  - **iOS (`clients/ios/`):** SwiftUI + Apple ARKit + SceneKit (`ARSCNView`) + `CoreLocation` *(requires macOS + Xcode to compile)*.
- **Experimental modules (DEFAULT OFF):** `GEOTAG_SERVER_VIO=false`, `GEOTAG_EXPERIMENTAL_DEPTH=false`, `GEOTAG_ENABLE_MOBILE_HARNESS=false`.

---

## Quick Start (Python 3.14)

```powershell
# 1. Install core dependencies (no PyTorch / OpenVINO required)
pip install -e ".[dev]"

# 2. Start the self-contained server (serves /api/v1/*, /ar, /stage2, /8thwall/*, /LICENSE)
uvicorn geotag_ar.main:app --host 0.0.0.0 --port 8000

# 3. Run the automated test suite
pytest
```

- **WebAR module:** `https://<your-https-host>/ar` (alias: `/stage2`)
- **Swagger OpenAPI docs:** `https://<your-https-host>/docs`
- **Production OpenAPI export:** [docs/openapi.json](docs/openapi.json)
- **Native integration contract:** [docs/CLIENT_INTEGRATION.md](docs/CLIENT_INTEGRATION.md)

*(Mobile browsers require HTTPS or `localhost` for camera and GPS access.)*

### Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `GEOTAG_ENABLE_WEB_AR` | `true` | Serves integrated WebAR (`/ar`, `/stage2`, `/8thwall/*`, `/LICENSE`) |
| `GEOTAG_GEOCODER_PROVIDER` | `nominatim` | Reverse geocoder (`nominatim` for dev or `none`) |
| `GEOTAG_NOMINATIM_USER_AGENT` | `GeoTag-AR-Python/0.3 (dev-validation)` | Nominatim policy-compliant `User-Agent` |
| `GEOTAG_MAX_LOCATION_ACCURACY_METERS` | `100` | Maximum accepted GPS error radius |
| `GEOTAG_MAX_LOCATION_AGE_MS` | `60000` | Maximum accepted GPS fix age |
| `GEOTAG_STAMP_JPEG_QUALITY` | `95` | JPEG quality for stamped photo exports |
| `GEOTAG_ENABLE_MOBILE_HARNESS` | `false` | Legacy diagnostic harness (`/harness/mobile`) |
| `GEOTAG_EXPERIMENTAL_DEPTH` | `false` | Optional OpenVINO depth assist (disabled by default) |
| `GEOTAG_SERVER_VIO` | `false` | Halted server-VIO prototype (disabled by default) |

---

## REST API Endpoints (`/api/v1`)

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Service status, Python version, asset counts (`8/64/358`) |
| `GET` | `/catalog` | Categories, subcategories, and icons (`category_id`, `subcategory_id` filters) |
| `GET` | `/markers/{icon_id}.png` | Unified `512×768` marker PNG (pin at `(256, 728)`) or `?variant=raw` (`160×160`) |
| `POST` | `/capabilities/evaluate` | Conservative native/web AR capability check |
| `POST` | `/sessions` | Start session-only AR session |
| `GET` | `/sessions/{session_id}` | Current `ARSessionSnapshot` |
| `POST` | `/sessions/{session_id}/select-icon` | Select active catalog icon |
| `POST` | `/sessions/{session_id}/tracking` | Sync tracking state (metric confidence-3 hysteresis) |
| `POST` | `/sessions/{session_id}/focus` | Validate/smooth focus reticle hit (`[0.4, 15.0] m`, EMA `0.35`) |
| `POST` | `/sessions/{session_id}/anchors` | Place world-space anchor |
| `PATCH` | `/sessions/{session_id}/anchors/{anchor_id}` | Reposition anchor preserving scale |
| `DELETE` | `/sessions/{session_id}/anchors/{anchor_id}` | Remove single anchor |
| `DELETE` | `/sessions/{session_id}/anchors` | Clear all active anchors |
| `DELETE` | `/sessions/{session_id}` | Stop session and clear all anchors |
| `POST` | `/location/reverse-geocode` | Reverse-geocode `lat`/`lon` via cached rate-limited proxy |
| `POST` | `/captures` | Validate fresh GPS, reverse-geocode, permanently stamp photo |

All errors return `{ "error": { "name": "GeoTagARError", "code": "...", "message": "...", "recoverable": true|false } }` across all 21 `GeoTagARErrorCode` values.

---

## Dependencies

- **Core Python (`pyproject.toml`):** `fastapi`, `uvicorn`, `pydantic`, `pillow`, `numpy`, `httpx`, `python-multipart` (`Python 3.14`).
- **WebAR Runtime (CDN + self-hosted):**
  - `three@0.172.0` (MIT, loaded via importmap from `unpkg.com`)
  - `XRExtras` (loaded from `cdn.8thwall.com/web/xrextras/xrextras.js`)
  - `@8thwall/engine-binary@1.0.0` (`web/vendor/8thwall/xr.js`, `xr-slam.js`, `LICENSE` — unmodified self-hosted binary)
- **Android Client:** `com.google.ar:core:1.58.0`, AndroidX AppCompat/Core/Activity.
- **iOS Client:** Built-in Apple frameworks (`SwiftUI`, `ARKit`, `SceneKit`, `CoreLocation`, `Photos`, `AVFoundation`).

---

## Known Limitations & Compliance Notes

1. **8th Wall Commercial Licensing (Legal Review Required Before Production):**
   - `web/vendor/8thwall/` ships the unmodified `@8thwall/engine-binary@1.0.0` under Niantic Spatial's **XR Engine License Agreement** (see [web/vendor/8thwall/LICENSE](web/vendor/8thwall/LICENSE)).
   - Internal testing/evaluation is permitted (Section 3), with mandatory copyright/attribution, disclaimer, and license link preserved in `web/index.html`.
   - Before commercial production deployment, legal must review **Section 1.2** (restrictions on paid products deriving value substantially from the engine), **closed-source / no-modification restrictions**, and **Section 7.2** (terminable on 5 days' written notice).
2. **Android Physical Verification Pending:**
   - WebAR on **iPhone Safari** has been physically verified (`Stage 1` + `Stage 2`).
   - Physical verification on **Android Chrome** (WebAR) and an **ARCore-supported Android phone** (`clients/android/app/build/outputs/apk/debug/app-debug.apk`) has not yet been completed.
   - `clients/ios/` source is complete and contract-tested, but requires **macOS + Xcode** to compile and sign.
3. **Depth Estimation vs. Placement Distance:**
   - Python/OpenVINO depth estimation is **disabled by default** (`GEOTAG_EXPERIMENTAL_DEPTH=false`).
   - WebAR places assets via `XR8` visual SLAM hits, assumed `y = 0` ground raycast, or `2.5 m` estimated-distance reticle ray — none of these is physically measured sensor depth (e.g., LiDAR/ToF).
4. **Reverse Geocoding Production Provider:**
   - Nominatim is for development/testing only (1 req/sec fair-use policy); configure a production geocoder before high-volume rollout.
5. **External CDN Note:**
   - `web/index.html` currently loads `three@0.172.0` and `xrextras.js` over public CDNs (requires internet access on the mobile device).
