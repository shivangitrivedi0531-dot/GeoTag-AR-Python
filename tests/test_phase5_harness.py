from io import BytesIO
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from geotag_ar.config import Settings
from geotag_ar.main import create_app
from geotag_ar.vision.experimental_depth import (
    ExperimentalOpenVINODepthBridge,
    compute_depth_error_metrics,
    evaluate_domain_suitability,
    sample_patch_depth,
)


def _sample_jpeg_bytes() -> bytes:
    arr = np.full((240, 320, 3), (90, 120, 150), dtype=np.uint8)
    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="JPEG")
    return buf.getvalue()


def test_depth_error_metrics_and_domain_warnings() -> None:
    err = compute_depth_error_metrics(2.2, 2.0)
    assert err is not None
    assert err["actual_distance_m"] == 2.0
    assert err["signed_bias_m"] == 0.2
    assert err["abs_error_m"] == 0.2
    assert err["rel_error_pct"] == 10.0
    assert compute_depth_error_metrics(2.2, None) is None
    assert compute_depth_error_metrics(2.2, 0.0) is None

    ok, warn = evaluate_domain_suitability("indoor", "indoor")
    assert ok is True and warn is None

    mismatch, m_warn = evaluate_domain_suitability("indoor", "outdoor")
    assert mismatch is False and m_warn is not None and "NOT validated" in m_warn


def test_sample_patch_depth_uses_median_robust_to_outlier() -> None:
    dm = np.full((100, 100), 3.0, dtype=np.float32)
    dm[45, 50] = 99.0  # single outlier pixel at reticle center
    est, std, min_m, max_m = sample_patch_depth(dm, 0.5, 0.45, patch_radius=2)
    assert est == 3.0
    assert std > 0.0
    assert min_m == 3.0
    assert max_m == 99.0


def test_production_defaults_disable_harness_and_experimental_depth() -> None:
    app = create_app()
    client = TestClient(app)
    assert client.get("/harness/mobile").status_code == 404
    assert client.get("/api/v1/experimental/depth/status").status_code == 404


def test_mobile_harness_and_experimental_depth_opt_in(tmp_path: Path) -> None:
    class _StubBridge(ExperimentalOpenVINODepthBridge):
        def __init__(self) -> None:
            super().__init__(
                ov_pkgs_dir=None,
                model_path=None,
                model_domain="indoor",
                device="GPU",
                log_path=tmp_path / "logs.jsonl",
            )
            self._loaded = True
            self._active_device = "GPU"
            self._ov_version = "stub"

        def estimate(self, image_bytes: bytes, **kwargs):  # type: ignore[override]
            actual = kwargs.get("actual_distance_m")
            est = 2.1
            domain = kwargs.get("requested_domain", "indoor")
            match, warn = evaluate_domain_suitability("indoor", domain)
            payload = {
                "depth_meters": est,
                "patch_std_meters": 0.03,
                "min_m": 0.8,
                "max_m": 8.0,
                "in_placement_range": True,
                "depth_source": "monocular-ml-estimate",
                "is_ground_truth": False,
                "focus_point": {"x": kwargs.get("norm_x", 0.5), "y": kwargs.get("norm_y", 0.45), "space": "normalized"},
                "model_domain": "indoor",
                "requested_domain": domain,
                "domain_match": match,
                "suitability_warning": warn,
                "device": "GPU",
                "inference_ms": 149.0,
                "server_processing_ms": 155.0,
                "timestamp_iso": "2026-12-23T12:00:00Z",
                "error_metrics": compute_depth_error_metrics(est, actual),
            }
            if actual is not None:
                self._append_log(payload)
            return payload

    cfg = Settings(enable_mobile_harness=True, experimental_depth_enabled=True)
    app = create_app(settings=cfg, experimental_depth=_StubBridge())
    client = TestClient(app)

    idx = client.get("/harness/mobile")
    assert idx.status_code == 200
    assert "no-store" in idx.headers["cache-control"]
    assert "GeoTag AR" in idx.text
    # Phase 5 native camera & controls preserved
    assert '<video id="camera" autoplay playsinline webkit-playsinline muted></video>' in idx.text
    assert 'id="cam-diag"' in idx.text
    for label in ("Start Camera", "Measure Depth", "Auto 1 Hz", "GPS", "Stamp", "Reset", "CSV", "Apply Asset", "Move", "Remove"):
        assert label in idx.text

    css = client.get("/harness/mobile/style.css")
    assert css.status_code == 200
    assert "[hidden]" in css.text and "display: none !important" in css.text

    js = client.get("/harness/mobile/app.js")
    assert js.status_code == 200
    assert "requestPermission" in js.text
    assert "getUserMedia" in js.text
    assert "/api/v1/catalog" in js.text
    assert "/api/v1/captures" in js.text
    # Confirm unstable viro-web / tinyvio camera takeover was removed
    assert "viro-web" not in js.text
    assert "tinyvio" not in js.text
    assert "NOT 6DoF SLAM" in idx.text

    # Removed vendor directory should no longer be served
    assert client.get("/harness/mobile/vendor/viro-web/dist/index.js").status_code == 404

    # /api/v1/health dynamically reflects live loaded depth bridge state
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["depth_model_loaded"] is True

    # Isolated Android Chrome WebXR capture spike served cleanly
    spike = client.get("/harness/mobile/webxr_spike.html")
    assert spike.status_code == 200
    assert "immersive-ar" in spike.text
    assert "getCameraImage" in spike.text

    traversal = client.get("/harness/mobile/../../pyproject.toml")
    assert traversal.status_code == 404

    st = client.get("/api/v1/experimental/depth/status")
    assert st.status_code == 200
    assert st.json()["enabled"] is True

    res = client.post(
        "/api/v1/experimental/depth/estimate",
        files={"image": ("frame.jpg", _sample_jpeg_bytes(), "image/jpeg")},
        data={
            "point_json": '{"x": 0.5, "y": 0.45}',
            "domain": "outdoor",
            "actual_distance_m": "2.0",
            "surface_type": "outdoor",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["depth_source"] == "monocular-ml-estimate"
    assert body["is_ground_truth"] is False
    assert body["domain_match"] is False
    assert body["error_metrics"]["abs_error_m"] == 0.1
    assert body["error_metrics"]["rel_error_pct"] == 5.0

    logs = client.get("/api/v1/experimental/depth/logs")
    assert logs.status_code == 200
    assert len(logs.json()["entries"]) == 1
