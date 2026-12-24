from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timezone

from .capabilities import assert_ar_capabilities, evaluate_capabilities
from .catalog import IconRegistry
from .errors import GeoTagARError
from .placement import (
    DEFAULT_HIT_FRESHNESS_MS,
    compute_controlled_world_scale,
    evaluate_focus_state,
    is_accidental_duplicate_placement,
    is_reliable_hit,
    now_epoch_ms,
    projection_from_intrinsics,
    smooth_hit_pose,
)
from .schemas import (
    VERIFIED_6DOF_SOURCES,
    ARCapabilities,
    ARSessionMetrics,
    ARSessionSnapshot,
    CameraIntrinsics,
    CreateAnchorRequest,
    CreateSessionRequest,
    ErrorSummary,
    FocusUpdateRequest,
    FocusUpdateResponse,
    HitTestResult,
    PlacedAnchor,
    Platform,
    RepositionAnchorRequest,
    StopSessionResponse,
    TrackingSource,
    TrackingStatus,
    TrackingUpdateRequest,
)

CONF_DROP_HYSTERESIS_FRAMES = 8


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class ARSessionState:
    """Session-only AR state machine mirroring `@geotag-ar/core` GeoTagARSession."""

    def __init__(
        self,
        session_id: str,
        platform: Platform,
        registry: IconRegistry,
        *,
        tracking_source: TrackingSource = "unknown",
        capabilities: ARCapabilities | None = None,
        initial_icon_id: str | None = None,
        intrinsics: CameraIntrinsics | None = None,
    ) -> None:
        self.session_id = session_id
        self.platform = platform
        self.tracking_source: TrackingSource = tracking_source
        self._registry = registry
        self.active = True
        self.capabilities = capabilities
        self.intrinsics = intrinsics
        self.tracking = TrackingStatus(
            state="initializing",
            reason="initializing",
            confidence=0,
            tracking_source=tracking_source,
            updated_at_iso=utc_now_iso(),
        )
        self.selected_icon_id: str | None = None
        self.preview_enabled = False
        self.preview_pose: HitTestResult | None = None
        self.focused_hit: HitTestResult | None = None
        self.anchors: dict[str, PlacedAnchor] = {}
        self.last_error: ErrorSummary | None = None
        self.metrics = ARSessionMetrics()
        self._anchor_seq = 0
        self._had_metric_lock = False
        self._conf_drop_frames = 0
        self.last_touched_monotonic = time.monotonic()

        if initial_icon_id is not None:
            self.select_icon(initial_icon_id)
        else:
            self.selected_icon_id = registry.get_selected_id()

    def touch(self) -> None:
        self.last_touched_monotonic = time.monotonic()

    def _record_error(self, error: GeoTagARError) -> GeoTagARError:
        self.last_error = ErrorSummary(code=error.code, message=error.message)
        return error

    def _assert_active(self) -> None:
        if not self.active:
            raise self._record_error(
                GeoTagARError(
                    "SESSION_NOT_ACTIVE",
                    "Start the AR session before performing this action.",
                )
            )

    def has_verified_6dof_evidence(self) -> bool:
        """True only when a declared 6DoF engine has reported live tracking with metric lock."""
        return (
            self.active
            and self.tracking_source in VERIFIED_6DOF_SOURCES
            and self._had_metric_lock
            and self.tracking.state == "tracking"
        )

    def _assert_full_tracking(self) -> None:
        if self.tracking.state != "tracking":
            raise self._record_error(
                GeoTagARError(
                    "TRACKING_UNAVAILABLE",
                    f"Reliable 6DoF tracking is required before placing (current: '{self.tracking.state}', reason: {self.tracking.reason}).",
                    details={"tracking": self.tracking.model_dump()},
                )
            )

    def select_icon(self, icon_id: str) -> ARSessionSnapshot:
        self.touch()
        try:
            icon = self._registry.require(icon_id)
        except GeoTagARError as exc:
            raise self._record_error(exc) from exc
        self.selected_icon_id = icon.id
        self.last_error = None
        return self.snapshot()

    def set_preview_enabled(self, enabled: bool) -> ARSessionSnapshot:
        self.touch()
        self.preview_enabled = enabled
        if not enabled:
            self.preview_pose = None
        return self.snapshot()

    def update_tracking(self, req: TrackingUpdateRequest) -> ARSessionSnapshot:
        self._assert_active()
        self.touch()

        effective_source: TrackingSource = req.tracking_source or self.tracking_source
        effective_state = req.state
        effective_reason = req.reason

        # Refuse to let orientation-only 3DoF claim full metric 6DoF tracking
        if effective_source == "3dof-orientation" and effective_state == "tracking":
            effective_state = "limited"
            if effective_reason == "none":
                effective_reason = "initializing"

        if req.confidence is not None:
            if req.confidence == 3 and effective_source != "3dof-orientation":
                self._had_metric_lock = True
                self._conf_drop_frames = 0
            elif self._had_metric_lock:
                self._conf_drop_frames += 1

            if effective_state == "tracking" and req.confidence < 3:
                if self._conf_drop_frames < CONF_DROP_HYSTERESIS_FRAMES and self.tracking.state == "tracking":
                    effective_state = "tracking"
                    effective_reason = "none"
                else:
                    effective_state = "limited"
                    if effective_reason == "none":
                        effective_reason = "initializing"

        self.tracking_source = effective_source
        self.tracking = TrackingStatus(
            state=effective_state,
            reason=effective_reason,
            confidence=req.confidence,
            tracking_source=effective_source,
            updated_at_iso=req.updated_at_iso or utc_now_iso(),
        )
        if effective_state != "tracking":
            self.focused_hit = None
            if not self.preview_enabled:
                self.preview_pose = None
        return self.snapshot()

    def update_focus(self, req: FocusUpdateRequest) -> FocusUpdateResponse:
        self._assert_active()
        self.touch()
        t0 = time.perf_counter()

        if req.intrinsics is not None:
            self.intrinsics = req.intrinsics

        if self.tracking.state != "tracking":
            self.focused_hit = None
            latency = round((time.perf_counter() - t0) * 1000, 2)
            self.metrics.last_focus_latency_ms = latency
            return FocusUpdateResponse(focus_state="unavailable", focused_hit=None, latency_ms=latency)

        current_ms = now_epoch_ms() if req.now_ms is None else req.now_ms
        valid_hit: HitTestResult | None = None
        if req.hit is not None and is_reliable_hit(req.hit):
            valid_hit = req.hit.model_copy(
                update={
                    "rotation": (0.0, 0.0, 0.0),
                    "acquired_at_ms": req.hit.acquired_at_ms if req.hit.acquired_at_ms is not None else current_ms,
                }
            )

        smoothed = smooth_hit_pose(self.focused_hit, valid_hit) if valid_hit is not None else None
        state = evaluate_focus_state(self.tracking, smoothed, current_ms, DEFAULT_HIT_FRESHNESS_MS)
        self.focused_hit = smoothed
        if self.preview_enabled:
            self.preview_pose = smoothed

        latency = round((time.perf_counter() - t0) * 1000, 2)
        self.metrics.last_focus_latency_ms = latency
        return FocusUpdateResponse(
            focus_state=state,
            focused_hit=smoothed if state == "ready" else None,
            latency_ms=latency,
        )

    def create_anchor(self, req: CreateAnchorRequest) -> PlacedAnchor:
        self._assert_active()
        self._assert_full_tracking()
        self.touch()
        t0 = time.perf_counter()

        target_icon_id = req.icon_id or self.selected_icon_id
        if not target_icon_id:
            raise self._record_error(
                GeoTagARError("ICON_NOT_FOUND", "Select an icon before applying it in AR.")
            )
        try:
            icon = self._registry.require(target_icon_id)
        except GeoTagARError as exc:
            raise self._record_error(exc) from exc

        current_ms = now_epoch_ms() if req.now_ms is None else req.now_ms
        hit = self.focused_hit if req.use_focused_hit else req.hit
        if hit is not None and hit.acquired_at_ms is None and not req.use_focused_hit:
            hit = hit.model_copy(update={"acquired_at_ms": current_ms})

        if evaluate_focus_state(self.tracking, hit, current_ms, DEFAULT_HIT_FRESHNESS_MS) != "ready" or hit is None:
            raise self._record_error(
                GeoTagARError(
                    "NO_SURFACE_FOUND",
                    "Focus reticle does not have a fresh, reliable placement point yet.",
                )
            )

        if is_accidental_duplicate_placement(list(self.anchors.values()), icon.id, hit.position, current_ms):
            raise self._record_error(
                GeoTagARError(
                    "ADAPTER_ERROR",
                    "Duplicate placement ignored — move the reticle slightly to place another copy.",
                )
            )

        if req.intrinsics is not None:
            self.intrinsics = req.intrinsics
        projection = projection_from_intrinsics(req.intrinsics or self.intrinsics)
        scale = compute_controlled_world_scale(hit.distance_meters, icon.default_scale, projection)

        self._anchor_seq += 1
        anchor_id = f"anchor-{self._anchor_seq}"
        now_iso = utc_now_iso()
        anchor = PlacedAnchor(
            anchor_id=anchor_id,
            icon_id=icon.id,
            icon_name=icon.name,
            icon_subtitle=icon.subtitle,
            category_id=icon.category_id,
            category_name=icon.category_name,
            subcategory_id=icon.subcategory_id,
            subcategory_name=icon.subcategory_name,
            position=hit.position,
            rotation=(0.0, 0.0, 0.0),
            scale=scale,
            surface_type=hit.type,
            tracking_source=self.tracking_source,
            is_verified_6dof=self.has_verified_6dof_evidence(),
            physical_accuracy_verified=False,
            created_at_iso=now_iso,
            updated_at_iso=now_iso,
        )
        self.anchors[anchor_id] = anchor
        self.selected_icon_id = icon.id
        self.last_error = None
        self.metrics.last_placement_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        return anchor

    def reposition_anchor(self, anchor_id: str, req: RepositionAnchorRequest) -> PlacedAnchor:
        self._assert_active()
        self._assert_full_tracking()
        self.touch()

        existing = self.anchors.get(anchor_id)
        if existing is None:
            raise self._record_error(
                GeoTagARError(
                    "ANCHOR_NOT_FOUND",
                    f"Anchor '{anchor_id}' does not exist.",
                    details={"anchor_id": anchor_id},
                )
            )

        current_ms = now_epoch_ms() if req.now_ms is None else req.now_ms
        hit = self.focused_hit if req.use_focused_hit else req.hit
        if hit is not None and hit.acquired_at_ms is None and not req.use_focused_hit:
            hit = hit.model_copy(update={"acquired_at_ms": current_ms})

        if evaluate_focus_state(self.tracking, hit, current_ms, DEFAULT_HIT_FRESHNESS_MS) != "ready" or hit is None:
            raise self._record_error(
                GeoTagARError(
                    "NO_SURFACE_FOUND",
                    "Focus reticle does not have a fresh, reliable point to move the asset.",
                    details={"anchor_id": anchor_id},
                )
            )

        updated = existing.model_copy(
            update={
                "position": hit.position,
                "rotation": (0.0, 0.0, 0.0),
                "surface_type": hit.type,
                "updated_at_iso": utc_now_iso(),
            }
        )
        self.anchors[anchor_id] = updated
        self.last_error = None
        return updated

    def remove_anchor(self, anchor_id: str) -> None:
        self._assert_active()
        self.touch()
        if anchor_id not in self.anchors:
            raise self._record_error(
                GeoTagARError(
                    "ANCHOR_NOT_FOUND",
                    f"Anchor '{anchor_id}' does not exist.",
                    details={"anchor_id": anchor_id},
                )
            )
        del self.anchors[anchor_id]

    def clear_anchors(self) -> int:
        self._assert_active()
        self.touch()
        count = len(self.anchors)
        self.anchors.clear()
        return count

    def stop(self) -> StopSessionResponse:
        cleared = len(self.anchors)
        self.anchors.clear()
        self.active = False
        self.preview_pose = None
        self.focused_hit = None
        self._had_metric_lock = False
        self._conf_drop_frames = 0
        self.tracking = TrackingStatus(
            state="idle",
            reason="none",
            confidence=0,
            tracking_source=self.tracking_source,
            updated_at_iso=utc_now_iso(),
        )
        return StopSessionResponse(session_id=self.session_id, cleared_anchor_count=cleared)

    def snapshot(self, now_ms: int | None = None) -> ARSessionSnapshot:
        focus_state = (
            evaluate_focus_state(self.tracking, self.focused_hit, now_ms, DEFAULT_HIT_FRESHNESS_MS)
            if self.active
            else "unavailable"
        )
        return ARSessionSnapshot(
            session_id=self.session_id,
            platform=self.platform,
            active=self.active,
            tracking_source=self.tracking_source,
            is_verified_6dof=self.has_verified_6dof_evidence(),
            physical_accuracy_verified=False,
            capabilities=self.capabilities,
            tracking=self.tracking,
            selected_icon_id=self.selected_icon_id,
            preview_enabled=self.preview_enabled,
            preview_pose=self.preview_pose,
            focus_state=focus_state,
            focused_hit=self.focused_hit if focus_state == "ready" else None,
            anchors=list(self.anchors.values()),
            last_error=self.last_error,
            metrics=self.metrics,
        )


class SessionManager:
    """Thread-safe ephemeral in-memory store for active AR sessions."""

    def __init__(self, registry: IconRegistry, *, ttl_seconds: float = 3600.0) -> None:
        self._registry = registry
        self._ttl_seconds = ttl_seconds
        self._sessions: dict[str, ARSessionState] = {}
        self._lock = threading.RLock()

    def _evict_expired(self) -> None:
        if self._ttl_seconds <= 0:
            return
        cutoff = time.monotonic() - self._ttl_seconds
        expired = [sid for sid, sess in self._sessions.items() if sess.last_touched_monotonic < cutoff]
        for sid in expired:
            self._sessions[sid].stop()
            del self._sessions[sid]

    def create(self, req: CreateSessionRequest) -> ARSessionState:
        with self._lock:
            self._evict_expired()
            caps: ARCapabilities | None = None
            if req.capabilities is not None:
                caps = evaluate_capabilities(req.capabilities)
                assert_ar_capabilities(caps, require_full_world_tracking=req.require_full_world_tracking)

            session_id = uuid.uuid4().hex
            session = ARSessionState(
                session_id=session_id,
                platform=req.platform,
                registry=self._registry,
                tracking_source=req.tracking_source,
                capabilities=caps,
                initial_icon_id=req.initial_icon_id,
                intrinsics=req.intrinsics,
            )
            self._sessions[session_id] = session
            return session

    def require(self, session_id: str) -> ARSessionState:
        with self._lock:
            self._evict_expired()
            session = self._sessions.get(session_id)
            if session is None:
                raise GeoTagARError(
                    "SESSION_NOT_ACTIVE",
                    f"Session '{session_id}' does not exist or has expired.",
                    details={"session_id": session_id},
                    status_code=404,
                )
            return session

    def stop_and_remove(self, session_id: str) -> StopSessionResponse:
        with self._lock:
            self._evict_expired()
            session = self._sessions.pop(session_id, None)
            if session is None:
                raise GeoTagARError(
                    "SESSION_NOT_ACTIVE",
                    f"Session '{session_id}' does not exist or has already stopped.",
                    details={"session_id": session_id},
                    status_code=404,
                )
            return session.stop()
