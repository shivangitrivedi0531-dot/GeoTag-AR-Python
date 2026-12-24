import pytest

from geotag_ar.core.capabilities import (
    assert_ar_capabilities,
    can_place_spatially,
    create_unsupported_capabilities,
    evaluate_capabilities,
)
from geotag_ar.core.errors import GeoTagARError
from geotag_ar.core.schemas import CapabilityProbeRequest


def test_unsupported_capabilities_are_conservative() -> None:
    caps = create_unsupported_capabilities("web", "missing WebGL2")
    assert caps.supported is False
    assert caps.tracking == "unsupported"
    assert not can_place_spatially(caps)
    with pytest.raises(GeoTagARError) as exc:
        assert_ar_capabilities(caps)
    assert exc.value.code == "AR_UNSUPPORTED"
    assert exc.value.recoverable is False


def test_native_arcore_and_arkit_checks() -> None:
    android_ok = evaluate_capabilities(
        CapabilityProbeRequest(platform="android", has_camera=True, has_arcore_or_arkit=True)
    )
    assert android_ok.supported is True
    assert android_ok.tracking == "6dof-world"
    assert can_place_spatially(android_ok)

    ios_no_arkit = evaluate_capabilities(
        CapabilityProbeRequest(platform="ios", has_camera=True, has_arcore_or_arkit=False)
    )
    assert ios_no_arkit.supported is False
    assert "ARKit" in (ios_no_arkit.reason or "")

    android_no_cam = evaluate_capabilities(
        CapabilityProbeRequest(platform="android", has_camera=False, has_arcore_or_arkit=True)
    )
    assert android_no_cam.supported is False


def test_web_capability_prerequisites() -> None:
    insecure = evaluate_capabilities(
        CapabilityProbeRequest(
            platform="web",
            is_secure_context=False,
            has_webgl2=True,
            has_wasm=True,
            has_camera=True,
            has_imu=True,
        )
    )
    assert not insecure.supported
    assert "HTTPS" in (insecure.reason or "")

    no_imu = evaluate_capabilities(
        CapabilityProbeRequest(
            platform="web",
            is_secure_context=True,
            has_webgl2=True,
            has_wasm=True,
            has_camera=True,
            has_imu=False,
        )
    )
    assert not no_imu.supported
    assert "IMU" in (no_imu.reason or "")

    ios_safari = evaluate_capabilities(
        CapabilityProbeRequest(
            platform="web",
            is_secure_context=True,
            has_webgl2=True,
            has_wasm=True,
            has_camera=True,
            has_imu=True,
            requires_motion_permission=True,
        )
    )
    assert ios_safari.supported is True
    assert ios_safari.tracking == "6dof-world"
    assert "user gesture" in (ios_safari.reason or "")

    ios_safari_no_webxr = evaluate_capabilities(
        CapabilityProbeRequest(
            platform="web",
            is_secure_context=True,
            has_webgl2=True,
            has_wasm=True,
            has_camera=True,
            has_imu=True,
            requires_motion_permission=True,
            has_webxr_ar=False,
        )
    )
    assert ios_safari_no_webxr.supported is False
    assert ios_safari_no_webxr.tracking == "unsupported"
    assert "WebXR" in (ios_safari_no_webxr.reason or "")

    android_chrome_webxr = evaluate_capabilities(
        CapabilityProbeRequest(
            platform="web",
            is_secure_context=True,
            has_webgl2=True,
            has_wasm=True,
            has_camera=True,
            has_imu=True,
            has_webxr_ar=True,
        )
    )
    assert android_chrome_webxr.supported is True
    assert android_chrome_webxr.tracking == "6dof-world"
