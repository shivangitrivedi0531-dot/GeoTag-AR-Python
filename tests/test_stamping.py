from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from geotag_ar.core.errors import GeoTagARError
from geotag_ar.core.schemas import CaptureLocationStamp
from geotag_ar.core.stamping import compose_permanent_stamp, format_stamp_lines


def _make_sample_image(width: int, height: int, fmt: str = "PNG") -> bytes:
    arr = np.full((height, width, 3), (70, 130, 180), dtype=np.uint8)
    img = Image.fromarray(arr, mode="RGB")
    buf = BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _sample_stamp(*, geocoding_status: str = "resolved", location_name: str | None = "Grid Tower #14", address: str | None = "42 Station Road, Industrial Estate, Sampletown, Sample State 100001, Sampleland") -> CaptureLocationStamp:
    return CaptureLocationStamp(
        latitude=19.076090,
        longitude=72.877426,
        accuracy_meters=8.4,
        location_name=location_name,
        address=address,
        location_timestamp_iso="2026-12-23T11:59:55Z",
        captured_at_iso="2026-12-23T12:00:00Z",
        local_captured_at="2026-12-23 17:30:00 UTC+05:30",
        timezone="Asia/Kolkata (UTC+05:30)",
        coordinate_source="device-gps",
        location_status="verified",
        geocoding_status=geocoding_status,  # type: ignore[arg-type]
    )


def test_format_stamp_lines_never_fabricates_address() -> None:
    resolved = format_stamp_lines(_sample_stamp())
    assert "Grid Tower #14" in resolved[0]
    assert resolved[1] == "Lat: 19.076090, Lon: 72.877426"
    assert resolved[2] == "Date/Time: 2026-12-23 17:30:00 UTC+05:30"
    assert resolved[3] == "GPS Accuracy: ±8.4 m"

    unavailable = format_stamp_lines(
        _sample_stamp(geocoding_status="timeout", location_name=None, address=None)
    )
    assert unavailable[0] == "Address unavailable (timeout)"


def test_stamp_preserves_resolution_and_burns_pixels_portrait_and_landscape() -> None:
    for w, h, fmt, expected_mime in [
        (720, 1280, "PNG", "image/png"),
        (1280, 720, "JPEG", "image/jpeg"),
    ]:
        src = _make_sample_image(w, h, fmt)
        out = compose_permanent_stamp(src, _sample_stamp())
        assert out.stamped is True
        assert out.width == w
        assert out.height == h
        assert out.mime_type == expected_mime

        with Image.open(BytesIO(out.image_bytes)) as src_im, Image.open(BytesIO(out.image_bytes)) as dst_im:
            assert dst_im.size == (w, h)
            dst_arr = np.asarray(dst_im.convert("RGB"))
            # Top region untouched (original steel blue RGB 70,130,180)
            assert abs(int(dst_arr[10, 10, 0]) - 70) <= 5
            assert abs(int(dst_arr[10, 10, 2]) - 180) <= 5
            # Bottom strip darkened permanently with crisp bright text pixels
            bottom = dst_arr[h - 80 :, :, :]
            assert bottom.mean() < 110
            assert bottom.max() > 200


def test_stamp_applies_exif_orientation_transpose() -> None:
    # Create 400x200 landscape image tagged EXIF orientation=6 (90° CW -> 200x400 portrait)
    arr = np.full((200, 400, 3), (60, 120, 160), dtype=np.uint8)
    img = Image.fromarray(arr, mode="RGB")
    exif = img.getexif()
    exif[274] = 6  # Orientation = Rotate 90 CW
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())

    out = compose_permanent_stamp(buf.getvalue(), _sample_stamp())
    assert out.width == 200
    assert out.height == 400


def test_stamp_rejects_corrupt_and_empty_inputs() -> None:
    with pytest.raises(GeoTagARError) as empty_exc:
        compose_permanent_stamp(b"", _sample_stamp())
    assert empty_exc.value.code == "STAMP_FAILED"

    with pytest.raises(GeoTagARError) as bad_exc:
        compose_permanent_stamp(b"not-an-image", _sample_stamp())
    assert bad_exc.value.code == "STAMP_FAILED"
