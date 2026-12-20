"""Reproducible SHA-256 snapshot inventory and drift comparator.

build_snapshot_inventory(root) walks a directory tree (or records a single
regular file) and returns a SnapshotInventory listing every regular file by
its root-relative POSIX path, together with its SHA-256 digest and byte size.
Entries are sorted by path, symlinks are refused, and no absolute path, host
path, timestamp or permission bit is recorded, so two copies of the same tree
built at different locations or times produce identical inventories. The
inventory_sha256 field is the SHA-256 of the canonical JSON of the sorted
entries and acts as a single fingerprint of the whole tree.

compare_snapshot_inventories(baseline, current) compares two inventories and
returns a SnapshotDiffReport listing added, removed, changed and unchanged
paths, each sorted. Inputs may be SnapshotInventory objects, mappings in the
inventory dict form (as produced by SnapshotInventory.to_dict()), or paths to
JSON inventory files written with write_snapshot_inventory().

Optional write_snapshot_inventory() / load_snapshot_inventory() helpers store
and read inventories as deterministic JSON (sorted keys, 2-space indent,
trailing newline, UTF-8).

Standard library only, offline, deterministic, and free of network access.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

INVENTORY_FORMAT = "animepipe-snapshot-inventory"
INVENTORY_VERSION = 1
_CHUNK = 1 << 20
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

__all__ = [
    "SnapshotDiffReport",
    "SnapshotInventory",
    "build_snapshot_inventory",
    "compare_snapshot_inventories",
    "load_snapshot_inventory",
    "write_snapshot_inventory",
]


class SnapshotVerifyError(ValueError):
    """Raised when a snapshot root, path, or inventory document is invalid."""


@dataclass(frozen=True)
class SnapshotInventory:
    """Sorted file inventory. Every path is a root-relative POSIX path."""

    files: tuple[dict[str, Any], ...]
    total_bytes: int
    inventory_sha256: str

    @property
    def file_count(self) -> int:
        return len(self.files)

    def paths(self) -> tuple[str, ...]:
        return tuple(str(f["path"]) for f in self.files)

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_count": len(self.files),
            "files": [dict(f) for f in self.files],
            "format": INVENTORY_FORMAT,
            "inventory_sha256": self.inventory_sha256,
            "total_bytes": self.total_bytes,
            "version": INVENTORY_VERSION,
        }


@dataclass(frozen=True)
class SnapshotDiffReport:
    """Drift between a baseline and a current inventory. All path lists are sorted."""

    baseline_inventory_sha256: str
    current_inventory_sha256: str
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[dict[str, Any], ...]
    unchanged: tuple[str, ...]

    @property
    def drifted(self) -> bool:
        return bool(self.added or self.removed or self.changed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "added": list(self.added),
            "baseline_inventory_sha256": self.baseline_inventory_sha256,
            "changed": [dict(c) for c in self.changed],
            "changed_count": len(self.changed),
            "current_inventory_sha256": self.current_inventory_sha256,
            "drifted": self.drifted,
            "removed": list(self.removed),
            "unchanged": list(self.unchanged),
            "unchanged_count": len(self.unchanged),
        }


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_entries(files: Iterable[Mapping[str, Any]]) -> bytes:
    entries = [
        {"path": f["path"], "sha256": f["sha256"], "size_bytes": f["size_bytes"]} for f in files
    ]
    text = json.dumps(entries, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")


def _inventory_digest(files: Iterable[Mapping[str, Any]]) -> str:
    return hashlib.sha256(_canonical_entries(files)).hexdigest()


def _portable_rel(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise SnapshotVerifyError(f"{what} must be a non-empty string")
    if "\x00" in value:
        raise SnapshotVerifyError(f"{what} must not contain NUL")
    if "\\" in value:
        raise SnapshotVerifyError(f"{what} must use '/' separators: {value!r}")
    if (
        value.startswith("/")
        or value.startswith("~")
        or _DRIVE_RE.match(value)
        or PureWindowsPath(value).is_absolute()
    ):
        raise SnapshotVerifyError(f"{what} must be a relative path: {value!r}")
    parts = PurePosixPath(value).parts
    if not parts or any(p in ("", ".", "..") for p in parts) or "/".join(parts) != value:
        raise SnapshotVerifyError(f"{what} must be a normalized relative POSIX path: {value!r}")
    return value


def _name_set(values: Iterable[str] | None, what: str) -> frozenset[str]:
    if values is None:
        return frozenset()
    if isinstance(values, (str, bytes)):
        raise SnapshotVerifyError(f"{what} must be an iterable of names, not a string")
    out: set[str] = set()
    for v in values:
        if not isinstance(v, str) or not v or "/" in v or "\\" in v:
            raise SnapshotVerifyError(f"{what} entries must be plain names: {v!r}")
        out.add(v)
    return frozenset(out)


def _suffix_set(values: Iterable[str] | None) -> frozenset[str]:
    if values is None:
        return frozenset()
    if isinstance(values, (str, bytes)):
        raise SnapshotVerifyError("exclude_suffixes must be an iterable of suffixes, not a string")
    out: set[str] = set()
    for v in values:
        if not isinstance(v, str) or not v.startswith(".") or len(v) < 2 or "/" in v:
            raise SnapshotVerifyError(f"exclude_suffixes entries must look like '.ext': {v!r}")
        out.add(v)
    return frozenset(out)


def _make_inventory(files: list[dict[str, Any]]) -> SnapshotInventory:
    files = sorted(files, key=lambda f: str(f["path"]))
    entries = tuple(files)
    return SnapshotInventory(
        files=entries,
        total_bytes=sum(int(f["size_bytes"]) for f in entries),
        inventory_sha256=_inventory_digest(entries),
    )


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #
def build_snapshot_inventory(
    root: str | Path,
    *,
    exclude_dir_names: Iterable[str] | None = None,
    exclude_suffixes: Iterable[str] | None = None,
) -> SnapshotInventory:
    """Build a deterministic SHA-256 inventory of the regular files under root.

    root may be a directory (walked recursively) or a single regular file (then
    the inventory holds one entry named by the file name). Directories named in
    exclude_dir_names are skipped entirely, and files whose name ends with any
    suffix in exclude_suffixes are skipped. Symlinks and non-regular files are
    refused with SnapshotVerifyError.
    """
    skip_dirs = _name_set(exclude_dir_names, "exclude_dir_names")
    skip_suffixes = _suffix_set(exclude_suffixes)
    base = Path(root)
    if base.is_symlink():
        raise SnapshotVerifyError(f"refusing symlink snapshot root: {base.name!r}")
    found: list[dict[str, Any]] = []
    if base.is_file():
        if not any(base.name.endswith(s) for s in skip_suffixes):
            found.append(
                {"path": base.name, "sha256": _sha256_file(base), "size_bytes": base.stat().st_size}
            )
        return _make_inventory(found)
    if not base.exists():
        raise SnapshotVerifyError(f"snapshot root does not exist: {base.name!r}")
    if not base.is_dir():
        raise SnapshotVerifyError(f"snapshot root is not a regular file or directory: {base.name!r}")

    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if Path(dirpath, d).is_symlink():
                rel = Path(dirpath, d).relative_to(base).as_posix()
                raise SnapshotVerifyError(f"refusing symlink directory in snapshot: {rel!r}")
            if d not in skip_dirs:
                kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            p = Path(dirpath, name)
            rel = p.relative_to(base).as_posix()
            if p.is_symlink():
                raise SnapshotVerifyError(f"refusing symlink in snapshot: {rel!r}")
            if not p.is_file():
                raise SnapshotVerifyError(f"snapshot entry is not a regular file: {rel!r}")
            if any(name.endswith(s) for s in skip_suffixes):
                continue
            _portable_rel(rel, "snapshot path")
            found.append({"path": rel, "sha256": _sha256_file(p), "size_bytes": p.stat().st_size})
    return _make_inventory(found)


# --------------------------------------------------------------------------- #
# Serialize / load
# --------------------------------------------------------------------------- #
def refuse_symlink_ancestors(path: str | Path, what: str = "output path") -> None:
    """Refuse path, or any existing ancestor directory of path, that is a symlink.

    The path is inspected lexically (made absolute without resolving) and every
    component from the filesystem root down to the path itself is checked with
    is_symlink() before any resolve(), so a write can never pass through a
    symlinked parent directory. Paths containing ".." are refused because a
    lexical walk cannot see through them.
    """
    p = Path(path)
    if ".." in p.parts:
        raise SnapshotVerifyError(f"{what} must not contain '..' components: {p.name!r}")
    absolute = p if p.is_absolute() else Path.cwd() / p
    parts = absolute.parts
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        if current.is_symlink():
            if current == absolute:
                raise SnapshotVerifyError(
                    f"refusing to write inventory through a symlink: {current.name!r}"
                )
            raise SnapshotVerifyError(
                f"refusing to write inventory through a symlinked parent directory: {current.name!r}"
            )


def write_snapshot_inventory(inventory: SnapshotInventory, out_path: str | Path) -> Path:
    """Write inventory as deterministic UTF-8 JSON and return the output path.

    The output path and every ancestor directory are checked for symlinks
    before any directory is created or file is written.
    """
    inv = _coerce_inventory(inventory)
    target = Path(out_path)
    refuse_symlink_ancestors(target, "inventory output path")
    text = json.dumps(inv.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    return target


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _from_mapping(doc: Mapping[str, Any]) -> SnapshotInventory:
    fmt = doc.get("format", INVENTORY_FORMAT)
    if fmt != INVENTORY_FORMAT:
        raise SnapshotVerifyError(f"unsupported inventory format: {fmt!r}")
    version = doc.get("version", INVENTORY_VERSION)
    if version != INVENTORY_VERSION:
        raise SnapshotVerifyError(f"unsupported inventory version: {version!r}")
    raw_files = doc.get("files")
    if not isinstance(raw_files, list):
        raise SnapshotVerifyError("inventory 'files' must be a list")
    files: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, item in enumerate(raw_files):
        if not isinstance(item, Mapping):
            raise SnapshotVerifyError(f"inventory files[{i}] must be an object")
        rel = _portable_rel(item.get("path"), f"inventory files[{i}].path")
        digest = item.get("sha256")
        if not isinstance(digest, str) or not _SHA256_RE.match(digest):
            raise SnapshotVerifyError(f"inventory files[{i}].sha256 must be 64 lowercase hex chars")
        size = item.get("size_bytes")
        if not _is_int(size) or size < 0:
            raise SnapshotVerifyError(f"inventory files[{i}].size_bytes must be a non-negative integer")
        if rel in seen:
            raise SnapshotVerifyError(f"duplicate inventory path: {rel!r}")
        seen.add(rel)
        files.append({"path": rel, "sha256": digest, "size_bytes": size})
    paths = [str(f["path"]) for f in files]
    if paths != sorted(paths):
        raise SnapshotVerifyError("inventory files must be sorted by path")
    inv = _make_inventory(files)
    declared = doc.get("inventory_sha256")
    if declared is not None and declared != inv.inventory_sha256:
        raise SnapshotVerifyError("inventory_sha256 does not match the inventory entries")
    declared_count = doc.get("file_count")
    if declared_count is not None and declared_count != inv.file_count:
        raise SnapshotVerifyError("file_count does not match the inventory entries")
    declared_total = doc.get("total_bytes")
    if declared_total is not None and declared_total != inv.total_bytes:
        raise SnapshotVerifyError("total_bytes does not match the inventory entries")
    return inv


def _coerce_inventory(value: Any) -> SnapshotInventory:
    if isinstance(value, SnapshotInventory):
        return _from_mapping(value.to_dict())
    if isinstance(value, Mapping):
        return _from_mapping(value)
    if isinstance(value, (str, Path)):
        return load_snapshot_inventory(value)
    raise SnapshotVerifyError("inventory must be a SnapshotInventory, mapping, or JSON file path")


def load_snapshot_inventory(path: str | Path) -> SnapshotInventory:
    """Load and validate an inventory JSON file written by write_snapshot_inventory()."""
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise SnapshotVerifyError(f"inventory file is missing or not a regular file: {p.name!r}")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotVerifyError(f"inventory file is not valid JSON: {p.name!r}") from exc
    if not isinstance(doc, dict):
        raise SnapshotVerifyError(f"inventory file must contain a JSON object: {p.name!r}")
    return _from_mapping(doc)


# --------------------------------------------------------------------------- #
# Compare
# --------------------------------------------------------------------------- #
def compare_snapshot_inventories(baseline: Any, current: Any) -> SnapshotDiffReport:
    """Compare two inventories and report added, removed, changed and unchanged paths.

    Each argument may be a SnapshotInventory, an inventory mapping, or a path to
    an inventory JSON file. A path is "changed" when its SHA-256 or byte size
    differs between baseline and current.
    """
    base = _coerce_inventory(baseline)
    cur = _coerce_inventory(current)
    b = {str(f["path"]): f for f in base.files}
    c = {str(f["path"]): f for f in cur.files}
    added = tuple(sorted(set(c) - set(b)))
    removed = tuple(sorted(set(b) - set(c)))
    changed: list[dict[str, Any]] = []
    unchanged: list[str] = []
    for rel in sorted(set(b) & set(c)):
        if b[rel]["sha256"] != c[rel]["sha256"] or b[rel]["size_bytes"] != c[rel]["size_bytes"]:
            changed.append(
                {
                    "path": rel,
                    "baseline_sha256": b[rel]["sha256"],
                    "current_sha256": c[rel]["sha256"],
                    "baseline_size_bytes": b[rel]["size_bytes"],
                    "current_size_bytes": c[rel]["size_bytes"],
                }
            )
        else:
            unchanged.append(rel)
    return SnapshotDiffReport(
        baseline_inventory_sha256=base.inventory_sha256,
        current_inventory_sha256=cur.inventory_sha256,
        added=added,
        removed=removed,
        changed=tuple(changed),
        unchanged=tuple(unchanged),
    )
