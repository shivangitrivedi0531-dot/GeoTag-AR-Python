from __future__ import annotations

from .errors import GeoTagARError
from .schemas import ARCapabilities, CapabilityProbeRequest, Platform


def create_unsupported_capabilities(platform: Platform, reason: str) -> ARCapabilities:
    """Conservative unsupported capability record; never claims 6DoF without verification."""
    return ARCapabilities(
        platform=platform,
        supported=False,
        tracking="unsupported",
        markerless_tracking=False,
        hit_testing=False,
        composite_capture=False,
        reason=reason,
    )


def evaluate_capabilities(probe: CapabilityProbeRequest) -> ARCapabilities:
    """Evaluates reported client runtime capabilities conservatively."""
    if probe.platform in ("android", "ios"):
        if not probe.has_camera:
            return create_unsupported_capabilities(
                probe.platform,
                "Camera access is unavailable on this device.",
            )
        if not probe.has_arcore_or_arkit:
            detail = (
                "Device is not ARCore-supported or Google Play Services for AR is unavailable."
                if probe.platform == "android"
                else "Device does not support ARKit world tracking."
            )
            return create_unsupported_capabilities(probe.platform, detail)
        return ARCapabilities(
            platform=probe.platform,
            supported=True,
            tracking="6dof-world",
            markerless_tracking=True,
            hit_testing=True,
            composite_capture=True,
        )

    # Web (iOS Safari / Android Chrome)
    if not probe.is_secure_context:
        return create_unsupported_capabilities(
            "web",
            "WebAR requires a secure context (HTTPS or localhost) for camera and motion sensor access.",
        )
    if probe.has_webxr_ar is False:
        return create_unsupported_capabilities(
            "web",
            "Browser does not support WebXR immersive-ar world tracking (e.g., iOS Safari). Use native ARKit/App Clip or ARCore for verified 6DoF tracking.",
        )
    if not probe.has_wasm:
        return create_unsupported_capabilities(
            "web",
            "WebAssembly is unavailable; WebAR 6DoF tracking cannot start.",
        )
    if not probe.has_webgl2:
        return create_unsupported_capabilities(
            "web",
            "WebGL2 is unavailable on this browser/device.",
        )
    if not probe.has_camera:
        return create_unsupported_capabilities(
            "web",
            "Camera streaming API (navigator.mediaDevices.getUserMedia) is unavailable.",
        )
    if not probe.has_imu:
        return create_unsupported_capabilities(
            "web",
            "DeviceMotion (IMU accelerometer/gyroscope) is unavailable; markerless 6DoF tracking requires IMU input.",
        )

    reason = (
        "DeviceMotion permission must be requested from a user gesture (iOS Safari)."
        if probe.requires_motion_permission
        else None
    )
    return ARCapabilities(
        platform="web",
        supported=True,
        tracking="6dof-world",
        markerless_tracking=True,
        hit_testing=True,
        composite_capture=True,
        reason=reason,
    )


def assert_ar_capabilities(
    capabilities: ARCapabilities,
    *,
    require_full_world_tracking: bool = True,
) -> None:
    if not capabilities.supported or capabilities.tracking == "unsupported":
        raise GeoTagARError(
            "AR_UNSUPPORTED",
            capabilities.reason
            or f"AR tracking is not supported on platform '{capabilities.platform}'.",
            recoverable=False,
            details={"capabilities": capabilities.model_dump()},
        )
    if require_full_world_tracking and capabilities.tracking != "6dof-world":
        raise GeoTagARError(
            "AR_UNSUPPORTED",
            capabilities.reason
            or f"Full 6DoF world tracking is required, but platform '{capabilities.platform}' reported '{capabilities.tracking}'.",
            recoverable=False,
            details={"capabilities": capabilities.model_dump()},
        )
    if not capabilities.composite_capture:
        raise GeoTagARError(
            "AR_UNSUPPORTED",
            f"Composite camera + AR capture is unavailable on platform '{capabilities.platform}'.",
            recoverable=False,
            details={"capabilities": capabilities.model_dump()},
        )


def can_place_spatially(capabilities: ARCapabilities) -> bool:
    return (
        capabilities.supported
        and capabilities.markerless_tracking
        and capabilities.hit_testing
    )
