from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    project_root: Path = DEFAULT_PROJECT_ROOT
    icons_dir: Path = DEFAULT_PROJECT_ROOT / "assets" / "icons"
    catalog_path: Path = DEFAULT_PROJECT_ROOT / "assets" / "icons" / "catalog.json"
    api_prefix: str = "/api/v1"
    session_ttl_seconds: float = 3600.0
    max_location_accuracy_meters: float = 100.0
    max_location_age_ms: int = 60_000
    location_timeout_ms: int = 12_000
    geocoding_timeout_ms: int = 6_000
    geocoder_provider: str = "nominatim"
    nominatim_base_url: str = "https://nominatim.openstreetmap.org/reverse"
    nominatim_user_agent: str = "GeoTag-AR-Python/0.3 (dev-validation)"
    nominatim_min_interval_ms: int = 1100
    geocode_cache_max_entries: int = 50
    geocode_cache_ttl_seconds: float = 300.0
    stamp_jpeg_quality: int = 95
    marker_cache_size: int = 128
    depth_enabled: bool = False
    enable_web_ar: bool = True
    enable_mobile_harness: bool = False
    experimental_depth_enabled: bool = False
    ov_pkgs_dir: Path | None = None
    ov_model_path: Path | None = None
    ov_model_domain: str = "indoor"
    ov_device: str = "GPU"
    ov_cache_dir: Path | None = None
    depth_log_path: Path | None = None
    server_vio_enabled: bool = False
    xfeat_model_path: Path | None = None
    xfeat_device: str = "GPU"

    @classmethod
    def from_env(cls) -> Settings:
        icons_override = os.getenv("GEOTAG_ICONS_DIR")
        icons_dir = Path(icons_override) if icons_override else DEFAULT_PROJECT_ROOT / "assets" / "icons"
        catalog_override = os.getenv("GEOTAG_CATALOG_PATH")
        catalog_path = Path(catalog_override) if catalog_override else icons_dir / "catalog.json"
        ov_pkgs = os.getenv("GEOTAG_OV_PKGS_DIR")
        ov_model = os.getenv("GEOTAG_OV_MODEL_PATH")
        ov_cache = os.getenv("GEOTAG_OV_CACHE_DIR")
        depth_log = os.getenv("GEOTAG_DEPTH_LOG_PATH")
        xfeat_model = os.getenv("GEOTAG_XFEAT_MODEL_PATH")
        return cls(
            project_root=DEFAULT_PROJECT_ROOT,
            icons_dir=icons_dir,
            catalog_path=catalog_path,
            api_prefix=os.getenv("GEOTAG_API_PREFIX", "/api/v1"),
            session_ttl_seconds=float(os.getenv("GEOTAG_SESSION_TTL_SECONDS", "3600")),
            max_location_accuracy_meters=float(os.getenv("GEOTAG_MAX_LOCATION_ACCURACY_METERS", "100")),
            max_location_age_ms=int(os.getenv("GEOTAG_MAX_LOCATION_AGE_MS", "60000")),
            location_timeout_ms=int(os.getenv("GEOTAG_LOCATION_TIMEOUT_MS", "12000")),
            geocoding_timeout_ms=int(os.getenv("GEOTAG_GEOCODING_TIMEOUT_MS", "6000")),
            geocoder_provider=os.getenv("GEOTAG_GEOCODER_PROVIDER", "nominatim").strip().lower(),
            nominatim_base_url=os.getenv(
                "GEOTAG_NOMINATIM_BASE_URL",
                "https://nominatim.openstreetmap.org/reverse",
            ),
            nominatim_user_agent=os.getenv(
                "GEOTAG_NOMINATIM_USER_AGENT",
                "GeoTag-AR-Python/0.3 (dev-validation)",
            ),
            nominatim_min_interval_ms=int(os.getenv("GEOTAG_NOMINATIM_MIN_INTERVAL_MS", "1100")),
            geocode_cache_max_entries=int(os.getenv("GEOTAG_GEOCODE_CACHE_MAX_ENTRIES", "50")),
            geocode_cache_ttl_seconds=float(os.getenv("GEOTAG_GEOCODE_CACHE_TTL_SECONDS", "300")),
            stamp_jpeg_quality=int(os.getenv("GEOTAG_STAMP_JPEG_QUALITY", "95")),
            marker_cache_size=int(os.getenv("GEOTAG_MARKER_CACHE_SIZE", "128")),
            depth_enabled=os.getenv("GEOTAG_DEPTH_ENABLED", "false").lower() in {"1", "true", "yes"},
            enable_web_ar=os.getenv("GEOTAG_ENABLE_WEB_AR", "true").lower() in {"1", "true", "yes"},
            enable_mobile_harness=os.getenv("GEOTAG_ENABLE_MOBILE_HARNESS", "false").lower()
            in {"1", "true", "yes"},
            experimental_depth_enabled=os.getenv("GEOTAG_EXPERIMENTAL_DEPTH", "false").lower()
            in {"1", "true", "yes"},
            ov_pkgs_dir=Path(ov_pkgs) if ov_pkgs else None,
            ov_model_path=Path(ov_model) if ov_model else None,
            ov_model_domain=os.getenv("GEOTAG_OV_MODEL_DOMAIN", "indoor").strip().lower(),
            ov_device=os.getenv("GEOTAG_OV_DEVICE", "GPU").strip().upper(),
            ov_cache_dir=Path(ov_cache) if ov_cache else None,
            depth_log_path=Path(depth_log) if depth_log else None,
            server_vio_enabled=os.getenv("GEOTAG_SERVER_VIO", "false").lower() in {"1", "true", "yes"},
            xfeat_model_path=Path(xfeat_model) if xfeat_model else None,
            xfeat_device=os.getenv("GEOTAG_XFEAT_DEVICE", "GPU").strip().upper(),
        )
