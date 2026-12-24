import asyncio
import json

import httpx
import pytest

from geotag_ar.core.errors import GeoTagARError
from geotag_ar.core.location import (
    CachedReverseGeocoder,
    HttpReverseGeocoder,
    LocationService,
    NominatimReverseGeocoder,
    format_address_details,
    format_local_capture_datetime,
    parse_nominatim_response,
    validate_position_fix,
)
from geotag_ar.core.schemas import GeocodingAddressDetails, GeocodingResult, GeoPositionFix


def test_validate_position_fix_rules() -> None:
    now_ms = 1_700_000_000_000
    valid = GeoPositionFix(latitude=28.6139, longitude=77.2090, accuracy_meters=12.5, timestamp_ms=now_ms - 5_000)
    assert validate_position_fix(valid, now_ms=lambda: now_ms) == valid

    # Missing fix never fabricates coordinates
    with pytest.raises(GeoTagARError) as missing:
        validate_position_fix(None, now_ms=lambda: now_ms)
    assert missing.value.code == "LOCATION_UNAVAILABLE"

    # Out-of-range latitude/longitude
    for bad_lat, bad_lon in [(95.0, 10.0), (10.0, -190.0), (float("nan"), 10.0), (10.0, float("inf"))]:
        with pytest.raises(GeoTagARError) as bad:
            validate_position_fix(
                GeoPositionFix(latitude=bad_lat, longitude=bad_lon, accuracy_meters=10.0, timestamp_ms=now_ms),
                now_ms=lambda: now_ms,
            )
        assert bad.value.code == "LOCATION_UNAVAILABLE"

    # Inaccurate GPS
    with pytest.raises(GeoTagARError) as inacc:
        validate_position_fix(
            GeoPositionFix(latitude=12.9, longitude=77.6, accuracy_meters=150.0, timestamp_ms=now_ms),
            max_accuracy_meters=100.0,
            now_ms=lambda: now_ms,
        )
    assert inacc.value.code == "LOCATION_INACCURATE"

    # Stale timestamp & missing timestamp & excessive future skew
    with pytest.raises(GeoTagARError) as stale:
        validate_position_fix(
            GeoPositionFix(latitude=12.9, longitude=77.6, accuracy_meters=10.0, timestamp_ms=now_ms - 90_000),
            max_age_ms=60_000,
            now_ms=lambda: now_ms,
        )
    assert stale.value.code == "LOCATION_STALE"

    with pytest.raises(GeoTagARError) as zero_ts:
        validate_position_fix(
            GeoPositionFix(latitude=12.9, longitude=77.6, accuracy_meters=10.0, timestamp_ms=0),
            now_ms=lambda: now_ms,
        )
    assert zero_ts.value.code == "LOCATION_STALE"

    with pytest.raises(GeoTagARError) as future_ts:
        validate_position_fix(
            GeoPositionFix(latitude=12.9, longitude=77.6, accuracy_meters=10.0, timestamp_ms=now_ms + 60_000),
            now_ms=lambda: now_ms,
        )
    assert future_ts.value.code == "LOCATION_STALE"


def test_parse_nominatim_and_deduplicated_address() -> None:
    sample = {
        "name": "Example Substation",
        "display_name": "Full fallback string",
        "address": {
            "house_number": "42",
            "road": "Station Road",
            "suburb": "Central Ward",
            "city": "Sampletown",
            "state_district": "Sample District",
            "state": "Sample State",
            "postcode": "100001",
            "country": "Sampleland",
        },
    }
    parsed = parse_nominatim_response(sample)
    assert parsed.location_name == "Example Substation"
    assert parsed.address_details is not None
    assert parsed.address_details.street == "42 Station Road"
    assert parsed.address_details.locality == "Central Ward"
    assert parsed.address_details.city == "Sampletown"
    assert parsed.address_details.district == "Sample District"
    assert parsed.address_details.state == "Sample State"
    assert parsed.address_details.postal_code == "100001"
    assert parsed.address_details.country == "Sampleland"
    assert parsed.address == "42 Station Road, Central Ward, Sampletown, Sample District, Sample State, 100001, Sampleland"

    dedup = format_address_details(
        GeocodingAddressDetails(locality="Alpha", city="Alpha", country="Beta")
    )
    assert dedup == "Alpha, Beta"


def test_nominatim_rate_limit_timeout_and_cache() -> None:
    async def _run() -> None:
        sleep_calls: list[float] = []
        clock = [100.0]

        async def fake_sleep(seconds: float) -> None:
            sleep_calls.append(seconds)
            clock[0] += seconds

        seen_headers: list[dict[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(dict(request.headers))
            return httpx.Response(
                200,
                content=json.dumps(
                    {
                        "name": "Site Alpha",
                        "address": {"road": "Main Rd", "city": "Testburg", "country": "Testland"},
                    }
                ),
                headers={"Content-Type": "application/json"},
            )

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            geocoder = NominatimReverseGeocoder(
                user_agent="GeoTag-Test/1.0",
                min_interval_ms=1100,
                client=client,
                sleep_fn=fake_sleep,
                monotonic_fn=lambda: clock[0],
            )
            cached = CachedReverseGeocoder(
                geocoder,
                max_entries=2,
                ttl_seconds=300.0,
                monotonic_fn=lambda: clock[0],
            )
            r1, h1 = await cached.reverse_geocode_with_meta(10.00001, 20.00001)
            r2, h2 = await cached.reverse_geocode_with_meta(10.00002, 20.00002)  # same ~11m cell
            assert h1 is False
            assert h2 is True
            assert r1 == r2
            assert seen_headers[0]["user-agent"] == "GeoTag-Test/1.0"
            assert len(sleep_calls) == 0

            # Distinct cell triggers rate-limit wait of ~1.1s
            _, h3 = await cached.reverse_geocode_with_meta(10.0050, 20.0050)
            assert h3 is False
            assert len(sleep_calls) == 1
            assert abs(sleep_calls[0] - 1.1) < 1e-6

            # Third distinct cell evicts oldest entry (LRU max_entries=2)
            await cached.reverse_geocode_with_meta(10.0100, 20.0100)
            _, h_evicted = await cached.reverse_geocode_with_meta(10.00001, 20.00001)
            assert h_evicted is False

    asyncio.run(_run())


def test_http_geocoder_timeout_and_429() -> None:
    async def _run() -> None:
        def timeout_handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out")

        def limit_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, text="Too Many Requests")

        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as c_to:
            g_to = HttpReverseGeocoder(
                build_url=lambda lat, lon: f"https://example.invalid/{lat},{lon}",
                parse_response=parse_nominatim_response,
                client=c_to,
            )
            svc_to = LocationService(reverse_geocoder=g_to, now_ms=lambda: 1_000_000)
            stamp = await svc_to.process_capture_location(
                GeoPositionFix(latitude=1.0, longitude=2.0, accuracy_meters=5.0, timestamp_ms=999_000),
                captured_at_iso="2026-12-23T12:00:00Z",
                tz_name="Asia/Kolkata",
            )
            assert stamp.geocoding_status == "timeout"
            assert stamp.location_status == "verified"
            assert stamp.location_name is None
            assert stamp.address is None
            assert "+05:30" in (stamp.local_captured_at or "")

        async with httpx.AsyncClient(transport=httpx.MockTransport(limit_handler)) as c_429:
            g_429 = HttpReverseGeocoder(
                build_url=lambda lat, lon: f"https://example.invalid/{lat},{lon}",
                parse_response=parse_nominatim_response,
                client=c_429,
            )
            with pytest.raises(GeoTagARError) as exc:
                await g_429.reverse_geocode(1.0, 2.0)
            assert exc.value.code == "GEOCODING_FAILED"
            assert exc.value.details and exc.value.details["rate_limited"] is True

    asyncio.run(_run())


def test_local_datetime_timezone_formatting() -> None:
    local_str, tz_label = format_local_capture_datetime("2026-12-23T12:00:00Z", "Asia/Kolkata")
    assert local_str == "2026-12-23 17:30:00 UTC+05:30"
    assert tz_label == "Asia/Kolkata (UTC+05:30)"

    fallback_str, fallback_tz = format_local_capture_datetime("2026-12-23T12:00:00Z", "Invalid/Zone")
    assert fallback_str == "2026-12-23 12:00:00 UTC+00:00"
    assert fallback_tz == "UTC+00:00"
