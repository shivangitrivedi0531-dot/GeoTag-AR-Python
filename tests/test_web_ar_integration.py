from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from geotag_ar.main import create_app

ROOT = Path(__file__).resolve().parents[1]


def test_web_ar_self_contained_routes_and_cache_busting() -> None:
    client = TestClient(create_app())

    for route in ("/ar", "/stage2"):
        resp = client.get(route)
        assert resp.status_code == 200
        cc = resp.headers.get("cache-control", "")
        assert "no-store" in cc and "no-cache" in cc
        assert resp.headers.get("pragma") == "no-cache"
        assert "asset-search" in resp.text
        assert "btn-gps" not in resp.text
        assert "btn-recenter" not in resp.text
        assert ">Capture<" in resp.text

        css_match = re.search(r"/ar/style\.css\?v=([0-9a-f]{8})", resp.text)
        js_match = re.search(r"/ar/app\.js\?v=([0-9a-f]{8})", resp.text)
        assert css_match and js_match

        css = client.get(css_match.group(0))
        assert css.status_code == 200
        assert "no-store" in css.headers.get("cache-control", "")
        assert "minmax(0, 1fr)" in css.text

        js = client.get(js_match.group(0))
        assert js.status_code == 200
        assert "no-store" in js.headers.get("cache-control", "")
        assert "* 1.25" in js.text
        assert "All Subcategories" in js.text
        assert "No matching assets" in js.text

    for bin_name in ("xr.js", "xr-slam.js"):
        r = client.get(f"/8thwall/{bin_name}")
        assert r.status_code == 200
        assert len(r.content) > 500_000

    lic = client.get("/LICENSE")
    assert lic.status_code == 200
    assert "Niantic Spatial" in lic.text

    # Path traversal blocked
    assert client.get("/ar/../pyproject.toml").status_code == 404
    assert client.get("/8thwall/../../pyproject.toml").status_code == 404


def test_no_scratch_or_old_repo_dependencies_in_project() -> None:
    forbidden = ("scratch\\", "scratch/", "d:\\geotag\\geotag-ar-", "d:/geotag/geotag-ar-", "geotag new", "c:\\users\\")
    scan_dirs = [ROOT / "src", ROOT / "web"]
    checked = 0
    for base in scan_dirs:
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix not in {".py", ".html", ".css", ".js"}:
                continue
            if "vendor" in p.parts or "__pycache__" in p.parts:
                continue
            low = p.read_text(encoding="utf-8").lower()
            for term in forbidden:
                assert term not in low, f"Found external path reference '{term}' in {p}"
            checked += 1
    assert checked >= 10
