from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .errors import GeoTagARErrorCode

Platform = Literal["android", "ios", "web"]
ARCapabilityTier = Literal["6dof-world", "limited", "unsupported"]
TrackingState = Literal["idle", "initializing", "tracking", "limited", "lost"]
TrackingLossReason = Literal[
    "none",
    "initializing",
    "excessive-motion",
    "insufficient-features",
    "insufficient-light",
    "relocalizing",
    "unknown",
]
FocusState = Literal["unavailable", "searching", "ready"]
SurfaceType = Literal["plane", "feature-point", "estimated-surface"]
TrackingSource = Literal[
    "arcore",
    "arkit",
    "webxr",
    "8thwall",
    "server-vio",
    "3dof-orientation",
    "unknown",
]
VERIFIED_6DOF_SOURCES: frozenset[str] = frozenset({"arcore", "arkit", "webxr", "8thwall"})
CoordinateSource = Literal["device-gps"]
LocationStatus = Literal["verified", "inaccurate", "stale", "unavailable"]
GeocodingStatus = Literal["resolved", "unavailable", "failed", "timeout", "skipped"]
ProcessingStatus = Literal["raw", "stamped", "failed"]

Vector3 = tuple[float, float, float]


class ARBaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ARCapabilities(ARBaseModel):
    platform: Platform
    supported: bool
    tracking: ARCapabilityTier
    markerless_tracking: bool
    hit_testing: bool
    composite_capture: bool
    reason: str | None = None


class CapabilityProbeRequest(ARBaseModel):
    platform: Platform
    is_secure_context: bool = True
    has_webgl2: bool = False
    has_wasm: bool = False
    has_camera: bool = False
    has_imu: bool = False
    requires_motion_permission: bool = False
    has_arcore_or_arkit: bool = False
    has_webxr_ar: bool | None = None


class ARSubcategoryDefinition(ARBaseModel):
    id: str
    name: str


class ARCategoryDefinition(ARBaseModel):
    id: str
    name: str
    subcategories: list[ARSubcategoryDefinition]


class ARIconDefinition(ARBaseModel):
    id: str
    name: str
    subtitle: str | None = None
    label: str
    category_id: str
    category_name: str
    subcategory_id: str
    subcategory_name: str
    file: str | None = None
    raw_url: str | None = None
    marker_url: str | None = None
    default_scale: Vector3 = (0.3, 0.3, 0.3)


class CatalogResponse(ARBaseModel):
    categories: list[ARCategoryDefinition]
    icons: list[ARIconDefinition]


class ScreenPoint(ARBaseModel):
    x: float
    y: float
    space: Literal["normalized", "pixels"] = "normalized"


class CameraIntrinsics(ARBaseModel):
    fx: float | None = Field(default=None, gt=0)
    fy: float | None = Field(default=None, gt=0)
    cx: float | None = None
    cy: float | None = None
    viewport_width: float = Field(gt=0)
    viewport_height: float = Field(gt=0)
    vertical_fov_deg: float | None = Field(default=None, gt=0, le=179)
    distortion: list[float] | None = None
    source: Literal["calibrated", "estimated"] = "estimated"


class ARProjectionContext(ARBaseModel):
    viewport_width: float = Field(gt=0)
    viewport_height: float = Field(gt=0)
    vertical_fov_deg: float | None = None


class HitTestResult(ARBaseModel):
    type: SurfaceType
    position: Vector3
    rotation: Vector3 = (0.0, 0.0, 0.0)
    distance_meters: float | None = None
    acquired_at_ms: int | None = None


class PlacedAnchor(ARBaseModel):
    anchor_id: str
    icon_id: str
    icon_name: str
    icon_subtitle: str | None = None
    category_id: str
    category_name: str
    subcategory_id: str
    subcategory_name: str
    position: Vector3
    rotation: Vector3
    scale: Vector3
    surface_type: SurfaceType
    tracking_source: TrackingSource = "unknown"
    is_verified_6dof: bool = False
    physical_accuracy_verified: bool = False
    created_at_iso: str
    updated_at_iso: str


class CaptureAssetMetadata(ARBaseModel):
    anchor_id: str
    category_id: str
    category_name: str
    subcategory_id: str
    subcategory_name: str
    icon_id: str
    icon_name: str
    icon_subtitle: str | None = None


class GeocodingAddressDetails(ARBaseModel):
    street: str | None = None
    locality: str | None = None
    city: str | None = None
    district: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None


class CaptureLocationStamp(ARBaseModel):
    latitude: float
    longitude: float
    accuracy_meters: float
    location_name: str | None = None
    address: str | None = None
    address_details: GeocodingAddressDetails | None = None
    location_timestamp_iso: str
    captured_at_iso: str
    local_captured_at: str | None = None
    timezone: str | None = None
    coordinate_source: CoordinateSource = "device-gps"
    location_status: LocationStatus
    geocoding_status: GeocodingStatus


class GeoPositionFix(ARBaseModel):
    latitude: float
    longitude: float
    accuracy_meters: float
    timestamp_ms: int


class GeocodingResult(ARBaseModel):
    location_name: str | None = None
    address: str | None = None
    address_details: GeocodingAddressDetails | None = None


class ReverseGeocodeResponse(ARBaseModel):
    latitude: float
    longitude: float
    location_name: str | None = None
    address: str | None = None
    address_details: GeocodingAddressDetails | None = None
    geocoding_status: GeocodingStatus
    cache_hit: bool = False


class StampComposeOutput(ARBaseModel):
    image_bytes: bytes
    width: int
    height: int
    mime_type: str
    stamped: Literal[True] = True


class CaptureResult(ARBaseModel):
    image_uri: str
    file_name: str
    width: int | None = None
    height: int | None = None
    mime_type: str
    saved_to_camera_roll: bool = False
    placed_anchors: list[PlacedAnchor]
    assets: list[CaptureAssetMetadata]
    coordinate_source: CoordinateSource = "device-gps"
    tracking_source: TrackingSource = "unknown"
    is_verified_6dof: bool = False
    physical_accuracy_verified: bool = False
    location_status: LocationStatus
    processing_status: ProcessingStatus
    stamped: bool
    location_stamp: CaptureLocationStamp | None = None
    captured_at_iso: str


class TrackingStatus(ARBaseModel):
    state: TrackingState
    reason: TrackingLossReason = "none"
    confidence: int | None = Field(default=None, ge=0, le=3)
    tracking_source: TrackingSource = "unknown"
    updated_at_iso: str


class ErrorSummary(ARBaseModel):
    code: GeoTagARErrorCode
    message: str


class ARSessionMetrics(ARBaseModel):
    last_focus_latency_ms: float | None = None
    last_placement_latency_ms: float | None = None
    last_capture_latency_ms: float | None = None


class ARSessionSnapshot(ARBaseModel):
    session_id: str
    platform: Platform
    active: bool
    tracking_source: TrackingSource = "unknown"
    is_verified_6dof: bool = False
    physical_accuracy_verified: bool = False
    capabilities: ARCapabilities | None = None
    tracking: TrackingStatus
    selected_icon_id: str | None = None
    preview_enabled: bool = False
    preview_pose: HitTestResult | None = None
    focus_state: FocusState = "unavailable"
    focused_hit: HitTestResult | None = None
    anchors: list[PlacedAnchor] = Field(default_factory=list)
    last_error: ErrorSummary | None = None
    metrics: ARSessionMetrics = Field(default_factory=ARSessionMetrics)


class CreateSessionRequest(ARBaseModel):
    platform: Platform
    tracking_source: TrackingSource = "unknown"
    require_full_world_tracking: bool = True
    initial_icon_id: str | None = None
    intrinsics: CameraIntrinsics | None = None
    capabilities: CapabilityProbeRequest | None = None


class SelectIconRequest(ARBaseModel):
    icon_id: str


class TrackingUpdateRequest(ARBaseModel):
    state: TrackingState
    reason: TrackingLossReason = "none"
    confidence: int | None = Field(default=None, ge=0, le=3)
    tracking_source: TrackingSource | None = None
    updated_at_iso: str | None = None


class FocusUpdateRequest(ARBaseModel):
    screen_point: ScreenPoint
    hit: HitTestResult | None = None
    intrinsics: CameraIntrinsics | None = None
    now_ms: int | None = None


class FocusUpdateResponse(ARBaseModel):
    focus_state: FocusState
    focused_hit: HitTestResult | None = None
    latency_ms: float


class CreateAnchorRequest(ARBaseModel):
    icon_id: str | None = None
    use_focused_hit: bool = True
    hit: HitTestResult | None = None
    intrinsics: CameraIntrinsics | None = None
    now_ms: int | None = None


class RepositionAnchorRequest(ARBaseModel):
    use_focused_hit: bool = True
    hit: HitTestResult | None = None
    now_ms: int | None = None


class StopSessionResponse(ARBaseModel):
    session_id: str
    status: Literal["idle"] = "idle"
    cleared_anchor_count: int


class HealthResponse(ARBaseModel):
    status: Literal["ok"] = "ok"
    version: str
    python: str
    depth_model_loaded: bool
    category_count: int
    subcategory_count: int
    asset_count: int
