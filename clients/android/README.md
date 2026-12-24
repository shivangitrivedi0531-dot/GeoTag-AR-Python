# GeoTag AR — Standalone Android Client (ARCore + Kotlin + OpenGL ES)

Standalone native Android client delivering true on-device **6DoF world-space anchoring** via **Google ARCore** (`com.google.ar:core:1.58.0`) and **OpenGL ES 2.0**, connected directly to the Python FastAPI backend (`/api/v1`).

## Features
- Live rear camera passthrough (`OES_EGL_image_external` with proper `transformCoordinates2d` rotation/aspect).
- Real ARCore 6DoF world tracking (horizontal & vertical planes, automatic depth when supported).
- Focus reticle validated by Python FastAPI (`[0.4, 15.0] m`, `<= 1500 ms` freshness, EMA smoothing).
- All 358 original engineering assets (8 categories, 64 subcategories) fetched from `GET /api/v1/catalog`.
- Unified `512×768` marker PNGs anchored to true ARCore `Anchor` poses, with green pin center `(256, 728)` pinned at local `(0, 0, 0)` and Y-axis-only billboarding.
- Multiple independent anchors with **Move**, **Remove**, and **Clear**.
- Clean composite capture (`PixelCopy.request` on `GLSurfaceView`, UI/reticle excluded) + fresh GPS fix (`LocationManager`, never stale cached) + permanent server-side Pillow stamping + save to `Pictures/GeoTagAR`.
- Automatic cleanup: detaches all native anchors and stops the backend session on pause/close.
- Zero Viro, zero TinyVIO, zero paid SDKs, zero Retrofit/Play Services bloat.

## Build & Run on Windows
Requires JDK 17 (`D:\dev\jdk-17`) and Android SDK (`D:\Android\Sdk`, Platform 37 + Build-Tools 37.0.0).

```powershell
$env:JAVA_HOME = "D:\dev\jdk-17"
$env:ANDROID_HOME = "D:\Android\Sdk"
cd clients\android
D:\dev\gradle\gradle-9.9.4\bin\gradle.bat assembleDebug
```

Output APK: `clients/android/app/build/outputs/apk/debug/app-debug.apk`.

Install on a connected ARCore-supported Android phone:
```powershell
D:\Android\Sdk\platform-tools\adb.exe install -r app\build\outputs\apk\debug\app-debug.apk
```

Inside the app, tap **API** and enter your HTTPS FastAPI URL (e.g. a Cloudflare Quick Tunnel to your Windows-hosted backend, or `http://<LAN-IP>:8000` on the same Wi-Fi).
