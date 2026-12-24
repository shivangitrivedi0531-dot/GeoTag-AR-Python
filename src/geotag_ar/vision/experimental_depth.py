from __future__ import annotations

import json
import math
import sys
import threading
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from ..core.errors import GeoTagARError
from ..core.placement import MAX_HIT_DISTANCE_METERS, MIN_HIT_DISTANCE_METERS

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def compute_depth_error_metrics(
    estimated_m: float,
    actual_m: float | None,
) -> dict[str, float] | None:
    """Computes absolute, signed bias, and relative error against measured ground truth."""
    if actual_m is None or not math.isfinite(actual_m) or actual_m <= 0.0:
        return None
    signed_bias = estimated_m - actual_m
    abs_error = abs(signed_bias)
    rel_error_pct = (abs_error / actual_m) * 100.0
    return {
        "actual_distance_m": round(actual_m, 4),
        "signed_bias_m": round(signed_bias, 4),
        "abs_error_m": round(abs_error, 4),
        "rel_error_pct": round(rel_error_pct, 2),
    }


def sample_patch_depth(
    depth_map: np.ndarray,
    norm_x: float,
    norm_y: float,
    patch_radius: int = 2,
) -> tuple[float, float, float, float]:
    """Samples median & std depth around normalized (x, y) plus global min/max."""
    h, w = depth_map.shape
    cx = min(w - 1, max(0, int(round(norm_x * (w - 1)))))
    cy = min(h - 1, max(0, int(round(norm_y * (h - 1)))))
    y0 = max(0, cy - patch_radius)
    y1 = min(h, cy + patch_radius + 1)
    x0 = max(0, cx - patch_radius)
    x1 = min(w, cx + patch_radius + 1)
    patch = depth_map[y0:y1, x0:x1]
    return (
        float(np.median(patch)),
        float(np.std(patch)),
        float(np.min(depth_map)),
        float(np.max(depth_map)),
    )


def evaluate_domain_suitability(model_domain: str, requested_domain: str) -> tuple[bool, str | None]:
    """Flags clearly when an indoor-calibrated model is queried on an outdoor scene."""
    m = model_domain.strip().lower()
    r = requested_domain.strip().lower()
    if m == r:
        return True, None
    if m == "indoor" and r == "outdoor":
        return (
            False,
            "Experimental checkpoint is Indoor Hypersim (max_depth=20 m); outdoor accuracy is NOT validated and likely biased.",
        )
    if m == "outdoor" and r == "indoor":
        return (
            False,
            "Experimental checkpoint is Outdoor VKITTI (max_depth=80 m); indoor close-range accuracy is NOT validated.",
        )
    return False, f"Model domain '{m}' does not match requested scene domain '{r}'."


class ExperimentalOpenVINODepthBridge:
    """Lazy, isolated OpenVINO wrapper strictly for Phase 5 mobile accuracy testing.

    Does NOT import OpenVINO unless `estimate()` is invoked and enabled explicitly.
    """

    def __init__(
        self,
        *,
        ov_pkgs_dir: Path | None,
        model_path: Path | None,
        model_domain: str = "indoor",
        device: str = "GPU",
        cache_dir: Path | None = None,
        input_size: int = 518,
        log_path: Path | None = None,
    ) -> None:
        self._ov_pkgs_dir = ov_pkgs_dir
        self._model_path = model_path
        self._model_domain = model_domain.strip().lower()
        self._requested_device = device.strip().upper()
        self._cache_dir = cache_dir
        self._input_size = input_size
        self._log_path = log_path

        self._lock = threading.Lock()
        self._loaded = False
        self._active_device: str | None = None
        self._ov_version: str | None = None
        self._infer_req: Any = None
        self._load_ms: float | None = None
        self._last_error: str | None = None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "loaded": self._loaded,
            "model_path": str(self._model_path) if self._model_path else None,
            "model_exists": bool(self._model_path and self._model_path.is_file()),
            "model_domain": self._model_domain,
            "requested_device": self._requested_device,
            "active_device": self._active_device,
            "openvino_version": self._ov_version,
            "input_size": self._input_size,
            "load_compile_ms": self._load_ms,
            "log_path": str(self._log_path) if self._log_path else None,
            "last_error": self._last_error,
        }

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            if self._model_path is None or not self._model_path.is_file():
                self._last_error = f"OpenVINO IR model not found: {self._model_path}"
                raise GeoTagARError(
                    "ADAPTER_ERROR",
                    self._last_error,
                    status_code=503,
                )

            if self._ov_pkgs_dir is not None and self._ov_pkgs_dir.is_dir():
                pkgs_str = str(self._ov_pkgs_dir)
                if pkgs_str not in sys.path:
                    sys.path.insert(0, pkgs_str)

            try:
                import openvino as ov  # type: ignore[import-not-found]
            except ImportError as exc:
                self._last_error = (
                    "OpenVINO is not available. Point GEOTAG_OV_PKGS_DIR to the isolated benchmark packages."
                )
                raise GeoTagARError("ADAPTER_ERROR", self._last_error, status_code=503) from exc

            t0 = time.perf_counter()
            core = ov.Core()
            if self._cache_dir is not None:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                core.set_property({"CACHE_DIR": str(self._cache_dir)})

            available = list(core.available_devices)
            chosen = self._requested_device if self._requested_device in available else "CPU"

            model = core.read_model(str(self._model_path))
            compiled = core.compile_model(model, device_name=chosen)
            self._infer_req = compiled.create_infer_request()
            self._active_device = chosen
            self._ov_version = str(ov.__version__)
            self._load_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self._last_error = None
            self._loaded = True

    def _preprocess(self, image_bytes: bytes) -> tuple[np.ndarray, int, int]:
        try:
            with Image.open(BytesIO(image_bytes)) as raw_im:
                oriented = ImageOps.exif_transpose(raw_im).convert("RGB")
                src_w, src_h = oriented.size
                resized = oriented.resize(
                    (self._input_size, self._input_size),
                    Image.Resampling.BICUBIC,
                )
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise GeoTagARError("CAPTURE_FAILED", f"Invalid depth frame image: {exc}") from exc

        arr = np.asarray(resized, dtype=np.float32) / 255.0
        norm = (arr - IMAGENET_MEAN) / IMAGENET_STD
        tensor = np.transpose(norm, (2, 0, 1))[np.newaxis, :, :, :]
        return tensor, src_w, src_h

    def estimate(
        self,
        image_bytes: bytes,
        *,
        norm_x: float = 0.5,
        norm_y: float = 0.45,
        requested_domain: str = "indoor",
        actual_distance_m: float | None = None,
        surface_type: str | None = None,
        notes: str | None = None,
        device_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not (0.0 <= norm_x <= 1.0 and 0.0 <= norm_y <= 1.0):
            raise GeoTagARError(
                "HIT_TEST_FAILED",
                "Focus point coordinates must be normalized within [0.0, 1.0].",
                status_code=422,
            )

        self._ensure_loaded()
        t_proc0 = time.perf_counter()
        tensor, src_w, src_h = self._preprocess(image_bytes)

        with self._lock:
            t_inf0 = time.perf_counter()
            result = self._infer_req.infer({0: tensor})
            inference_ms = round((time.perf_counter() - t_inf0) * 1000.0, 1)
            depth_map = np.asarray(next(iter(result.values())), dtype=np.float32).squeeze()

        est_m, patch_std_m, min_m, max_m = sample_patch_depth(depth_map, norm_x, norm_y, patch_radius=2)
        total_server_ms = round((time.perf_counter() - t_proc0) * 1000.0, 1)

        domain_match, suitability_warning = evaluate_domain_suitability(
            self._model_domain, requested_domain
        )
        error_metrics = compute_depth_error_metrics(est_m, actual_distance_m)
        in_range = MIN_HIT_DISTANCE_METERS <= est_m <= MAX_HIT_DISTANCE_METERS

        payload: dict[str, Any] = {
            "depth_meters": round(est_m, 4),
            "patch_std_meters": round(patch_std_m, 4),
            "min_m": round(min_m, 4),
            "max_m": round(max_m, 4),
            "in_placement_range": in_range,
            "depth_source": "monocular-ml-estimate",
            "is_ground_truth": False,
            "focus_point": {"x": norm_x, "y": norm_y, "space": "normalized"},
            "model_domain": self._model_domain,
            "requested_domain": requested_domain,
            "domain_match": domain_match,
            "suitability_warning": suitability_warning,
            "device": self._active_device,
            "openvino_version": self._ov_version,
            "input_size": f"{self._input_size}x{self._input_size}",
            "frame_size": {"width": src_w, "height": src_h},
            "inference_ms": inference_ms,
            "server_processing_ms": total_server_ms,
            "timestamp_iso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "error_metrics": error_metrics,
        }

        if self._log_path is not None and (actual_distance_m is not None or surface_type or notes):
            log_entry = {
                **payload,
                "surface_type": surface_type,
                "notes": notes,
                "device_info": device_info,
            }
            self._append_log(log_entry)

        return payload

    def _append_log(self, entry: dict[str, Any]) -> None:
        assert self._log_path is not None
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def read_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        if self._log_path is None or not self._log_path.is_file():
            return []
        lines = self._log_path.read_text(encoding="utf-8").splitlines()
        out: list[dict[str, Any]] = []
        for raw in lines[-max(1, limit) :]:
            try:
                out.append(json.loads(raw))
            except ValueError:
                continue
        return out
