from __future__ import annotations

import json
import plistlib
from pathlib import Path

from geotag_ar.core.placement import (
    ICON_QUAD_LOCAL_WIDTH,
    MAX_HIT_DISTANCE_METERS,
    MIN_HIT_DISTANCE_METERS,
)
from geotag_ar.core.stamping import MARKER_HEIGHT, MARKER_PIN_CENTER, MARKER_WIDTH

ROOT = Path(__file__).resolve().parents[1]
ANDROID_DIR = ROOT / "clients" / "android"
IOS_DIR = ROOT / "clients" / "ios"

SHARED_ENDPOINTS = (
    "/api/v1/capabilities/evaluate",
    "/api/v1/catalog",
    "/api/v1/markers/",
    "/api/v1/sessions",
    "/tracking",
    "/focus",
    "/anchors",
    "/api/v1/captures",
)

SHARED_CAPTURE_FIELDS = (
    "session_id",
    "anchors_json",
    "gps_json",
    "timezone",
    "tracking_source",
    "require_location",
    "require_stamp",
    "geocode",
    "output_format",
)

FORBIDDEN_TERMS = ("viroreact", "viro-web", "@reactvision", "tinyvio", "server-vio", "3dof-orientation")


def _read_client_sources(base: Path, exts: set[str]) -> str:
    chunks: list[str] = []
    for p in sorted(base.rglob("*")):
        if not p.is_file() or p.suffix not in exts:
            continue
        if "build" in p.parts or ".gradle" in p.parts or ".kotlin" in p.parts:
            continue
        chunks.append(p.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def test_android_and_ios_share_exact_api_contracts() -> None:
    android_src = _read_client_sources(ANDROID_DIR / "app" / "src", {".kt", ".xml"})
    ios_src = _read_client_sources(IOS_DIR / "Sources", {".swift"})

    for label, src, expected_source in (
        ("android", android_src, '"arcore"'),
        ("ios", ios_src, '"arkit"'),
    ):
        for ep in SHARED_ENDPOINTS:
            assert ep in src, f"{label} client missing endpoint '{ep}'"
        for field in SHARED_CAPTURE_FIELDS:
            assert f'"{field}"' in src, f"{label} client missing capture field '{field}'"
        assert expected_source in src, f"{label} client missing tracking_source {expected_source}"
        assert "location_name" in src, f"{label} client missing location_name parity"
        assert "0.96" in src, f"{label} client must match ICON_QUAD_LOCAL_WIDTH={ICON_QUAD_LOCAL_WIDTH}"
        assert "768" in src and "512" in src, f"{label} client must match {MARKER_WIDTH}x{MARKER_HEIGHT} marker ratio"
        assert "40" in src, f"{label} client must pin center y={MARKER_PIN_CENTER[1]} (40 px from bottom)"
        assert f"{MIN_HIT_DISTANCE_METERS}" in src and f"{MAX_HIT_DISTANCE_METERS}" in src
        low = src.lower()
        for bad in FORBIDDEN_TERMS:
            assert bad not in low, f"{label} client must not reference forbidden term '{bad}'"


def test_ios_info_plist_and_project_spec_valid() -> None:
    plist_path = IOS_DIR / "Info.plist"
    with plist_path.open("rb") as f:
        plist = plistlib.load(f)
    for key in (
        "NSCameraUsageDescription",
        "NSLocationWhenInUseUsageDescription",
        "NSPhotoLibraryAddUsageDescription",
        "ITSAppUsesNonExemptEncryption",
    ):
        assert key in plist, f"Info.plist missing {key}"

    proj_text = (IOS_DIR / "project.yml").read_text(encoding="utf-8")
    assert "GeoTagAR" in proj_text
    assert 'iOS: "15.1"' in proj_text
    assert "Info.plist" in proj_text
    assert (IOS_DIR / "ci" / "build-ios.yml").is_file()


def test_openapi_excludes_experimental_and_covers_client_endpoints() -> None:
    openapi = json.loads((ROOT / "docs" / "openapi.json").read_text(encoding="utf-8"))
    paths = set(openapi["paths"].keys())
    for p in paths:
        assert "experimental" not in p
        assert "vio" not in p
        assert "harness" not in p
    for required in (
        "/api/v1/health",
        "/api/v1/catalog",
        "/api/v1/markers/{icon_id}",
        "/api/v1/capabilities/evaluate",
        "/api/v1/sessions",
        "/api/v1/sessions/{session_id}",
        "/api/v1/sessions/{session_id}/tracking",
        "/api/v1/sessions/{session_id}/focus",
        "/api/v1/sessions/{session_id}/anchors",
        "/api/v1/sessions/{session_id}/anchors/{anchor_id}",
        "/api/v1/location/reverse-geocode",
        "/api/v1/captures",
    ):
        assert required in paths, f"OpenAPI missing {required}"
