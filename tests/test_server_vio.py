import cv2
import numpy as np
from fastapi.testclient import TestClient

from geotag_ar.main import create_app
from geotag_ar.vision.server_vio import (
    OpenVINOXFeatExtractor,
    ServerVIOManager,
    _solve_pnp_robust,
    build_intrinsics,
    decode_xfeat_numpy,
    mnn_match_descriptors,
)


def test_build_intrinsics_estimated_and_calibrated() -> None:
    K_est, src_est = build_intrinsics(384, 512, vertical_fov_deg=70.0)
    assert src_est == "estimated"
    assert K_est.shape == (3, 3)
    assert K_est[0, 2] == 192.0 and K_est[1, 2] == 256.0
    assert K_est[0, 0] > 300.0

    K_cal, src_cal = build_intrinsics(384, 512, fx=500.0, fy=510.0, cx=190.0, cy=250.0)
    assert src_cal == "calibrated"
    assert K_cal[0, 0] == 500.0 and K_cal[1, 1] == 510.0


def test_decode_xfeat_numpy_zero_torch() -> None:
    rng = np.random.default_rng(7)
    feats = rng.normal(size=(1, 64, 64, 48)).astype(np.float32)
    logits = rng.normal(size=(1, 65, 64, 48)).astype(np.float32)
    # Force strong peaks at two locations
    logits[0, 0, 10, 10] = 20.0
    logits[0, 5, 30, 20] = 20.0

    kpts, descs = decode_xfeat_numpy(feats, logits, 384, 512, top_k=50, det_thresh=0.1)
    assert len(kpts) >= 2
    assert kpts.shape[1] == 2
    assert descs.shape == (len(kpts), 64)
    norms = np.linalg.norm(descs, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-4)
    assert np.all((kpts[:, 0] >= 0) & (kpts[:, 0] <= 384))
    assert np.all((kpts[:, 1] >= 0) & (kpts[:, 1] <= 512))


def test_mnn_match_and_usac_magsac_pnp() -> None:
    rng = np.random.default_rng(42)
    d0 = rng.normal(size=(60, 64)).astype(np.float32)
    d0 /= np.linalg.norm(d0, axis=1, keepdims=True)
    perm = rng.permutation(60)
    d1 = d0[perm].copy()
    i0, i1 = mnn_match_descriptors(d0, d1, min_cossim=0.95)
    assert len(i0) == 60
    assert np.array_equal(perm[i1], i0)

    # Planar points at z = 2.0 m under rotation + tilt + translation
    K, _ = build_intrinsics(384, 512, vertical_fov_deg=70.0)
    xs, ys = np.meshgrid(np.linspace(-0.8, 0.8, 8), np.linspace(-0.8, 0.8, 8))
    pts3d = np.stack([xs.ravel(), ys.ravel(), np.full(64, 2.0)], axis=1)
    rvec_gt = np.deg2rad([10.0, -14.0, 8.0]).reshape(3, 1)
    tvec_gt = np.array([[0.15], [-0.08], [0.25]])
    pts2d, _ = cv2.projectPoints(pts3d, rvec_gt, tvec_gt, K, None)
    pts2d = pts2d.reshape(-1, 2)

    solved = _solve_pnp_robust(pts3d, pts2d, K)
    assert solved is not None
    R_est, t_est, n_inl, med_err = solved
    assert n_inl >= 60
    assert med_err < 0.05
    assert np.linalg.norm(t_est - tvec_gt.ravel()) < 0.01

    # Random corrupted correspondences MUST be rejected (zero fake pose)
    bad2d = rng.uniform(0, 400, size=pts2d.shape)
    assert _solve_pnp_robust(pts3d, bad2d, K) is None


def test_server_vio_disabled_by_default() -> None:
    client = TestClient(create_app())
    assert client.get("/api/v1/experimental/vio/status").status_code == 404


def test_server_vio_lifecycle_look_away_and_relocalize() -> None:
    rng = np.random.default_rng(9)
    K, _ = build_intrinsics(384, 512, vertical_fov_deg=70.0)
    xs, ys = np.meshgrid(np.linspace(-0.8, 0.8, 7), np.linspace(-0.8, 0.8, 7))
    pts3d = np.stack([xs.ravel(), ys.ravel(), np.full(49, 2.0)], axis=1)
    base_descs = rng.normal(size=(49, 64)).astype(np.float32)
    base_descs /= np.linalg.norm(base_descs, axis=1, keepdims=True)
    base_kpts, _ = cv2.projectPoints(pts3d, np.zeros((3, 1)), np.zeros((3, 1)), K, None)
    base_kpts = base_kpts.reshape(-1, 2).astype(np.float32)

    # Moved camera pose
    moved_rvec = np.deg2rad([0.0, -10.0, 0.0]).reshape(3, 1)
    moved_tvec = np.array([[0.25], [0.0], [0.10]])
    moved_kpts, _ = cv2.projectPoints(pts3d, moved_rvec, moved_tvec, K, None)
    moved_kpts = moved_kpts.reshape(-1, 2).astype(np.float32)

    class _FakeExtractor(OpenVINOXFeatExtractor):
        def __init__(self) -> None:
            super().__init__(ov_pkgs_dir=None, model_path=None)
            self.mode = "kf0"

        def extract(self, image_bytes: bytes):  # type: ignore[override]
            if self.mode == "kf0":
                return base_kpts, base_descs, 45.0, 384, 512
            if self.mode == "moved":
                return moved_kpts, base_descs, 45.0, 384, 512
            # look away: unrelated descriptors
            rand_d = rng.normal(size=(49, 64)).astype(np.float32)
            rand_d /= np.linalg.norm(rand_d, axis=1, keepdims=True)
            return base_kpts, rand_d, 45.0, 384, 512

    ext = _FakeExtractor()
    vio = ServerVIOManager(extractor=ext, depth_bridge=None)

    init = vio.init_session("s1", b"fake", use_depth_scale=False)
    assert init["tracking_state"] == "tracking"
    assert init["scale_source"] == "assumed-plane-2m"

    anc = vio.add_or_update_anchor("s1", anchor_id="a1", norm_x=0.5, norm_y=0.45, icon_id="i1", icon_name="Tower")
    assert anc["tracking_source"] == "server-vio"

    ext.mode = "moved"
    tr = vio.track_frame("s1", b"fake")
    assert tr["tracking_state"] == "tracking"
    assert tr["inliers"] >= 40
    assert len(tr["projected_anchors"]) == 1
    assert tr["projected_anchors"][0]["visible"] is True

    # Look away -> honestly reports lost (no fake pose, empty projected list)
    ext.mode = "away"
    lost = vio.track_frame("s1", b"fake")
    assert lost["tracking_state"] == "lost"
    assert lost["camera_position"] is None
    assert lost["projected_anchors"] == []

    # Return -> relocalizes cleanly back to exact original anchor
    ext.mode = "kf0"
    back = vio.track_frame("s1", b"fake")
    assert back["tracking_state"] == "tracking"
    assert back["relocalized"] is True
    assert abs(back["projected_anchors"][0]["norm_x"] - 0.5) < 0.01
    assert abs(back["projected_anchors"][0]["norm_y"] - 0.45) < 0.01

    vio.clear_session("s1")
    assert vio.status()["active_sessions"] == 0
