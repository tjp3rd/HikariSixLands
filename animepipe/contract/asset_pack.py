"""AssetPack: loader, sheet.json compiler, and 3-slot reference budget.

An AssetPack is a directory containing source slices and a compiled sheet.json:

    <pack_dir>/
        sheet.json
        angles/<name>.png
        expressions/<name>.png
        props/<name>.png
        deltas/<name>.png

sheet.json maps slot names to paths relative to the pack directory.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from animepipe.contract.validation_gate import load_schema

SHEET_FILENAME = "sheet.json"
SLOT_CATEGORIES = ("angles", "expressions", "props", "deltas")
IMAGE_EXTENSIONS = (".png", ".webp", ".jpg", ".jpeg")
REFERENCE_SLOT_BUDGET = 3  # 1 angle + 1 expression + 1 prop/delta


def _validate_sheet_doc(doc: Any, source: str) -> None:
    errors = sorted(Draft202012Validator(load_schema("asset_pack")).iter_errors(doc), key=lambda e: str(list(e.absolute_path)))
    if errors:
        msgs = "; ".join(f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors)
        raise ValueError(f"invalid AssetPack sheet {source}: {msgs}")


def compile_sheet(pack_dir: str | Path, pack_id: str | None = None, write: bool = True) -> dict[str, Any]:
    """Scan category folders and compile a deterministic sheet.json.

    Slot names are file stems; paths are POSIX-relative to pack_dir. Output is
    sorted so recompiling identical contents yields byte-identical JSON.
    """
    root = Path(pack_dir)
    if not root.is_dir():
        raise ValueError(f"AssetPack directory not found: {root}")
    sheet: dict[str, Any] = {"pack_id": pack_id or root.name}
    for category in SLOT_CATEGORIES:
        slots: dict[str, str] = {}
        folder = root / category
        if folder.is_dir():
            for f in sorted(folder.iterdir(), key=lambda p: p.name):
                if not f.is_file() or f.suffix.lower() not in IMAGE_EXTENSIONS:
                    continue
                if f.stem in slots:
                    raise ValueError(f"duplicate slot name {f.stem!r} in {folder}")
                slots[f.stem] = f.relative_to(root).as_posix()
        sheet[category] = slots
    _validate_sheet_doc(sheet, str(root))
    if write:
        (root / SHEET_FILENAME).write_text(json.dumps(sheet, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return sheet


@dataclass
class AssetPack:
    pack_dir: Path
    sheet: dict[str, Any] = field(default_factory=dict)

    @property
    def pack_id(self) -> str:
        return self.sheet["pack_id"]

    @classmethod
    def load(cls, pack_dir: str | Path, check_files: bool = True) -> "AssetPack":
        root = Path(pack_dir)
        sheet_path = root / SHEET_FILENAME
        if not sheet_path.is_file():
            raise ValueError(f"AssetPack sheet not found: {sheet_path} (run compile_sheet first)")
        try:
            doc = json.loads(sheet_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"AssetPack sheet is not valid JSON: {sheet_path}: {exc}") from exc
        _validate_sheet_doc(doc, str(sheet_path))
        pack = cls(pack_dir=root, sheet=doc)
        if check_files:
            missing = [
                f"{cat}/{name} -> {rel}"
                for cat in SLOT_CATEGORIES
                for name, rel in sorted(doc[cat].items())
                if not (root / rel).is_file()
            ]
            if missing:
                raise ValueError(f"AssetPack {doc['pack_id']} has missing files: " + ", ".join(missing))
        return pack

    def resolve(self, category: str, name: str) -> Path:
        if category not in SLOT_CATEGORIES:
            raise ValueError(f"unknown AssetPack category {category!r}")
        slots = self.sheet[category]
        if name not in slots:
            raise ValueError(f"AssetPack {self.pack_id}: no {category} slot named {name!r}")
        path = self.pack_dir / slots[name]
        if not path.is_file():
            raise ValueError(f"AssetPack {self.pack_id}: file missing for {category}/{name}: {path}")
        return path


def _as_names(value: Any, slot: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        if not all(isinstance(v, str) for v in value):
            raise ValueError(f"{slot} slot names must be strings")
        return list(value)
    raise ValueError(f"{slot} must be a string, a list of strings, or None")


def select_reference_slots(
    pack: AssetPack | str | Path,
    angle: str | list[str] | None,
    expression: str | list[str] | None,
    prop: str | list[str] | None = None,
) -> list[Path]:
    """Return at most 3 resolved reference image paths: 1 angle + 1 expression + 1 prop/delta.

    Raises ValueError if the request exceeds the 3-slot budget (more than one
    name in any slot, or more than 3 names total) or if a named file is missing.
    """
    if not isinstance(pack, AssetPack):
        pack = AssetPack.load(pack)

    angles = _as_names(angle, "angle")
    expressions = _as_names(expression, "expression")
    props = _as_names(prop, "prop")

    for slot, names in (("angle", angles), ("expression", expressions), ("prop/delta", props)):
        if len(names) > 1:
            raise ValueError(f"reference budget exceeded: {slot} slot allows 1 image, got {len(names)}")
    total = len(angles) + len(expressions) + len(props)
    if total > REFERENCE_SLOT_BUDGET:
        raise ValueError(f"reference budget exceeded: at most {REFERENCE_SLOT_BUDGET} references, got {total}")

    resolved: list[Path] = []
    for name in angles:
        resolved.append(pack.resolve("angles", name))
    for name in expressions:
        resolved.append(pack.resolve("expressions", name))
    for name in props:
        in_props = name in pack.sheet["props"]
        in_deltas = name in pack.sheet["deltas"]
        if in_props and in_deltas:
            raise ValueError(f"AssetPack {pack.pack_id}: prop/delta name {name!r} is ambiguous (exists in both)")
        if in_props:
            resolved.append(pack.resolve("props", name))
        elif in_deltas:
            resolved.append(pack.resolve("deltas", name))
        else:
            raise ValueError(f"AssetPack {pack.pack_id}: no prop or delta slot named {name!r}")
    return resolved
