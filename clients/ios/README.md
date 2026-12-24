# GeoTag AR — Standalone iOS Client (ARKit + SwiftUI)

Standalone native iOS testing client delivering true on-device **6DoF world-space anchoring** via **Apple ARKit** (`ARWorldTrackingConfiguration`) and **SceneKit** (`ARSCNView`), connected directly to the shared Python FastAPI backend (`/api/v1`).

## Parity With Android & FastAPI Backend
- Capability gate via `POST /api/v1/capabilities/evaluate` (`platform="ios"`, `has_arcore_or_arkit`).
- Live rear camera with ARKit 6DoF world tracking (horizontal & vertical planes, LiDAR `.mesh` reconstruction and `.sceneDepth` when supported).
- Focus reticle `(0.5, 0.45)` validated by Python FastAPI (`[0.4, 15.0] m`, `<= 1500 ms` freshness, EMA smoothing).
- All 358 original engineering assets (8 categories, 64 subcategories) fetched dynamically from `GET /api/v1/catalog`.
- Unified `512×768` marker PNGs anchored to true `ARAnchor` poses: unscaled `W = 0.96, H = 1.44`, pin center `(256, 728)` pinned at exact local `(0, 0, 0)`, Y-axis-only billboarding (`SCNBillboardConstraint.freeAxes = .Y`).
- Viewport-matched portrait `fx`/`fy` derived from `ARCamera.projectionMatrix(for: .portrait, ...)`.
- Multiple independent anchors with **Move**, **Remove**, and **Clear** + backend rollback on native error + double-tap placement guard.
- Clean composite capture (`ARSCNView.snapshot()`, UI/reticle excluded) + fresh `CoreLocation` GPS fix (`<= 100 m`, never stale cached) + permanent server-side Pillow stamping + save to Photos.
- Automatic session cleanup: clears all native and backend anchors when leaving active state.
- Zero Viro, zero TinyVIO, zero paid SDKs, zero third-party pods/SPM dependencies.

## Practical Build & Testing From Windows
Xcode cannot run locally on Windows. Use one of these three verified paths:

### Path A — Free Compile Verification via Cloud macOS CI (No Mac Required)
Copy [ci/build-ios.yml](ci/build-ios.yml) to `.github/workflows/build-ios.yml` in a GitHub repo (or equivalent Codemagic macOS runner). It installs `xcodegen`, generates `GeoTagAR.xcodeproj` from [project.yml](project.yml), and runs an **unsigned arm64 `xcodebuild`** on `macos-latest` — proving full Swift/ARKit compilation without requiring local Mac hardware or an Apple cert.

### Path B — Install on Physical iPhone (TestFlight / Ad-Hoc)
- Add Apple Developer signing (`TEAM_ID`, provisioning profile, `.p12` certificate) to your macOS CI runner (Codemagic / GitHub Actions / EAS-style signing) or open `GeoTagAR.xcodeproj` on a team/rented Mac (`MacStadium`, `AWS EC2 Mac`, `MacinCloud`).
- Distribute the signed `.ipa` to your physical iPhone via **TestFlight** or **Ad-Hoc**.
- On Windows, run FastAPI on port `8000` with `GEOTAG_SERVER_VIO=false`, expose it via `cloudflared` HTTPS tunnel, tap **API** in the iOS app, and paste the HTTPS URL (no iOS rebuild needed for backend changes).

### Path C — Local Mac + Xcode (Fastest ARKit Iteration)
```bash
cd clients/ios
brew install xcodegen   # one-time
xcodegen generate
open GeoTagAR.xcodeproj
```
1. Select your **Signing Team** under *Signing & Capabilities*.
2. Connect a physical iPhone (iOS 15.1+; simulator cannot test live ARKit world tracking).
3. Press **Run** and enter your HTTPS FastAPI URL under **API**.

> **Status:** Source complete & contract-verified against `docs/openapi.json` and `tests/test_native_client_contracts.py`. Actual Swift compilation and physical iPhone 6DoF verification remain pending macOS/Xcode CI execution and a physical iPhone install.
