"""Asset rights, clearance, and SHA-256 provenance ledger.

A provenance ledger records, for each asset file, a portable root-relative POSIX path, its
SHA-256 digest and byte size, a free-text origin label (where the asset came from), and a
clearance status: one of "cleared", "pending", "restricted", or "rejected".

Guarantees:
- Portable paths: entries store paths relative to the ledger root, with forward slashes only.
  Absolute paths, drive letters, empty paths, and any ".." component are rejected at record time;
  verification additionally resolves symlinks and rejects anything that lands outside root_dir.
- Integrity: verification recomputes SHA-256 for every recorded file and reports missing files,
  non-file targets, and digest or size mismatches.
- Clearance: check_clearance_ready() reports whether every recorded asset is "cleared".
- Deterministic JSON: entries are sorted by path, keys are sorted, and the output is stable across
  load/save round trips.

Path convention: record_asset_provenance() has no root argument, so a relative "path" is taken
relative to the current working directory when the file is read, and the stored portable path is
the normalized relative form of that argument. Callers should therefore pass paths relative to the
ledger root (or absolute paths that lie inside it, in which case the ledger root must be supplied
by the caller through ProvenanceLedger.root; see record_asset_provenance()).

Standard library only, offline, deterministic, and free of network access.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LEDGER_VERSION = "1"
CLEARANCE_STATUSES: tuple[str, ...] = ("cleared", "pending", "restricted", "rejected")
READY_CLEARANCE = "cleared"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

__all__ = [
    "ProvenanceEntry",
    "ProvenanceLedger",
    "check_clearance_ready",
    "record_asset_provenance",
    "verify_provenance_ledger",
]


class ProvenanceError(ValueError):
    """Raised when a provenance input, path, or ledger document is invalid."""


@dataclass(frozen=True)
class ProvenanceEntry:
    """One recorded asset: portable path, integrity digest, origin label, and clearance status."""

    path: str
    sha256: str
    size_bytes: int
    origin: str
    clearance: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clearance": self.clearance,
            "origin": self.origin,
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "ProvenanceEntry":
        if not isinstance(data, dict):
            raise ProvenanceError("provenance entry must be an object")
        path = _portable_relative(data.get("path"))
        sha = data.get("sha256")
        if not isinstance(sha, str) or not _SHA256_RE.match(sha):
            raise ProvenanceError(f"entry {path!r}: sha256 must be 64 lowercase hex characters")
        size = data.get("size_bytes")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ProvenanceError(f"entry {path!r}: size_bytes must be a non-negative integer")
        origin = _validate_origin(data.get("origin"))
        clearance = _validate_clearance(data.get("clearance"))
        return cls(path=path, sha256=sha, size_bytes=size, origin=origin, clearance=clearance)


@dataclass
class ProvenanceLedger:
    """An ordered, path-unique collection of provenance entries.

    "root" is an optional absolute or relative directory used only at record time to convert
    absolute asset paths into portable relative ones and to read relative paths. It is never
    serialized, so saved ledgers stay portable.
    """

    entries: list[ProvenanceEntry] = field(default_factory=list)
    root: str | None = None

    def to_dict(self) -> dict[str, Any]:
        ordered = sorted(self.entries, key=lambda e: e.path)
        return {"entries": [e.to_dict() for e in ordered], "ledger_version": LEDGER_VERSION}

    def to_json(self) -> str:
        """Canonical JSON text (sorted keys, two-space indent, trailing newline)."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    @classmethod
    def from_dict(cls, data: Any) -> "ProvenanceLedger":
        if not isinstance(data, dict):
            raise ProvenanceError("provenance ledger must be an object")
        version = data.get("ledger_version", LEDGER_VERSION)
        if version != LEDGER_VERSION:
            raise ProvenanceError(f"unsupported ledger_version: {version!r}")
        raw = data.get("entries", [])
        if not isinstance(raw, list):
            raise ProvenanceError("ledger entries must be a list")
        entries = [ProvenanceEntry.from_dict(item) for item in raw]
        seen: set[str] = set()
        for e in entries:
            if e.path in seen:
                raise ProvenanceError(f"duplicate provenance path: {e.path!r}")
            seen.add(e.path)
        entries.sort(key=lambda e: e.path)
        return cls(entries=entries)

    @classmethod
    def from_json(cls, text: str) -> "ProvenanceLedger":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProvenanceError(f"invalid ledger JSON: {exc}") from exc
        return cls.from_dict(data)

    def save(self, path: str | os.PathLike[str]) -> None:
        Path(path).write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "ProvenanceLedger":
        return cls.from_json(Path(path).read_text(encoding="utf-8"))

    def get(self, path: str) -> ProvenanceEntry | None:
        for e in self.entries:
            if e.path == path:
                return e
        return None


def _portable_relative(value: Any) -> str:
    """Validate and normalize a stored portable path (must already be relative)."""
    if not isinstance(value, str) or not value.strip():
        raise ProvenanceError("provenance path must be a non-empty string")
    if "\x00" in value:
        raise ProvenanceError("provenance path must not contain NUL")
    text = value.replace("\\", "/")
    if text.startswith("/") or _DRIVE_RE.match(text):
        raise ProvenanceError(f"provenance path must be relative, got {value!r}")
    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ProvenanceError(f"provenance path must not traverse upward: {value!r}")
        parts.append(part)
    if not parts:
        raise ProvenanceError(f"provenance path names no file: {value!r}")
    return "/".join(parts)


def _validate_origin(origin: Any) -> str:
    if not isinstance(origin, str) or not origin.strip():
        raise ProvenanceError("origin must be a non-empty string")
    return origin.strip()


def _validate_clearance(clearance: Any) -> str:
    if not isinstance(clearance, str):
        raise ProvenanceError("clearance must be a string")
    value = clearance.strip().lower()
    if value not in CLEARANCE_STATUSES:
        raise ProvenanceError(
            f"unknown clearance {clearance!r}; expected one of {', '.join(CLEARANCE_STATUSES)}"
        )
    return value


def _sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _record_relative(path: Any, root: Path | None) -> tuple[str, Path]:
    """Return (portable relative path, filesystem path to read)."""
    if isinstance(path, os.PathLike):
        path = os.fspath(path)
    if not isinstance(path, str) or not path.strip():
        raise ProvenanceError("provenance path must be a non-empty string")
    if "\x00" in path:
        raise ProvenanceError("provenance path must not contain NUL")
    text = path.replace("\\", "/")
    is_abs = text.startswith("/") or bool(_DRIVE_RE.match(text))
    if is_abs:
        if root is None:
            raise ProvenanceError(
                "absolute asset paths need a ledger root (set ledger.root) to become portable"
            )
        root_abs = Path(os.path.abspath(root))
        target_abs = Path(os.path.abspath(text))
        try:
            rel = target_abs.relative_to(root_abs)
        except ValueError as exc:
            raise ProvenanceError(f"asset path {path!r} is outside the ledger root") from exc
        portable = _portable_relative(rel.as_posix())
        return portable, target_abs
    portable = _portable_relative(text)
    base = Path(root) if root is not None else Path.cwd()
    return portable, base / portable


def record_asset_provenance(
    ledger: ProvenanceLedger, path: str | os.PathLike[str], origin: str, clearance: str
) -> ProvenanceEntry:
    """Hash the asset at "path" and add (or replace) its entry in "ledger"; return the entry.

    Relative paths are read against ledger.root when set, otherwise against the current working
    directory, and are stored in normalized portable form. Absolute paths are accepted only when
    ledger.root is set and the path lies inside it. Re-recording a path replaces its entry.
    """
    if not isinstance(ledger, ProvenanceLedger):
        raise ProvenanceError("ledger must be a ProvenanceLedger")
    origin_v = _validate_origin(origin)
    clearance_v = _validate_clearance(clearance)
    root = Path(ledger.root) if ledger.root is not None else None
    portable, fs_path = _record_relative(path, root)
    if root is not None:
        _ensure_inside(fs_path, root, portable)
    if not fs_path.exists():
        raise ProvenanceError(f"asset not found: {portable!r}")
    if not fs_path.is_file():
        raise ProvenanceError(f"asset is not a regular file: {portable!r}")
    digest, size = _sha256_file(fs_path)
    entry = ProvenanceEntry(
        path=portable, sha256=digest, size_bytes=size, origin=origin_v, clearance=clearance_v
    )
    ledger.entries = [e for e in ledger.entries if e.path != portable] + [entry]
    ledger.entries.sort(key=lambda e: e.path)
    return entry


def _ensure_inside(fs_path: Path, root: Path, label: str) -> None:
    """Reject when fs_path (after resolving symlinks) is not inside root."""
    try:
        resolved = fs_path.resolve()
        root_resolved = root.resolve()
    except (OSError, RuntimeError) as exc:
        raise ProvenanceError(f"cannot resolve asset path {label!r}: {exc}") from exc
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ProvenanceError(f"asset path {label!r} escapes the ledger root")


def _resolve_entry(root: Path, rel: str) -> Path | None:
    candidate = root / rel
    try:
        resolved = candidate.resolve()
        root_resolved = root.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved != root_resolved and root_resolved not in resolved.parents:
        return None
    return candidate


def _resolve_nested_entry(
    root: Path, rel: str, expected_sha256: str, expected_size: int
) -> Path | None:
    """Resolve a flat or partial relative ledger path against nested regular files under root."""
    try:
        root_resolved = root.resolve()
    except (OSError, RuntimeError):
        return None
    suffix = f"/{rel}"
    matches: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        dirnames[:] = [d for d in dirnames if not Path(dirpath, d).is_symlink()]
        for name in sorted(filenames):
            p = Path(dirpath, name)
            if p.is_symlink() or not p.is_file():
                continue
            rel_posix = p.relative_to(root).as_posix()
            if not rel_posix.endswith(suffix):
                continue
            try:
                resolved = p.resolve()
            except (OSError, RuntimeError):
                continue
            if resolved != root_resolved and root_resolved not in resolved.parents:
                continue
            matches.append(p)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        exact = [p for p in matches if _sha256_file(p) == (expected_sha256, expected_size)]
        if len(exact) == 1:
            return exact[0]
    return None


def verify_provenance_ledger(ledger: ProvenanceLedger, root_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """Verify every ledger entry against files under root_dir.

    Returns a deterministic report dict:
    {"ok": bool, "checked": int, "root": str, "issues": [{"path", "code", "message"}, ...]}
    Issue codes: "path_escape", "missing", "not_a_file", "hash_mismatch", "size_mismatch".
    "root" is the directory name only, so reports never leak absolute host paths.
    """
    if not isinstance(ledger, ProvenanceLedger):
        raise ProvenanceError("ledger must be a ProvenanceLedger")
    root = Path(root_dir)
    issues: list[dict[str, str]] = []
    checked = 0
    if not root.is_dir():
        return {
            "checked": 0,
            "issues": [{"code": "missing_root", "message": "root directory not found", "path": "."}],
            "ok": False,
            "root": root.name,
        }
    for entry in sorted(ledger.entries, key=lambda e: e.path):
        checked += 1
        try:
            rel = _portable_relative(entry.path)
        except ProvenanceError as exc:
            issues.append({"code": "path_escape", "message": str(exc), "path": str(entry.path)})
            continue
        target = _resolve_entry(root, rel)
        if target is None:
            issues.append(
                {"code": "path_escape", "message": "path resolves outside root_dir", "path": rel}
            )
            continue
        if not target.exists():
            nested = _resolve_nested_entry(root, rel, entry.sha256, entry.size_bytes)
            if nested is None:
                issues.append({"code": "missing", "message": "recorded file is missing", "path": rel})
                continue
            target = nested
        if not target.is_file():
            issues.append({"code": "not_a_file", "message": "recorded path is not a file", "path": rel})
            continue
        digest, size = _sha256_file(target)
        if digest != entry.sha256:
            issues.append(
                {"code": "hash_mismatch", "message": "file content changed since recording", "path": rel}
            )
        elif size != entry.size_bytes:
            issues.append(
                {"code": "size_mismatch", "message": "file size changed since recording", "path": rel}
            )
    return {"checked": checked, "issues": issues, "ok": not issues, "root": root.name}


def check_clearance_ready(ledger: ProvenanceLedger) -> dict[str, Any]:
    """Report whether every recorded asset has clearance "cleared".

    Returns {"ready": bool, "total": int, "counts": {status: int}, "blocking": [{"path", "clearance"}]}.
    An empty ledger is not ready (nothing has been cleared). Blocking entries are sorted by path.
    """
    if not isinstance(ledger, ProvenanceLedger):
        raise ProvenanceError("ledger must be a ProvenanceLedger")
    counts = {status: 0 for status in CLEARANCE_STATUSES}
    blocking: list[dict[str, str]] = []
    for entry in sorted(ledger.entries, key=lambda e: e.path):
        if entry.clearance in counts:
            counts[entry.clearance] += 1
        if entry.clearance != READY_CLEARANCE:
            blocking.append({"clearance": entry.clearance, "path": entry.path})
    total = len(ledger.entries)
    return {"blocking": blocking, "counts": counts, "ready": total > 0 and not blocking, "total": total}
