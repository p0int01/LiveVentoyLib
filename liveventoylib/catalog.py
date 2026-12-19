"""Catalog loading, validation, and space calculations."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

GB = 1_000_000_000
GIB = 1 << 30
# Keep 10 percent of the chosen size free for Ventoy, the filesystem, and spare room.
BUDGET_PERCENT = 90


class CatalogError(ValueError):
    """The catalog file is missing data or contains bad data."""


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    summary: str


@dataclass(frozen=True)
class Iso:
    id: str
    name: str
    version: str
    category: str
    filename: str
    url: str
    size_bytes: int
    sha256: str
    description: str

    @property
    def label(self) -> str:
        return f"{self.name} {self.version}"


@dataclass(frozen=True)
class VentoyRelease:
    version: str
    url: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class Preset:
    size_gb: int
    label: str
    iso_ids: Tuple[str, ...]


def budget_bytes(size_gb: int) -> int:
    """Space available for ISO files for a given nominal USB size."""
    return size_gb * GB * BUDGET_PERCENT // 100


def drive_fits_size(drive_size_bytes: int, size_gb: int) -> bool:
    """A nominal size fits when the real drive has at least 90 percent of it."""
    return drive_size_bytes >= budget_bytes(size_gb)


def format_gb(size_bytes: int) -> str:
    return f"{size_bytes / GB:.2f} GB"


def format_gib(size_bytes: int) -> str:
    return f"{size_bytes / GIB:.1f} GiB"


class Catalog:
    def __init__(
        self,
        checked_on: str,
        ventoy: VentoyRelease,
        size_options_gb: Tuple[int, ...],
        categories: Tuple[Category, ...],
        isos: Tuple[Iso, ...],
        presets: Dict[int, Preset],
    ) -> None:
        self.checked_on = checked_on
        self.ventoy = ventoy
        self.size_options_gb = size_options_gb
        self.categories = categories
        self.isos = isos
        self.presets = presets
        self.categories_by_id = {c.id: c for c in categories}
        self.isos_by_id = {i.id: i for i in isos}

    def isos_in(self, category_id: str) -> List[Iso]:
        return [i for i in self.isos if i.category == category_id]

    def ordered(self, iso_ids: Iterable[str]) -> List[Iso]:
        wanted = set(iso_ids)
        return [i for i in self.isos if i.id in wanted]

    def preset(self, size_gb: int) -> Preset:
        return self.presets[size_gb]


def _require_str(obj: dict, key: str, where: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{where}: '{key}' must be a non-empty string")
    return value.strip()


def _require_int(obj: dict, key: str, where: str) -> int:
    value = obj.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise CatalogError(f"{where}: '{key}' must be a positive integer")
    return value


def _require_sha256(value: str, where: str) -> str:
    if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise CatalogError(f"{where}: SHA-256 must be 64 lowercase hex characters")
    return value


def load_catalog(path: Optional[Path] = None) -> Catalog:
    path = path or Path(__file__).with_name("catalog.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CatalogError(f"Cannot read catalog {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CatalogError(f"Catalog {path} is not valid JSON: {exc}") from exc

    if not isinstance(data, dict) or data.get("schema") != 1:
        raise CatalogError("Unsupported catalog format (expected schema 1)")

    checked_on = _require_str(data, "checked_on", "catalog")
    size_options = data.get("size_options_gb")
    if (
        not isinstance(size_options, list)
        or not size_options
        or any(not isinstance(v, int) or isinstance(v, bool) or v <= 0 for v in size_options)
        or size_options != sorted(set(size_options))
    ):
        raise CatalogError("catalog: 'size_options_gb' must be a sorted list of positive integers")
    size_options_t = tuple(size_options)

    ventoy_data = data.get("ventoy")
    if not isinstance(ventoy_data, dict):
        raise CatalogError("catalog: 'ventoy' must be an object")
    ventoy = VentoyRelease(
        version=_require_str(ventoy_data, "version", "ventoy"),
        url=_require_str(ventoy_data, "url", "ventoy"),
        sha256=_require_sha256(_require_str(ventoy_data, "sha256", "ventoy"), "ventoy"),
        size_bytes=_require_int(ventoy_data, "size_bytes", "ventoy"),
    )
    if not ventoy.url.startswith("https://"):
        raise CatalogError("ventoy: URL must use https")

    categories: List[Category] = []
    for index, raw in enumerate(data.get("categories", [])):
        where = f"categories[{index}]"
        if not isinstance(raw, dict):
            raise CatalogError(f"{where} must be an object")
        categories.append(
            Category(
                id=_require_str(raw, "id", where),
                name=_require_str(raw, "name", where),
                summary=_require_str(raw, "summary", where),
            )
        )
    if not categories:
        raise CatalogError("catalog: at least one category is required")
    category_ids = [c.id for c in categories]
    if len(category_ids) != len(set(category_ids)):
        raise CatalogError("catalog: category ids must be unique")

    isos: List[Iso] = []
    for index, raw in enumerate(data.get("isos", [])):
        where = f"isos[{index}]"
        if not isinstance(raw, dict):
            raise CatalogError(f"{where} must be an object")
        filename = _require_str(raw, "filename", where)
        if Path(filename).name != filename or not filename.lower().endswith(".iso"):
            raise CatalogError(f"{where}: filename must be a plain .iso file name")
        url = _require_str(raw, "url", where)
        if not url.startswith("https://"):
            raise CatalogError(f"{where}: URL must use https")
        iso = Iso(
            id=_require_str(raw, "id", where),
            name=_require_str(raw, "name", where),
            version=_require_str(raw, "version", where),
            category=_require_str(raw, "category", where),
            filename=filename,
            url=url,
            size_bytes=_require_int(raw, "size_bytes", where),
            sha256=_require_sha256(_require_str(raw, "sha256", where), where),
            description=_require_str(raw, "description", where),
        )
        if iso.category not in category_ids:
            raise CatalogError(f"{where}: unknown category '{iso.category}'")
        isos.append(iso)
    if not isos:
        raise CatalogError("catalog: at least one ISO is required")
    iso_ids = [i.id for i in isos]
    if len(iso_ids) != len(set(iso_ids)):
        raise CatalogError("catalog: ISO ids must be unique")
    filenames = [i.filename.lower() for i in isos]
    if len(filenames) != len(set(filenames)):
        raise CatalogError("catalog: ISO filenames must be unique")

    raw_presets = data.get("presets")
    if not isinstance(raw_presets, dict):
        raise CatalogError("catalog: 'presets' must be an object")
    presets: Dict[int, Preset] = {}
    by_id = {i.id: i for i in isos}
    for size_gb in size_options_t:
        raw = raw_presets.get(str(size_gb))
        where = f"presets[{size_gb}]"
        if not isinstance(raw, dict):
            raise CatalogError(f"{where} is required for every size option")
        label = _require_str(raw, "label", where)
        ids = raw.get("isos")
        if (
            not isinstance(ids, list)
            or not ids
            or any(not isinstance(v, str) for v in ids)
            or len(ids) != len(set(ids))
        ):
            raise CatalogError(f"{where}: 'isos' must be a non-empty list of unique ids")
        for iso_id in ids:
            if iso_id not in by_id:
                raise CatalogError(f"{where}: unknown ISO id '{iso_id}'")
        total = sum(by_id[i].size_bytes for i in ids)
        if total > budget_bytes(size_gb):
            raise CatalogError(
                f"{where}: preset uses {format_gb(total)}, over the "
                f"{format_gb(budget_bytes(size_gb))} budget"
            )
        presets[size_gb] = Preset(size_gb=size_gb, label=label, iso_ids=tuple(ids))

    return Catalog(
        checked_on=checked_on,
        ventoy=ventoy,
        size_options_gb=size_options_t,
        categories=tuple(categories),
        isos=tuple(isos),
        presets=presets,
    )


def selection_total(catalog: Catalog, iso_ids: Iterable[str]) -> int:
    return sum(catalog.isos_by_id[i].size_bytes for i in iso_ids)


def try_add_iso(catalog: Catalog, selected: set, iso_id: str, budget: int) -> Tuple[bool, str]:
    """Add one ISO when it fits. Return (changed, message)."""
    iso = catalog.isos_by_id[iso_id]
    if iso_id in selected:
        selected.remove(iso_id)
        return True, f"Removed {iso.label}."
    total = selection_total(catalog, selected)
    if total + iso.size_bytes > budget:
        free = max(0, budget - total)
        return False, (
            f"Cannot add {iso.label}: it needs {format_gb(iso.size_bytes)}, "
            f"but only {format_gb(free)} is free in this plan."
        )
    selected.add(iso_id)
    return True, f"Added {iso.label}."


def try_toggle_category(
    catalog: Catalog, selected: set, category_id: str, budget: int
) -> Tuple[bool, str]:
    """Toggle a whole category. Return (changed, message)."""
    members = catalog.isos_in(category_id)
    category = catalog.categories_by_id[category_id]
    if members and all(i.id in selected for i in members):
        for iso in members:
            selected.discard(iso.id)
        return True, f"Removed all {len(members)} systems in {category.name}."

    added: List[str] = []
    skipped: List[str] = []
    for iso in members:
        if iso.id in selected:
            continue
        changed, _ = try_add_iso(catalog, selected, iso.id, budget)
        if changed:
            added.append(iso.name)
        else:
            skipped.append(iso.name)
    if not added and skipped:
        return False, f"No system in {category.name} fits in the free space."
    message = f"Added {len(added)} system(s) in {category.name}."
    if skipped:
        message += " No room for: " + ", ".join(skipped) + "."
    return True, message


def select_all_that_fit(catalog: Catalog, budget: int) -> set:
    """Greedy selection in catalog order. Stays inside the budget."""
    selected: set = set()
    total = 0
    for iso in catalog.isos:
        if total + iso.size_bytes <= budget:
            selected.add(iso.id)
            total += iso.size_bytes
    return selected
