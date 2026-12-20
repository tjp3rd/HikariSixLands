"""CastSheet: pure-data continuity sheet contract for characters, props and locations.

A CastSheet lists the reusable visual entities of a production (character, prop
and location entries) so every shot can refer to them by a stable entry_id and
resolve the same reference assets. The module stores only caller-supplied
identifiers and asset references; it contains no story content.

Guarantees:
- deterministic ordering: entries are stored sorted by kind
  (character, prop, location) and then by entry_id;
- unique entry_id values and unique aliases (an alias may not equal any
  entry_id or another entry's alias), so resolve_shot_cast is unambiguous;
- asset references are relative POSIX paths (no absolute paths, no '..', no
  backslashes), so the JSON is portable;
- deterministic JSON via cast_sheet_to_json (sorted keys, fixed indent).

The sheet is a plain dict (JSON-serialisable). No schema file is added here;
the schema directory is reserved for the integration pass.

Standard library only; offline, $0.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Mapping

CAST_SHEET_VERSION = "1.0"
ENTRY_KINDS: tuple[str, ...] = ("character", "prop", "location")
_KIND_RANK = {kind: idx for idx, kind in enumerate(ENTRY_KINDS)}
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_TOP_KEYS = frozenset({"sheet_version", "sheet_id", "entries", "counts"})
_ENTRY_KEYS = frozenset({
    "entry_id", "kind", "label", "asset_pack_path", "reference_paths",
    "variants", "default_variant", "aliases", "tags",
})

__all__ = [
    "CAST_SHEET_VERSION",
    "ENTRY_KINDS",
    "CastEntry",
    "CastSheet",
    "CastSheetError",
    "CastSheetValidationResult",
    "build_cast_sheet",
    "cast_sheet_to_json",
    "resolve_shot_cast",
    "validate_cast_sheet",
]


class CastSheetError(ValueError):
    """Raised when a CastSheet cannot be built or a shot's cast cannot be resolved."""


def _path_problem(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return "must be a non-empty string"
    if "\x00" in value:
        return "must not contain NUL"
    if "\\" in value:
        return "must use POSIX '/' separators"
    if PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute() or value.startswith("~"):
        return "must be a relative path"
    if ".." in PurePosixPath(value).parts:
        return "must not contain '..'"
    return None


def _str_list(value: Any) -> list[Any] | None:
    if isinstance(value, (list, tuple)):
        return list(value)
    return None


def _str_list_problem(value: Any, *, ids: bool) -> str | None:
    items = _str_list(value)
    if items is None:
        return "must be a list of strings"
    for item in items:
        if not isinstance(item, str) or not item:
            return "must contain only non-empty strings"
        if ids and not _ID_RE.match(item):
            return f"must contain only ids matching {_ID_RE.pattern}"
    if len(set(items)) != len(items):
        return "must not contain duplicates"
    return None


def _sorted_strs(value: Any) -> Any:
    items = _str_list(value)
    if items is None:
        return value
    if all(isinstance(v, str) for v in items):
        return sorted(items)
    return items


@dataclass(frozen=True)
class CastEntry:
    """One continuity entry: a character, prop or location and its reference assets."""

    entry_id: str
    kind: str
    label: str | None = None
    asset_pack_path: str | None = None
    reference_paths: tuple[str, ...] | list[str] = ()
    variants: tuple[str, ...] | list[str] = ()
    default_variant: str | None = None
    aliases: tuple[str, ...] | list[str] = ()
    tags: tuple[str, ...] | list[str] = ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"entry_id": self.entry_id, "kind": self.kind}
        if self.label is not None:
            out["label"] = self.label
        if self.asset_pack_path is not None:
            out["asset_pack_path"] = self.asset_pack_path
        for key in ("reference_paths", "variants"):
            items = _str_list(getattr(self, key))
            if items:
                out[key] = items
            elif items is None:
                out[key] = getattr(self, key)
        if self.default_variant is not None:
            out["default_variant"] = self.default_variant
        for key in ("aliases", "tags"):
            items = _str_list(getattr(self, key))
            if items:
                out[key] = _sorted_strs(items)
            elif items is None:
                out[key] = getattr(self, key)
        return out

    @classmethod
    def from_obj(cls, obj: Any) -> "CastEntry":
        """Coerce a CastEntry or a mapping into a CastEntry (raises CastSheetError)."""
        if isinstance(obj, cls):
            return obj
        if not isinstance(obj, Mapping):
            raise CastSheetError(f"entry must be a CastEntry or mapping, got {type(obj).__name__}")
        if not all(isinstance(k, str) for k in obj):
            raise CastSheetError("entry keys must be strings")
        unknown = sorted(set(obj) - _ENTRY_KEYS)
        if unknown:
            raise CastSheetError(f"entry has unknown keys: {', '.join(unknown)}")
        for key in ("entry_id", "kind"):
            if key not in obj:
                raise CastSheetError(f"entry missing required key {key!r}")
        return cls(
            entry_id=obj["entry_id"],
            kind=obj["kind"],
            label=obj.get("label"),
            asset_pack_path=obj.get("asset_pack_path"),
            reference_paths=obj.get("reference_paths", []),
            variants=obj.get("variants", []),
            default_variant=obj.get("default_variant"),
            aliases=obj.get("aliases", []),
            tags=obj.get("tags", []),
        )


@dataclass
class CastSheet:
    """Typed view of a CastSheet dict."""

    sheet_id: str
    entries: list[CastEntry] = field(default_factory=list)
    sheet_version: str = CAST_SHEET_VERSION

    def to_dict(self) -> dict[str, Any]:
        counts = {kind: 0 for kind in ENTRY_KINDS}
        for entry in self.entries:
            if isinstance(entry.kind, str) and entry.kind in counts:
                counts[entry.kind] += 1
        return {
            "sheet_version": self.sheet_version,
            "sheet_id": self.sheet_id,
            "entries": [e.to_dict() for e in self.entries],
            "counts": counts,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CastSheet":
        if not isinstance(data, Mapping):
            raise CastSheetError(f"cast sheet must be a mapping, got {type(data).__name__}")
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise CastSheetError("entries must be a list")
        return cls(
            sheet_id=data.get("sheet_id", ""),
            entries=[CastEntry.from_obj(e) for e in entries],
            sheet_version=data.get("sheet_version", CAST_SHEET_VERSION),
        )


@dataclass
class CastSheetValidationResult:
    """Outcome of validating one CastSheet."""

    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    duplicate_entry_ids: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "duplicate_entry_ids": list(self.duplicate_entry_ids),
            "counts": dict(self.counts),
        }


def _entry_errors(entry: CastEntry, label: str) -> list[str]:
    errs: list[str] = []
    if not isinstance(entry.entry_id, str) or not _ID_RE.match(entry.entry_id):
        errs.append(f"{label}: entry_id must match {_ID_RE.pattern}")
    if not isinstance(entry.kind, str) or entry.kind not in ENTRY_KINDS:
        errs.append(f"{label}: kind must be one of {', '.join(ENTRY_KINDS)}")
    if entry.label is not None and (not isinstance(entry.label, str) or not entry.label.strip()):
        errs.append(f"{label}: label must be a non-empty string")
    if entry.asset_pack_path is not None:
        problem = _path_problem(entry.asset_pack_path)
        if problem:
            errs.append(f"{label}: asset_pack_path {problem}")
    problem = _str_list_problem(entry.reference_paths, ids=False)
    if problem:
        errs.append(f"{label}: reference_paths {problem}")
    else:
        for idx, ref in enumerate(_str_list(entry.reference_paths) or []):
            ref_problem = _path_problem(ref)
            if ref_problem:
                errs.append(f"{label}: reference_paths[{idx}] {ref_problem}")
    variants_problem = _str_list_problem(entry.variants, ids=True)
    if variants_problem:
        errs.append(f"{label}: variants {variants_problem}")
    if entry.default_variant is not None:
        if not isinstance(entry.default_variant, str) or not _ID_RE.match(entry.default_variant):
            errs.append(f"{label}: default_variant must match {_ID_RE.pattern}")
        elif not variants_problem and entry.default_variant not in (_str_list(entry.variants) or []):
            errs.append(f"{label}: default_variant {entry.default_variant!r} is not listed in variants")
    aliases_problem = _str_list_problem(entry.aliases, ids=True)
    if aliases_problem:
        errs.append(f"{label}: aliases {aliases_problem}")
    elif isinstance(entry.entry_id, str) and entry.entry_id in (_str_list(entry.aliases) or []):
        errs.append(f"{label}: aliases must not repeat the entry's own entry_id")
    tags_problem = _str_list_problem(entry.tags, ids=False)
    if tags_problem:
        errs.append(f"{label}: tags {tags_problem}")
    return errs


def _sorted_entries(entries: list[CastEntry]) -> list[CastEntry]:
    def key(e: CastEntry) -> tuple[int, str]:
        rank = _KIND_RANK.get(e.kind, len(ENTRY_KINDS)) if isinstance(e.kind, str) else len(ENTRY_KINDS)
        return (rank, str(e.entry_id))

    return sorted(entries, key=key)


def _normalise(entry: CastEntry) -> CastEntry:
    return CastEntry(
        entry_id=entry.entry_id,
        kind=entry.kind,
        label=entry.label,
        asset_pack_path=entry.asset_pack_path,
        reference_paths=list(_str_list(entry.reference_paths) or []),
        variants=list(_str_list(entry.variants) or []),
        default_variant=entry.default_variant,
        aliases=sorted(_str_list(entry.aliases) or []),
        tags=sorted(_str_list(entry.tags) or []),
    )


def _alias_conflicts(entries: Iterable[CastEntry]) -> list[str]:
    owners: dict[str, list[str]] = {}
    ids: set[str] = set()
    items = list(entries)
    for e in items:
        if isinstance(e.entry_id, str):
            ids.add(e.entry_id)
    for e in items:
        for alias in _str_list(e.aliases) or []:
            if isinstance(alias, str) and alias != e.entry_id:
                owners.setdefault(alias, []).append(str(e.entry_id))
    conflicts: list[str] = []
    for alias in sorted(owners):
        holders = owners[alias]
        if alias in ids:
            conflicts.append(f"alias {alias!r} collides with an entry_id")
        elif len(holders) > 1:
            conflicts.append(f"alias {alias!r} is used by several entries: {', '.join(sorted(holders))}")
    return conflicts


def _duplicates(ids: Iterable[Any]) -> list[str]:
    seen: set[str] = set()
    dups: list[str] = []
    for i in ids:
        if not isinstance(i, str):
            continue
        if i in seen and i not in dups:
            dups.append(i)
        seen.add(i)
    return dups


def _coerce_entries(entries: Any) -> list[CastEntry]:
    if isinstance(entries, (str, bytes, Mapping)) or not isinstance(entries, Iterable):
        raise CastSheetError("entries must be a list of CastEntry or mappings")
    return [CastEntry.from_obj(e) for e in entries]


def build_cast_sheet(sheet_id: str, entries: Iterable[CastEntry | Mapping[str, Any]]) -> dict[str, Any]:
    """Build a validated CastSheet dict with deterministic entry order.

    Raises CastSheetError on invalid ids, kinds, unsafe paths, duplicate entry ids,
    or alias conflicts.
    """
    refs = _coerce_entries(entries)
    if not refs:
        raise CastSheetError("entries must contain at least one entry")
    problems: list[str] = []
    if not isinstance(sheet_id, str) or not _ID_RE.match(sheet_id):
        problems.append(f"sheet_id must match {_ID_RE.pattern}")
    for idx, ref in enumerate(refs):
        problems.extend(_entry_errors(ref, f"entries[{idx}]"))
    dups = _duplicates(r.entry_id for r in refs)
    if dups:
        problems.append(f"duplicate entry_id values: {', '.join(dups)}")
    if not problems:
        problems.extend(_alias_conflicts(refs))
    if problems:
        raise CastSheetError("; ".join(problems))
    ordered = [_normalise(e) for e in _sorted_entries(refs)]
    sheet = CastSheet(sheet_id=sheet_id, entries=ordered).to_dict()
    result = validate_cast_sheet(sheet)
    if not result.passed:
        raise CastSheetError("; ".join(result.errors))
    return sheet


def validate_cast_sheet(sheet: Any) -> CastSheetValidationResult:
    """Validate a CastSheet dict (or CastSheet) and report all problems found."""
    if isinstance(sheet, CastSheet):
        sheet = sheet.to_dict()
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(sheet, Mapping):
        return CastSheetValidationResult(False, [f"cast sheet must be a mapping, got {type(sheet).__name__}"])
    if not all(isinstance(k, str) for k in sheet):
        return CastSheetValidationResult(False, ["cast sheet keys must be strings"])
    unknown = sorted(set(sheet) - _TOP_KEYS)
    if unknown:
        errors.append(f"unknown keys: {', '.join(unknown)}")
    if sheet.get("sheet_version", CAST_SHEET_VERSION) != CAST_SHEET_VERSION:
        errors.append(f"sheet_version must be {CAST_SHEET_VERSION!r}")
    sheet_id = sheet.get("sheet_id")
    if not isinstance(sheet_id, str) or not _ID_RE.match(sheet_id):
        errors.append(f"sheet_id must match {_ID_RE.pattern}")

    dups: list[str] = []
    counts = {kind: 0 for kind in ENTRY_KINDS}
    entries = sheet.get("entries")
    if not isinstance(entries, list) or not entries:
        errors.append("entries must be a non-empty list")
    else:
        parsed: list[CastEntry] = []
        all_ok = True
        for idx, item in enumerate(entries):
            try:
                entry = CastEntry.from_obj(item)
            except CastSheetError as exc:
                errors.append(f"entries[{idx}]: {exc}")
                all_ok = False
                continue
            entry_errs = _entry_errors(entry, f"entries[{idx}]")
            errors.extend(entry_errs)
            if entry_errs:
                all_ok = False
            if isinstance(entry.kind, str) and entry.kind in counts:
                counts[entry.kind] += 1
            parsed.append(entry)
        dups = _duplicates(e.entry_id for e in parsed)
        if dups:
            errors.append(f"duplicate entry_id values: {', '.join(dups)}")
        if all_ok:
            errors.extend(_alias_conflicts(parsed))
        if all_ok and len(parsed) == len(entries):
            if [str(e.entry_id) for e in parsed] != [str(e.entry_id) for e in _sorted_entries(parsed)]:
                warnings.append(
                    "entries are not stored in canonical kind/entry_id order; rebuild for deterministic order"
                )
            if "counts" in sheet and sheet["counts"] != counts:
                errors.append(f"counts {sheet['counts']!r} does not match entries {counts}")
    return CastSheetValidationResult(not errors, errors, warnings, dups, counts)


def _require_valid_sheet(sheet: Any) -> dict[str, Any]:
    if isinstance(sheet, CastSheet):
        sheet = sheet.to_dict()
    result = validate_cast_sheet(sheet)
    if not result.passed:
        raise CastSheetError("invalid cast sheet: " + "; ".join(result.errors))
    return dict(sheet)


def _shot_items(shot: Any) -> tuple[str | None, list[Any], str | None]:
    if isinstance(shot, Mapping):
        shot_id = shot.get("shot_id")
        if shot_id is not None and not isinstance(shot_id, str):
            raise CastSheetError("shot_id must be a string")
        location = shot.get("location")
        if location is not None and (not isinstance(location, str) or not location):
            raise CastSheetError("shot location must be a non-empty entry_id or alias string")
        cast = shot.get("cast", [])
        if isinstance(cast, (str, bytes, Mapping)) or not isinstance(cast, (list, tuple)):
            raise CastSheetError("shot cast must be a list of entry ids or mappings")
        return shot_id, list(cast), location
    if isinstance(shot, (list, tuple)):
        return None, list(shot), None
    raise CastSheetError("shot must be a mapping or a list of cast references")


def resolve_shot_cast(sheet: Any, shot: Any, *, strict: bool = True) -> dict[str, Any]:
    """Resolve a shot's cast references against a CastSheet.

    shot is either a list of references or a mapping with optional shot_id,
    optional location (entry_id or alias) and cast (list of references). Each
    reference is an entry_id/alias string, or a mapping
    {"entry_id": <id or alias>, "variant": <variant id>}.

    Returns a deterministic dict with resolved entries (canonical ids, kind,
    chosen variant, asset references), unresolved references and warnings.
    With strict=True (default) any unresolved reference or unknown variant
    raises CastSheetError.
    """
    doc = _require_valid_sheet(sheet)
    shot_id, items, location = _shot_items(shot)

    by_id: dict[str, dict[str, Any]] = {}
    alias_to_id: dict[str, str] = {}
    for entry in doc["entries"]:
        by_id[entry["entry_id"]] = entry
        for alias in entry.get("aliases", []):
            alias_to_id[alias] = entry["entry_id"]

    unresolved: list[str] = []
    warnings: list[str] = []
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()

    def lookup(ref: str) -> dict[str, Any] | None:
        if ref in by_id:
            return by_id[ref]
        target = alias_to_id.get(ref)
        return by_id.get(target) if target is not None else None

    def add(entry: dict[str, Any], variant: Any, label: str, expect_location: bool) -> None:
        entry_id = entry["entry_id"]
        variants = list(entry.get("variants", []))
        if variant is None:
            variant = entry.get("default_variant")
        elif not isinstance(variant, str) or variant not in variants:
            unresolved.append(f"{label}: unknown variant {variant!r} for {entry_id!r}")
            return
        if expect_location and entry["kind"] != "location":
            unresolved.append(f"{label}: {entry_id!r} is a {entry['kind']}, not a location")
            return
        if entry_id in seen:
            warnings.append(f"{label}: {entry_id!r} listed more than once; kept first occurrence")
            return
        seen.add(entry_id)
        resolved.append({
            "entry_id": entry_id,
            "kind": entry["kind"],
            "variant": variant,
            "asset_pack_path": entry.get("asset_pack_path"),
            "reference_paths": list(entry.get("reference_paths", [])),
        })

    requests: list[tuple[str, Any, bool]] = []
    if location is not None:
        requests.append((location, None, True))
    for idx, raw in enumerate(items):
        if isinstance(raw, str):
            if not raw:
                raise CastSheetError(f"cast[{idx}]: reference must be a non-empty string")
            requests.append((raw, None, False))
        elif isinstance(raw, Mapping):
            extra = sorted(str(k) for k in set(raw) - {"entry_id", "variant"})
            if extra:
                raise CastSheetError(f"cast[{idx}] has unknown keys: {', '.join(extra)}")
            ref = raw.get("entry_id")
            if not isinstance(ref, str) or not ref:
                raise CastSheetError(f"cast[{idx}].entry_id must be a non-empty string")
            requests.append((ref, raw.get("variant"), False))
        else:
            raise CastSheetError(f"cast[{idx}] must be a string or mapping")

    cast_idx = 0
    for ref, variant, is_location in requests:
        if is_location:
            label = "location"
        else:
            label = f"cast[{cast_idx}]"
            cast_idx += 1
        entry = lookup(ref)
        if entry is None:
            unresolved.append(f"{label}: unknown cast reference {ref!r}")
            continue
        add(entry, variant, label, is_location)

    if strict and unresolved:
        raise CastSheetError("unresolved shot cast: " + "; ".join(unresolved))

    out: dict[str, Any] = {"sheet_id": doc["sheet_id"]}
    if shot_id is not None:
        out["shot_id"] = shot_id
    out["resolved"] = resolved
    out["by_kind"] = {kind: [r["entry_id"] for r in resolved if r["kind"] == kind] for kind in ENTRY_KINDS}
    out["unresolved"] = unresolved
    out["warnings"] = warnings
    return out


def cast_sheet_to_json(sheet: Any) -> str:
    """Serialise a valid CastSheet to deterministic, portable JSON text (trailing newline)."""
    doc = _require_valid_sheet(sheet)
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
