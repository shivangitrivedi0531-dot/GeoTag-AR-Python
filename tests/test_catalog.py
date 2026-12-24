from pathlib import Path

import pytest

from geotag_ar.core.catalog import IconRegistry
from geotag_ar.core.errors import GeoTagARError
from geotag_ar.core.schemas import ARIconDefinition

CATALOG_PATH = Path(__file__).resolve().parents[1] / "assets" / "icons" / "catalog.json"


def test_full_catalog_loads_exact_counts() -> None:
    registry = IconRegistry.from_json_file(CATALOG_PATH)
    categories = registry.get_categories()
    assert len(categories) == 8
    assert registry.subcategory_count() == 64
    icons = registry.list_icons()
    assert len(icons) == 358

    expected_counts = {
        "agriculture-farm-survey": 75,
        "communication-infrastructure": 55,
        "fuel-gas-chemical-pipeline": 43,
        "railways-metro": 41,
        "water-infrastructure": 41,
        "civil-construction": 40,
        "roads-highways": 40,
        "energy-infrastructure": 23,
    }
    for cat_id, expected in expected_counts.items():
        assert len(registry.get_icons_by_category(cat_id)) == expected

    # Verify every catalog icon points to an existing PNG inside assets/icons
    for ic in icons:
        assert registry.resolve_icon_path(ic.id).is_file()

    # Verify production assets/icons contains strictly the 358 engineering PNGs (no test PNGs)
    icons_root = CATALOG_PATH.parent
    all_pngs = list(icons_root.rglob("*.png"))
    assert len(all_pngs) == 358
    assert list(icons_root.glob("*.png")) == []


def test_registry_filtering_and_validation() -> None:
    registry = IconRegistry.from_json_file(CATALOG_PATH)
    subs = registry.get_subcategories("water-infrastructure")
    assert len(subs) == 8
    filtered = registry.get_icons_by_subcategory("water-infrastructure", subs[0].id)
    assert len(filtered) > 0
    assert all(ic.category_id == "water-infrastructure" and ic.subcategory_id == subs[0].id for ic in filtered)

    with pytest.raises(GeoTagARError) as exc:
        registry.require("nonexistent/icon")
    assert exc.value.code == "ICON_NOT_FOUND"

    with pytest.raises(GeoTagARError) as dup_exc:
        registry.register(filtered[0])
    assert dup_exc.value.code == "INVALID_ICON"

    with pytest.raises(GeoTagARError) as bad_exc:
        registry.register(
            ARIconDefinition(
                id=" ",
                name="Bad",
                label="Bad",
                category_id="c",
                category_name="C",
                subcategory_id="s",
                subcategory_name="S",
            )
        )
    assert bad_exc.value.code == "INVALID_ICON"
