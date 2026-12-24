"""Hybrid Server-Side 6DoF Visual Tracking using Apache-2.0 XFeat (OpenVINO FP16) + OpenCV.

Zero PyTorch import at runtime. Zero fake poses or screen-space anchoring:
when geometric PnP verification fails, the tracker explicitly reports `lost`
and freezes world-space anchors until visual relocalization recovers.
"""

from __future__ import annotations

import math
import sys
import threading
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from ..core.errors import GeoTagARError
from .experimental_depth import ExperimentalOpenVINODepthBridge

MAX_KEYFRAMES = 12
MIN_PNP_INLIERS = 18
MAX_MEDIAN_REPROJ_PX = 4.0
MIN_MNN_COSSIM = 0.82
DEFAULT_VFOV_DEG = 70.0
DEFAULT_ASSUMED_DEPTH_M = 2.0
KEYFRAME_TRANS_THRESHOLD_M = 0.25
KEYFRAME_ROT_THRESHOLD_DEG = 15.0
MAX_STEP_JUMP_M = 1.5


def build_intrinsics(
    width: int,
    height: int,
    *,
    vertical_fov_deg: float = DEFAULT_VFOV_DEG,
    fx: float | None = None,
    fy: float | None = None,
    cx: float | None = None,
    cy: float | None = None,
) -> tuple[np.ndarray, str]:
    """Builds pinhole intrinsics matrix K; tags whether calibrated or estimated."""
    if fx and fy and fx > 0 and fy > 0:
        K = np.array(
            [
                [float(fx), 0.0, float(cx if cx is not None else width * 0.5)],
                [0.0, float(fy), float(cy if cy is not None else height * 0.5)],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        return K, "calibrated"

    vfov_rad = math.radians(max(20.0, min(120.0, vertical_fov_deg)))
    f = (height * 0.5) / math.tan(vfov_rad * 0.5)
    K = np.array(
        [[f, 0.0, width * 0.5], [0.0, f, height * 0.5], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    return K, "estimated"


def mnn_match_descriptors(
    desc0: np.ndarray,
    desc1: np.ndarray,
    min_cossim: float = MIN_MNN_COSSIM,
) -> tuple[np.ndarray, np.ndarray]:
    """Fast vectorized Mutual Nearest Neighbor matching on L2-normalized descriptors."""
    if len(desc0) < 4 or len(desc1) < 4:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    cossim = desc0 @ desc1.T
    m01 = np.argmax(cossim, axis=1)
    m10 = np.argmax(cossim, axis=0)
    idx0 = np.arange(len(desc0))
    mutual = (m10[m01] == idx0) & (cossim[idx0, m01] >= min_cossim)
    return idx0[mutual], m01[mutual]


def decode_xfeat_numpy(
    feats_raw: np.ndarray,
    logits_raw: np.ndarray,
    out_w: int,
    out_h: int,
    *,
    top_k: int = 800,
    det_thresh: float = 0.05,
) -> tuple[np.ndarray, np.ndarray]:
    """Pure NumPy/OpenCV post-processor for OpenVINO XFeat outputs (zero PyTorch)."""
    # feats_raw: [1, 64, hc, wc], logits_raw: [1, 65, hc, wc]
    feats = feats_raw[0].astype(np.float32, copy=False)
    norm = np.linalg.norm(feats, axis=0, keepdims=True) + 1e-8
    feats = feats / norm

    logits = logits_raw[0].astype(np.float32, copy=False)
    shifted = logits - np.max(logits, axis=0, keepdims=True)
    exp_l = np.exp(shifted)
    probs = exp_l[:64] / (np.sum(exp_l, axis=0, keepdims=True) + 1e-8)

    _, hc, wc = probs.shape
    heatmap = probs.reshape(8, 8, hc, wc).transpose(2, 0, 3, 1).reshape(hc * 8, wc * 8)

    # 5x5 local max suppression using OpenCV dilate (fast C++)
    kernel = np.ones((5, 5), dtype=np.uint8)
    dilated = cv2.dilate(heatmap, kernel)
    keep = (heatmap == dilated) & (heatmap > det_thresh)
    ys, xs = np.where(keep)
    if len(xs) == 0:
        return np.empty((0, 2), dtype=np.float32), np.empty((0, 64), dtype=np.float32)

    scores = heatmap[ys, xs]
    if len(scores) > top_k:
        top_idx = np.argpartition(scores, -top_k)[-top_k:]
        xs = xs[top_idx]
        ys = ys[top_idx]

    # Bilinear descriptor sampling from [64, hc, wc] coarse grid
    gx = xs.astype(np.float32) / float(max(1, wc * 8 - 1)) * float(wc - 1)
    gy = ys.astype(np.float32) / float(max(1, hc * 8 - 1)) * float(hc - 1)
    x0 = np.floor(gx).astype(np.int32)
    y0 = np.floor(gy).astype(np.int32)
    x1 = np.clip(x0 + 1, 0, wc - 1)
    y1 = np.clip(y0 + 1, 0, hc - 1)
    wx = (gx - x0).reshape(1, -1)
    wy = (gy - y0).reshape(1, -1)

    v00 = feats[:, y0, x0]
    v01 = feats[:, y0, x1]
    v10 = feats[:, y1, x0]
    v11 = feats[:, y1, x1]
    interp = (1 - wy) * ((1 - wx) * v00 + wx * v01) + wy * ((1 - wx) * v10 + wx * v11)
    descs = interp.T
    descs /= np.linalg.norm(descs, axis=1, keepdims=True) + 1e-8

    sx = out_w / float(wc * 8)
    sy = out_h / float(hc * 8)
    kpts = np.stack([xs.astype(np.float32) * sx, ys.astype(np.float32) * sy], axis=-1)
    return kpts, descs.astype(np.float32)


def _solve_pnp_robust(
    pts3d: np.ndarray,
    pts2d: np.ndarray,
    K: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, int, float] | None:
    """Solves 6DoF pose using USAC_MAGSAC (handles planar tilts cleanly) + LM refine."""
    if len(pts3d) < MIN_PNP_INLIERS:
        return None
    flag = cv2.USAC_MAGSAC if hasattr(cv2, "USAC_MAGSAC") else cv2.SOLVEPNP_SQPNP
    try:
        ok, rvec, tvec, inliers = cv2.solvePnPRansac(
            pts3d.astype(np.float64),
            pts2d.astype(np.float64),
            K,
            None,
            iterationsCount=200,
            reprojectionError=3.5,
            confidence=0.995,
            flags=flag,
        )
    except cv2.error:
        return None
    if not ok or inliers is None or len(inliers) < MIN_PNP_INLIERS:
        return None
    inl = inliers.ravel()
    try:
        rvec, tvec = cv2.solvePnPRefineLM(
            pts3d[inl].astype(np.float64),
            pts2d[inl].astype(np.float64),
            K,
            None,
            rvec,
            tvec,
        )
    except cv2.error:
        pass

    reproj, _ = cv2.projectPoints(pts3d[inl], rvec, tvec, K, None)
    errs = np.linalg.norm(reproj.reshape(-1, 2) - pts2d[inl], axis=1)
    med_err = float(np.median(errs))
    if not math.isfinite(med_err) or med_err > MAX_MEDIAN_REPROJ_PX:
        return None

    R_cw, _ = cv2.Rodrigues(rvec)
    t_cw = tvec.reshape(3)
    if not (np.all(np.isfinite(R_cw)) and np.all(np.isfinite(t_cw))):
        return None
    return R_cw, t_cw, int(len(inl)), med_err


def _rotation_diff_deg(R_a: np.ndarray, R_b: np.ndarray) -> float:
    trace = float(np.trace(R_a @ R_b.T))
    return math.degrees(math.acos(max(-1.0, min(1.0, (trace - 1.0) * 0.5))))


def _rot_to_quat_xyzw(R: np.ndarray) -> list[float]:
    t = float(np.trace(R))
    if t > 0.0:
        s = math.sqrt(t + 1.0) * 2.0
        w = 0.25 * s
        x = (R[2, 1] - R[1, 2]) / s
        y = (R[0, 2] - R[2, 0]) / s
        z = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = math.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2.0
        w = (R[2, 1] - R[1, 2]) / s
        x = 0.25 * s
        y = (R[0, 1] + R[1, 0]) / s
        z = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = math.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2.0
        w = (R[0, 2] - R[2, 0]) / s
        x = (R[0, 1] + R[1, 0]) / s
        y = 0.25 * s
        z = (R[1, 2] + R[2, 1]) / s
    else:
        s = math.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2.0
        w = (R[1, 0] - R[0, 1]) / s
        x = (R[0, 2] + R[2, 0]) / s
        y = (R[1, 2] + R[2, 1]) / s
        z = 0.25 * s
    return [round(float(x), 6), round(float(y), 6), round(float(z), 6), round(float(w), 6)]


@dataclass
class Keyframe:
    kf_id: int
    R_cw: np.ndarray
    t_cw: np.ndarray
    pts3d_world: np.ndarray
    descs: np.ndarray
    scale_source: str


@dataclass
class WorldAnchor3D:
    anchor_id: str
    position_world: np.ndarray
    icon_id: str | None = None
    icon_name: str | None = None
    distance_at_place_m: float = DEFAULT_ASSUMED_DEPTH_M
    scale_source: str = "assumed-plane-2m"


@dataclass
class SessionVIOState:
    session_id: str
    K: np.ndarray
    width: int
    height: int
    intrinsics_source: str
    keyframes: list[Keyframe] = field(default_factory=list)
    anchors: dict[str, WorldAnchor3D] = field(default_factory=dict)
    last_R_cw: np.ndarray = field(default_factory=lambda: np.eye(3, dtype=np.float64))
    last_t_cw: np.ndarray = field(default_factory=lambda: np.zeros(3, dtype=np.float64))
    last_tracking_state: str = "initializing"
    last_kf_id: int = -1
    last_depth_map: np.ndarray | None = None
    last_depth_source: str = "assumed-plane-2m"


class OpenVINOXFeatExtractor:
    """Lazy OpenVINO FP16 wrapper for 1.38 MB Apache-2.0 XFeat feature extractor."""

    def __init__(
        self,
        *,
        ov_pkgs_dir: Path | None,
        model_path: Path | None,
        device: str = "GPU",
        cache_dir: Path | None = None,
        input_w: int = 384,
        input_h: int = 512,
    ) -> None:
        self._ov_pkgs_dir = ov_pkgs_dir
        self._model_path = model_path
        self._requested_device = device.strip().upper()
        self._cache_dir = cache_dir
        self.input_w = input_w
        self.input_h = input_h
        self._lock = threading.Lock()
        self._loaded = False
        self._active_device: str | None = None
        self._infer_req: Any = None
        self._compiled: Any = None
        self._load_ms: float | None = None

    def status(self) -> dict[str, Any]:
        return {
            "loaded": self._loaded,
            "model_path": str(self._model_path) if self._model_path else None,
            "model_exists": bool(self._model_path and self._model_path.is_file()),
            "requested_device": self._requested_device,
            "active_device": self._active_device,
            "input_size": f"{self.input_w}x{self.input_h}",
            "load_compile_ms": self._load_ms,
        }

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            if self._model_path is None or not self._model_path.is_file():
                raise GeoTagARError(
                    "ADAPTER_ERROR",
                    f"XFeat OpenVINO model not found: {self._model_path}",
                    status_code=503,
                )
            if self._ov_pkgs_dir is not None and self._ov_pkgs_dir.is_dir():
                p = str(self._ov_pkgs_dir)
                if p not in sys.path:
                    sys.path.insert(0, p)
            try:
                import openvino as ov  # type: ignore[import-not-found]
            except ImportError as exc:
                raise GeoTagARError(
                    "ADAPTER_ERROR",
                    "OpenVINO runtime not available for XFeat.",
                    status_code=503,
                ) from exc

            t0 = time.perf_counter()
            core = ov.Core()
            if self._cache_dir is not None:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                core.set_property({"CACHE_DIR": str(self._cache_dir)})
            avail = list(core.available_devices)
            chosen = self._requested_device if self._requested_device in avail else "CPU"
            compiled = core.compile_model(core.read_model(str(self._model_path)), device_name=chosen)
            self._compiled = compiled
            self._infer_req = compiled.create_infer_request()
            self._active_device = chosen
            self._load_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self._loaded = True

    def extract(self, image_bytes: bytes) -> tuple[np.ndarray, np.ndarray, float, int, int]:
        self._ensure_loaded()
        try:
            with Image.open(BytesIO(image_bytes)) as raw:
                rgb = ImageOps.exif_transpose(raw).convert("RGB")
                src_w, src_h = rgb.size
                resized = rgb.resize((self.input_w, self.input_h), Image.Resampling.BILINEAR)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise GeoTagARError("CAPTURE_FAILED", f"Invalid camera frame: {exc}") from exc

        arr = np.asarray(resized, dtype=np.float32) / 255.0
        tensor = np.transpose(arr, (2, 0, 1))[np.newaxis, :, :, :]

        with self._lock:
            t0 = time.perf_counter()
            res = self._infer_req.infer({0: tensor})
            inf_ms = (time.perf_counter() - t0) * 1000.0
            feats_np = np.asarray(res[self._compiled.outputs[0]])
            logits_np = np.asarray(res[self._compiled.outputs[1]])

        kpts, descs = decode_xfeat_numpy(feats_np, logits_np, self.input_w, self.input_h)
        return kpts, descs, inf_ms, src_w, src_h


class ServerVIOManager:
    """Manages ephemeral per-session keyframe 6DoF trackers (zero persistence)."""

    def __init__(
        self,
        extractor: OpenVINOXFeatExtractor,
        depth_bridge: ExperimentalOpenVINODepthBridge | None = None,
    ) -> None:
        self._extractor = extractor
        self._depth_bridge = depth_bridge
        self._sessions: dict[str, SessionVIOState] = {}
        self._lock = threading.RLock()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "tracking_source": "server-vio",
            "algorithm": "XFeat (Apache-2.0, OpenVINO FP16) + OpenCV USAC_MAGSAC PnP + Keyframe Relocalization",
            "extractor": self._extractor.status(),
            "depth_scale_available": self._depth_bridge is not None,
            "active_sessions": len(self._sessions),
        }

    def _compute_depth_map(self, image_bytes: bytes) -> tuple[np.ndarray | None, str]:
        if self._depth_bridge is None:
            return None, "assumed-plane-2m"
        try:
            self._depth_bridge._ensure_loaded()
            tensor, _, _ = self._depth_bridge._preprocess(image_bytes)
            with self._depth_bridge._lock:
                res = self._depth_bridge._infer_req.infer({0: tensor})
                dm = np.asarray(next(iter(res.values())), dtype=np.float32).squeeze()
            if dm.ndim == 2 and np.all(np.isfinite(dm)):
                return dm, "openvino-metric-depth"
        except Exception:
            pass
        return None, "assumed-plane-2m"

    def _lift_keypoints_to_world(
        self,
        kpts: np.ndarray,
        descs: np.ndarray,
        K: np.ndarray,
        R_cw: np.ndarray,
        t_cw: np.ndarray,
        depth_map: np.ndarray | None,
        w: int,
        h: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        pts3d = []
        valid_descs = []
        R_wc = R_cw.T
        C_w = -(R_wc @ t_cw)
        dh, dw = depth_map.shape if depth_map is not None else (0, 0)

        for kp, d in zip(kpts, descs):
            u, v = float(kp[0]), float(kp[1])
            if depth_map is not None:
                du = int(np.clip(round(u / w * (dw - 1)), 0, dw - 1))
                dv = int(np.clip(round(v / h * (dh - 1)), 0, dh - 1))
                z = float(depth_map[dv, du])
                if not (0.4 <= z <= 15.0):
                    continue
            else:
                z = DEFAULT_ASSUMED_DEPTH_M

            p_cam = np.array(
                [(u - K[0, 2]) * z / K[0, 0], (v - K[1, 2]) * z / K[1, 1], z],
                dtype=np.float64,
            )
            p_world = R_wc @ p_cam + C_w
            pts3d.append(p_world)
            valid_descs.append(d)

        if not pts3d:
            return np.empty((0, 3), dtype=np.float64), np.empty((0, 64), dtype=np.float32)
        return np.array(pts3d, dtype=np.float64), np.array(valid_descs, dtype=np.float32)

    def _project_anchors(self, state: SessionVIOState, R_cw: np.ndarray, t_cw: np.ndarray) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        K = state.K
        for anchor in state.anchors.values():
            p_cam = R_cw @ anchor.position_world + t_cw
            z = float(p_cam[2])
            if z <= 0.15:
                out.append(
                    {
                        "anchor_id": anchor.anchor_id,
                        "visible": False,
                        "distance_meters": round(max(0.0, z), 3),
                        "position_world": [round(float(x), 4) for x in anchor.position_world],
                    }
                )
                continue
            u = float((K[0, 0] * p_cam[0] / z + K[0, 2]) / state.width)
            v = float((K[1, 1] * p_cam[1] / z + K[1, 2]) / state.height)
            out.append(
                {
                    "anchor_id": anchor.anchor_id,
                    "icon_id": anchor.icon_id,
                    "icon_name": anchor.icon_name,
                    "visible": -0.3 <= u <= 1.3 and -0.3 <= v <= 1.3,
                    "norm_x": round(u, 5),
                    "norm_y": round(v, 5),
                    "distance_meters": round(z, 3),
                    "position_world": [round(float(x), 4) for x in anchor.position_world],
                    "scale_source": anchor.scale_source,
                }
            )
        return out

    def init_session(
        self,
        session_id: str,
        image_bytes: bytes,
        *,
        vertical_fov_deg: float = DEFAULT_VFOV_DEG,
        use_depth_scale: bool = True,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        kpts, descs, inf_ms, _src_w, _src_h = self._extractor.extract(image_bytes)
        w, h = self._extractor.input_w, self._extractor.input_h
        K, k_source = build_intrinsics(w, h, vertical_fov_deg=vertical_fov_deg)

        depth_map, scale_source = self._compute_depth_map(image_bytes) if use_depth_scale else (None, "assumed-plane-2m")
        R0 = np.eye(3, dtype=np.float64)
        t0_vec = np.zeros(3, dtype=np.float64)
        pts3d, valid_descs = self._lift_keypoints_to_world(kpts, descs, K, R0, t0_vec, depth_map, w, h)
        if len(pts3d) < MIN_PNP_INLIERS:
            raise GeoTagARError(
                "TRACKING_UNAVAILABLE",
                f"Too few visual features on initial keyframe ({len(pts3d)} < {MIN_PNP_INLIERS}). Aim at a textured surface.",
                status_code=422,
            )

        kf0 = Keyframe(kf_id=0, R_cw=R0, t_cw=t0_vec, pts3d_world=pts3d, descs=valid_descs, scale_source=scale_source)
        state = SessionVIOState(
            session_id=session_id,
            K=K,
            width=w,
            height=h,
            intrinsics_source=k_source,
            keyframes=[kf0],
            last_R_cw=R0,
            last_t_cw=t0_vec,
            last_tracking_state="tracking",
            last_kf_id=0,
            last_depth_map=depth_map,
            last_depth_source=scale_source,
        )
        with self._lock:
            self._sessions[session_id] = state

        return {
            "session_id": session_id,
            "tracking_state": "tracking",
            "tracking_source": "server-vio",
            "scale_source": scale_source,
            "intrinsics_source": k_source,
            "keyframe_count": 1,
            "map_points": int(len(pts3d)),
            "inference_ms": round(inf_ms, 1),
            "server_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "camera_position": [0.0, 0.0, 0.0],
            "camera_quat_cw": [0.0, 0.0, 0.0, 1.0],
        }

    def track_frame(self, session_id: str, image_bytes: bytes) -> dict[str, Any]:
        with self._lock:
            state = self._sessions.get(session_id)
        if state is None:
            raise GeoTagARError(
                "SESSION_NOT_ACTIVE",
                f"Server-VIO session '{session_id}' not initialized.",
                status_code=404,
            )

        t0 = time.perf_counter()
        kpts, descs, inf_ms, _, _ = self._extractor.extract(image_bytes)

        # Match against active keyframe first, then all saved keyframes for relocalization
        order = sorted(state.keyframes, key=lambda kf: (0 if kf.kf_id == state.last_kf_id else 1, -kf.kf_id))
        best_result: tuple[Keyframe, np.ndarray, np.ndarray, int, float, int] | None = None
        for kf in order:
            i0, i1 = mnn_match_descriptors(kf.descs, descs, min_cossim=MIN_MNN_COSSIM)
            if len(i0) < MIN_PNP_INLIERS:
                continue
            solved = _solve_pnp_robust(kf.pts3d_world[i0], kpts[i1], state.K)
            if solved is None:
                continue
            R_cw, t_cw, n_inl, med_err = solved
            if best_result is None or n_inl > best_result[3]:
                best_result = (kf, R_cw, t_cw, n_inl, med_err, int(len(i0)))
            if kf.kf_id == state.last_kf_id and n_inl >= 45:
                break

        if best_result is None:
            state.last_tracking_state = "lost"
            return {
                "session_id": session_id,
                "tracking_state": "lost",
                "tracking_source": "server-vio",
                "inliers": 0,
                "matches": 0,
                "med_reproj_px": None,
                "keyframe_count": len(state.keyframes),
                "active_keyframe_id": state.last_kf_id,
                "relocalized": False,
                "camera_position": None,
                "camera_quat_cw": None,
                "projected_anchors": [],
                "inference_ms": round(inf_ms, 1),
                "server_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }

        kf, R_cw, t_cw, n_inl, med_err, n_matches = best_result
        relocalized = state.last_tracking_state == "lost" or kf.kf_id != state.last_kf_id
        C_prev = -(state.last_R_cw.T @ state.last_t_cw)
        C_curr = -(R_cw.T @ t_cw)
        step_m = float(np.linalg.norm(C_curr - C_prev))
        if not relocalized and step_m > MAX_STEP_JUMP_M:
            state.last_tracking_state = "lost"
            return {
                "session_id": session_id,
                "tracking_state": "lost",
                "tracking_source": "server-vio",
                "inliers": n_inl,
                "matches": n_matches,
                "med_reproj_px": round(med_err, 2),
                "keyframe_count": len(state.keyframes),
                "active_keyframe_id": state.last_kf_id,
                "relocalized": False,
                "camera_position": None,
                "camera_quat_cw": None,
                "projected_anchors": [],
                "inference_ms": round(inf_ms, 1),
                "server_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }

        # Expand keyframes on meaningful motion so user can walk around & return
        if len(state.keyframes) < MAX_KEYFRAMES and n_inl >= 40:
            C_kf = -(kf.R_cw.T @ kf.t_cw)
            trans_diff = float(np.linalg.norm(C_curr - C_kf))
            rot_diff = _rotation_diff_deg(R_cw, kf.R_cw)
            if trans_diff >= KEYFRAME_TRANS_THRESHOLD_M or rot_diff >= KEYFRAME_ROT_THRESHOLD_DEG:
                # Re-lift current frame's keypoints using plane depth interpolated from last median depth
                kf_depth_m = float(np.median(np.linalg.norm(kf.pts3d_world - C_curr, axis=1)))
                dummy_map = np.full((64, 64), max(0.5, min(15.0, kf_depth_m)), dtype=np.float32)
                new_pts, new_descs = self._lift_keypoints_to_world(
                    kpts, descs, state.K, R_cw, t_cw, dummy_map, state.width, state.height
                )
                if len(new_pts) >= 40:
                    new_id = state.keyframes[-1].kf_id + 1
                    state.keyframes.append(
                        Keyframe(
                            kf_id=new_id,
                            R_cw=R_cw.copy(),
                            t_cw=t_cw.copy(),
                            pts3d_world=new_pts,
                            descs=new_descs,
                            scale_source=kf.scale_source,
                        )
                    )
                    kf = state.keyframes[-1]

        state.last_R_cw = R_cw
        state.last_t_cw = t_cw
        state.last_kf_id = kf.kf_id
        state.last_tracking_state = "tracking"

        return {
            "session_id": session_id,
            "tracking_state": "tracking",
            "tracking_source": "server-vio",
            "scale_source": kf.scale_source,
            "inliers": n_inl,
            "matches": n_matches,
            "med_reproj_px": round(med_err, 2),
            "keyframe_count": len(state.keyframes),
            "active_keyframe_id": kf.kf_id,
            "relocalized": relocalized,
            "camera_position": [round(float(x), 4) for x in C_curr],
            "camera_quat_cw": _rot_to_quat_xyzw(R_cw),
            "projected_anchors": self._project_anchors(state, R_cw, t_cw),
            "inference_ms": round(inf_ms, 1),
            "server_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    def add_or_update_anchor(
        self,
        session_id: str,
        *,
        anchor_id: str,
        norm_x: float,
        norm_y: float,
        icon_id: str | None = None,
        icon_name: str | None = None,
        depth_override_m: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            state = self._sessions.get(session_id)
        if state is None:
            raise GeoTagARError("SESSION_NOT_ACTIVE", f"Server-VIO session '{session_id}' not initialized.", status_code=404)
        if state.last_tracking_state != "tracking":
            raise GeoTagARError("TRACKING_UNAVAILABLE", "Cannot anchor while 6DoF tracking is lost.", status_code=409)

        K = state.K
        u = norm_x * state.width
        v = norm_y * state.height
        if depth_override_m is not None and 0.4 <= depth_override_m <= 15.0:
            z = float(depth_override_m)
            scale_src = "client-depth-est"
        elif state.last_depth_map is not None:
            dh, dw = state.last_depth_map.shape
            du = int(np.clip(round(norm_x * (dw - 1)), 0, dw - 1))
            dv = int(np.clip(round(norm_y * (dh - 1)), 0, dh - 1))
            raw_z = float(state.last_depth_map[dv, du])
            z = max(0.4, min(15.0, raw_z)) if math.isfinite(raw_z) else DEFAULT_ASSUMED_DEPTH_M
            scale_src = state.last_depth_source
        else:
            z = DEFAULT_ASSUMED_DEPTH_M
            scale_src = "assumed-plane-2m"

        p_cam = np.array([(u - K[0, 2]) * z / K[0, 0], (v - K[1, 2]) * z / K[1, 1], z], dtype=np.float64)
        R_wc = state.last_R_cw.T
        C_w = -(R_wc @ state.last_t_cw)
        p_world = R_wc @ p_cam + C_w

        anchor = WorldAnchor3D(
            anchor_id=anchor_id,
            position_world=p_world,
            icon_id=icon_id,
            icon_name=icon_name,
            distance_at_place_m=z,
            scale_source=scale_src,
        )
        with self._lock:
            state.anchors[anchor_id] = anchor

        return {
            "anchor_id": anchor_id,
            "position_world": [round(float(x), 4) for x in p_world],
            "distance_meters": round(z, 3),
            "scale_source": scale_src,
            "tracking_source": "server-vio",
        }

    def remove_anchor(self, session_id: str, anchor_id: str) -> None:
        with self._lock:
            state = self._sessions.get(session_id)
            if state is not None:
                state.anchors.pop(anchor_id, None)

    def clear_session(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)
