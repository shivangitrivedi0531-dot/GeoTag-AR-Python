/* globals XR8 XRExtras THREE */
/* Stage 2: Exact verified official 8th Wall + Three.js pipeline with all 358 Python FastAPI assets. */

const RETICLE_X = 0.5;
const RETICLE_Y = 0.45;
const MARKER_W = 0.96;
const MARKER_H = MARKER_W * (768 / 512); // 1.44 (matches backend unified 512x768 PNG)
const PIN_OFFSET_Y = MARKER_H * (0.5 - 40 / 768); // pin center (256, 728) -> local (0, 0, 0)
const DEFAULT_EST_DEPTH_M = 2.5;
const MIN_HIT_M = 0.25;
const MAX_HIT_M = 250.0;

const el = (id) => document.getElementById(id);
const reticle = el("reticle");
const reticleLabel = el("reticle-label");
const trackingBadge = el("tracking-badge");
const sensorBadge = el("sensor-badge");
const anchorStrip = el("anchor-strip");
const assetDrawer = el("asset-drawer");
const drawerTitle = el("drawer-title");
const searchCount = el("search-count");
const catSelect = el("cat-select");
const subSelect = el("sub-select");
const assetSearch = el("asset-search");
const iconStrip = el("icon-strip");
const selectedThumb = el("selected-thumb");
const selectedName = el("selected-name");
const selectedSub = el("selected-sub");
const anchorCountEl = el("anchor-count");
const btnAssets = el("btn-assets");
const btnCloseAssets = el("btn-close-assets");
const btnApply = el("btn-apply");
const btnMove = el("btn-move");
const btnRemove = el("btn-remove");
const btnCapture = el("btn-capture");
const btnClear = el("btn-clear");
const ALL_SUBCATEGORIES = "__all__";
const stampPreview = el("stamp-preview");
const stampImg = el("stamp-img");
const stampMeta = el("stamp-meta");
const stampDownload = el("stamp-download");
const btnClosePreview = el("btn-close-preview");

let catalog = { categories: [], icons: [] };
let selectedIcon = null;
let xrStarted = false;
let trackingStatus = "INITIALIZING";
let lastGps = null;

// Three.js objects managed strictly by XR8.Threejs.pipelineModule()
let threeScene = null;
let threeCamera = null;
let threeRenderer = null;
let groundPlane = null;
let raycaster = null;
let textureLoader = null;
let reticleNdc = null;

const BILLBOARD_YAW_DEADBAND_RAD = (0.3 * Math.PI) / 180;
const BILLBOARD_YAW_SMOOTH_RATE = 10.0;
const UI_SYNC_INTERVAL_MS = 100;
let lastUpdatePerfMs = 0;
let lastUiSyncMs = 0;
let lastTrackingStatus = "";

function shortestAngleDelta(current, target) {
  let d = (target - current) % (Math.PI * 2);
  if (d > Math.PI) d -= Math.PI * 2;
  if (d <= -Math.PI) d += Math.PI * 2;
  return d;
}

function computeBillboardYaw(anchorPos, cameraPos) {
  const dx = cameraPos.x - anchorPos.x;
  const dz = cameraPos.z - anchorPos.z;
  if (dx * dx + dz * dz < 1e-6) return null;
  return Math.atan2(dx, dz);
}

const textureCache = new Map(); // iconId -> Promise<THREE.Texture>
const placedAnchors = [];       // { id, icon, group, source, dist, surfaceBased, createdAtIso }
let activeAnchorId = null;
let anchorSeq = 0;

function computeScale(dist) {
  const d = Number.isFinite(dist) && dist > 0 ? dist : DEFAULT_EST_DEPTH_M;
  return THREE.MathUtils.clamp(d * 0.18 * 1.25, 0.14 * 1.25, 5.5 * 1.25);
}

function markerUrl(iconId, variant = "composite") {
  const clean = iconId.replace(/\.png$/i, "");
  return `/api/v1/markers/${clean}.png?variant=${variant}`;
}

function loadMarkerTexture(iconId) {
  if (textureCache.has(iconId)) return textureCache.get(iconId);
  const p = new Promise((resolve, reject) => {
    textureLoader.load(
      markerUrl(iconId, "composite"),
      (tex) => {
        tex.generateMipmaps = true;
        tex.minFilter = THREE.LinearMipmapLinearFilter;
        tex.magFilter = THREE.LinearFilter;
        const maxAniso =
          threeRenderer &&
          threeRenderer.capabilities &&
          typeof threeRenderer.capabilities.getMaxAnisotropy === "function"
            ? threeRenderer.capabilities.getMaxAnisotropy()
            : 1;
        tex.anisotropy = Math.max(1, Math.min(8, maxAniso));
        tex.needsUpdate = true;
        resolve(tex);
      },
      undefined,
      (err) => {
        textureCache.delete(iconId);
        reject(err || new Error(`Failed to load texture for ${iconId}`));
      },
    );
  });
  textureCache.set(iconId, p);
  return p;
}

// Determine best world-space 3D position along the reticle WITHOUT mandatory floor/plane detection.
function resolveReticleTarget() {
  if (!threeCamera || !raycaster || !reticleNdc) return null;

  // 1) Direct 8th Wall SLAM hit (FEATURE_POINT / surface when available)
  if (trackingStatus === "NORMAL" && window.XR8 && XR8.XrController && XR8.XrController.hitTest) {
    try {
      const hits = XR8.XrController.hitTest(RETICLE_X, RETICLE_Y, [
        "FEATURE_POINT",
        "DETECTED_SURFACE",
        "ESTIMATED_SURFACE",
      ]);
      if (Array.isArray(hits) && hits.length > 0) {
        const valid = hits.filter((h) => {
          const p = h && h.position;
          return p && Number.isFinite(p.x) && Number.isFinite(p.y) && Number.isFinite(p.z);
        });
        if (valid.length > 0) {
          const best = valid.find((h) => h.type !== "FEATURE_POINT") || valid[0];
          const pos = new THREE.Vector3(best.position.x, best.position.y, best.position.z);
          const dist = pos.distanceTo(threeCamera.position);
          if (Number.isFinite(dist) && dist >= MIN_HIT_M && dist <= MAX_HIT_M) {
            return { pos, dist, source: `slam-hit:${best.type}`, surfaceBased: true };
          }
        }
      }
    } catch {
      // Fall through cleanly to ground ray or estimated-distance ray
    }
  }

  // 2) Official Three.js ground-plane raycast (when aiming downward onto y=0 within 30m)
  raycaster.setFromCamera(reticleNdc, threeCamera);
  if (groundPlane) {
    const hits = raycaster.intersectObject(groundPlane);
    if (hits.length > 0) {
      const p = hits[0].point;
      const dist = p.distanceTo(threeCamera.position);
      if (Number.isFinite(dist) && dist >= MIN_HIT_M && dist <= 30.0) {
        return { pos: p.clone(), dist, source: "ground-plane", surfaceBased: true };
      }
    }
  }

  // 3) Instant estimated-distance world-space ray (never blocks placement; fixed in scene!)
  const estPos = new THREE.Vector3();
  raycaster.ray.at(DEFAULT_EST_DEPTH_M, estPos);
  return {
    pos: estPos,
    dist: DEFAULT_EST_DEPTH_M,
    source: "estimated-distance",
    surfaceBased: false,
  };
}

function createUprightMarkerGroup(texture, pos, scale) {
  const geo = new THREE.PlaneGeometry(MARKER_W, MARKER_H);
  geo.translate(0, PIN_OFFSET_Y, 0);
  const mat = new THREE.MeshBasicMaterial({
    map: texture,
    transparent: true,
    alphaTest: 0.02,
    side: THREE.DoubleSide,
    depthWrite: false,
  });
  const mesh = new THREE.Mesh(geo, mat);
  const group = new THREE.Group();
  group.add(mesh);
  group.position.copy(pos);
  group.scale.setScalar(scale);
  return group;
}

function disposeAnchorGroup(group) {
  if (threeScene) threeScene.remove(group);
  group.traverse((obj) => {
    if (obj.geometry) obj.geometry.dispose();
    if (obj.material) obj.material.dispose();
  });
}

function syncUi() {
  const ready = xrStarted && Boolean(threeScene) && Boolean(threeCamera);
  btnApply.disabled = !ready || !selectedIcon;
  btnMove.disabled = !ready || !activeAnchorId;
  btnRemove.disabled = !activeAnchorId;
  btnClear.disabled = placedAnchors.length === 0;
  btnCapture.disabled = !ready;
  anchorCountEl.textContent = `${placedAnchors.length} placed`;

  trackingBadge.textContent = xrStarted
    ? `8th Wall: ${trackingStatus}`
    : "AR: loading…";

  if (!ready) {
    reticle.className = "";
    reticleLabel.className = "";
    reticleLabel.textContent = "Initializing 8th Wall…";
    return;
  }

  const target = resolveReticleTarget();
  reticle.className = target && target.surfaceBased ? "surface" : "estimated";
  reticleLabel.className = target && target.surfaceBased ? "surface" : "estimated";
  if (target && target.surfaceBased) {
    reticleLabel.textContent = `${target.source === "ground-plane" ? "Ground" : "Hit"} ${target.dist.toFixed(1)}m — Apply ready`;
  } else {
    reticleLabel.textContent = `Estimated ${DEFAULT_EST_DEPTH_M.toFixed(1)}m — Apply ready`;
  }
}

function renderAnchorStrip() {
  anchorStrip.innerHTML = "";
  if (placedAnchors.length === 0) {
    anchorStrip.hidden = true;
    return;
  }
  anchorStrip.hidden = false;
  for (const a of placedAnchors) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `anchor-pill${a.id === activeAnchorId ? " active" : ""}`;
    btn.textContent = a.icon.name;
    btn.onclick = () => {
      activeAnchorId = a.id;
      renderAnchorStrip();
      syncUi();
    };
    anchorStrip.appendChild(btn);
  }
}

async function applySelectedAsset() {
  if (!threeScene || !selectedIcon) return;
  const target = resolveReticleTarget();
  if (!target) return;

  btnApply.disabled = true;
  const icon = selectedIcon;
  try {
    const tex = await loadMarkerTexture(icon.id);
    const scale = computeScale(target.dist);
    const group = createUprightMarkerGroup(tex, target.pos, scale);
    if (threeCamera) {
      const initialYaw = computeBillboardYaw(group.position, threeCamera.position);
      if (initialYaw !== null) group.rotation.set(0, initialYaw, 0);
    }
    threeScene.add(group);
    const entry = {
      id: `a-${++anchorSeq}`,
      icon,
      group,
      source: target.source,
      dist: target.dist,
      surfaceBased: target.surfaceBased,
      createdAtIso: new Date().toISOString(),
    };
    placedAnchors.push(entry);
    activeAnchorId = entry.id;
    assetDrawer.hidden = true;
    renderAnchorStrip();
  } catch (err) {
    reticleLabel.textContent = `Asset load failed: ${err.message || err}`;
  } finally {
    syncUi();
  }
}

function moveActiveAnchor() {
  const entry = placedAnchors.find((a) => a.id === activeAnchorId);
  if (!entry) return;
  const target = resolveReticleTarget();
  if (!target) return;
  entry.group.position.copy(target.pos);
  if (threeCamera) {
    const yaw = computeBillboardYaw(entry.group.position, threeCamera.position);
    if (yaw !== null) entry.group.rotation.set(0, yaw, 0);
  }
  entry.source = target.source;
  entry.dist = target.dist;
  entry.surfaceBased = target.surfaceBased;
  syncUi();
}

function removeActiveAnchor() {
  const idx = placedAnchors.findIndex((a) => a.id === activeAnchorId);
  if (idx < 0) return;
  const [removed] = placedAnchors.splice(idx, 1);
  disposeAnchorGroup(removed.group);
  activeAnchorId = placedAnchors.length ? placedAnchors[placedAnchors.length - 1].id : null;
  renderAnchorStrip();
  syncUi();
}

function clearAllAnchors() {
  while (placedAnchors.length > 0) {
    const entry = placedAnchors.pop();
    disposeAnchorGroup(entry.group);
  }
  activeAnchorId = null;
  renderAnchorStrip();
  syncUi();
}

function selectIcon(icon) {
  selectedIcon = icon;
  selectedName.textContent = icon.name;
  selectedSub.textContent = `${icon.category_name} › ${icon.subcategory_name}`;
  selectedThumb.src = markerUrl(icon.id, "raw");
  selectedThumb.hidden = false;
  syncUi();
}

function getFilteredIcons() {
  const catId = catSelect.value;
  const subId = subSelect.value;
  const query = (assetSearch.value || "").trim().toLowerCase();
  return catalog.icons.filter((ic) => {
    if (catId && ic.category_id !== catId) return false;
    if (subId && subId !== ALL_SUBCATEGORIES && ic.subcategory_id !== subId) return false;
    if (query && !ic.name.toLowerCase().includes(query)) return false;
    return true;
  });
}

function renderIconStrip() {
  const filtered = getFilteredIcons();
  searchCount.textContent = `${filtered.length} ${filtered.length === 1 ? "asset" : "assets"}`;
  if (assetDrawer.hidden) return;
  iconStrip.innerHTML = "";
  if (filtered.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    const q = (assetSearch.value || "").trim();
    empty.textContent = q ? `No matching assets found for "${q}".` : "No assets found in this selection.";
    iconStrip.appendChild(empty);
    return;
  }
  for (const icon of filtered) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = `icon-card${selectedIcon && selectedIcon.id === icon.id ? " selected" : ""}`;
    const img = document.createElement("img");
    img.loading = "lazy";
    img.alt = icon.name;
    img.src = markerUrl(icon.id, "raw");
    const label = document.createElement("span");
    label.textContent = icon.name;
    card.appendChild(img);
    card.appendChild(label);
    card.onclick = () => {
      selectIcon(icon);
      renderIconStrip();
    };
    iconStrip.appendChild(card);
  }
}

function populateSubcategories() {
  const cat = catalog.categories.find((c) => c.id === catSelect.value);
  subSelect.innerHTML = "";
  const allOpt = document.createElement("option");
  allOpt.value = ALL_SUBCATEGORIES;
  allOpt.textContent = "All Subcategories";
  subSelect.appendChild(allOpt);
  if (cat) {
    for (const sub of cat.subcategories) {
      const opt = document.createElement("option");
      opt.value = sub.id;
      opt.textContent = sub.name;
      subSelect.appendChild(opt);
    }
  }
  // Always reset subcategory to "All Subcategories" whenever category changes
  subSelect.value = ALL_SUBCATEGORIES;
  renderIconStrip();
}

async function loadCatalog() {
  try {
    const resp = await fetch("/api/v1/catalog");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    catalog = await resp.json();
    drawerTitle.textContent = `Engineering Assets (${catalog.icons.length})`;
    btnAssets.textContent = `Assets (${catalog.icons.length})`;

    catSelect.innerHTML = "";
    for (const c of catalog.categories) {
      const opt = document.createElement("option");
      opt.value = c.id;
      opt.textContent = c.name;
      catSelect.appendChild(opt);
    }
    if (catalog.categories.length > 0) {
      catSelect.value = catalog.categories[0].id;
      populateSubcategories();
    }
    if (catalog.icons.length > 0) selectIcon(catalog.icons[0]);
  } catch (err) {
    selectedName.textContent = "Catalog unavailable";
    selectedSub.textContent = err.message || String(err);
  }
}

function requestFreshGps() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) {
      return reject(new Error("Location services unavailable on this browser."));
    }
    sensorBadge.textContent = "GPS: acquiring…";
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const acc = Number(pos.coords.accuracy);
        if (!Number.isFinite(pos.coords.latitude) || !Number.isFinite(pos.coords.longitude) || !Number.isFinite(acc)) {
          sensorBadge.textContent = "GPS: invalid fix";
          return reject(new Error("Invalid GPS coordinates returned by device."));
        }
        const fix = {
          latitude: pos.coords.latitude,
          longitude: pos.coords.longitude,
          accuracy_meters: acc,
          timestamp_ms: pos.timestamp || Date.now(),
        };
        lastGps = fix;
        sensorBadge.textContent = `GPS: ±${fix.accuracy_meters.toFixed(1)}m`;
        resolve(fix);
      },
      (err) => {
        const msg = err && err.code === 1
          ? "Location permission denied. Enable location access in browser settings and retry."
          : err && err.code === 3
            ? "Timed out waiting for a fresh GPS fix. Retry in an open area."
            : (err && err.message) || "Unable to fetch fresh GPS location.";
        sensorBadge.textContent = "GPS: unavailable";
        reject(new Error(msg));
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 0 },
    );
  });
}

async function captureAndStamp() {
  const canvas = el("camerafeed");
  if (!canvas) return;
  btnCapture.disabled = true;
  btnCapture.textContent = "Capturing…";
  try {
    // Snapshot the live AR canvas immediately so motion during GPS lock never shifts the frame
    const blob = await new Promise((resolve, reject) => {
      canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("Canvas capture failed"))), "image/jpeg", 0.92);
    });
    const snapshotAnchors = placedAnchors.map((a) => ({
      anchor_id: a.id,
      icon_id: a.icon.id,
      icon_name: a.icon.name,
      icon_subtitle: a.icon.subtitle || null,
      category_id: a.icon.category_id,
      category_name: a.icon.category_name,
      subcategory_id: a.icon.subcategory_id,
      subcategory_name: a.icon.subcategory_name,
      position: [a.group.position.x, a.group.position.y, a.group.position.z],
      rotation: [0, 0, 0],
      scale: [a.group.scale.x, a.group.scale.y, a.group.scale.z],
      surface_type: a.surfaceBased ? "feature-point" : "estimated-surface",
      tracking_source: "8thwall",
      is_verified_6dof: trackingStatus === "NORMAL",
      physical_accuracy_verified: false,
      created_at_iso: a.createdAtIso,
      updated_at_iso: a.createdAtIso,
    }));

    btnCapture.textContent = "GPS…";
    const gps = await requestFreshGps();

    btnCapture.textContent = "Stamping…";
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    const fd = new FormData();
    fd.append("image", blob, "ar_capture.jpg");
    fd.append("anchors_json", JSON.stringify(snapshotAnchors));
    fd.append("gps_json", JSON.stringify(gps));
    fd.append("timezone", tz);
    fd.append("tracking_source", "8thwall");
    fd.append("require_location", "true");
    fd.append("require_stamp", "true");
    fd.append("geocode", "true");
    fd.append("output_format", "jpeg");

    const resp = await fetch("/api/v1/captures", { method: "POST", body: fd });
    const body = await resp.json();
    if (!resp.ok) {
      throw new Error((body.error && body.error.message) || `Stamp HTTP ${resp.status}`);
    }

    stampImg.src = body.image_uri;
    stampDownload.href = body.image_uri;
    const st = body.location_stamp || {};
    stampMeta.textContent = [
      `${Number(st.latitude).toFixed(6)}, ${Number(st.longitude).toFixed(6)} (±${Number(st.accuracy_meters).toFixed(1)} m)`,
      st.location_name || "",
      st.address || `Address: ${st.geocoding_status || "unavailable"}`,
      st.local_captured_at || "",
      st.timezone ? `Timezone: ${st.timezone}` : "",
      `Assets: ${snapshotAnchors.length}`,
    ].filter(Boolean).join("\n");
    stampPreview.hidden = false;
  } catch (err) {
    const msg = err && err.message ? err.message : String(err);
    sensorBadge.textContent = "Capture failed";
    reticleLabel.textContent = msg;
    window.alert(`Capture failed:\n${msg}`);
  } finally {
    btnCapture.textContent = "Capture";
    syncUi();
  }
}

// Official 8th Wall + Three.js pipeline module (preserves Stage 1 exactly!)
const geotagStage2PipelineModule = () => ({
  name: "geotag-stage2-assets",
  onStart: () => {
    const { scene, camera, renderer } = XR8.Threejs.xrScene();
    threeScene = scene;
    threeCamera = camera;
    threeRenderer = renderer;
    raycaster = new THREE.Raycaster();
    textureLoader = new THREE.TextureLoader();
    reticleNdc = new THREE.Vector2(RETICLE_X * 2 - 1, 1 - RETICLE_Y * 2);
    lastUpdatePerfMs = performance.now();
    lastUiSyncMs = 0;
    lastTrackingStatus = "";

    THREE.ColorManagement.enabled = false;
    scene.add(new THREE.AmbientLight(0xffffff, 1.0));

    // Invisible y=0 ground plane matching official placeground example
    groundPlane = new THREE.Mesh(
      new THREE.PlaneGeometry(100, 100, 1, 1),
      new THREE.MeshBasicMaterial({ visible: false }),
    );
    groundPlane.rotateX(-Math.PI / 2);
    groundPlane.position.set(0, 0, 0);
    scene.add(groundPlane);

    camera.position.set(0, 1.5, 0);
    XR8.XrController.updateCameraProjectionMatrix({
      origin: camera.position,
      facing: camera.quaternion,
    });

    xrStarted = true;
    syncUi();
  },
  onUpdate: ({ processCpuResult }) => {
    const nowMs = performance.now();
    const dt = lastUpdatePerfMs > 0
      ? Math.min(0.1, Math.max(0.001, (nowMs - lastUpdatePerfMs) / 1000))
      : 1 / 60;
    lastUpdatePerfMs = nowMs;

    const reality = processCpuResult && processCpuResult.reality;
    if (reality && reality.trackingStatus) {
      trackingStatus = reality.trackingStatus;
    }
    // Frame-rate-independent Y-axis billboard smoothing with shortest-angle wrap & 0.3 deg deadband.
    // World-space anchor positions (a.group.position) are NEVER modified or smoothed.
    if (threeCamera) {
      const alpha = 1 - Math.exp(-BILLBOARD_YAW_SMOOTH_RATE * dt);
      for (const a of placedAnchors) {
        const targetYaw = computeBillboardYaw(a.group.position, threeCamera.position);
        if (targetYaw === null) continue;
        const delta = shortestAngleDelta(a.group.rotation.y, targetYaw);
        if (Math.abs(delta) < BILLBOARD_YAW_DEADBAND_RAD) continue;
        a.group.rotation.y += delta * alpha;
      }
    }

    const statusChanged = trackingStatus !== lastTrackingStatus;
    if (statusChanged || (nowMs - lastUiSyncMs) >= UI_SYNC_INTERVAL_MS) {
      lastTrackingStatus = trackingStatus;
      lastUiSyncMs = nowMs;
      syncUi();
    }
  },
});

// UI wiring
catSelect.onchange = populateSubcategories;
subSelect.onchange = renderIconStrip;
assetSearch.addEventListener("input", renderIconStrip);
btnAssets.onclick = () => {
  assetDrawer.hidden = !assetDrawer.hidden;
  if (!assetDrawer.hidden) renderIconStrip();
};
btnCloseAssets.onclick = () => { assetDrawer.hidden = true; };
btnApply.onclick = applySelectedAsset;
btnMove.onclick = moveActiveAnchor;
btnRemove.onclick = removeActiveAnchor;
btnClear.onclick = clearAllAnchors;
btnCapture.onclick = captureAndStamp;
btnClosePreview.onclick = () => { stampPreview.hidden = true; };
window.addEventListener("pagehide", clearAllAnchors);

loadCatalog();

const startOfficialPipeline = () => {
  XR8.addCameraPipelineModules([
    XR8.GlTextureRenderer.pipelineModule(),
    XR8.Threejs.pipelineModule(),
    XR8.XrController.pipelineModule(),
    XRExtras.AlmostThere.pipelineModule(),
    XRExtras.FullWindowCanvas.pipelineModule(),
    XRExtras.Loading.pipelineModule(),
    XRExtras.RuntimeError.pipelineModule(),
    geotagStage2PipelineModule(),
  ]);
  XR8.run({
    canvas: el("camerafeed"),
    glContextConfig: { preserveDrawingBuffer: true },
  });
};

const waitAndLaunch = () => {
  const readyThree = () => {
    const onxrloaded = () => startOfficialPipeline();
    const load = () => XRExtras.Loading.showLoading({ onxrloaded });
    window.XRExtras ? load() : window.addEventListener("xrextrasloaded", load, { once: true });
  };
  window.THREE ? readyThree() : window.addEventListener("geotag-three-ready", readyThree, { once: true });
};

waitAndLaunch();
