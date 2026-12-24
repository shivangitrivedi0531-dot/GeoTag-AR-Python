from pathlib import Path

import pytest

from geotag_ar.core.catalog import IconRegistry
from geotag_ar.core.errors import GeoTagARError
from geotag_ar.core.schemas import (
    CapabilityProbeRequest,
    CreateAnchorRequest,
    CreateSessionRequest,
    FocusUpdateRequest,
    HitTestResult,
    RepositionAnchorRequest,
    ScreenPoint,
    TrackingUpdateRequest,
)
from geotag_ar.core.session import SessionManager

CATALOG_PATH = Path(__file__).resolve().parents[1] / "assets" / "icons" / "catalog.json"


def _make_manager() -> SessionManager:
    return SessionManager(IconRegistry.from_json_file(CATALOG_PATH))


def test_session_focus_first_lifecycle_and_stop_clears_all() -> None:
    mgr = _make_manager()
    session = mgr.create(
        CreateSessionRequest(
            platform="ios",
            capabilities=CapabilityProbeRequest(platform="ios", has_camera=True, has_arcore_or_arkit=True),
        )
    )
    snap = session.snapshot()
    assert snap.active is True
    assert snap.preview_enabled is False
    assert snap.focus_state == "unavailable"

    # Cannot place before tracking locks
    with pytest.raises(GeoTagARError) as exc:
        session.create_anchor(CreateAnchorRequest())
    assert exc.value.code == "TRACKING_UNAVAILABLE"

    # Lock full 6DoF metric tracking
    session.update_tracking(TrackingUpdateRequest(state="tracking", confidence=3))
    focus = session.update_focus(
        FocusUpdateRequest(
            screen_point=ScreenPoint(x=0.5, y=0.45),
            hit=HitTestResult(type="plane", position=(0.0, 0.0, -2.0), rotation=(0.3, 0.4, 0.5), distance_meters=2.0),
        )
    )
    assert focus.focus_state == "ready"
    assert focus.focused_hit is not None
    assert focus.focused_hit.rotation == (0.0, 0.0, 0.0)  # strictly upright

    anchor = session.create_anchor(CreateAnchorRequest())
    assert anchor.rotation == (0.0, 0.0, 0.0)
    assert anchor.scale[0] == anchor.scale[1] == anchor.scale[2]

    # Duplicate rapid placement of same icon at same spot rejected
    with pytest.raises(GeoTagARError) as dup_exc:
        session.create_anchor(CreateAnchorRequest())
    assert dup_exc.value.code == "ADAPTER_ERROR"

    # Reposition preserves scale
    original_scale = anchor.scale
    moved = session.reposition_anchor(
        anchor.anchor_id,
        RepositionAnchorRequest(
            use_focused_hit=False,
            hit=HitTestResult(type="estimated-surface", position=(1.2, 0.0, -3.0), distance_meters=3.2),
        ),
    )
    assert moved.position == (1.2, 0.0, -3.0)
    assert moved.scale == original_scale

    # Stop clears ALL placed anchors
    stopped = mgr.stop_and_remove(session.session_id)
    assert stopped.status == "idle"
    assert stopped.cleared_anchor_count == 1
    with pytest.raises(GeoTagARError) as gone:
        mgr.require(session.session_id)
    assert gone.value.code == "SESSION_NOT_ACTIVE"


def test_confidence_hysteresis_blocks_single_frame_flicker() -> None:
    mgr = _make_manager()
    session = mgr.create(CreateSessionRequest(platform="web"))
    session.update_tracking(TrackingUpdateRequest(state="tracking", confidence=3))
    assert session.snapshot().tracking.state == "tracking"

    # 7 transient confidence dips stay 'tracking'
    for _ in range(7):
        snap = session.update_tracking(TrackingUpdateRequest(state="tracking", confidence=2))
        assert snap.tracking.state == "tracking"

    # 8th consecutive dip drops cleanly to 'limited'
    snap = session.update_tracking(TrackingUpdateRequest(state="tracking", confidence=2))
    assert snap.tracking.state == "limited"


def test_create_session_with_initial_icon_id_regression() -> None:
    mgr = _make_manager()
    first_id = IconRegistry.from_json_file(CATALOG_PATH).list_icons()[0].id
    session = mgr.create(CreateSessionRequest(platform="web", initial_icon_id=first_id))
    snap = session.snapshot()
    assert snap.active is True
    assert snap.selected_icon_id == first_id
    assert snap.focus_state == "unavailable"


def test_tracking_source_contract_and_3dof_guard() -> None:
    mgr = _make_manager()
    # Declared ARKit WITHOUT tracking lock must NOT report is_verified_6dof=True
    ios = mgr.create(CreateSessionRequest(platform="ios", tracking_source="arkit"))
    assert ios.snapshot().tracking_source == "arkit"
    assert ios.snapshot().is_verified_6dof is False
    assert ios.snapshot().physical_accuracy_verified is False

    # Even state="tracking" without confidence=3 metric lock must NOT claim verified 6DoF
    ios.update_tracking(TrackingUpdateRequest(state="tracking", confidence=1))
    assert ios.snapshot().is_verified_6dof is False

    # Once live metric lock (confidence=3, state="tracking") is reported, runtime evidence flips True
    # while physical_accuracy_verified stays False until physically benchmarked on hardware.
    ios.update_tracking(TrackingUpdateRequest(state="tracking", confidence=3))
    assert ios.snapshot().is_verified_6dof is True
    assert ios.snapshot().physical_accuracy_verified is False

    ios.update_focus(
        FocusUpdateRequest(
            screen_point=ScreenPoint(x=0.5, y=0.45),
            hit=HitTestResult(type="plane", position=(0.0, 0.0, -2.0), distance_meters=2.0),
        )
    )
    anchor = ios.create_anchor(CreateAnchorRequest())
    assert anchor.tracking_source == "arkit"
    assert anchor.is_verified_6dof is True
    assert anchor.physical_accuracy_verified is False

    # Dropping out of active tracking clears live verified_6dof flag
    ios.update_tracking(TrackingUpdateRequest(state="lost", reason="insufficient-features", confidence=0))
    assert ios.snapshot().is_verified_6dof is False

    # 3DoF browser orientation cannot claim full metric 6DoF tracking
    web = mgr.create(CreateSessionRequest(platform="web", tracking_source="3dof-orientation"))
    snap = web.update_tracking(TrackingUpdateRequest(state="tracking", confidence=3))
    assert snap.tracking.state == "limited"
    assert snap.is_verified_6dof is False
    assert snap.physical_accuracy_verified is False
    with pytest.raises(GeoTagARError) as exc:
        web.create_anchor(CreateAnchorRequest())
    assert exc.value.code == "TRACKING_UNAVAILABLE"

