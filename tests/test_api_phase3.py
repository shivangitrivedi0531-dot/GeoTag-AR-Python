import base64
import json
import time
from io import BytesIO

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from geotag_ar.core.schemas import GeocodingAddressDetails, GeocodingResult
from geotag_ar.main import create_app


class _FakeGeocoder:
    def __init__(self) -> None:
        self.calls = 0

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        timeout_ms: int | None = None,
    ) -> GeocodingResult:
        self.calls += 1
        return GeocodingResult(
            location_name=f"Site {self.calls}",
            address=f"Road {self.calls}, Town, District, State, 123456, Country",
            address_details=GeocodingAddressDetails(
                street=f"Road {self.calls}",
                city="Town",
                district="District",
                state="State",
                postal_code="123456",
                country="Country",
            ),
        )


def _png_bytes(w: int = 640, h: int = 960) -> bytes:
    arr = np.full((h, w, 3), (40, 90, 140), dtype=np.uint8)
    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def test_reverse_geocode_endpoint_and_validation() -> None:
    fake = _FakeGeocoder()
    app = create_app(reverse_geocoder=fake)
    client = TestClient(app)

    ok = client.post("/api/v1/location/reverse-geocode", params={"lat": 12.3456, "lon": 76.5432})
    assert ok.status_code == 200
    body = ok.json()
    assert body["geocoding_status"] == "resolved"
    assert body["location_name"] == "Site 1"
    assert body["address_details"]["postal_code"] == "123456"

    bad = client.post("/api/v1/location/reverse-geocode", params={"lat": 120.0, "lon": 10.0})
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "LOCATION_UNAVAILABLE"


def test_captures_endpoint_end_to_end_and_refuses_unstamped() -> None:
    fake = _FakeGeocoder()
    app = create_app(reverse_geocoder=fake)
    client = TestClient(app)

    # Start session declaring arcore AND acquire live metric tracking lock
    sid = client.post("/api/v1/sessions", json={"platform": "android", "tracking_source": "arcore"}).json()["session_id"]
    client.post(f"/api/v1/sessions/{sid}/tracking", json={"state": "tracking", "confidence": 3, "tracking_source": "arcore"})
    client.post(
        f"/api/v1/sessions/{sid}/focus",
        json={
            "screen_point": {"x": 0.5, "y": 0.45},
            "hit": {"type": "plane", "position": [0.0, 0.0, -2.0], "distance_meters": 2.0},
        },
    )
    anchor = client.post(f"/api/v1/sessions/{sid}/anchors", json={}).json()

    now_ms = int(time.time() * 1000)
    gps_ok = json.dumps(
        {
            "latitude": 12.971599,
            "longitude": 77.594566,
            "accuracy_meters": 9.2,
            "timestamp_ms": now_ms - 2_000,
        }
    )

    cap = client.post(
        "/api/v1/captures",
        files={"image": ("frame.png", _png_bytes(640, 960), "image/png")},
        data={
            "session_id": sid,
            "gps_json": gps_ok,
            "timezone": "Asia/Kolkata",
            "file_name": "test_capture",
            "tracking_source": "arcore",
            "require_location": "true",
            "require_stamp": "true",
        },
    )
    assert cap.status_code == 200
    res = cap.json()
    assert res["stamped"] is True
    assert res["tracking_source"] == "arcore"
    assert res["is_verified_6dof"] is True
    assert res["physical_accuracy_verified"] is False
    assert res["processing_status"] == "stamped"
    assert res["location_status"] == "verified"
    assert res["coordinate_source"] == "device-gps"
    assert res["width"] == 640
    assert res["height"] == 960
    assert res["image_uri"].startswith("data:image/png;base64,")
    assert res["location_stamp"]["geocoding_status"] == "resolved"
    assert "UTC+05:30" in res["location_stamp"]["local_captured_at"]
    assert res["captured_at_iso"].endswith("Z")
    assert res["location_stamp"]["location_timestamp_iso"].endswith("Z")
    assert len(res["placed_anchors"]) == 1
    assert res["assets"][0]["icon_id"] == anchor["icon_id"]

    # Decoded image is valid PNG at original resolution
    b64_part = res["image_uri"].split(",", 1)[1]
    with Image.open(BytesIO(base64.b64decode(b64_part))) as decoded:
        assert decoded.size == (640, 960)

    # Missing GPS with require_location=true is rejected (never substitutes default coords)
    missing_gps = client.post(
        "/api/v1/captures",
        files={"image": ("frame.png", _png_bytes(320, 480), "image/png")},
        data={"require_location": "true", "require_stamp": "true"},
    )
    assert missing_gps.status_code == 422
    assert missing_gps.json()["error"]["code"] == "LOCATION_UNAVAILABLE"

    # Stale GPS rejected
    gps_stale = json.dumps(
        {
            "latitude": 12.971599,
            "longitude": 77.594566,
            "accuracy_meters": 5.0,
            "timestamp_ms": now_ms - 120_000,
        }
    )
    stale_cap = client.post(
        "/api/v1/captures",
        files={"image": ("frame.png", _png_bytes(320, 480), "image/png")},
        data={"gps_json": gps_stale, "require_location": "true", "require_stamp": "true"},
    )
    assert stale_cap.status_code == 422
    assert stale_cap.json()["error"]["code"] == "LOCATION_STALE"

    # require_location=false + require_stamp=true cannot silently return unstamped
    no_loc_stamp = client.post(
        "/api/v1/captures",
        files={"image": ("frame.png", _png_bytes(320, 480), "image/png")},
        data={"require_location": "false", "require_stamp": "true"},
    )
    assert no_loc_stamp.status_code == 422
    assert no_loc_stamp.json()["error"]["code"] == "LOCATION_UNAVAILABLE"

    # Repeat capture with require_location=false & require_stamp=false does not mix prior metadata
    raw_cap = client.post(
        "/api/v1/captures",
        files={"image": ("frame.png", _png_bytes(320, 480), "image/png")},
        data={"anchors_json": "[]", "require_location": "false", "require_stamp": "false"},
    )
    assert raw_cap.status_code == 200
    raw_res = raw_cap.json()
    assert raw_res["stamped"] is False
    assert raw_res["processing_status"] == "raw"
    assert raw_res["location_stamp"] is None
    assert raw_res["assets"] == []
    assert raw_res["is_verified_6dof"] is False
    assert raw_res["physical_accuracy_verified"] is False

    # Capture declaring arcore WITHOUT a tracked session must NOT report verified_6dof=True
    unverified_cap = client.post(
        "/api/v1/captures",
        files={"image": ("frame.png", _png_bytes(320, 480), "image/png")},
        data={
            "tracking_source": "arcore",
            "anchors_json": "[]",
            "require_location": "false",
            "require_stamp": "false",
        },
    )
    assert unverified_cap.status_code == 200
    assert unverified_cap.json()["is_verified_6dof"] is False
    assert unverified_cap.json()["physical_accuracy_verified"] is False
