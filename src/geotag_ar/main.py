from __future__ import annotations

import hashlib
import re
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from . import __version__
from .api.experimental_routes import build_experimental_router, build_server_vio_router
from .api.routes import build_router
from .config import Settings
from .core.catalog import IconRegistry
from .core.errors import GeoTagARError
from .core.location import (
    CachedReverseGeocoder,
    LocationService,
    NominatimReverseGeocoder,
    ReverseGeocoder,
)
from .core.session import SessionManager
from .core.stamping import MarkerCache
from .vision.experimental_depth import ExperimentalOpenVINODepthBridge
from .vision.server_vio import OpenVINOXFeatExtractor, ServerVIOManager


def _build_default_geocoder(cfg: Settings) -> ReverseGeocoder | None:
    if cfg.geocoder_provider in {"none", "disabled", ""}:
        return None
    if cfg.geocoder_provider == "nominatim":
        inner = NominatimReverseGeocoder(
            base_url=cfg.nominatim_base_url,
            user_agent=cfg.nominatim_user_agent,
            min_interval_ms=cfg.nominatim_min_interval_ms,
        )
        return CachedReverseGeocoder(
            inner,
            max_entries=cfg.geocode_cache_max_entries,
            ttl_seconds=cfg.geocode_cache_ttl_seconds,
        )
    raise ValueError(
        f"Unsupported GEOTAG_GEOCODER_PROVIDER '{cfg.geocoder_provider}'. "
        "Pass a custom reverse_geocoder into create_app() for production providers."
    )


def create_app(
    settings: Settings | None = None,
    *,
    reverse_geocoder: ReverseGeocoder | None = None,
    location_service: LocationService | None = None,
    experimental_depth: ExperimentalOpenVINODepthBridge | None = None,
    server_vio: ServerVIOManager | None = None,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    app = FastAPI(
        title="GeoTag AR API",
        version=__version__,
        description="Python FastAPI REST backend for cross-platform GeoTag AR.",
    )

    registry = IconRegistry.from_json_file(
        cfg.catalog_path,
        icons_dir=cfg.icons_dir,
        api_prefix=cfg.api_prefix,
    )
    geocoder = reverse_geocoder if reverse_geocoder is not None else _build_default_geocoder(cfg)
    loc_service = location_service or LocationService(
        reverse_geocoder=geocoder,
        max_accuracy_meters=cfg.max_location_accuracy_meters,
        max_age_ms=cfg.max_location_age_ms,
        geocoding_timeout_ms=cfg.geocoding_timeout_ms,
    )

    depth_bridge = experimental_depth
    if depth_bridge is None and cfg.experimental_depth_enabled:
        depth_bridge = ExperimentalOpenVINODepthBridge(
            ov_pkgs_dir=cfg.ov_pkgs_dir,
            model_path=cfg.ov_model_path,
            model_domain=cfg.ov_model_domain,
            device=cfg.ov_device,
            cache_dir=cfg.ov_cache_dir,
            log_path=cfg.depth_log_path,
        )

    vio_manager = server_vio
    if vio_manager is None and cfg.server_vio_enabled:
        extractor = OpenVINOXFeatExtractor(
            ov_pkgs_dir=cfg.ov_pkgs_dir,
            model_path=cfg.xfeat_model_path,
            device=cfg.xfeat_device,
            cache_dir=cfg.ov_cache_dir,
        )
        vio_manager = ServerVIOManager(extractor=extractor, depth_bridge=depth_bridge)

    app.state.settings = cfg
    app.state.registry = registry
    app.state.marker_cache = MarkerCache(max_entries=cfg.marker_cache_size)
    app.state.sessions = SessionManager(registry, ttl_seconds=cfg.session_ttl_seconds)
    app.state.location_service = loc_service
    app.state.experimental_depth = depth_bridge
    app.state.server_vio = vio_manager
    app.state.depth_model_loaded = bool(depth_bridge and depth_bridge.status().get("loaded"))

    @app.exception_handler(GeoTagARError)
    async def geotag_error_handler(_request: Request, exc: GeoTagARError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.to_dict()})

    app.include_router(build_router(prefix=cfg.api_prefix))

    if depth_bridge is not None or cfg.experimental_depth_enabled:
        app.include_router(build_experimental_router(prefix=cfg.api_prefix))

    if vio_manager is not None or cfg.server_vio_enabled:
        app.include_router(build_server_vio_router(prefix=cfg.api_prefix))

    if cfg.enable_web_ar:
        web_dir = (cfg.project_root / "web").resolve()
        vendor_8thwall_dir = (web_dir / "vendor" / "8thwall").resolve()
        no_store_headers = {
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        }
        cache_vendor_headers = {"Cache-Control": "public, max-age=3600"}
        web_media_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".wasm": "application/wasm",
            ".svg": "image/svg+xml",
            ".png": "image/png",
        }

        def _render_web_ar_index() -> HTMLResponse:
            css_hash = hashlib.sha256((web_dir / "style.css").read_bytes()).hexdigest()[:8]
            js_hash = hashlib.sha256((web_dir / "app.js").read_bytes()).hexdigest()[:8]
            html = (web_dir / "index.html").read_text(encoding="utf-8")
            html = re.sub(r'/ar/style\.css(?:\?v=[^"]*)?', f"/ar/style.css?v={css_hash}", html)
            html = re.sub(r'/ar/app\.js(?:\?v=[^"]*)?', f"/ar/app.js?v={js_hash}", html)
            return HTMLResponse(content=html, headers=no_store_headers)

        @app.get("/ar", include_in_schema=False)
        @app.get("/ar/", include_in_schema=False)
        def web_ar_index() -> HTMLResponse:
            return _render_web_ar_index()

        @app.get("/stage2", include_in_schema=False)
        @app.get("/stage2/", include_in_schema=False)
        def web_ar_stage2_alias() -> HTMLResponse:
            return _render_web_ar_index()

        @app.get("/ar/{asset_path:path}", include_in_schema=False)
        def web_ar_asset(asset_path: str) -> FileResponse:
            candidate = (web_dir / asset_path).resolve()
            if web_dir not in candidate.parents or not candidate.is_file():
                raise GeoTagARError("ADAPTER_ERROR", "WebAR asset not found.", status_code=404)
            if vendor_8thwall_dir in candidate.parents:
                raise GeoTagARError("ADAPTER_ERROR", "WebAR asset not found.", status_code=404)
            ext = candidate.suffix.lower()
            return FileResponse(
                candidate,
                media_type=web_media_types.get(ext),
                headers=no_store_headers,
            )

        @app.get("/8thwall/{asset_path:path}", include_in_schema=False)
        def web_ar_8thwall_asset(asset_path: str) -> FileResponse:
            candidate = (vendor_8thwall_dir / asset_path).resolve()
            if vendor_8thwall_dir not in candidate.parents or not candidate.is_file():
                raise GeoTagARError("ADAPTER_ERROR", "8th Wall runtime asset not found.", status_code=404)
            ext = candidate.suffix.lower()
            return FileResponse(
                candidate,
                media_type=web_media_types.get(ext, "application/octet-stream"),
                headers=cache_vendor_headers,
            )

        @app.get("/LICENSE", include_in_schema=False)
        def web_ar_license() -> FileResponse:
            return FileResponse(
                vendor_8thwall_dir / "LICENSE",
                media_type="text/plain; charset=utf-8",
                headers=no_store_headers,
            )

    if cfg.enable_mobile_harness:
        harness_dir = (cfg.project_root / "harness" / "mobile").resolve()
        no_store = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}
        cache_static = {"Cache-Control": "public, max-age=3600"}
        media_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".mjs": "application/javascript; charset=utf-8",
            ".wasm": "application/wasm",
            ".data": "application/octet-stream",
            ".json": "application/json; charset=utf-8",
            ".png": "image/png",
            ".md": "text/plain; charset=utf-8",
        }

        @app.get("/harness/mobile", include_in_schema=False)
        @app.get("/harness/mobile/", include_in_schema=False)
        def harness_index() -> FileResponse:
            return FileResponse(
                harness_dir / "index.html",
                media_type="text/html; charset=utf-8",
                headers=no_store,
            )

        @app.get("/harness/mobile/{asset_path:path}", include_in_schema=False)
        def harness_asset(asset_path: str) -> FileResponse:
            candidate = (harness_dir / asset_path).resolve()
            if harness_dir not in candidate.parents or not candidate.is_file():
                raise GeoTagARError("ADAPTER_ERROR", "Harness asset not found.", status_code=404)
            ext = candidate.suffix.lower()
            is_vendor_bin = ext in {".wasm", ".data"} or "vendor" in candidate.relative_to(harness_dir).parts
            return FileResponse(
                candidate,
                media_type=media_types.get(ext),
                headers=cache_static if is_vendor_bin else no_store,
            )

    return app


app = create_app()
