from io import BytesIO
from urllib.parse import quote

from fastapi.testclient import TestClient
from PIL import Image

from geotag_ar.main import create_app


def test_phase2_rest_endpoints_end_to_end() -> None:
    app = create_app()
    client = TestClient(app)

    # Health
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["category_count"] == 8
    assert body["subcategory_count"] == 64
    assert body["asset_count"] == 358
    assert body["depth_model_loaded"] is False

    # Catalog & filtering
    catalog = client.get("/api/v1/catalog")
    assert catalog.status_code == 200
    cat_body = catalog.json()
    assert len(cat_body["categories"]) == 8
    assert len(cat_body["icons"]) == 358
    first_icon = cat_body["icons"][0]

    filtered = client.get("/api/v1/catalog", params={"category_id": "energy-infrastructure"})
    assert filtered.status_code == 200
    assert len(filtered.json()["icons"]) == 23

    # Composite & raw marker endpoints (with slash-containing icon ID)
    encoded = quote(first_icon["id"], safe="")
    comp = client.get(f"/api/v1/markers/{encoded}.png")
    assert comp.status_code == 200
    assert comp.headers["content-type"] == "image/png"
    with Image.open(BytesIO(comp.content)) as im:
        assert im.size == (512, 768)

    # Also works unencoded via :path routing
    raw = client.get(f"/api/v1/markers/{first_icon['id']}.png", params={"variant": "raw"})
    assert raw.status_code == 200
    with Image.open(BytesIO(raw.content)) as im:
        assert im.size == (160, 160)

    # Missing icon returns structured GeoTagARError envelope
    missing = client.get("/api/v1/markers/does/not/exist.png")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ICON_NOT_FOUND"

    # Capabilities endpoint
    caps = client.post(
        "/api/v1/capabilities/evaluate",
        json={"platform": "android", "has_camera": True, "has_arcore_or_arkit": True},
    )
    assert caps.status_code == 200
    assert caps.json()["tracking"] == "6dof-world"

    # Session -> tracking -> focus -> place -> move -> delete -> stop
    created = client.post(
        "/api/v1/sessions",
        json={
            "platform": "android",
            "capabilities": {"platform": "android", "has_camera": True, "has_arcore_or_arkit": True},
        },
    )
    assert created.status_code == 201
    sid = created.json()["session_id"]

    tr = client.post(
        f"/api/v1/sessions/{sid}/tracking",
        json={"state": "tracking", "confidence": 3},
    )
    assert tr.status_code == 200

    foc = client.post(
        f"/api/v1/sessions/{sid}/focus",
        json={
            "screen_point": {"x": 0.5, "y": 0.45},
            "hit": {"type": "plane", "position": [0.0, 0.0, -2.0], "distance_meters": 2.0},
        },
    )
    assert foc.status_code == 200
    assert foc.json()["focus_state"] == "ready"

    placed = client.post(f"/api/v1/sessions/{sid}/anchors", json={})
    assert placed.status_code == 201
    aid = placed.json()["anchor_id"]

    moved = client.patch(
        f"/api/v1/sessions/{sid}/anchors/{aid}",
        json={"use_focused_hit": False, "hit": {"type": "plane", "position": [0.5, 0.0, -2.5], "distance_meters": 2.55}},
    )
    assert moved.status_code == 200
    assert moved.json()["position"] == [0.5, 0.0, -2.5]

    stopped = client.delete(f"/api/v1/sessions/{sid}")
    assert stopped.status_code == 200
    assert stopped.json()["cleared_anchor_count"] == 1

    # OpenAPI schema validity check
    spec = client.get("/openapi.json")
    assert spec.status_code == 200
    paths = spec.json()["paths"]
    assert "/api/v1/catalog" in paths
    assert "/api/v1/sessions/{session_id}/anchors" in paths
