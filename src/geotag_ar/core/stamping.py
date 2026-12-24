from __future__ import annotations

from collections import OrderedDict
from io import BytesIO
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, UnidentifiedImageError

from .errors import GeoTagARError
from .location import format_local_capture_datetime
from .schemas import CaptureLocationStamp, StampComposeOutput

MARKER_WIDTH = 512
MARKER_HEIGHT = 768
MARKER_PIN_CENTER = (256, 728)
MARKER_PIN_OUTER_RADIUS = 28
MARKER_PIN_INNER_RADIUS = 21
MARKER_PIN_COLOR = (34, 197, 94, 255)  # #22C55E

STAMP_BAR_BG_RGBA = (15, 23, 42, 199)  # rgba(15, 23, 42, 0.78) == #0F172AC7
STAMP_TEXT_COLOR = (255, 255, 255, 255)
STAMP_SUBTEXT_COLOR = (226, 232, 240, 255)  # #E2E8F0
STAMP_MIN_FONT_SIZE = 14

_FONT_CANDIDATES = (
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/calibrib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)

_REGULAR_FONT_CANDIDATES = (
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/calibri.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)


def _load_font(size: int, *, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _FONT_CANDIDATES if bold else _REGULAR_FONT_CANDIDATES
    for candidate in candidates:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _load_bold_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _load_font(size, bold=True)


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: float,
    max_lines: int = 3,
) -> list[str]:
    words = text.strip().split()
    if not words:
        return [""]

    lines: list[str] = []
    current = words[0]
    for idx in range(1, len(words)):
        candidate = f"{current} {words[idx]}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            if len(lines) == max_lines - 1:
                current = " ".join(words[idx:])
                break
            current = words[idx]
    lines.append(current)

    last = lines[-1]
    if draw.textlength(last, font=font) > max_width:
        while len(last) > 1 and draw.textlength(f"{last}…", font=font) > max_width:
            last = last[:-1]
        lines[-1] = f"{last}…"
    return lines


def render_composite_marker_image(name: str, icon_image: Image.Image) -> Image.Image:
    """Renders the unified 512x768 single-quad AR marker matching `@geotag-ar/core`.

    Pin dot center is placed at exact pixel coordinates (256, 728) so clients
    anchoring that UV point to local (0, 0) eliminate multi-quad Z-fighting.
    """
    canvas = Image.new("RGBA", (MARKER_WIDTH, MARKER_HEIGHT), (0, 0, 0, 0))

    # Drop shadow behind white card
    shadow = Image.new("RGBA", (MARKER_WIDTH, MARKER_HEIGHT), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.rounded_rectangle((32, 28, 480, 476), radius=42, fill=(0, 0, 0, 108))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=8))
    canvas.alpha_composite(shadow)

    draw = ImageDraw.Draw(canvas)

    # White rounded card + subtle slate border
    draw.rounded_rectangle(
        (32, 24, 480, 472),
        radius=42,
        fill=(255, 255, 255, 255),
        outline=(15, 23, 42, 62),
        width=6,
    )

    # Icon aspect-fit inside 384x384 box
    rgba_icon = icon_image.convert("RGBA")
    src_w, src_h = rgba_icon.size
    if src_w > 0 and src_h > 0:
        max_side = 384
        aspect = src_w / src_h
        if aspect >= 1.0:
            draw_w = max_side
            draw_h = max(1, round(max_side / aspect))
        else:
            draw_h = max_side
            draw_w = max(1, round(max_side * aspect))
        resized = rgba_icon.resize((draw_w, draw_h), Image.Resampling.LANCZOS)
        paste_x = (MARKER_WIDTH - draw_w) // 2
        paste_y = 24 + (448 - draw_h) // 2
        canvas.alpha_composite(resized, dest=(paste_x, paste_y))

    # Opaque dark slate label pill below the card
    draw.rounded_rectangle(
        (8, 492, 504, 676),
        radius=30,
        fill=(15, 23, 42, 245),
        outline=(255, 255, 255, 56),
        width=4,
    )

    # Original asset name rendered verbatim
    clean_name = name.strip()
    font_size = 34 if len(clean_name) > 26 else 40 if len(clean_name) > 16 else 46
    font = _load_bold_font(font_size)
    lines = _wrap_text(draw, clean_name, font, max_width=464, max_lines=3)
    line_height = font_size * 1.18
    start_y = 584 - ((len(lines) - 1) * line_height) / 2.0
    for idx, line in enumerate(lines):
        draw.text(
            (MARKER_WIDTH / 2.0, start_y + idx * line_height),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            anchor="mm",
        )

    # Subtle vertical stem connecting pill to base pin
    draw.rectangle((252, 676, 260, 708), fill=(255, 255, 255, 255))

    # High-contrast green base-pin dot centered exactly at (256, 728)
    cx, cy = MARKER_PIN_CENTER
    r_out = MARKER_PIN_OUTER_RADIUS
    r_in = MARKER_PIN_INNER_RADIUS
    draw.ellipse((cx - r_out, cy - r_out, cx + r_out, cy + r_out), fill=(255, 255, 255, 255))
    draw.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=MARKER_PIN_COLOR)

    return canvas


class MarkerCache:
    """Bounded in-memory LRU cache for rendered 512x768 composite marker PNGs."""

    def __init__(self, max_entries: int = 128) -> None:
        self._max_entries = max(1, max_entries)
        self._cache: OrderedDict[str, bytes] = OrderedDict()

    def get_or_render(self, icon_id: str, name: str, icon_path: Path) -> bytes:
        cached = self._cache.get(icon_id)
        if cached is not None:
            self._cache.move_to_end(icon_id)
            return cached

        with Image.open(icon_path) as icon_img:
            marker_img = render_composite_marker_image(name, icon_img)
            buf = BytesIO()
            marker_img.save(buf, format="PNG")
            data = buf.getvalue()

        self._cache[icon_id] = data
        if len(self._cache) > self._max_entries:
            self._cache.popitem(last=False)
        return data

    def clear(self) -> None:
        self._cache.clear()


def format_stamp_lines(location: CaptureLocationStamp) -> list[str]:
    """Formats the exact bottom-bar stamp lines from verified capture location data.

    Uses local date/time + UTC offset on the image; UTC ISO timestamps stay in metadata.
    Never fabricates a place name or address when reverse geocoding is unavailable.
    """
    heading = (location.location_name or "").strip()
    addr = (location.address or "").strip()

    if heading and addr and not addr.lower().startswith(heading.lower()):
        location_line = f"{heading} — {addr}"
    elif heading or addr:
        location_line = addr or heading
    else:
        location_line = f"Address unavailable ({location.geocoding_status})"

    coords_line = f"Lat: {location.latitude:.6f}, Lon: {location.longitude:.6f}"
    local_time = (location.local_captured_at or "").strip()
    if not local_time:
        local_time, _ = format_local_capture_datetime(location.captured_at_iso)
    time_line = f"Date/Time: {local_time}"
    acc_rounded = round(location.accuracy_meters, 1)
    acc_str = f"{acc_rounded:.0f}" if acc_rounded == int(acc_rounded) else f"{acc_rounded:.1f}"
    accuracy_line = f"GPS Accuracy: ±{acc_str} m"

    return [location_line, coords_line, time_line, accuracy_line]


def compose_permanent_stamp(
    image_bytes: bytes,
    location: CaptureLocationStamp,
    *,
    output_format: Literal["auto", "png", "jpeg"] = "auto",
    jpeg_quality: int = 95,
) -> StampComposeOutput:
    """Permanently burns the dark bottom location strip onto an image using Pillow.

    Preserves native resolution, aspect ratio, and upright EXIF orientation.
    Raises GeoTagARError('STAMP_FAILED') on invalid/unreadable input or output.
    """
    if not image_bytes:
        raise GeoTagARError("STAMP_FAILED", "Captured image payload is empty.")

    try:
        with Image.open(BytesIO(image_bytes)) as raw_img:
            source_format = (raw_img.format or "").upper()
            transposed = ImageOps.exif_transpose(raw_img)
            base_rgba = transposed.convert("RGBA")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise GeoTagARError("STAMP_FAILED", f"Unable to decode captured image: {exc}") from exc

    width, height = base_rgba.size
    if width <= 0 or height <= 0:
        raise GeoTagARError(
            "STAMP_FAILED",
            "Cannot stamp image with invalid dimensions.",
            details={"width": width, "height": height},
        )

    # Dynamic typography scaled to short edge so portrait and landscape stay crisp & readable
    short_side = min(width, height)
    font_size = max(STAMP_MIN_FONT_SIZE, round(short_side * 0.026))
    sub_font_size = max(12, round(font_size * 0.92))
    bold_font = _load_font(font_size, bold=True)
    sub_font = _load_font(sub_font_size, bold=False)

    pad_x = max(12, round(width * 0.025))
    pad_y = max(10, round(height * 0.016))
    max_text_width = max(1, width - pad_x * 2)
    line_height = round(font_size * 1.36)
    sub_line_height = round(sub_font_size * 1.36)

    raw_lines = format_stamp_lines(location)
    probe_draw = ImageDraw.Draw(base_rgba)

    rendered_lines: list[tuple[str, ImageFont.FreeTypeFont | ImageFont.ImageFont, tuple[int, int, int, int], int]] = []
    for idx, raw_line in enumerate(raw_lines):
        if idx == 0:
            wrapped = _wrap_text(probe_draw, raw_line, bold_font, max_text_width, max_lines=4)
            for wl in wrapped:
                rendered_lines.append((wl, bold_font, STAMP_TEXT_COLOR, line_height))
        else:
            wrapped = _wrap_text(probe_draw, raw_line, sub_font, max_text_width, max_lines=2)
            for wl in wrapped:
                rendered_lines.append((wl, sub_font, STAMP_SUBTEXT_COLOR, sub_line_height))

    total_text_height = sum(item[3] for item in rendered_lines)
    bar_height = min(height, pad_y * 2 + total_text_height)
    bar_y = height - bar_height

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay)
    ov_draw.rectangle((0, bar_y, width, height), fill=STAMP_BAR_BG_RGBA)

    cursor_y = bar_y + pad_y
    for text, font, color, step_h in rendered_lines:
        ov_draw.text((pad_x, cursor_y), text, font=font, fill=color, anchor="lt")
        cursor_y += step_h

    composited = Image.alpha_composite(base_rgba, overlay)

    if output_format == "auto":
        target_fmt = "JPEG" if source_format in {"JPEG", "JPG"} else "PNG"
    elif output_format == "jpeg":
        target_fmt = "JPEG"
    else:
        target_fmt = "PNG"

    buf = BytesIO()
    quality = min(100, max(70, jpeg_quality))
    try:
        if target_fmt == "JPEG":
            composited.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
            mime_type = "image/jpeg"
        else:
            composited.save(buf, format="PNG")
            mime_type = "image/png"
    except OSError as exc:
        raise GeoTagARError("STAMP_FAILED", f"Failed to encode stamped image: {exc}") from exc

    output_bytes = buf.getvalue()
    if not output_bytes:
        raise GeoTagARError("STAMP_FAILED", "Image compositor produced empty output bytes.")

    # Verify output decodes cleanly and preserves exact dimensions
    try:
        with Image.open(BytesIO(output_bytes)) as check_img:
            out_w, out_h = check_img.size
    except (UnidentifiedImageError, OSError) as exc:
        raise GeoTagARError("STAMP_FAILED", f"Stamped output failed verification: {exc}") from exc

    if out_w != width or out_h != height:
        raise GeoTagARError(
            "STAMP_FAILED",
            f"Stamped output dimensions mismatch ({out_w}x{out_h} != {width}x{height}).",
        )

    return StampComposeOutput(
        image_bytes=output_bytes,
        width=out_w,
        height=out_h,
        mime_type=mime_type,
        stamped=True,
    )

