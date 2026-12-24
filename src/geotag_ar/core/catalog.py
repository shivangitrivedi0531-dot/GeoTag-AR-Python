from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from .errors import GeoTagARError
from .schemas import (
    ARCategoryDefinition,
    ARIconDefinition,
    ARSubcategoryDefinition,
)


class IconRegistry:
    """In-memory catalog mirroring `@geotag-ar/core` IconRegistry."""

    def __init__(
        self,
        icons: list[ARIconDefinition] | None = None,
        categories: list[ARCategoryDefinition] | None = None,
        *,
        icons_dir: Path | None = None,
        api_prefix: str = "/api/v1",
    ) -> None:
        self._icons: dict[str, ARIconDefinition] = {}
        self._categories: dict[str, tuple[str, dict[str, ARSubcategoryDefinition]]] = {}
        self._selected_id: str | None = None
        self._icons_dir = icons_dir
        self._api_prefix = api_prefix.rstrip("/")

        for cat in categories or []:
            self._ensure_category(cat.id, cat.name)
            for sub in cat.subcategories:
                self._ensure_subcategory(cat.id, cat.name, sub.id, sub.name)

        for icon in icons or []:
            self.register(icon)

        if icons:
            self._selected_id = icons[0].id

    @classmethod
    def from_json_file(
        cls,
        catalog_path: Path,
        *,
        icons_dir: Path | None = None,
        api_prefix: str = "/api/v1",
    ) -> IconRegistry:
        data = json.loads(catalog_path.read_text(encoding="utf-8"))
        categories = [ARCategoryDefinition.model_validate(c) for c in data.get("categories", [])]
        icons = [ARIconDefinition.model_validate(i) for i in data.get("icons", [])]
        resolved_icons_dir = icons_dir if icons_dir is not None else catalog_path.parent
        return cls(icons=icons, categories=categories, icons_dir=resolved_icons_dir, api_prefix=api_prefix)

    @property
    def icons_dir(self) -> Path | None:
        return self._icons_dir

    def _ensure_category(self, category_id: str, category_name: str) -> tuple[str, dict[str, ARSubcategoryDefinition]]:
        if category_id not in self._categories:
            self._categories[category_id] = (category_name, {})
        return self._categories[category_id]

    def _ensure_subcategory(
        self,
        category_id: str,
        category_name: str,
        subcategory_id: str,
        subcategory_name: str,
    ) -> None:
        _, subs = self._ensure_category(category_id, category_name)
        if subcategory_id not in subs:
            subs[subcategory_id] = ARSubcategoryDefinition(id=subcategory_id, name=subcategory_name)

    def register(self, icon: ARIconDefinition) -> None:
        icon_id = icon.id.strip()
        display_name = (icon.name or icon.label or "").strip()
        cat_id = icon.category_id.strip()
        cat_name = icon.category_name.strip()
        sub_id = icon.subcategory_id.strip()
        sub_name = icon.subcategory_name.strip()

        if not icon_id:
            raise GeoTagARError("INVALID_ICON", "Icon id must be a non-empty string.")
        if not display_name:
            raise GeoTagARError("INVALID_ICON", f"Icon '{icon_id}' must have a non-empty name.")
        if not cat_id or not cat_name or not sub_id or not sub_name:
            raise GeoTagARError(
                "INVALID_ICON",
                f"Icon '{icon_id}' must specify non-empty category_id, category_name, subcategory_id, and subcategory_name.",
                details={"icon_id": icon_id},
            )
        if icon_id in self._icons:
            raise GeoTagARError(
                "INVALID_ICON",
                f"Icon '{icon_id}' is already registered.",
                details={"icon_id": icon_id},
            )

        self._ensure_subcategory(cat_id, cat_name, sub_id, sub_name)
        encoded_id = quote(icon_id, safe="")
        marker_url = icon.marker_url or f"{self._api_prefix}/markers/{encoded_id}.png"
        raw_url = icon.raw_url or f"{self._api_prefix}/markers/{encoded_id}.png?variant=raw"

        self._icons[icon_id] = icon.model_copy(
            update={
                "id": icon_id,
                "name": display_name,
                "label": display_name,
                "category_id": cat_id,
                "category_name": cat_name,
                "subcategory_id": sub_id,
                "subcategory_name": sub_name,
                "marker_url": marker_url,
                "raw_url": raw_url,
            }
        )

    def list_icons(self) -> list[ARIconDefinition]:
        return list(self._icons.values())

    def get_categories(self) -> list[ARCategoryDefinition]:
        return [
            ARCategoryDefinition(id=cat_id, name=cat_name, subcategories=list(subs.values()))
            for cat_id, (cat_name, subs) in self._categories.items()
        ]

    def get_category(self, category_id: str) -> ARCategoryDefinition | None:
        entry = self._categories.get(category_id)
        if entry is None:
            return None
        cat_name, subs = entry
        return ARCategoryDefinition(id=category_id, name=cat_name, subcategories=list(subs.values()))

    def get_subcategories(self, category_id: str) -> list[ARSubcategoryDefinition]:
        entry = self._categories.get(category_id)
        return list(entry[1].values()) if entry else []

    def get_icons_by_category(self, category_id: str) -> list[ARIconDefinition]:
        return [ic for ic in self._icons.values() if ic.category_id == category_id]

    def get_icons_by_subcategory(self, category_id: str, subcategory_id: str) -> list[ARIconDefinition]:
        return [
            ic
            for ic in self._icons.values()
            if ic.category_id == category_id and ic.subcategory_id == subcategory_id
        ]

    def get(self, icon_id: str) -> ARIconDefinition | None:
        return self._icons.get(icon_id)

    def require(self, icon_id: str) -> ARIconDefinition:
        icon = self._icons.get(icon_id)
        if icon is None:
            raise GeoTagARError(
                "ICON_NOT_FOUND",
                f"Icon '{icon_id}' is not registered.",
                details={"icon_id": icon_id},
            )
        return icon

    def resolve_icon_path(self, icon_id: str) -> Path:
        icon = self.require(icon_id)
        if self._icons_dir is None or not icon.file:
            raise GeoTagARError(
                "INVALID_ICON",
                f"Icon '{icon_id}' does not have a backing image file.",
                details={"icon_id": icon_id},
            )
        base = self._icons_dir.resolve()
        full = (base / icon.file).resolve()
        if base not in full.parents:
            raise GeoTagARError("INVALID_ICON", f"Icon '{icon_id}' path escapes icons directory.")
        if not full.is_file():
            raise GeoTagARError(
                "ICON_NOT_FOUND",
                f"Image file for icon '{icon_id}' not found on disk.",
                details={"icon_id": icon_id, "file": icon.file},
            )
        return full

    def subcategory_count(self) -> int:
        return sum(len(subs) for _, subs in self._categories.values())

    def select(self, icon_id: str) -> ARIconDefinition:
        icon = self.require(icon_id)
        self._selected_id = icon.id
        return icon

    def get_selected_id(self) -> str | None:
        return self._selected_id

    def get_selected(self) -> ARIconDefinition | None:
        return self._icons.get(self._selected_id) if self._selected_id else None
