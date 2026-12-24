from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from geotag_ar.core.catalog import IconRegistry
from geotag_ar.core.stamping import (
    MARKER_HEIGHT,
    MARKER_PIN_CENTER,
    MARKER_WIDTH,
    MarkerCache,
    render_composite_marker_image,
)

CATALOG_PATH = Path(__file__).resolve().parents[1] / "assets" / "icons" / "catalog.json"


def test_composite_marker_dimensions_and_pin_center() -> None:
    registry = IconRegistry.from_json_file(CATALOG_PATH)
    icon = registry.list_icons()[0]
    icon_path = registry.resolve_icon_path(icon.id)

    with Image.open(icon_path) as raw_icon:
        marker = render_composite_marker_image(icon.name, raw_icon)

    assert marker.size == (MARKER_WIDTH, MARKER_HEIGHT)
    assert marker.mode == "RGBA"

    arr = np.asarray(marker)
    # Green base-pin pixels (#22C55E) should be centered at (256, 728) ±1 px
    green_mask = (
        (arr[:, :, 0] == 34)
        & (arr[:, :, 1] == 197)
        & (arr[:, :, 2] == 94)
        & (arr[:, :, 3] == 255)
    )
    ys, xs = np.where(green_mask)
    assert len(xs) > 500
    assert abs(float(xs.mean()) - MARKER_PIN_CENTER[0]) <= 1.0
    assert abs(float(ys.mean()) - MARKER_PIN_CENTER[1]) <= 1.0


def test_marker_cache_returns_valid_cached_png_bytes() -> None:
    registry = IconRegistry.from_json_file(CATALOG_PATH)
    icon = registry.list_icons()[1]
    icon_path = registry.resolve_icon_path(icon.id)

    cache = MarkerCache(max_entries=2)
    first = cache.get_or_render(icon.id, icon.name, icon_path)
    second = cache.get_or_render(icon.id, icon.name, icon_path)
    assert first is second

    with Image.open(BytesIO(first)) as decoded:
        assert decoded.size == (512, 768)
