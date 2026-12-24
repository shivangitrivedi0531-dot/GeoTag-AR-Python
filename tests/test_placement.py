from datetime import datetime, timezone

from geotag_ar.core.placement import (
    compute_controlled_world_scale,
    estimate_viewport_width_at_unit_depth,
    evaluate_focus_state,
    is_accidental_duplicate_placement,
    is_reliable_hit,
    smooth_hit_pose,
)
from geotag_ar.core.schemas import ARProjectionContext, HitTestResult, PlacedAnchor, TrackingStatus


def _tracking(state: str = "tracking") -> TrackingStatus:
    return TrackingStatus(state=state, reason="none", confidence=3, updated_at_iso="2026-12-23T12:00:00Z")  # type: ignore[arg-type]


def test_hit_reliability_bounds() -> None:
    assert not is_reliable_hit(None)
    assert not is_reliable_hit(HitTestResult(type="plane", position=(0, 0, -0.2), distance_meters=0.2))
    assert not is_reliable_hit(HitTestResult(type="plane", position=(0, 0, -20.0), distance_meters=20.0))
    assert not is_reliable_hit(HitTestResult(type="plane", position=(float("nan"), 0, -1.0), distance_meters=1.0))
    assert is_reliable_hit(HitTestResult(type="plane", position=(0, 0, -0.4), distance_meters=0.4))
    assert is_reliable_hit(HitTestResult(type="feature-point", position=(0, 0, -15.0), distance_meters=15.0))


def test_focus_state_transitions_and_freshness() -> None:
    hit = HitTestResult(type="plane", position=(0, 0, -2.0), distance_meters=2.0, acquired_at_ms=10_000)
    assert evaluate_focus_state(_tracking("limited"), hit, now_ms=10_100) == "unavailable"
    assert evaluate_focus_state(_tracking("lost"), hit, now_ms=10_100) == "unavailable"
    assert evaluate_focus_state(_tracking("tracking"), None, now_ms=10_100) == "searching"
    assert evaluate_focus_state(_tracking("tracking"), hit, now_ms=11_500) == "ready"
    assert evaluate_focus_state(_tracking("tracking"), hit, now_ms=11_501) == "searching"


def test_projection_scale_matches_ts_baseline() -> None:
    proj = ARProjectionContext(viewport_width=1080, viewport_height=1920, vertical_fov_deg=70)
    w = estimate_viewport_width_at_unit_depth(proj)
    assert 0.78 < w < 0.80
    scale = compute_controlled_world_scale(2.0, projection=proj)
    assert scale[0] == scale[1] == scale[2]
    assert 0.34 < scale[0] < 0.38
    assert compute_controlled_world_scale(None) == (0.28, 0.28, 0.28)
    assert compute_controlled_world_scale(0.1) == (0.28, 0.28, 0.28)


def test_ema_smoothing_and_snap() -> None:
    prev = HitTestResult(type="plane", position=(0.0, 0.0, -2.0), distance_meters=2.0)
    small = HitTestResult(type="plane", position=(0.1, 0.0, -2.0), distance_meters=2.1)
    smoothed = smooth_hit_pose(prev, small, alpha=0.35, snap_distance_meters=0.35)
    assert abs(smoothed.position[0] - 0.035) < 1e-6
    assert abs((smoothed.distance_meters or 0.0) - 2.035) < 1e-6

    large = HitTestResult(type="plane", position=(1.0, 0.0, -2.0), distance_meters=2.5)
    snapped = smooth_hit_pose(prev, large, alpha=0.35, snap_distance_meters=0.35)
    assert snapped.position == (1.0, 0.0, -2.0)


def test_duplicate_placement_guard() -> None:
    now_iso = datetime.fromtimestamp(100.0, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    anchor = PlacedAnchor(
        anchor_id="a1",
        icon_id="icon-1",
        icon_name="Icon 1",
        category_id="cat",
        category_name="Cat",
        subcategory_id="sub",
        subcategory_name="Sub",
        position=(0.0, 0.0, -2.0),
        rotation=(0.0, 0.0, 0.0),
        scale=(0.3, 0.3, 0.3),
        surface_type="plane",
        created_at_iso=now_iso,
        updated_at_iso=now_iso,
    )
    assert is_accidental_duplicate_placement([anchor], "icon-1", (0.02, 0.0, -2.0), now_ms=100_500)
    assert not is_accidental_duplicate_placement([anchor], "icon-2", (0.02, 0.0, -2.0), now_ms=100_500)
    assert not is_accidental_duplicate_placement([anchor], "icon-1", (0.25, 0.0, -2.0), now_ms=100_500)
    assert not is_accidental_duplicate_placement([anchor], "icon-1", (0.02, 0.0, -2.0), now_ms=102_000)
