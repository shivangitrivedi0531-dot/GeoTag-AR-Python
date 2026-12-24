from __future__ import annotations

import asyncio
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from .errors import GeoTagARError, to_geotag_ar_error
from .schemas import (
    CaptureLocationStamp,
    GeocodingAddressDetails,
    GeocodingResult,
    GeocodingStatus,
    GeoPositionFix,
)

DEFAULT_MAX_ACCURACY_METERS = 100.0
DEFAULT_MAX_AGE_MS = 60_000
DEFAULT_MAX_FUTURE_SKEW_MS = 30_000
DEFAULT_LOCATION_TIMEOUT_MS = 12_000
DEFAULT_GEOCODING_TIMEOUT_MS = 6_000


def _default_now_ms() -> int:
    return int(time.time() * 1000)


class ReverseGeocoder(Protocol):
    """Pluggable async reverse-geocoding contract for dev and production providers."""

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        timeout_ms: int | None = None,
    ) -> GeocodingResult: ...


def validate_coordinates(latitude: float, longitude: float) -> None:
    if (
        not math.isfinite(latitude)
        or latitude < -90.0
        or latitude > 90.0
        or not math.isfinite(longitude)
        or longitude < -180.0
        or longitude > 180.0
    ):
        raise GeoTagARError(
            "LOCATION_UNAVAILABLE",
            f"Invalid GPS coordinates received (lat={latitude}, lon={longitude}).",
            details={"latitude": latitude, "longitude": longitude},
        )


def validate_position_fix(
    fix: GeoPositionFix | None,
    *,
    max_accuracy_meters: float = DEFAULT_MAX_ACCURACY_METERS,
    max_age_ms: int = DEFAULT_MAX_AGE_MS,
    max_future_skew_ms: int = DEFAULT_MAX_FUTURE_SKEW_MS,
    now_ms: Callable[[], int] | None = None,
) -> GeoPositionFix:
    """Validates a client-supplied GPS fix. Never fabricates or substitutes defaults."""
    if fix is None:
        raise GeoTagARError(
            "LOCATION_UNAVAILABLE",
            "GPS location fix is missing.",
        )

    validate_coordinates(fix.latitude, fix.longitude)

    if not math.isfinite(fix.accuracy_meters) or fix.accuracy_meters < 0:
        raise GeoTagARError(
            "LOCATION_INACCURATE",
            f"Invalid GPS accuracy value ({fix.accuracy_meters} m).",
            details={"accuracy_meters": fix.accuracy_meters},
        )

    if fix.accuracy_meters > max_accuracy_meters:
        raise GeoTagARError(
            "LOCATION_INACCURATE",
            f"GPS accuracy ({fix.accuracy_meters:.1f} m) exceeds maximum allowed ({max_accuracy_meters:.1f} m).",
            details={
                "accuracy_meters": fix.accuracy_meters,
                "max_accuracy_meters": max_accuracy_meters,
            },
        )

    if fix.timestamp_ms <= 0:
        raise GeoTagARError(
            "LOCATION_STALE",
            "GPS fix is missing a valid acquisition timestamp.",
            details={"timestamp_ms": fix.timestamp_ms},
        )

    current_ms = (now_ms or _default_now_ms)()
    age_ms = current_ms - fix.timestamp_ms
    if age_ms > max_age_ms:
        raise GeoTagARError(
            "LOCATION_STALE",
            f"GPS fix is stale ({round(age_ms / 1000)} s old; max allowed {round(max_age_ms / 1000)} s).",
            details={"age_ms": age_ms, "max_age_ms": max_age_ms},
        )

    if age_ms < -max_future_skew_ms:
        raise GeoTagARError(
            "LOCATION_STALE",
            f"GPS fix timestamp is too far in the future ({round(-age_ms / 1000)} s ahead).",
            details={"age_ms": age_ms, "max_future_skew_ms": max_future_skew_ms},
        )

    return fix


def format_address_details(details: GeocodingAddressDetails | None) -> str | None:
    """Formats structured address fields without duplicates or fabricated placeholders."""
    if details is None:
        return None
    parts = [
        details.street,
        details.locality,
        details.city,
        details.district,
        details.state,
        details.postal_code,
        details.country,
    ]
    seen: set[str] = set()
    unique: list[str] = []
    for raw in parts:
        cleaned = raw.strip() if raw else ""
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            unique.append(cleaned)
    return ", ".join(unique) if unique else None


def parse_nominatim_response(payload: Any) -> GeocodingResult:
    """Parses OpenStreetMap Nominatim `jsonv2` reverse-geocode payload."""
    if not isinstance(payload, dict):
        return GeocodingResult()

    addr = payload.get("address")
    a: dict[str, Any] = addr if isinstance(addr, dict) else {}

    def _clean(val: Any) -> str | None:
        if isinstance(val, str):
            stripped = val.strip()
            return stripped or None
        return None

    house_no = _clean(a.get("house_number"))
    road = _clean(a.get("road"))
    street = " ".join(p for p in (house_no, road) if p) or None

    details = GeocodingAddressDetails(
        street=street,
        locality=_clean(a.get("neighbourhood"))
        or _clean(a.get("suburb"))
        or _clean(a.get("hamlet"))
        or _clean(a.get("village")),
        city=_clean(a.get("city"))
        or _clean(a.get("town"))
        or _clean(a.get("municipality"))
        or _clean(a.get("village")),
        district=_clean(a.get("state_district")) or _clean(a.get("county")),
        state=_clean(a.get("state")),
        postal_code=_clean(a.get("postcode")),
        country=_clean(a.get("country")),
    )
    has_details = any(
        getattr(details, field) is not None
        for field in ("street", "locality", "city", "district", "state", "postal_code", "country")
    )
    formatted = format_address_details(details)
    display_name = _clean(payload.get("display_name"))
    location_name = _clean(payload.get("name")) or details.locality or details.city

    return GeocodingResult(
        location_name=location_name,
        address=formatted or display_name,
        address_details=details if has_details else None,
    )


class HttpReverseGeocoder:
    """Configurable HTTPS reverse-geocoding client for production providers."""

    def __init__(
        self,
        *,
        build_url: Callable[[float, float], str],
        parse_response: Callable[[Any], GeocodingResult],
        headers: dict[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._build_url = build_url
        self._parse_response = parse_response
        self._headers = dict(headers or {})
        self._client = client

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        timeout_ms: int | None = None,
    ) -> GeocodingResult:
        validate_coordinates(latitude, longitude)
        timeout_s = (timeout_ms or DEFAULT_GEOCODING_TIMEOUT_MS) / 1000.0
        url = self._build_url(latitude, longitude)

        try:
            if self._client is not None:
                resp = await self._client.get(url, headers=self._headers, timeout=timeout_s)
            else:
                async with httpx.AsyncClient() as temp_client:
                    resp = await temp_client.get(url, headers=self._headers, timeout=timeout_s)
        except httpx.TimeoutException as exc:
            raise GeoTagARError(
                "GEOCODING_FAILED",
                f"Reverse geocoding timed out after {int(timeout_s * 1000)} ms.",
                details={"timeout": True},
            ) from exc
        except httpx.HTTPError as exc:
            raise GeoTagARError(
                "GEOCODING_FAILED",
                f"Reverse geocoding request failed: {exc}",
            ) from exc

        if resp.status_code >= 400:
            rate_limited = resp.status_code == 429
            msg = (
                "Reverse geocoding rate limit reached (HTTP 429)."
                if rate_limited
                else f"Reverse geocoding HTTP error {resp.status_code}."
            )
            raise GeoTagARError(
                "GEOCODING_FAILED",
                msg,
                details={"status": resp.status_code, "rate_limited": rate_limited},
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise GeoTagARError(
                "GEOCODING_FAILED",
                "Reverse geocoding provider returned invalid JSON.",
            ) from exc

        return self._parse_response(payload)


class NominatimReverseGeocoder:
    """Rate-limited OpenStreetMap Nominatim reverse geocoder (default 1 req/sec policy)."""

    def __init__(
        self,
        *,
        base_url: str = "https://nominatim.openstreetmap.org/reverse",
        user_agent: str = "GeoTag-AR-Python/0.3 (dev-validation)",
        min_interval_ms: int = 1100,
        client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Any] = asyncio.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._min_interval_s = max(0.0, min_interval_ms / 1000.0)
        self._sleep_fn = sleep_fn
        self._monotonic_fn = monotonic_fn
        self._lock = asyncio.Lock()
        self._last_request_s: float | None = None

        def _build_url(lat: float, lon: float) -> str:
            query = urlencode(
                {
                    "format": "jsonv2",
                    "lat": f"{lat:.6f}",
                    "lon": f"{lon:.6f}",
                    "addressdetails": "1",
                }
            )
            return f"{base_url}?{query}"

        self._inner = HttpReverseGeocoder(
            build_url=_build_url,
            headers={
                "User-Agent": user_agent,
                "Accept-Language": "en",
            },
            parse_response=parse_nominatim_response,
            client=client,
        )

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        timeout_ms: int | None = None,
    ) -> GeocodingResult:
        validate_coordinates(latitude, longitude)
        async with self._lock:
            now_s = self._monotonic_fn()
            if self._last_request_s is not None:
                wait_s = self._min_interval_s - (now_s - self._last_request_s)
                if wait_s > 0:
                    await self._sleep_fn(wait_s)
            self._last_request_s = self._monotonic_fn()
        return await self._inner.reverse_geocode(latitude, longitude, timeout_ms=timeout_ms)


class CachedReverseGeocoder:
    """Bounded LRU cache keyed by rounded ~11 m coordinate grid cell (`lat.4f,lon.4f`)."""

    def __init__(
        self,
        inner: ReverseGeocoder,
        *,
        max_entries: int = 50,
        ttl_seconds: float = 300.0,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner = inner
        self._max_entries = max(1, max_entries)
        self._ttl_seconds = max(0.0, ttl_seconds)
        self._monotonic_fn = monotonic_fn
        self._cache: OrderedDict[str, tuple[GeocodingResult, float]] = OrderedDict()

    @staticmethod
    def _to_key(latitude: float, longitude: float) -> str:
        return f"{latitude:.4f},{longitude:.4f}"

    async def reverse_geocode_with_meta(
        self,
        latitude: float,
        longitude: float,
        *,
        timeout_ms: int | None = None,
    ) -> tuple[GeocodingResult, bool]:
        validate_coordinates(latitude, longitude)
        key = self._to_key(latitude, longitude)
        now_s = self._monotonic_fn()
        cached = self._cache.get(key)
        if cached is not None:
            value, expires_at_s = cached
            if expires_at_s > now_s:
                self._cache.move_to_end(key)
                return value, True
            del self._cache[key]

        fresh = await self._inner.reverse_geocode(latitude, longitude, timeout_ms=timeout_ms)
        if fresh.location_name or fresh.address:
            self._cache[key] = (fresh, now_s + self._ttl_seconds)
            if len(self._cache) > self._max_entries:
                self._cache.popitem(last=False)
        return fresh, False

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        timeout_ms: int | None = None,
    ) -> GeocodingResult:
        result, _ = await self.reverse_geocode_with_meta(
            latitude, longitude, timeout_ms=timeout_ms
        )
        return result

    def clear(self) -> None:
        self._cache.clear()


def format_local_capture_datetime(
    captured_at_iso: str,
    tz_name: str | None = None,
) -> tuple[str, str]:
    """Formats local capture date/time with explicit UTC offset; falls back cleanly to UTC."""
    try:
        dt = datetime.fromisoformat(captured_at_iso.replace("Z", "+00:00"))
    except ValueError:
        return captured_at_iso, "UTC"

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    resolved_tz_label = "UTC"
    target_tz: timezone | ZoneInfo = timezone.utc
    if tz_name and tz_name.strip():
        candidate = tz_name.strip()
        try:
            target_tz = ZoneInfo(candidate)
            resolved_tz_label = candidate
        except ZoneInfoNotFoundError:
            target_tz = timezone.utc
            resolved_tz_label = "UTC"

    local_dt = dt.astimezone(target_tz)
    offset = local_dt.utcoffset()
    total_minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "+" if total_minutes >= 0 else "-"
    abs_min = abs(total_minutes)
    off_h = abs_min // 60
    off_m = abs_min % 60
    offset_label = f"UTC{sign}{off_h:02d}:{off_m:02d}"

    local_str = local_dt.strftime("%Y-%m-%d %H:%M:%S") + f" {offset_label}"
    timezone_display = (
        f"{resolved_tz_label} ({offset_label})" if resolved_tz_label != "UTC" else offset_label
    )
    return local_str, timezone_display


def utc_iso_from_ms(epoch_ms: int) -> str:
    return (
        datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


class LocationService:
    """Stateless per-capture GPS validation and optional reverse-geocoding service."""

    def __init__(
        self,
        *,
        reverse_geocoder: ReverseGeocoder | None = None,
        max_accuracy_meters: float = DEFAULT_MAX_ACCURACY_METERS,
        max_age_ms: int = DEFAULT_MAX_AGE_MS,
        geocoding_timeout_ms: int = DEFAULT_GEOCODING_TIMEOUT_MS,
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        self._reverse_geocoder = reverse_geocoder
        self._max_accuracy_meters = max_accuracy_meters
        self._max_age_ms = max_age_ms
        self._geocoding_timeout_ms = geocoding_timeout_ms
        self._now_ms = now_ms

    async def process_capture_location(
        self,
        fix: GeoPositionFix | None,
        *,
        captured_at_iso: str,
        tz_name: str | None = None,
        geocode: bool = True,
    ) -> CaptureLocationStamp:
        validated = validate_position_fix(
            fix,
            max_accuracy_meters=self._max_accuracy_meters,
            max_age_ms=self._max_age_ms,
            now_ms=self._now_ms,
        )

        location_name: str | None = None
        address: str | None = None
        address_details: GeocodingAddressDetails | None = None
        geocoding_status: GeocodingStatus = "skipped"

        if geocode and self._reverse_geocoder is not None:
            try:
                geo = await asyncio.wait_for(
                    self._reverse_geocoder.reverse_geocode(
                        validated.latitude,
                        validated.longitude,
                        timeout_ms=self._geocoding_timeout_ms,
                    ),
                    timeout=(self._geocoding_timeout_ms + 250) / 1000.0,
                )
                location_name = geo.location_name.strip() if geo.location_name else None
                address = (geo.address.strip() if geo.address else None) or format_address_details(
                    geo.address_details
                )
                address_details = geo.address_details
                geocoding_status = "resolved" if (location_name or address) else "unavailable"
            except TimeoutError:
                geocoding_status = "timeout"
            except Exception as exc:
                err = to_geotag_ar_error(exc, "GEOCODING_FAILED")
                is_timeout = bool(err.details and err.details.get("timeout") is True)
                geocoding_status = "timeout" if is_timeout else "failed"

        local_captured_at, tz_display = format_local_capture_datetime(captured_at_iso, tz_name)

        return CaptureLocationStamp(
            latitude=validated.latitude,
            longitude=validated.longitude,
            accuracy_meters=validated.accuracy_meters,
            location_name=location_name,
            address=address,
            address_details=address_details,
            location_timestamp_iso=utc_iso_from_ms(validated.timestamp_ms),
            captured_at_iso=captured_at_iso,
            local_captured_at=local_captured_at,
            timezone=tz_display,
            coordinate_source="device-gps",
            location_status="verified",
            geocoding_status=geocoding_status,
        )

    async def reverse_geocode_coords(
        self,
        latitude: float,
        longitude: float,
    ) -> tuple[GeocodingResult, GeocodingStatus, bool]:
        validate_coordinates(latitude, longitude)
        if self._reverse_geocoder is None:
            return GeocodingResult(), "skipped", False

        try:
            if isinstance(self._reverse_geocoder, CachedReverseGeocoder):
                geo, cache_hit = await asyncio.wait_for(
                    self._reverse_geocoder.reverse_geocode_with_meta(
                        latitude, longitude, timeout_ms=self._geocoding_timeout_ms
                    ),
                    timeout=(self._geocoding_timeout_ms + 250) / 1000.0,
                )
            else:
                geo = await asyncio.wait_for(
                    self._reverse_geocoder.reverse_geocode(
                        latitude, longitude, timeout_ms=self._geocoding_timeout_ms
                    ),
                    timeout=(self._geocoding_timeout_ms + 250) / 1000.0,
                )
                cache_hit = False
        except TimeoutError as exc:
            raise GeoTagARError(
                "GEOCODING_FAILED",
                f"Reverse geocoding timed out after {self._geocoding_timeout_ms} ms.",
                details={"timeout": True},
            ) from exc

        status: GeocodingStatus = (
            "resolved" if (geo.location_name or geo.address) else "unavailable"
        )
        return geo, status, cache_hit
