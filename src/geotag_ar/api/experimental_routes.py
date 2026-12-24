from __future__ import annotations

import json
import logging
from typing import Any, Literal

from fastapi import APIRouter, File, Form, Query, Request, UploadFile, WebSocket, WebSocketDisconnect

from ..core.errors import GeoTagARError

logger = logging.getLogger("geotag_ar.vio")


def build_experimental_router(prefix: str = "/api/v1") -> APIRouter:
    router = APIRouter(prefix=f"{prefix}/experimental/depth", tags=["experimental-depth"])

    @router.get("/status")
    def depth_status(request: Request) -> dict[str, Any]:
        bridge = getattr(request.app.state, "experimental_depth", None)
        if bridge is None:
            return {"enabled": False, "loaded": False}
        return bridge.status()

    @router.post("/estimate")
    async def estimate_depth(
        request: Request,
        image: UploadFile = File(...),
        point_json: str | None = Form(default=None),
        domain: Literal["indoor", "outdoor"] = Form(default="indoor"),
        actual_distance_m: str | None = Form(default=None),
        surface_type: str | None = Form(default=None),
        notes: str | None = Form(default=None),
        device_info_json: str | None = Form(default=None),
    ) -> dict[str, Any]:
        bridge = getattr(request.app.state, "experimental_depth", None)
        if bridge is None:
            raise GeoTagARError(
                "ADAPTER_ERROR",
                "Experimental depth bridge is disabled. Start server with GEOTAG_EXPERIMENTAL_DEPTH=true.",
                status_code=503,
            )

        raw_bytes = await image.read()
        if not raw_bytes:
            raise GeoTagARError("CAPTURE_FAILED", "Uploaded frame image is empty.")

        norm_x, norm_y = 0.5, 0.45
        if point_json and point_json.strip():
            try:
                pt = json.loads(point_json)
                norm_x = float(pt.get("x", 0.5))
                norm_y = float(pt.get("y", 0.45))
            except (ValueError, TypeError) as exc:
                raise GeoTagARError(
                    "HIT_TEST_FAILED", f"Invalid point_json: {exc}", status_code=422
                ) from exc

        actual_m: float | None = None
        if actual_distance_m and actual_distance_m.strip():
            try:
                actual_m = float(actual_distance_m)
            except ValueError as exc:
                raise GeoTagARError(
                    "HIT_TEST_FAILED",
                    f"Invalid actual_distance_m value: {actual_distance_m}",
                    status_code=422,
                ) from exc

        device_info: dict[str, Any] | None = None
        if device_info_json and device_info_json.strip():
            try:
                parsed = json.loads(device_info_json)
                if isinstance(parsed, dict):
                    device_info = parsed
            except ValueError:
                device_info = None

        return bridge.estimate(
            raw_bytes,
            norm_x=norm_x,
            norm_y=norm_y,
            requested_domain=domain,
            actual_distance_m=actual_m,
            surface_type=surface_type or None,
            notes=notes or None,
            device_info=device_info,
        )

    @router.get("/logs")
    def depth_logs(
        request: Request,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        bridge = getattr(request.app.state, "experimental_depth", None)
        if bridge is None:
            return {"enabled": False, "entries": []}
        return {"enabled": True, "entries": bridge.read_logs(limit=limit)}

    return router


def build_server_vio_router(prefix: str = "/api/v1") -> APIRouter:
    router = APIRouter(prefix=f"{prefix}/experimental/vio", tags=["experimental-server-vio"])

    def _require_vio(request_or_ws: Any) -> Any:
        vio = getattr(request_or_ws.app.state, "server_vio", None)
        if vio is None:
            raise GeoTagARError(
                "ADAPTER_ERROR",
                "Server-VIO tracker is disabled. Start server with GEOTAG_SERVER_VIO=true.",
                status_code=503,
            )
        return vio

    @router.get("/status")
    def vio_status(request: Request) -> dict[str, Any]:
        vio = getattr(request.app.state, "server_vio", None)
        if vio is None:
            return {"enabled": False}
        return vio.status()

    @router.post("/{session_id}/init")
    async def vio_init(
        session_id: str,
        request: Request,
        image: UploadFile = File(...),
        vertical_fov_deg: float = Form(default=70.0),
        use_depth_scale: bool = Form(default=True),
    ) -> dict[str, Any]:
        vio = _require_vio(request)
        raw_bytes = await image.read()
        if not raw_bytes:
            raise GeoTagARError("CAPTURE_FAILED", "Uploaded keyframe image is empty.")
        res = vio.init_session(
            session_id,
            raw_bytes,
            vertical_fov_deg=vertical_fov_deg,
            use_depth_scale=use_depth_scale,
        )
        logger.warning(
            "VIO INIT sid=%s state=%s pts=%s scale=%s inf=%.1fms srv=%.1fms",
            session_id[:8],
            res.get("tracking_state"),
            res.get("map_points"),
            res.get("scale_source"),
            res.get("inference_ms", 0.0),
            res.get("server_ms", 0.0),
        )
        return res

    @router.post("/{session_id}/track")
    async def vio_track(
        session_id: str,
        request: Request,
        image: UploadFile = File(...),
    ) -> dict[str, Any]:
        vio = _require_vio(request)
        raw_bytes = await image.read()
        if not raw_bytes:
            raise GeoTagARError("CAPTURE_FAILED", "Uploaded frame image is empty.")
        return vio.track_frame(session_id, raw_bytes)

    @router.post("/{session_id}/anchor")
    async def vio_add_anchor(
        session_id: str,
        request: Request,
        anchor_id: str = Form(...),
        norm_x: float = Form(default=0.5),
        norm_y: float = Form(default=0.45),
        icon_id: str | None = Form(default=None),
        icon_name: str | None = Form(default=None),
        depth_override_m: str | None = Form(default=None),
    ) -> dict[str, Any]:
        vio = _require_vio(request)
        override: float | None = None
        if depth_override_m and depth_override_m.strip():
            try:
                override = float(depth_override_m)
            except ValueError:
                override = None
        res = vio.add_or_update_anchor(
            session_id,
            anchor_id=anchor_id,
            norm_x=norm_x,
            norm_y=norm_y,
            icon_id=icon_id,
            icon_name=icon_name,
            depth_override_m=override,
        )
        logger.warning(
            "VIO ANCHOR sid=%s aid=%s norm=(%.3f,%.3f) world=%s dist=%.2fm scale=%s",
            session_id[:8],
            anchor_id,
            norm_x,
            norm_y,
            res.get("position_world"),
            res.get("distance_meters", 0.0),
            res.get("scale_source"),
        )
        return res

    @router.delete("/{session_id}/anchor/{anchor_id}", status_code=204)
    def vio_remove_anchor(session_id: str, anchor_id: str, request: Request) -> None:
        vio = _require_vio(request)
        vio.remove_anchor(session_id, anchor_id)

    @router.delete("/{session_id}", status_code=204)
    def vio_clear(session_id: str, request: Request) -> None:
        vio = _require_vio(request)
        vio.clear_session(session_id)

    @router.websocket("/ws/{session_id}")
    async def vio_ws(websocket: WebSocket, session_id: str) -> None:
        await websocket.accept()
        vio = getattr(websocket.app.state, "server_vio", None)
        if vio is None:
            await websocket.send_json({"error": "Server-VIO disabled"})
            await websocket.close(code=1011)
            return
        logger.warning("VIO WS OPEN sid=%s", session_id[:8])
        frame_count = 0
        try:
            while True:
                raw_bytes = await websocket.receive_bytes()
                if not raw_bytes:
                    continue
                frame_count += 1
                try:
                    result = vio.track_frame(session_id, raw_bytes)
                    if frame_count <= 3 or frame_count % 10 == 0 or result.get("tracking_state") != "tracking":
                        logger.warning(
                            "VIO WS f=%d sid=%s state=%s matches=%s inl=%s err=%s cam=%s proj=%d inf=%.1fms srv=%.1fms",
                            frame_count,
                            session_id[:8],
                            result.get("tracking_state"),
                            result.get("matches"),
                            result.get("inliers"),
                            result.get("med_reproj_px"),
                            result.get("camera_position"),
                            len(result.get("projected_anchors") or []),
                            result.get("inference_ms", 0.0),
                            result.get("server_ms", 0.0),
                        )
                    await websocket.send_json(result)
                except GeoTagARError as exc:
                    logger.warning("VIO WS ERR sid=%s %s: %s", session_id[:8], exc.code, exc.message)
                    await websocket.send_json({"error": exc.to_dict()})
        except WebSocketDisconnect:
            logger.warning("VIO WS CLOSE sid=%s frames=%d", session_id[:8], frame_count)
            return

    return router
