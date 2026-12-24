from __future__ import annotations

import base64
import json
import platform
import time
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import ValidationError

from .. import __version__
from ..core.capabilities import evaluate_capabilities
from ..core.errors import GeoTagARError
from ..core.schemas import (
    VERIFIED_6DOF_SOURCES,
    ARCapabilities,
    ARSessionSnapshot,
    CapabilityProbeRequest,
    CaptureAssetMetadata,
    CaptureLocationStamp,
    CaptureResult,
    CatalogResponse,
    CreateAnchorRequest,
    CreateSessionRequest,
    FocusUpdateRequest,
    FocusUpdateResponse,
    GeoPositionFix,
    HealthResponse,
    PlacedAnchor,
    RepositionAnchorRequest,
    ReverseGeocodeResponse,
    SelectIconRequest,
    StopSessionResponse,
    TrackingSource,
    TrackingUpdateRequest,
)
from ..core.session import utc_now_iso
from ..core.stamping import compose_permanent_stamp


def build_router(prefix: str = "/api/v1") -> APIRouter:
    router = APIRouter(prefix=prefix)

    @router.get("/health", response_model=HealthResponse, tags=["system"])
    def health(request: Request) -> HealthResponse:
        registry = request.app.state.registry
        bridge = getattr(request.app.state, "experimental_depth", None)
        loaded = bool(bridge.status().get("loaded")) if bridge is not None else bool(
            getattr(request.app.state, "depth_model_loaded", False)
        )
        return HealthResponse(
            version=__version__,
            python=platform.python_version(),
            depth_model_loaded=loaded,
            category_count=len(registry.get_categories()),
            subcategory_count=registry.subcategory_count(),
            asset_count=len(registry.list_icons()),
        )

    @router.get("/catalog", response_model=CatalogResponse, tags=["catalog"])
    def get_catalog(
        request: Request,
        category_id: str | None = Query(default=None),
        subcategory_id: str | None = Query(default=None),
    ) -> CatalogResponse:
        registry = request.app.state.registry
        categories = registry.get_categories()
        if category_id and subcategory_id:
            icons = registry.get_icons_by_subcategory(category_id, subcategory_id)
        elif category_id:
            icons = registry.get_icons_by_category(category_id)
        else:
            icons = registry.list_icons()
        return CatalogResponse(categories=categories, icons=icons)

    @router.get("/markers/{icon_id:path}", tags=["catalog"])
    def get_marker_image(
        icon_id: str,
        request: Request,
        variant: Literal["composite", "raw"] = Query(default="composite"),
    ) -> Response:
        normalized_id = icon_id[:-4] if icon_id.endswith(".png") else icon_id
        registry = request.app.state.registry
        icon = registry.require(normalized_id)
        icon_path = registry.resolve_icon_path(normalized_id)

        if variant == "raw":
            png_bytes = icon_path.read_bytes()
        else:
            marker_cache = request.app.state.marker_cache
            png_bytes = marker_cache.get_or_render(icon.id, icon.name, icon_path)

        return Response(
            content=png_bytes,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @router.post("/capabilities/evaluate", response_model=ARCapabilities, tags=["capabilities"])
    def check_capabilities(probe: CapabilityProbeRequest) -> ARCapabilities:
        return evaluate_capabilities(probe)

    @router.post("/sessions", response_model=ARSessionSnapshot, status_code=201, tags=["sessions"])
    def create_session(req: CreateSessionRequest, request: Request) -> ARSessionSnapshot:
        session = request.app.state.sessions.create(req)
        return session.snapshot()

    @router.get("/sessions/{session_id}", response_model=ARSessionSnapshot, tags=["sessions"])
    def get_session(session_id: str, request: Request) -> ARSessionSnapshot:
        session = request.app.state.sessions.require(session_id)
        return session.snapshot()

    @router.post(
        "/sessions/{session_id}/select-icon",
        response_model=ARSessionSnapshot,
        tags=["sessions"],
    )
    def select_icon(
        session_id: str,
        req: SelectIconRequest,
        request: Request,
    ) -> ARSessionSnapshot:
        session = request.app.state.sessions.require(session_id)
        return session.select_icon(req.icon_id)

    @router.post(
        "/sessions/{session_id}/tracking",
        response_model=ARSessionSnapshot,
        tags=["sessions"],
    )
    def update_tracking(
        session_id: str,
        req: TrackingUpdateRequest,
        request: Request,
    ) -> ARSessionSnapshot:
        session = request.app.state.sessions.require(session_id)
        return session.update_tracking(req)

    @router.post(
        "/sessions/{session_id}/focus",
        response_model=FocusUpdateResponse,
        tags=["sessions"],
    )
    def update_focus(
        session_id: str,
        req: FocusUpdateRequest,
        request: Request,
    ) -> FocusUpdateResponse:
        session = request.app.state.sessions.require(session_id)
        return session.update_focus(req)

    @router.post(
        "/sessions/{session_id}/anchors",
        response_model=PlacedAnchor,
        status_code=201,
        tags=["anchors"],
    )
    def create_anchor(
        session_id: str,
        req: CreateAnchorRequest,
        request: Request,
    ) -> PlacedAnchor:
        session = request.app.state.sessions.require(session_id)
        return session.create_anchor(req)

    @router.patch(
        "/sessions/{session_id}/anchors/{anchor_id}",
        response_model=PlacedAnchor,
        tags=["anchors"],
    )
    def reposition_anchor(
        session_id: str,
        anchor_id: str,
        req: RepositionAnchorRequest,
        request: Request,
    ) -> PlacedAnchor:
        session = request.app.state.sessions.require(session_id)
        return session.reposition_anchor(anchor_id, req)

    @router.delete(
        "/sessions/{session_id}/anchors/{anchor_id}",
        status_code=204,
        tags=["anchors"],
    )
    def remove_anchor(session_id: str, anchor_id: str, request: Request) -> Response:
        session = request.app.state.sessions.require(session_id)
        session.remove_anchor(anchor_id)
        return Response(status_code=204)

    @router.delete(
        "/sessions/{session_id}/anchors",
        status_code=204,
        tags=["anchors"],
    )
    def clear_anchors(session_id: str, request: Request) -> Response:
        session = request.app.state.sessions.require(session_id)
        session.clear_anchors()
        return Response(status_code=204)

    @router.delete(
        "/sessions/{session_id}",
        response_model=StopSessionResponse,
        tags=["sessions"],
    )
    def stop_session(session_id: str, request: Request) -> StopSessionResponse:
        return request.app.state.sessions.stop_and_remove(session_id)

    @router.post(
        "/location/reverse-geocode",
        response_model=ReverseGeocodeResponse,
        tags=["location"],
    )
    async def reverse_geocode(
        request: Request,
        lat: float = Query(..., description="Latitude in degrees (-90..90)"),
        lon: float = Query(..., description="Longitude in degrees (-180..180)"),
    ) -> ReverseGeocodeResponse:
        location_service = request.app.state.location_service
        geo, status, cache_hit = await location_service.reverse_geocode_coords(lat, lon)
        return ReverseGeocodeResponse(
            latitude=lat,
            longitude=lon,
            location_name=geo.location_name,
            address=geo.address,
            address_details=geo.address_details,
            geocoding_status=status,
            cache_hit=cache_hit,
        )

    @router.post(
        "/captures",
        response_model=CaptureResult,
        tags=["captures"],
    )
    async def create_capture(
        request: Request,
        image: UploadFile = File(...),
        session_id: str | None = Form(default=None),
        anchors_json: str | None = Form(default=None),
        gps_json: str | None = Form(default=None),
        timezone: str | None = Form(default=None),
        file_name: str | None = Form(default=None),
        require_location: bool = Form(default=True),
        require_stamp: bool = Form(default=True),
        geocode: bool = Form(default=True),
        tracking_source: TrackingSource | None = Form(default=None),
        output_format: Literal["auto", "png", "jpeg"] = Form(default="auto"),
    ) -> CaptureResult:
        t0 = time.perf_counter()
        captured_at_iso = utc_now_iso()
        raw_bytes = await image.read()
        if not raw_bytes:
            raise GeoTagARError("CAPTURE_FAILED", "Uploaded capture image is empty.")

        session = None
        if session_id:
            session = request.app.state.sessions.require(session_id)

        # Resolve per-capture placed anchors without mixing metadata across captures
        placed_anchors: list[PlacedAnchor] = []
        if anchors_json is not None and anchors_json.strip():
            try:
                raw_anchors = json.loads(anchors_json)
                if not isinstance(raw_anchors, list):
                    raise ValueError("anchors_json must be a JSON array")
                placed_anchors = [PlacedAnchor.model_validate(a) for a in raw_anchors]
            except (ValueError, ValidationError) as exc:
                raise GeoTagARError(
                    "CAPTURE_FAILED",
                    f"Invalid anchors_json payload: {exc}",
                    status_code=422,
                ) from exc
        elif session is not None:
            placed_anchors = [a.model_copy(deep=True) for a in session.anchors.values()]

        # Parse client-supplied GPS fix (never fabricate default coordinates)
        gps_fix: GeoPositionFix | None = None
        if gps_json is not None and gps_json.strip():
            try:
                gps_fix = GeoPositionFix.model_validate(json.loads(gps_json))
            except (ValueError, ValidationError) as exc:
                raise GeoTagARError(
                    "LOCATION_UNAVAILABLE",
                    f"Invalid gps_json payload: {exc}",
                    status_code=422,
                ) from exc

        location_stamp: CaptureLocationStamp | None = None
        location_service = request.app.state.location_service
        if gps_fix is not None or require_location:
            try:
                location_stamp = await location_service.process_capture_location(
                    gps_fix,
                    captured_at_iso=captured_at_iso,
                    tz_name=timezone,
                    geocode=geocode,
                )
            except GeoTagARError:
                if require_location:
                    raise
                location_stamp = None

        assets = [
            CaptureAssetMetadata(
                anchor_id=a.anchor_id,
                category_id=a.category_id,
                category_name=a.category_name,
                subcategory_id=a.subcategory_id,
                subcategory_name=a.subcategory_name,
                icon_id=a.icon_id,
                icon_name=a.icon_name,
                icon_subtitle=a.icon_subtitle,
            )
            for a in placed_anchors
        ]

        base_name = (file_name or "").strip() or f"geotag_ar_{int(time.time() * 1000)}"
        effective_source: TrackingSource = (
            tracking_source
            if tracking_source is not None
            else (session.tracking_source if session is not None else "unknown")
        )
        # Never report verified_6dof from a declared tracking_source alone:
        # require an active session whose declared source matches and has live metric lock.
        verified_6dof = bool(
            session is not None
            and (tracking_source is None or tracking_source == session.tracking_source)
            and session.has_verified_6dof_evidence()
            and effective_source in VERIFIED_6DOF_SOURCES
        )

        if require_stamp:
            if location_stamp is None:
                raise GeoTagARError(
                    "LOCATION_UNAVAILABLE",
                    "Cannot permanently stamp photo without a fresh verified GPS location.",
                )
            stamped_out = compose_permanent_stamp(
                raw_bytes,
                location_stamp,
                output_format=output_format,
                jpeg_quality=request.app.state.settings.stamp_jpeg_quality,
            )
            data_uri = f"data:{stamped_out.mime_type};base64,{base64.b64encode(stamped_out.image_bytes).decode('ascii')}"
            result = CaptureResult(
                image_uri=data_uri,
                file_name=base_name,
                width=stamped_out.width,
                height=stamped_out.height,
                mime_type=stamped_out.mime_type,
                saved_to_camera_roll=False,
                placed_anchors=placed_anchors,
                assets=assets,
                coordinate_source="device-gps",
                tracking_source=effective_source,
                is_verified_6dof=verified_6dof,
                physical_accuracy_verified=False,
                location_status=location_stamp.location_status,
                processing_status="stamped",
                stamped=True,
                location_stamp=location_stamp,
                captured_at_iso=captured_at_iso,
            )
        else:
            try:
                with Image.open(BytesIO(raw_bytes)) as img:
                    transposed = ImageOps.exif_transpose(img)
                    width, height = transposed.size
                    fmt = (img.format or "PNG").upper()
            except (UnidentifiedImageError, OSError) as exc:
                raise GeoTagARError("CAPTURE_FAILED", f"Unable to decode uploaded image: {exc}") from exc
            mime_type = "image/jpeg" if fmt in {"JPEG", "JPG"} else "image/png"
            data_uri = f"data:{mime_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
            result = CaptureResult(
                image_uri=data_uri,
                file_name=base_name,
                width=width,
                height=height,
                mime_type=mime_type,
                saved_to_camera_roll=False,
                placed_anchors=placed_anchors,
                assets=assets,
                coordinate_source="device-gps",
                tracking_source=effective_source,
                is_verified_6dof=verified_6dof,
                physical_accuracy_verified=False,
                location_status=location_stamp.location_status if location_stamp else "unavailable",
                processing_status="raw",
                stamped=False,
                location_stamp=location_stamp,
                captured_at_iso=captured_at_iso,
            )

        if session is not None:
            session.metrics.last_capture_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        return result

    return router
