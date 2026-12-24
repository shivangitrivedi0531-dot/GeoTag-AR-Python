from __future__ import annotations

import math
import time
from datetime import datetime

from .schemas import (
    ARProjectionContext,
    CameraIntrinsics,
    FocusState,
    HitTestResult,
    PlacedAnchor,
    TrackingStatus,
    Vector3,
)

MIN_HIT_DISTANCE_METERS = 0.4
MAX_HIT_DISTANCE_METERS = 15.0
DEFAULT_HIT_FRESHNESS_MS = 1500
DEFAULT_WORLD_ICON_SIZE_METERS = 0.28
MIN_WORLD_ICON_SIZE_METERS = 0.08
MAX_WORLD_ICON_SIZE_METERS = 1.6
ICON_QUAD_LOCAL_WIDTH = 0.96
DEFAULT_ICON_VIEWPORT_WIDTH_FRACTION = 0.22
DEFAULT_VERTICAL_FOV_DEG = 70.0
DEFAULT_REFERENCE_ASPECT = 9.0 / 16.0
MIN_UNIT_WIDTH_FACTOR = 0.55
MAX_UNIT_WIDTH_FACTOR = 1.45


def now_epoch_ms() -> int:
    return int(time.time() * 1000)


def projection_from_intrinsics(intrinsics: CameraIntrinsics | None) -> ARProjectionContext | None:
    if intrinsics is None:
        return None
    vfov = intrinsics.vertical_fov_deg
    if vfov is None and intrinsics.fy is not None and intrinsics.fy > 0:
        vfov = math.degrees(2.0 * math.atan(intrinsics.viewport_height / (2.0 * intrinsics.fy)))
    return ARProjectionContext(
        viewport_width=intrinsics.viewport_width,
        viewport_height=intrinsics.viewport_height,
        vertical_fov_deg=vfov,
    )


def estimate_viewport_width_at_unit_depth(
    projection: ARProjectionContext | None = None,
) -> float:
    if (
        projection is not None
        and math.isfinite(projection.viewport_width)
        and math.isfinite(projection.viewport_height)
        and projection.viewport_width > 0
        and projection.viewport_height > 0
    ):
        aspect = projection.viewport_width / projection.viewport_height
    else:
        aspect = DEFAULT_REFERENCE_ASPECT

    if projection is not None and projection.vertical_fov_deg is not None and math.isfinite(projection.vertical_fov_deg):
        vfov_deg = min(120.0, max(20.0, projection.vertical_fov_deg))
    else:
        vfov_deg = DEFAULT_VERTICAL_FOV_DEG

    raw_width_factor = 2.0 * math.tan(vfov_deg * math.pi / 360.0) * aspect
    return min(MAX_UNIT_WIDTH_FACTOR, max(MIN_UNIT_WIDTH_FACTOR, raw_width_factor))


def is_reliable_hit(hit: HitTestResult | None) -> bool:
    if hit is None:
        return False
    if not all(math.isfinite(v) for v in hit.position):
        return False
    if hit.distance_meters is None:
        return True
    return (
        math.isfinite(hit.distance_meters)
        and MIN_HIT_DISTANCE_METERS <= hit.distance_meters <= MAX_HIT_DISTANCE_METERS
    )


def evaluate_focus_state(
    tracking: TrackingStatus,
    hit: HitTestResult | None,
    now_ms: int | None = None,
    max_freshness_ms: int = DEFAULT_HIT_FRESHNESS_MS,
) -> FocusState:
    if tracking.state != "tracking":
        return "unavailable"
    if hit is None or not is_reliable_hit(hit):
        return "searching"
    current_ms = now_epoch_ms() if now_ms is None else now_ms
    if hit.acquired_at_ms is not None and (current_ms - hit.acquired_at_ms) > max_freshness_ms:
        return "searching"
    return "ready"


def compute_controlled_world_scale(
    distance_meters: float | None = None,
    fallback_scale: Vector3 | None = None,
    projection: ARProjectionContext | None = None,
    viewport_width_fraction: float = DEFAULT_ICON_VIEWPORT_WIDTH_FRACTION,
) -> Vector3:
    if (
        distance_meters is not None
        and math.isfinite(distance_meters)
        and MIN_HIT_DISTANCE_METERS <= distance_meters <= MAX_HIT_DISTANCE_METERS
    ):
        unit_width_factor = estimate_viewport_width_at_unit_depth(projection)
        target_fraction = min(0.28, max(0.12, viewport_width_fraction))
        target_icon_width_meters = distance_meters * unit_width_factor * target_fraction
        raw_scale = target_icon_width_meters / ICON_QUAD_LOCAL_WIDTH
        size = min(MAX_WORLD_ICON_SIZE_METERS, max(MIN_WORLD_ICON_SIZE_METERS, round(raw_scale, 3)))
        return (size, size, size)

    if fallback_scale is not None and math.isfinite(fallback_scale[0]) and fallback_scale[0] > 0:
        clamped = min(MAX_WORLD_ICON_SIZE_METERS, max(MIN_WORLD_ICON_SIZE_METERS, fallback_scale[0]))
        return (clamped, clamped, clamped)

    return (
        DEFAULT_WORLD_ICON_SIZE_METERS,
        DEFAULT_WORLD_ICON_SIZE_METERS,
        DEFAULT_WORLD_ICON_SIZE_METERS,
    )


def smooth_hit_pose(
    prev: HitTestResult | None,
    nxt: HitTestResult,
    alpha: float = 0.35,
    snap_distance_meters: float = 0.35,
) -> HitTestResult:
    if prev is None:
        return nxt

    dx = nxt.position[0] - prev.position[0]
    dy = nxt.position[1] - prev.position[1]
    dz = nxt.position[2] - prev.position[2]
    jump = math.sqrt(dx * dx + dy * dy + dz * dz)

    if not math.isfinite(jump) or jump > snap_distance_meters:
        return nxt

    a = min(1.0, max(0.05, alpha))
    position: Vector3 = (
        prev.position[0] + dx * a,
        prev.position[1] + dy * a,
        prev.position[2] + dz * a,
    )
    distance_meters = (
        prev.distance_meters + (nxt.distance_meters - prev.distance_meters) * a
        if prev.distance_meters is not None and nxt.distance_meters is not None
        else nxt.distance_meters
    )
    return nxt.model_copy(update={"position": position, "distance_meters": distance_meters})


def is_accidental_duplicate_placement(
    existing_anchors: list[PlacedAnchor],
    icon_id: str,
    position: Vector3,
    now_ms: int | None = None,
    min_distance_meters: float = 0.08,
    window_ms: int = 1500,
) -> bool:
    current_ms = now_epoch_ms() if now_ms is None else now_ms
    for anchor in existing_anchors:
        if anchor.icon_id != icon_id:
            continue
        try:
            created_ms = int(datetime.fromisoformat(anchor.created_at_iso.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            continue
        if (current_ms - created_ms) > window_ms:
            continue
        dist = math.sqrt(
            (anchor.position[0] - position[0]) ** 2
            + (anchor.position[1] - position[1]) ** 2
            + (anchor.position[2] - position[2]) ** 2
        )
        if dist < min_distance_meters:
            return True
    return False
