// GeoTag AR — Phase 5 Camera/Depth/Stamp UI + Honest Asset Catalog & 3DoF Orientation Placement
// Restores direct native <video> getUserMedia() pipeline (zero Viro/TinyVIO camera takeover).
// Camera startup is strictly decoupled from backend/tracking/depth initialization.
// IMPORTANT: Browser orientation tracking is 3DoF (rotation/tilt only, NOT 6DoF SLAM).
// Translational walking stability requires native ARCore (Android) or ARKit (iOS).

const RETICLE_X = 0.5;
const RETICLE_Y = 0.45;
const MAX_GRAB_EDGE = 640;
const ALL_SUBCATEGORIES = "__all__";
const DEFAULT_VFOV_DEG = 70;
const MARKER_PIN_V = 728 / 768; // Green base-pin dot center in Python 512x768 marker PNG

const el = (id) => document.getElementById(id);

const video = el("camera");
const overlayCanvas = el("overlay-canvas");
const overlayCtx = overlayCanvas.getContext("2d");
const grabCanvas = el("grab-canvas");
const reticle = el("reticle");
const reticleReadout = el("reticle-readout");
const serverBadge = el("server-badge");
const sensorBadge = el("sensor-badge");
const warningBanner = el("warning-banner");
const assetDrawer = el("asset-drawer");
const drawerTitle = el("drawer-title");
const catSelect = el("cat-select");
const subSelect = el("sub-select");
const iconStrip = el("icon-strip");
const selectedThumb = el("selected-thumb");
const selectedName = el("selected-name");
const selectedSub = el("selected-sub");
const anchorCountEl = el("anchor-count");
const anchorStrip = el("anchor-strip");

const mEst = el("m-est");
const mAbs = el("m-abs");
const mRel = el("m-rel");
const mLat = el("m-lat");
const temporalStatus = el("temporal-status");
const statusMsg = el("status-msg");
const camDiag = el("cam-diag");
const vioDiag = el("vio-diag");
const sensorDetail = el("sensor-detail");
const actualInput = el("actual-distance");
const domainSelect = el("domain-select");
const surfaceSelect = el("surface-select");
const notesInput = el("notes-input");

const btnStart = el("btn-start");
const btnMeasure = el("btn-measure");
const btnAuto = el("btn-auto");
const btnGps = el("btn-gps");
const btnCapture = el("btn-capture");
const btnReset = el("btn-reset");
const btnExport = el("btn-export");
const btnAssets = el("btn-assets");
const btnCloseAssets = el("btn-close-assets");
const btnVio = el("btn-vio");
const btnApply = el("btn-apply");
const btnMove = el("btn-move");
const btnRemove = el("btn-remove");
const stampPreview = el("stamp-preview");
const stampImg = el("stamp-img");
const stampMeta = el("stamp-meta");
const btnCloseStamp = el("btn-close-stamp");
const logWrap = el("log-wrap");
const logBody = el("log-body");

// Camera & Phase 5 state
let stream = null;
let autoTimer = null;
let inFlight = false;
let depthSamples = [];
let logRows = [];
let lastDepthEstimate = null;
let lastGps = null;
let motionState = "idle";
let gpsState = "idle";
let lastAccel = "—";
let lastGyro = "—";
let depthStatus = null;
let listenersAttached = false;

// Live 3DoF orientation (quaternion in world-from-device ENU frame)
let liveQuat = null;
let rafId = null;

// Catalog & placed assets (3DoF world-direction anchors — never faked as 6DoF SLAM)
let catalog = { categories: [], icons: [] };
let selectedIcon = null;
let sessionId = null;
const markerImgCache = new Map();
const placedAssets = [];
let anchorSeq = 0;
let activeAnchorId = null;
let movingAnchorId = null;

// Opt-in Hybrid Server-Side 6DoF Tracking (Apache-2.0 XFeat OpenVINO FP16 + OpenCV USAC_MAGSAC)
let vioStatus = { enabled: false };
let vioActive = false;
let vioWs = null;
let vioInFlight = false;
let vioLoopActive = false;
let vioTrackingState = "idle";
let vioMatches = 0;
let vioInliers = 0;
let vioReprojPx = null;
let vioInfMs = 0;
let vioRttMs = 0;
let vioLastSentMs = 0;
let vioWsFrames = 0;
let vioFps = 0;
let vioFpsWinStart = 0;
let vioFpsWinCount = 0;
let vioKeyframes = 0;
let vioCamPos = null;
const vioProjections = new Map(); // anchor_id -> { visible, norm_x, norm_y, distance_meters, position_world }
const vioSmoothed = new Map(); // anchor_id -> { x, y, dist }

function computeCoverCrop(videoW, videoH, viewW, viewH) {
  if (!videoW || !videoH || !viewW || !viewH) {
    return { scale: 1, offsetX: 0, offsetY: 0, drawW: viewW || 1, drawH: viewH || 1 };
  }
  const scale = Math.max(viewW / videoW, viewH / videoH);
  const drawW = videoW * scale;
  const drawH = videoH * scale;
  const offsetX = (viewW - drawW) * 0.5;
  const offsetY = (viewH - drawH) * 0.5;
  return { scale, offsetX, offsetY, drawW, drawH };
}

function screenNormToVideoNorm(nx, ny) {
  const vw = video ? video.videoWidth : 0;
  const vh = video ? video.videoHeight : 0;
  const sw = window.innerWidth || 1;
  const sh = window.innerHeight || 1;
  if (!vw || !vh) return { x: nx, y: ny };
  const crop = computeCoverCrop(vw, vh, sw, sh);
  const vx = (nx * sw - crop.offsetX) / crop.drawW;
  const vy = (ny * sh - crop.offsetY) / crop.drawH;
  return {
    x: Math.min(1, Math.max(0, vx)),
    y: Math.min(1, Math.max(0, vy)),
  };
}

function videoNormToCanvasPx(vx, vy, canvasW, canvasH) {
  const vw = video ? video.videoWidth : 0;
  const vh = video ? video.videoHeight : 0;
  if (!vw || !vh) return { x: vx * canvasW, y: vy * canvasH };
  const crop = computeCoverCrop(vw, vh, canvasW, canvasH);
  return {
    x: crop.offsetX + vx * crop.drawW,
    y: crop.offsetY + vy * crop.drawH,
  };
}

function updateVioDiag() {
  if (!vioDiag) return;
  const src = vioActive ? "server-vio" : vioStatus.enabled ? "standby(6dof)" : "off";
  const camStr = vioCamPos ? vioCamPos.map((v) => v.toFixed(2)).join(",") : "—";
  const activeEntry = placedAssets.find((a) => a.anchor_id === activeAnchorId) || placedAssets[placedAssets.length - 1];
  const worldStr = activeEntry && activeEntry.position ? activeEntry.position.map((v) => v.toFixed(2)).join(",") : "—";
  const proj = activeEntry ? vioProjections.get(activeEntry.anchor_id) : null;
  const projStr = proj && proj.visible ? `${proj.norm_x.toFixed(2)},${proj.norm_y.toFixed(2)} d=${proj.distance_meters.toFixed(2)}m` : proj ? "hidden" : "—";
  vioDiag.textContent = `6DoF: ${vioTrackingState} src=${src} | cam=[${camStr}] | m=${vioMatches} inl=${vioInliers} err=${vioReprojPx ?? "—"}px | ws=${vioWsFrames} ${vioFps.toFixed(1)}fps ${Math.round(vioRttMs)}ms | w=[${worldStr}] p=(${projStr})`;
}

function setStatus(text, reticleMode) {
  statusMsg.textContent = text;
  if (reticleMode) {
    reticle.className = reticleMode;
  }
}

function updateCamDiag(extra) {
  const tracks = stream ? stream.getVideoTracks() : [];
  const tState = tracks.length > 0 ? tracks.map((t) => t.readyState).join(",") : "none";
  const rs = video ? video.readyState : 0;
  const vw = video ? video.videoWidth : 0;
  const vh = video ? video.videoHeight : 0;
  const hasSrc = Boolean(video && video.srcObject);
  camDiag.textContent = `Cam: ${stream ? "active" : "idle"} | src=${hasSrc} | tracks=${tracks.length}(${tState}) | rs=${rs} | ${vw}x${vh}${extra ? " | " + extra : ""}`;
}

window.addEventListener("error", (ev) => {
  const msg = ev.message || "JS runtime error";
  setStatus(`JS error: ${msg}`, "error");
  updateCamDiag(`err=${msg}`);
});
window.addEventListener("unhandledrejection", (ev) => {
  const msg = ev.reason?.message || String(ev.reason || "Promise rejection");
  setStatus(`Async error: ${msg}`, "error");
  updateCamDiag(`rej=${msg}`);
});

function updateWarning() {
  if (!depthStatus || !depthStatus.enabled) {
    warningBanner.hidden = false;
    warningBanner.textContent =
      "Experimental depth bridge is DISABLED (GEOTAG_EXPERIMENTAL_DEPTH=false). Camera, Assets, GPS & Stamp still work.";
    return;
  }
  const modelDomain = (depthStatus.model_domain || "indoor").toLowerCase();
  const reqDomain = domainSelect.value;
  if (modelDomain !== reqDomain) {
    warningBanner.hidden = false;
    warningBanner.textContent = `Warning: Loaded model is '${modelDomain}' (Hypersim, max 20 m). '${reqDomain}' depth is NOT validated.`;
  } else {
    warningBanner.hidden = true;
  }
}

function updateSensorUi() {
  sensorBadge.textContent = `IMU: ${motionState} | GPS: ${gpsState}`;
  const gpsText = lastGps
    ? `${lastGps.latitude.toFixed(5)}, ${lastGps.longitude.toFixed(5)} (±${lastGps.accuracy_meters.toFixed(1)}m)`
    : "—";
  if (vioActive) {
    const posStr = vioCamPos ? vioCamPos.map((v) => v.toFixed(2)).join(",") : "—";
    sensorDetail.textContent = `6DoF XFeat: ${vioTrackingState} | inl=${vioInliers} kf=${vioKeyframes} err=${vioReprojPx ?? "—"}px ${Math.round(vioInfMs)}/${Math.round(vioRttMs)}ms | pos=[${posStr}]m`;
  } else {
    sensorDetail.textContent = `Mode: 3DoF orientation + ML depth assist (tap 6DoF Track for XFeat PnP) | GPS: ${gpsText} | Accel: ${lastAccel} | Gyro: ${lastGyro}`;
  }
}

function updateAssetControls() {
  const hasActive = Boolean(activeAnchorId && placedAssets.some((a) => a.anchor_id === activeAnchorId));
  btnVio.disabled = !stream || !vioStatus.enabled;
  btnVio.textContent = vioActive ? "Stop 6DoF" : "6DoF Track";
  btnVio.classList.toggle("active-toggle", vioActive);
  // Allow Apply Asset whenever camera+icon ready (if 6DoF is standby, Apply auto-initializes 6DoF first!)
  btnApply.disabled = !stream || !selectedIcon || (vioActive && vioTrackingState !== "tracking");
  updateVioDiag();
  btnApply.textContent = movingAnchorId ? "Apply Move" : "Apply Asset";
  btnMove.disabled = !stream || !hasActive;
  btnMove.textContent = movingAnchorId ? "Cancel Move" : "Move";
  btnMove.classList.toggle("moving", Boolean(movingAnchorId));
  btnRemove.disabled = !stream || !hasActive;
  anchorCountEl.textContent = `${placedAssets.length} placed`;

  if (placedAssets.length === 0) {
    anchorStrip.hidden = true;
    anchorStrip.innerHTML = "";
  } else {
    anchorStrip.hidden = false;
    anchorStrip.innerHTML = "";
    for (const entry of placedAssets) {
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = "placed-pill" + (entry.anchor_id === activeAnchorId ? " active" : "");
      pill.textContent = `${entry.icon_name} (${entry.distance_meters.toFixed(1)}m)`;
      pill.onclick = () => {
        activeAnchorId = entry.anchor_id;
        if (movingAnchorId && movingAnchorId !== entry.anchor_id) movingAnchorId = null;
        updateAssetControls();
      };
      anchorStrip.appendChild(pill);
    }
  }
}

function updateSelectedUi() {
  if (!selectedIcon) {
    selectedThumb.hidden = true;
    selectedName.textContent = "No asset selected";
    selectedSub.textContent = "Tap Assets to pick (358 icons)";
  } else {
    selectedThumb.hidden = false;
    selectedThumb.src = selectedIcon.raw_url;
    selectedName.textContent = selectedIcon.subtitle
      ? `${selectedIcon.name} ${selectedIcon.subtitle}`
      : selectedIcon.name;
    selectedSub.textContent = `${selectedIcon.category_name} / ${selectedIcon.subcategory_name}`;
  }
  updateAssetControls();
}

function renderIconStrip() {
  const catId = catSelect.value;
  const subId = subSelect.value;
  const visible = catalog.icons.filter(
    (ic) => ic.category_id === catId && (subId === ALL_SUBCATEGORIES || ic.subcategory_id === subId)
  );
  drawerTitle.textContent = `Engineering Assets (${visible.length} / ${catalog.icons.length})`;
  iconStrip.innerHTML = "";
  for (const ic of visible) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "icon-card" + (selectedIcon && selectedIcon.id === ic.id ? " selected" : "");
    btn.innerHTML = `<img loading="lazy" alt="" src="${ic.raw_url}" /><span></span>`;
    btn.querySelector("span").textContent = ic.name;
    btn.onclick = () => {
      selectedIcon = ic;
      updateSelectedUi();
      renderIconStrip();
      assetDrawer.hidden = true;
      if (sessionId) {
        fetch(`/api/v1/sessions/${sessionId}/select-icon`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ icon_id: ic.id }),
        }).catch(() => {});
      }
      setStatus(`Selected: ${ic.name}`);
    };
    iconStrip.appendChild(btn);
  }
}

function populateSubcategories() {
  const cat = catalog.categories.find((c) => c.id === catSelect.value);
  subSelect.innerHTML = "";
  const allOpt = document.createElement("option");
  allOpt.value = ALL_SUBCATEGORIES;
  allOpt.textContent = `All subcategories (${cat ? cat.subcategories.length : 0})`;
  subSelect.appendChild(allOpt);
  subSelect.value = ALL_SUBCATEGORIES;
  if (cat) {
    for (const sub of cat.subcategories) {
      const opt = document.createElement("option");
      opt.value = sub.id;
      opt.textContent = sub.name;
      subSelect.appendChild(opt);
    }
  }
  // Only load thumbnail PNGs when the user actually opens the Assets drawer
  if (!assetDrawer.hidden) {
    renderIconStrip();
  }
}

async function checkServerAndCatalog() {
  try {
    const [hRes, dRes, cRes, vRes] = await Promise.all([
      fetch("/api/v1/health"),
      fetch("/api/v1/experimental/depth/status"),
      fetch("/api/v1/catalog"),
      fetch("/api/v1/experimental/vio/status"),
    ]);
    const health = hRes.ok ? await hRes.json() : null;
    depthStatus = dRes.ok ? await dRes.json() : { enabled: false };
    vioStatus = vRes.ok ? await vRes.json() : { enabled: false };
    const devLabel = depthStatus.active_device || depthStatus.requested_device || "off";
    serverBadge.textContent = health
      ? `API v${health.version} | Depth: ${depthStatus.enabled ? devLabel : "off"} | 6DoF: ${vioStatus.enabled ? "on" : "off"}`
      : "API error";

    if (cRes.ok) {
      catalog = await cRes.json();
      catSelect.innerHTML = "";
      for (const cat of catalog.categories) {
        const opt = document.createElement("option");
        opt.value = cat.id;
        opt.textContent = cat.name;
        catSelect.appendChild(opt);
      }
      if (catalog.categories.length > 0) {
        catSelect.value = catalog.categories[0].id;
      }
      if (catalog.icons.length > 0 && !selectedIcon) {
        selectedIcon = catalog.icons[0];
      }
      populateSubcategories();
      updateSelectedUi();
      btnAssets.textContent = `Assets (${catalog.icons.length})`;
    }
    updateWarning();
  } catch (err) {
    serverBadge.textContent = "API unreachable";
    setStatus(`API check failed: ${err.message}`, "error");
  }
}

function requestMotionPermissionsSync() {
  // CRITICAL on iOS Safari: call requestPermission synchronously inside user tap handler BEFORE any await
  let motionP = Promise.resolve("not-required");
  let orientP = Promise.resolve("not-required");
  if (typeof DeviceMotionEvent === "undefined") {
    motionP = Promise.resolve("unavailable");
  } else if (typeof DeviceMotionEvent.requestPermission === "function") {
    motionP = DeviceMotionEvent.requestPermission()
      .then((r) => (r === "granted" ? "granted" : "denied"))
      .catch(() => "denied");
  }
  if (typeof DeviceOrientationEvent !== "undefined" && typeof DeviceOrientationEvent.requestPermission === "function") {
    orientP = DeviceOrientationEvent.requestPermission()
      .then((r) => (r === "granted" ? "granted" : "denied"))
      .catch(() => "denied");
  }
  return Promise.all([motionP, orientP]);
}

// --- Minimal 3DoF orientation quaternion math (rotation/tilt only, NOT 6DoF translation) ---
function eulerToDeviceQuat(alphaDeg, betaDeg, gammaDeg, screenAngleDeg) {
  const deg = Math.PI / 180;
  const a = (alphaDeg || 0) * deg;
  const b = (betaDeg || 0) * deg;
  const g = (gammaDeg || 0) * deg;
  // W3C DeviceOrientation Z-X'-Y'' intrinsic Tait-Bryan -> quaternion
  const c1 = Math.cos(a / 2), s1 = Math.sin(a / 2);
  const c2 = Math.cos(b / 2), s2 = Math.sin(b / 2);
  const c3 = Math.cos(g / 2), s3 = Math.sin(g / 2);
  let qw = c1 * c2 * c3 - s1 * s2 * s3;
  let qx = c1 * s2 * c3 - s1 * c2 * s3;
  let qy = c1 * c2 * s3 + s1 * s2 * c3;
  let qz = s1 * c2 * c3 + c1 * s2 * s3;

  // Align rear camera axis (-Z in device frame) with screen orientation
  const q1 = [-Math.SQRT1_2, 0, 0, Math.SQRT1_2]; // -PI/2 around X
  let r = quatMul([qx, qy, qz, qw], q1);
  if (screenAngleDeg) {
    const half = -screenAngleDeg * deg * 0.5;
    r = quatMul(r, [0, 0, Math.sin(half), Math.cos(half)]);
  }
  return quatNorm(r);
}

function quatMul(a, b) {
  return [
    a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
    a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
    a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
    a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2],
  ];
}

function quatConj(q) {
  return [-q[0], -q[1], -q[2], q[3]];
}

function quatNorm(q) {
  const len = Math.hypot(q[0], q[1], q[2], q[3]) || 1;
  return [q[0] / len, q[1] / len, q[2] / len, q[3] / len];
}

function quatRotateVec(q, v) {
  const t = quatMul(quatMul(q, [v[0], v[1], v[2], 0]), quatConj(q));
  return [t[0], t[1], t[2]];
}

function screenRayToCamDir(nx, ny, width, height) {
  const vFovRad = (DEFAULT_VFOV_DEG * Math.PI) / 180;
  const tanHalfV = Math.tan(vFovRad / 2);
  const aspect = height > 0 ? width / height : 9 / 16;
  const x = (nx - 0.5) * 2 * tanHalfV * aspect;
  const y = (0.5 - ny) * 2 * tanHalfV;
  const z = -1;
  const len = Math.hypot(x, y, z) || 1;
  return [x / len, y / len, z / len];
}

function projectWorldDirToScreen(worldDir, camQuat, width, height) {
  if (!camQuat) {
    // NEVER silently pin an asset to the reticle when orientation is unavailable!
    return { x: 0, y: 0, visible: false };
  }
  const camDir = quatRotateVec(quatConj(camQuat), worldDir);
  if (camDir[2] >= -0.05) {
    return { x: 0, y: 0, visible: false };
  }
  const vFovRad = (DEFAULT_VFOV_DEG * Math.PI) / 180;
  const tanHalfV = Math.tan(vFovRad / 2);
  const aspect = height > 0 ? width / height : 9 / 16;
  const ndcX = camDir[0] / (-camDir[2] * tanHalfV * aspect);
  const ndcY = camDir[1] / (-camDir[2] * tanHalfV);
  return {
    x: (ndcX * 0.5 + 0.5) * width,
    y: (0.5 - ndcY * 0.5) * height,
    visible: Math.abs(ndcX) <= 1.25 && Math.abs(ndcY) <= 1.25,
  };
}

function attachSensorListeners() {
  if (listenersAttached) return;
  listenersAttached = true;

  window.addEventListener("devicemotion", (ev) => {
    const a = ev.accelerationIncludingGravity;
    const r = ev.rotationRate;
    if (a && Number.isFinite(a.x)) {
      lastAccel = `${a.x.toFixed(1)},${a.y.toFixed(1)},${a.z.toFixed(1)}`;
    }
    if (r && Number.isFinite(r.alpha)) {
      lastGyro = `${r.alpha.toFixed(0)},${r.beta.toFixed(0)},${r.gamma.toFixed(0)}°/s`;
    }
    updateSensorUi();
  });

  window.addEventListener("deviceorientation", (ev) => {
    if (ev.alpha === null && ev.beta === null && ev.gamma === null) return;
    const screenAngle =
      (window.screen && window.screen.orientation && window.screen.orientation.angle) ||
      window.orientation ||
      0;
    liveQuat = eulerToDeviceQuat(ev.alpha, ev.beta, ev.gamma, Number(screenAngle) || 0);
  });
}

function loadMarkerImage(icon) {
  const existing = markerImgCache.get(icon.id);
  if (existing) return Promise.resolve(existing);
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => {
      markerImgCache.set(icon.id, img);
      resolve(img);
    };
    img.onerror = () => reject(new Error(`Failed to load marker image for ${icon.name}`));
    img.src = icon.marker_url;
  });
}

function resizeOverlayCanvas() {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(1, Math.round(window.innerWidth * dpr));
  const h = Math.max(1, Math.round(window.innerHeight * dpr));
  if (overlayCanvas.width !== w || overlayCanvas.height !== h) {
    overlayCanvas.width = w;
    overlayCanvas.height = h;
  }
}

function drawPlacedMarkersOntoContext(ctx, width, height, camQuat) {
  const shortSide = Math.min(width, height);
  for (const entry of placedAssets) {
    const img = markerImgCache.get(entry.icon_id);
    if (!img) continue;

    let proj;
    let renderDist = entry.distance_meters;
    if (vioActive) {
      if (vioTrackingState !== "tracking") {
        // Tracking lost (e.g. looked away): keep world coords frozen, never follow camera!
        continue;
      }
      const vp = vioProjections.get(entry.anchor_id);
      if (!vp || !vp.visible) continue;
      // Gentle smoothing on server-side 6DoF projection in video-norm coords, then map through exact cover crop!
      const prev = vioSmoothed.get(entry.anchor_id);
      const sx = prev ? prev.x + (vp.norm_x - prev.x) * 0.6 : vp.norm_x;
      const sy = prev ? prev.y + (vp.norm_y - prev.y) * 0.6 : vp.norm_y;
      const sd = prev ? prev.dist + (vp.distance_meters - prev.dist) * 0.5 : vp.distance_meters;
      vioSmoothed.set(entry.anchor_id, { x: sx, y: sy, dist: sd });
      const px = videoNormToCanvasPx(sx, sy, width, height);
      proj = { x: px.x, y: px.y, visible: true };
      renderDist = sd;
    } else {
      // Never fall back to screen-pinned coordinates!
      if (!entry.world_dir || !camQuat) continue;
      proj = projectWorldDirToScreen(entry.world_dir, camQuat, width, height);
      if (!proj.visible) continue;
    }

    // Perspective-aware sizing (grows when walking closer, shrinks when stepping back)
    const distScale = Math.min(1.65, Math.max(0.45, 2.0 / Math.max(0.5, renderDist)));
    const drawW = shortSide * 0.24 * distScale;
    const drawH = drawW * (768 / 512);
    const drawX = proj.x - drawW / 2;
    const drawY = proj.y - drawH * MARKER_PIN_V;

    ctx.drawImage(img, drawX, drawY, drawW, drawH);

    // Subtle selection ring around active anchor pin
    if (entry.anchor_id === activeAnchorId && ctx === overlayCtx) {
      ctx.save();
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = Math.max(2, width * 0.005);
      ctx.beginPath();
      ctx.arc(proj.x, proj.y, Math.max(10, drawW * 0.14), 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }
  }
}

function startOverlayLoop() {
  if (rafId !== null) return;
  const tick = () => {
    resizeOverlayCanvas();
    overlayCtx.clearRect(0, 0, overlayCanvas.width, overlayCanvas.height);
    if (stream && placedAssets.length > 0) {
      drawPlacedMarkersOntoContext(overlayCtx, overlayCanvas.width, overlayCanvas.height, liveQuat);
    }
    rafId = requestAnimationFrame(tick);
  };
  rafId = requestAnimationFrame(tick);
}

function stopOverlayLoop() {
  if (rafId !== null) {
    cancelAnimationFrame(rafId);
    rafId = null;
  }
  overlayCtx.clearRect(0, 0, overlayCanvas.width, overlayCanvas.height);
}

async function applyOrMoveAsset() {
  if (!stream) return;

  // NEVER silently fall back to 3DoF when Server-VIO 6DoF is enabled!
  if (vioStatus.enabled && !vioActive) {
    setStatus("Starting 6DoF XFeat tracking before placing asset…", "busy");
    const ok = await startVioTracking();
    if (!ok || !vioActive) {
      return;
    }
  }

  const vw = overlayCanvas.width || window.innerWidth;
  const vh = overlayCanvas.height || window.innerHeight;
  const videoReticle = screenNormToVideoNorm(RETICLE_X, RETICLE_Y);
  const estDist =
    lastDepthEstimate && Number.isFinite(lastDepthEstimate)
      ? Math.min(15.0, Math.max(0.4, lastDepthEstimate))
      : 2.0;

  const camDir = screenRayToCamDir(RETICLE_X, RETICLE_Y, vw, vh);
  const worldDir = liveQuat ? quatRotateVec(liveQuat, camDir) : null;
  const position = worldDir
    ? [worldDir[0] * estDist, worldDir[1] * estDist, worldDir[2] * estDist]
    : [camDir[0] * estDist, camDir[1] * estDist, camDir[2] * estDist];
  const nowIso = new Date().toISOString();

  if (movingAnchorId) {
    const target = placedAssets.find((a) => a.anchor_id === movingAnchorId);
    if (target) {
      if (vioActive && sessionId) {
        const vf = new FormData();
        vf.append("anchor_id", target.anchor_id);
        vf.append("norm_x", String(videoReticle.x));
        vf.append("norm_y", String(videoReticle.y));
        vf.append("icon_id", target.icon_id);
        vf.append("icon_name", target.icon_name);
        if (lastDepthEstimate !== null) vf.append("depth_override_m", String(lastDepthEstimate));
        const r = await fetch(`/api/v1/experimental/vio/${sessionId}/anchor`, { method: "POST", body: vf });
        if (r.ok) {
          const d = await r.json();
          target.position = d.position_world;
          target.distance_meters = d.distance_meters;
          vioSmoothed.delete(target.anchor_id);
          setStatus(`Moved ${target.icon_name} in 6DoF world space (${d.scale_source}).`, "ready");
        }
      } else {
        target.world_dir = worldDir;
        target.screen_x = videoReticle.x;
        target.screen_y = videoReticle.y;
        target.distance_meters = estDist;
        target.position = position;
        setStatus(`Moved ${target.icon_name} (3DoF direction, ~${estDist.toFixed(2)}m).`, "ready");
      }
      target.updated_at_iso = nowIso;
    }
    movingAnchorId = null;
    updateAssetControls();
    return;
  }

  if (!selectedIcon) {
    setStatus("Tap Assets to pick an engineering icon first.");
    return;
  }

  btnApply.disabled = true;
  try {
    await loadMarkerImage(selectedIcon);
    anchorSeq += 1;
    const aid = `anchor-${anchorSeq}`;
    let finalPos = position;
    let finalDist = estDist;
    let placeNote = lastDepthEstimate !== null ? `ML est ${estDist.toFixed(2)}m` : "default 2.0m";
    if (vioActive && sessionId) {
      const vf = new FormData();
      vf.append("anchor_id", aid);
      vf.append("norm_x", String(videoReticle.x));
      vf.append("norm_y", String(videoReticle.y));
      vf.append("icon_id", selectedIcon.id);
      vf.append("icon_name", selectedIcon.name);
      if (lastDepthEstimate !== null) vf.append("depth_override_m", String(lastDepthEstimate));
      const vr = await fetch(`/api/v1/experimental/vio/${sessionId}/anchor`, { method: "POST", body: vf });
      const vd = await vr.json();
      if (!vr.ok) throw new Error(vd?.error?.message || `6DoF anchor HTTP ${vr.status}`);
      finalPos = vd.position_world;
      finalDist = vd.distance_meters;
      vioProjections.set(aid, {
        anchor_id: aid,
        visible: true,
        norm_x: videoReticle.x,
        norm_y: videoReticle.y,
        distance_meters: finalDist,
        position_world: finalPos,
      });
      placeNote = `6DoF world [${finalPos.map((v) => v.toFixed(2)).join(",")}] (${vd.scale_source})`;
    }
    const scaleVal = Math.round(Math.min(1.6, Math.max(0.08, (finalDist * 0.79 * 0.22) / 0.96)) * 1000) / 1000;
    const anchor = {
      anchor_id: aid,
      icon_id: selectedIcon.id,
      icon_name: selectedIcon.name,
      icon_subtitle: selectedIcon.subtitle || null,
      category_id: selectedIcon.category_id,
      category_name: selectedIcon.category_name,
      subcategory_id: selectedIcon.subcategory_id,
      subcategory_name: selectedIcon.subcategory_name,
      position: finalPos,
      rotation: [0, 0, 0],
      scale: [scaleVal, scaleVal, scaleVal],
      surface_type: lastDepthEstimate !== null ? "estimated-surface" : "feature-point",
      created_at_iso: nowIso,
      updated_at_iso: nowIso,
      world_dir: worldDir,
      screen_x: videoReticle.x,
      screen_y: videoReticle.y,
      distance_meters: finalDist,
    };
    placedAssets.push(anchor);
    activeAnchorId = anchor.anchor_id;
    const modeNote = vioActive ? placeNote : worldDir ? `3DoF locked, ${placeNote}` : `NO IMU — enable 6DoF Track`;
    setStatus(`Applied ${anchor.icon_name} (${modeNote}).`, "ready");
  } catch (err) {
    setStatus(`Apply failed: ${err.message}`, "error");
  } finally {
    updateAssetControls();
  }
}

function removeActiveAnchor() {
  if (!activeAnchorId) return;
  const idx = placedAssets.findIndex((a) => a.anchor_id === activeAnchorId);
  if (idx === -1) return;
  const [removed] = placedAssets.splice(idx, 1);
  vioProjections.delete(removed.anchor_id);
  vioSmoothed.delete(removed.anchor_id);
  if (vioActive && sessionId) {
    fetch(`/api/v1/experimental/vio/${sessionId}/anchor/${removed.anchor_id}`, { method: "DELETE" }).catch(() => {});
  }
  if (movingAnchorId === removed.anchor_id) movingAnchorId = null;
  activeAnchorId = placedAssets.length > 0 ? placedAssets[placedAssets.length - 1].anchor_id : null;
  setStatus(`Removed ${removed.icon_name}.`);
  updateAssetControls();
}

function sendNextVioFrame() {
  if (!vioActive || !vioLoopActive || !vioWs || vioWs.readyState !== WebSocket.OPEN || vioInFlight || !stream) {
    return;
  }
  vioInFlight = true;
  grabVideoBlob(512, 0.72, false)
    .then(async (blob) => {
      if (!vioActive || !vioWs || vioWs.readyState !== WebSocket.OPEN) {
        vioInFlight = false;
        return;
      }
      const buf = await blob.arrayBuffer();
      vioLastSentMs = performance.now();
      vioWs.send(buf);
    })
    .catch(() => {
      vioInFlight = false;
    });
}

function stopVioTracking() {
  vioLoopActive = false;
  vioActive = false;
  vioInFlight = false;
  vioTrackingState = "idle";
  vioMatches = 0;
  vioInliers = 0;
  vioReprojPx = null;
  vioWsFrames = 0;
  vioFps = 0;
  vioFpsWinCount = 0;
  vioFpsWinStart = 0;
  vioProjections.clear();
  vioSmoothed.clear();
  vioCamPos = null;
  if (vioWs) {
    try {
      vioWs.close();
    } catch {}
    vioWs = null;
  }
  if (sessionId) {
    fetch(`/api/v1/experimental/vio/${sessionId}`, { method: "DELETE" }).catch(() => {});
  }
  updateAssetControls();
  updateSensorUi();
}

async function startVioTracking() {
  if (!stream || !vioStatus.enabled) return false;
  if (!sessionId) {
    const sr = await fetch("/api/v1/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        platform: "web",
        tracking_source: "server-vio",
        initial_icon_id: selectedIcon ? selectedIcon.id : undefined,
      }),
    });
    if (!sr.ok) {
      setStatus("Failed to create backend session for 6DoF tracking.", "error");
      return false;
    }
    sessionId = (await sr.json()).session_id;
  }

  btnVio.disabled = true;
  setStatus("Initializing 6DoF XFeat keyframe + OpenVINO metric depth…", "busy");
  try {
    const kfBlob = await grabVideoBlob(512, 0.82, false);
    const form = new FormData();
    form.append("image", kfBlob, "kf0.jpg");
    form.append("vertical_fov_deg", String(DEFAULT_VFOV_DEG));
    form.append("use_depth_scale", "true");
    const initRes = await fetch(`/api/v1/experimental/vio/${sessionId}/init`, { method: "POST", body: form });
    const initData = await initRes.json();
    if (!initRes.ok) throw new Error(initData?.error?.message || `VIO init HTTP ${initRes.status}`);

    vioActive = true;
    vioLoopActive = true;
    vioTrackingState = "tracking";
    vioWsFrames = 0;
    vioFps = 0;
    vioFpsWinCount = 0;
    vioFpsWinStart = performance.now();
    vioKeyframes = initData.keyframe_count;
    vioCamPos = initData.camera_position;
    reticleReadout.textContent = `6DoF Ready (${initData.map_points} pts, ${initData.scale_source})`;

    const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${wsProto}//${window.location.host}/api/v1/experimental/vio/ws/${sessionId}`);
    vioWs = ws;
    ws.onopen = () => {
      setStatus("6DoF XFeat tracking live! Tap Apply Asset, then move phone.", "ready");
      sendNextVioFrame();
    };
    ws.onmessage = (ev) => {
      vioInFlight = false;
      const now = performance.now();
      vioRttMs = now - vioLastSentMs;
      vioWsFrames += 1;
      vioFpsWinCount += 1;
      if (now - vioFpsWinStart >= 1000) {
        vioFps = (vioFpsWinCount * 1000) / (now - vioFpsWinStart);
        vioFpsWinCount = 0;
        vioFpsWinStart = now;
      }
      try {
        const msg = JSON.parse(ev.data);
        if (msg.error) {
          vioTrackingState = "lost";
        } else {
          vioTrackingState = msg.tracking_state;
          vioMatches = msg.matches || 0;
          vioInliers = msg.inliers || 0;
          vioReprojPx = msg.med_reproj_px;
          vioInfMs = msg.inference_ms || 0;
          vioKeyframes = msg.keyframe_count || 1;
          vioCamPos = msg.camera_position;
          vioProjections.clear();
          if (Array.isArray(msg.projected_anchors)) {
            for (const p of msg.projected_anchors) {
              vioProjections.set(p.anchor_id, p);
            }
          }
          reticleReadout.textContent =
            vioTrackingState === "tracking"
              ? `6DoF LOCK (${vioInliers} inl, ${vioFps.toFixed(1)}fps${msg.relocalized ? " RELOC" : ""})`
              : "6DoF LOST — return to scene";
          reticle.className = vioTrackingState === "tracking" ? "ready" : "error";
        }
      } catch {}
      updateSensorUi();
      updateAssetControls();
      if (vioLoopActive) {
        setTimeout(sendNextVioFrame, 25);
      }
    };
    ws.onerror = () => {
      setStatus("6DoF WebSocket error.", "error");
    };
    ws.onclose = () => {
      if (vioActive) stopVioTracking();
    };
    updateAssetControls();
    return true;
  } catch (err) {
    setStatus(`6DoF init failed: ${err.message}`, "error");
    stopVioTracking();
    return false;
  } finally {
    updateAssetControls();
  }
}

function fetchFreshGps() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) {
      gpsState = "unavailable";
      updateSensorUi();
      reject(new Error("Geolocation API unavailable."));
      return;
    }
    gpsState = "fetching";
    updateSensorUi();
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        lastGps = {
          latitude: pos.coords.latitude,
          longitude: pos.coords.longitude,
          accuracy_meters: pos.coords.accuracy,
          timestamp_ms: Math.round(pos.timestamp),
        };
        gpsState = "ok";
        updateSensorUi();
        resolve(lastGps);
      },
      (err) => {
        gpsState = err.code === 1 ? "denied" : "error";
        updateSensorUi();
        reject(new Error(err.message || "GPS failed"));
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 0 }
    );
  });
}

function grabVideoBlob(maxEdge, quality, includePlacedAssets) {
  return new Promise((resolve, reject) => {
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh) {
      reject(new Error("Video stream not ready yet."));
      return;
    }
    const scale = maxEdge ? Math.min(1, maxEdge / Math.max(vw, vh)) : 1;
    const w = Math.max(1, Math.round(vw * scale));
    const h = Math.max(1, Math.round(vh * scale));
    grabCanvas.width = w;
    grabCanvas.height = h;
    const ctx = grabCanvas.getContext("2d");
    ctx.drawImage(video, 0, 0, w, h);
    if (includePlacedAssets && placedAssets.length > 0) {
      drawPlacedMarkersOntoContext(ctx, w, h, liveQuat);
    }
    grabCanvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error("Canvas encode failed."))),
      "image/jpeg",
      quality
    );
  });
}

function updateTemporalUi() {
  const n = depthSamples.length;
  if (n === 0) {
    temporalStatus.textContent =
      "Temporal (n=0): std — · range — | Source: monocular-ml-estimate (not ground truth)";
    return;
  }
  const mean = depthSamples.reduce((a, b) => a + b, 0) / n;
  const variance = depthSamples.reduce((a, b) => a + (b - mean) ** 2, 0) / n;
  const std = Math.sqrt(variance);
  const range = Math.max(...depthSamples) - Math.min(...depthSamples);
  temporalStatus.textContent = `Temporal (n=${n}): mean ${mean.toFixed(2)}m · std ${std.toFixed(3)}m · range ${range.toFixed(3)}m | monocular-ml-estimate`;
}

function appendLogRow(row) {
  logRows.push(row);
  logWrap.hidden = false;
  btnExport.disabled = false;
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td>${logRows.length}</td>
    <td>${row.domain.slice(0, 3)}</td>
    <td>${row.surface}</td>
    <td>${row.est.toFixed(2)}</td>
    <td>${row.actual !== null ? row.actual.toFixed(2) : "—"}</td>
    <td>${row.relErr !== null ? row.relErr.toFixed(1) : "—"}</td>
    <td>${Math.round(row.infMs)}</td>
    <td>${Math.round(row.rttMs)}</td>
  `;
  logBody.prepend(tr);
}

async function measureDepth() {
  if (inFlight || !stream) return;
  inFlight = true;
  btnMeasure.disabled = true;
  reticle.className = "busy";
  try {
    // Raw camera frame (never include overlaid asset icons in depth inference!)
    const blob = await grabVideoBlob(MAX_GRAB_EDGE, 0.8, false);
    const form = new FormData();
    form.append("image", blob, "frame.jpg");
    form.append("point_json", JSON.stringify({ x: RETICLE_X, y: RETICLE_Y, space: "normalized" }));
    form.append("domain", domainSelect.value);
    form.append("surface_type", surfaceSelect.value);
    if (actualInput.value.trim()) {
      form.append("actual_distance_m", actualInput.value.trim());
    }
    if (notesInput.value.trim()) {
      form.append("notes", notesInput.value.trim());
    }
    form.append(
      "device_info_json",
      JSON.stringify({
        user_agent: navigator.userAgent,
        video_w: video.videoWidth,
        video_h: video.videoHeight,
        screen_w: window.innerWidth,
        screen_h: window.innerHeight,
        gps: lastGps,
      })
    );

    const t0 = performance.now();
    const res = await fetch("/api/v1/experimental/depth/estimate", { method: "POST", body: form });
    const rttMs = performance.now() - t0;
    const data = await res.json();
    if (!res.ok) throw new Error(data?.error?.message || `HTTP ${res.status}`);

    const est = Number(data.depth_meters);
    lastDepthEstimate = est;
    depthSamples.push(est);
    if (depthSamples.length > 30) depthSamples.shift();

    mEst.textContent = `${est.toFixed(2)} m`;
    mLat.textContent = `${Math.round(data.inference_ms)}/${Math.round(rttMs)}ms`;
    if (data.error_metrics) {
      mAbs.textContent = `${data.error_metrics.abs_error_m.toFixed(2)} m`;
      mRel.textContent = `${data.error_metrics.rel_error_pct.toFixed(1)}%`;
    } else {
      mAbs.textContent = "—";
      mRel.textContent = "—";
    }

    reticleReadout.textContent = `Est: ${est.toFixed(2)} m (±${data.patch_std_meters.toFixed(2)}m)`;
    updateTemporalUi();
    appendLogRow({
      timestamp: data.timestamp_iso,
      domain: data.requested_domain,
      modelDomain: data.model_domain,
      surface: surfaceSelect.value,
      est,
      patchStd: data.patch_std_meters,
      actual: data.error_metrics ? data.error_metrics.actual_distance_m : null,
      absErr: data.error_metrics ? data.error_metrics.abs_error_m : null,
      relErr: data.error_metrics ? data.error_metrics.rel_error_pct : null,
      bias: data.error_metrics ? data.error_metrics.signed_bias_m : null,
      infMs: data.inference_ms,
      serverMs: data.server_processing_ms,
      rttMs,
      device: data.device,
      notes: notesInput.value.trim(),
    });

    const msg = data.suitability_warning
      ? data.suitability_warning
      : `Depth ${est.toFixed(2)} m on ${data.device} (${data.inference_ms} ms inf, ${Math.round(rttMs)} ms RTT).`;
    setStatus(msg, "ready");
    if (!depthStatus || !depthStatus.loaded) {
      void checkServerAndCatalog();
    }
  } catch (err) {
    setStatus(`Depth error: ${err.message}`, "error");
  } finally {
    inFlight = false;
    btnMeasure.disabled = !stream;
  }
}

async function captureAndStamp() {
  if (!stream) return;
  btnCapture.disabled = true;
  try {
    setStatus("Acquiring fresh GPS & stamping…", "busy");
    const gps = await fetchFreshGps();
    // Composite live camera + applied asset markers (UI reticle & HUD excluded)
    const blob = await grabVideoBlob(0, 0.92, true);
    const anchorsPayload = placedAssets.map((a) => ({
      anchor_id: a.anchor_id,
      icon_id: a.icon_id,
      icon_name: a.icon_name,
      icon_subtitle: a.icon_subtitle,
      category_id: a.category_id,
      category_name: a.category_name,
      subcategory_id: a.subcategory_id,
      subcategory_name: a.subcategory_name,
      position: a.position,
      rotation: a.rotation,
      scale: a.scale,
      surface_type: a.surface_type,
      created_at_iso: a.created_at_iso,
      updated_at_iso: a.updated_at_iso,
    }));

    const form = new FormData();
    form.append("image", blob, "capture.jpg");
    form.append("anchors_json", JSON.stringify(anchorsPayload));
    form.append("gps_json", JSON.stringify(gps));
    form.append("timezone", Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
    form.append("tracking_source", vioActive ? "server-vio" : "3dof-orientation");
    form.append("require_location", "true");
    form.append("require_stamp", "true");
    form.append("output_format", "jpeg");

    const res = await fetch("/api/v1/captures", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data?.error?.message || `HTTP ${res.status}`);

    stampImg.src = data.image_uri;
    stampMeta.textContent = `${data.width}x${data.height} | stamped=${data.stamped} | assets=${data.assets.length} | geo=${data.location_stamp?.geocoding_status} | ${data.location_stamp?.address || "address unavailable"}`;
    stampPreview.hidden = false;
    setStatus(`Stamped capture ready (${data.assets.length} asset(s)).`, "ready");
  } catch (err) {
    setStatus(`Capture failed: ${err.message}`, "error");
  } finally {
    btnCapture.disabled = !stream;
  }
}

function stopAuto() {
  if (autoTimer !== null) {
    clearInterval(autoTimer);
    autoTimer = null;
  }
  btnAuto.textContent = "Auto 1 Hz";
  btnAuto.classList.remove("active-toggle");
}

function stopCamera() {
  stopAuto();
  stopVioTracking();
  stopOverlayLoop();
  if (stream) {
    for (const track of stream.getTracks()) track.stop();
    stream = null;
  }
  video.srcObject = null;
  // Clear all session placed assets on stop
  placedAssets.length = 0;
  activeAnchorId = null;
  movingAnchorId = null;
  if (sessionId) {
    const sid = sessionId;
    sessionId = null;
    fetch(`/api/v1/sessions/${sid}`, { method: "DELETE" }).catch(() => {});
  }
  btnStart.textContent = "Start Camera";
  btnMeasure.disabled = true;
  btnAuto.disabled = true;
  btnCapture.disabled = true;
  updateAssetControls();
  updateCamDiag("stopped");
  reticleReadout.textContent = "Camera stopped";
  setStatus("Camera released. All placed assets cleared.", "idle");
}

btnStart.addEventListener("click", async () => {
  if (stream) {
    stopCamera();
    return;
  }
  if (!window.isSecureContext) {
    setStatus("Secure context (HTTPS or localhost) is required for camera/IMU/GPS.", "error");
    updateCamDiag("insecure-context");
    return;
  }
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
    setStatus("Camera API (navigator.mediaDevices.getUserMedia) unavailable in this browser.", "error");
    updateCamDiag("no-getUserMedia");
    return;
  }

  // Exact working Phase 5 sequence: request motion permission synchronously inside tap gesture,
  // never abort camera startup if motion permission is denied or unavailable.
  const permPromise = requestMotionPermissionsSync();
  updateCamDiag("requesting-permissions");

  try {
    const [mPerm] = await permPromise;
    motionState = mPerm;
    if (mPerm === "granted" || mPerm === "not-required") {
      attachSensorListeners();
    }
    updateSensorUi();
  } catch (err) {
    motionState = "error";
    updateSensorUi();
    updateCamDiag(`imu-err=${err.message}`);
  }

  // Start native camera stream (completely independent of asset loading, sessions, depth, or tracking)
  try {
    updateCamDiag("calling-getUserMedia");
    video.playsInline = true;
    video.muted = true;
    video.setAttribute("webkit-playsinline", "");
    stream = await navigator.mediaDevices.getUserMedia({
      video: {
        facingMode: { ideal: "environment" },
        width: { ideal: 1280 },
        height: { ideal: 720 },
      },
      audio: false,
    });
    video.srcObject = stream;
    updateCamDiag("calling-video.play");
    await video.play();
    updateCamDiag("playing");
    startOverlayLoop();

    btnStart.textContent = "Stop Camera";
    btnMeasure.disabled = false;
    btnAuto.disabled = false;
    btnCapture.disabled = false;
    updateAssetControls();
    const dimLabel = video.videoWidth && video.videoHeight ? `${video.videoWidth}×${video.videoHeight}` : "initializing…";
    reticleReadout.textContent = `Ready (${dimLabel})`;
    setStatus("Camera live. Measure Depth, or tap Assets → Apply Asset.", "ready");

    // Update dimensions once metadata arrives if still 0 immediately after play()
    if (!video.videoWidth || !video.videoHeight) {
      video.addEventListener(
        "loadedmetadata",
        () => {
          updateCamDiag("metadata-loaded");
          if (stream) {
            reticleReadout.textContent = `Ready (${video.videoWidth}×${video.videoHeight})`;
          }
        },
        { once: true }
      );
    }
  } catch (err) {
    const detail = `${err.name || "Error"}: ${err.message || String(err)}`;
    setStatus(`Camera start failed: ${detail}`, "error");
    updateCamDiag(detail);
    return;
  }

  // Optional backend session init (failure NEVER affects live camera)
  fetch("/api/v1/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      platform: "web",
      initial_icon_id: selectedIcon ? selectedIcon.id : undefined,
    }),
  })
    .then(async (r) => {
      if (r.ok) {
        const sessData = await r.json();
        sessionId = sessData.session_id;
      }
    })
    .catch(() => {});
});

btnMeasure.addEventListener("click", () => {
  void measureDepth();
});
btnAuto.addEventListener("click", () => {
  if (autoTimer !== null) {
    stopAuto();
    return;
  }
  btnAuto.textContent = "Stop Auto";
  btnAuto.classList.add("active-toggle");
  void measureDepth();
  autoTimer = setInterval(() => {
    void measureDepth();
  }, 1000);
});
btnGps.addEventListener("click", () => {
  fetchFreshGps()
    .then((g) => setStatus(`GPS ok: ±${g.accuracy_meters.toFixed(1)} m`))
    .catch((err) => setStatus(`GPS error: ${err.message}`));
});
btnCapture.addEventListener("click", () => {
  void captureAndStamp();
});
btnCloseStamp.addEventListener("click", () => {
  stampPreview.hidden = true;
});
btnReset.addEventListener("click", () => {
  depthSamples = [];
  lastDepthEstimate = null;
  updateTemporalUi();
  mEst.textContent = "—";
  mAbs.textContent = "—";
  mRel.textContent = "—";
  mLat.textContent = "—";
  reticleReadout.textContent = stream ? "Samples cleared" : "Tap Start Camera";
});
btnExport.addEventListener("click", () => {
  const header = "timestamp,domain,model_domain,surface,est_m,patch_std_m,actual_m,abs_err_m,rel_err_pct,bias_m,inf_ms,server_ms,rtt_ms,device,notes\n";
  const body = logRows
    .map((r) =>
      [
        r.timestamp,
        r.domain,
        r.modelDomain,
        r.surface,
        r.est,
        r.patchStd,
        r.actual ?? "",
        r.absErr ?? "",
        r.relErr ?? "",
        r.bias ?? "",
        r.infMs,
        r.serverMs,
        r.rttMs.toFixed(1),
        r.device ?? "",
        `"${(r.notes || "").replaceAll('"', '""')}"`,
      ].join(",")
    )
    .join("\n");
  const blob = new Blob([header + body], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `geotag_depth_eval_${Date.now()}.csv`;
  a.click();
  URL.revokeObjectURL(url);
});

btnAssets.addEventListener("click", () => {
  const willOpen = assetDrawer.hidden;
  assetDrawer.hidden = !willOpen;
  if (willOpen) {
    renderIconStrip();
  }
});
btnCloseAssets.addEventListener("click", () => {
  assetDrawer.hidden = true;
});
catSelect.addEventListener("change", populateSubcategories);
subSelect.addEventListener("change", renderIconStrip);
btnApply.addEventListener("click", () => {
  void applyOrMoveAsset();
});
btnMove.addEventListener("click", () => {
  if (movingAnchorId) {
    movingAnchorId = null;
    setStatus("Move cancelled.");
  } else if (activeAnchorId) {
    movingAnchorId = activeAnchorId;
    setStatus("Aim reticle at new direction/spot, then tap Apply Move.");
  }
  updateAssetControls();
});
btnRemove.addEventListener("click", removeActiveAnchor);
btnVio.addEventListener("click", () => {
  if (vioActive) stopVioTracking();
  else void startVioTracking();
});
domainSelect.addEventListener("change", updateWarning);
window.addEventListener("resize", resizeOverlayCanvas);

void checkServerAndCatalog();
