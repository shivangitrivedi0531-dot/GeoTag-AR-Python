from __future__ import annotations

from typing import Any, Literal

GeoTagARErrorCode = Literal[
    "AR_UNSUPPORTED",
    "CAMERA_PERMISSION_DENIED",
    "SESSION_NOT_ACTIVE",
    "SESSION_ALREADY_ACTIVE",
    "SCENE_NOT_READY",
    "TRACKING_UNAVAILABLE",
    "ICON_NOT_FOUND",
    "INVALID_ICON",
    "HIT_TEST_FAILED",
    "NO_SURFACE_FOUND",
    "ANCHOR_NOT_FOUND",
    "CAPTURE_FAILED",
    "LOCATION_PERMISSION_DENIED",
    "LOCATION_DISABLED",
    "LOCATION_UNAVAILABLE",
    "LOCATION_INACCURATE",
    "LOCATION_STALE",
    "LOCATION_TIMEOUT",
    "GEOCODING_FAILED",
    "STAMP_FAILED",
    "ADAPTER_ERROR",
]

ERROR_HTTP_STATUS: dict[GeoTagARErrorCode, int] = {
    "AR_UNSUPPORTED": 400,
    "CAMERA_PERMISSION_DENIED": 403,
    "SESSION_NOT_ACTIVE": 409,
    "SESSION_ALREADY_ACTIVE": 409,
    "SCENE_NOT_READY": 409,
    "TRACKING_UNAVAILABLE": 409,
    "ICON_NOT_FOUND": 404,
    "INVALID_ICON": 400,
    "HIT_TEST_FAILED": 422,
    "NO_SURFACE_FOUND": 422,
    "ANCHOR_NOT_FOUND": 404,
    "CAPTURE_FAILED": 500,
    "LOCATION_PERMISSION_DENIED": 403,
    "LOCATION_DISABLED": 422,
    "LOCATION_UNAVAILABLE": 422,
    "LOCATION_INACCURATE": 422,
    "LOCATION_STALE": 422,
    "LOCATION_TIMEOUT": 504,
    "GEOCODING_FAILED": 502,
    "STAMP_FAILED": 500,
    "ADAPTER_ERROR": 409,
}


class GeoTagARError(Exception):
    """Structured error mirroring `@geotag-ar/core` GeoTagARError."""

    def __init__(
        self,
        code: GeoTagARErrorCode,
        message: str,
        *,
        recoverable: bool = True,
        details: dict[str, Any] | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code: GeoTagARErrorCode = code
        self.message = message
        self.recoverable = recoverable
        self.details = details
        self.status_code = status_code if status_code is not None else ERROR_HTTP_STATUS.get(code, 400)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": "GeoTagARError",
            "code": self.code,
            "message": self.message,
            "recoverable": self.recoverable,
        }
        if self.details is not None:
            payload["details"] = self.details
        return payload


def to_geotag_ar_error(
    error: BaseException,
    fallback_code: GeoTagARErrorCode = "ADAPTER_ERROR",
) -> GeoTagARError:
    if isinstance(error, GeoTagARError):
        return error
    return GeoTagARError(fallback_code, str(error))
