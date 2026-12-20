"""Deterministic manifest-diff release notes generator.

diff_release_manifests(before, after) compares two release or snapshot
manifests and returns a ReleaseDiff listing added, removed and modified files,
added and removed modules, added and removed CLI commands, and the number of
unchanged files. Every list is sorted, so the same two inputs always produce
the same diff regardless of input ordering.

build_release_notes(before, after, *, title=None, highlights=()) returns a
ReleaseNotes holding that ReleaseDiff together with deterministic Markdown
release notes.

Accepted manifest inputs (each side independently):

- a mapping, such as a snapshot inventory (animepipe-snapshot-inventory), a
  release package manifest (animepipe-release-package), or a plain object
  with a "files" list;
- a SnapshotInventory or ReleaseManifest object exposing to_dict();
- a path (str or pathlib.Path) to a UTF-8 JSON file holding one of the above.
  Symlinks are refused on the path itself and on every ancestor directory,
  checked before the file is opened or resolved.

Version labels come from the first present of "release_version",
"release_id", or a string "version"; otherwise "unspecified". Files may be a
list of {"path", "sha256", ...} objects, a list of path strings, or a mapping
of path to digest. A file present on both sides counts as modified when both
sides carry a SHA-256 digest and the digests differ, or when neither side
carries a digest but both carry a byte size and the sizes differ. Modules are
taken from an explicit "modules" list when present, otherwise derived from
Python source files under the animepipe/ package directory. CLI commands are
taken from an explicit "commands" or "cli_commands" list when present.

Standard library only, offline, deterministic, and free of network access.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

UNSPECIFIED_VERSION = "unspecified"
PACKAGE_DIR = "animepipe"
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_VERSION_KEYS = ("release_version", "release_id")
_COMMAND_KEYS = ("commands", "cli_commands")

__all__ = [
    "ReleaseDiff",
    "ReleaseNotes",
    "ReleaseNotesError",
    "build_release_notes",
    "diff_release_manifests",
    "render_release_notes_markdown",
]


class ReleaseNotesError(ValueError):
    """Raised when a release manifest, path, or option is invalid."""


@dataclass(frozen=True)
class ReleaseDiff:
    """Deterministic difference between two release manifests. All lists are sorted."""

    from_version: str
    to_version: str
    added_files: tuple[str, ...]
    removed_files: tuple[str, ...]
    modified_files: tuple[str, ...]
    unchanged_count: int
    added_commands: tuple[str, ...]
    removed_commands: tuple[str, ...]
    added_modules: tuple[str, ...]
    removed_modules: tuple[str, ...]

    @property
    def has_changes(self) -> bool:
        return bool(
            self.added_files
            or self.removed_files
            or self.modified_files
            or self.added_commands
            or self.removed_commands
            or self.added_modules
            or self.removed_modules
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_version": self.from_version,
            "to_version": self.to_version,
            "added_files": list(self.added_files),
            "removed_files": list(self.removed_files),
            "modified_files": list(self.modified_files),
            "unchanged_count": self.unchanged_count,
            "added_commands": list(self.added_commands),
            "removed_commands": list(self.removed_commands),
            "added_modules": list(self.added_modules),
            "removed_modules": list(self.removed_modules),
            "has_changes": self.has_changes,
        }


@dataclass(frozen=True)
class ReleaseNotes:
    """Structured diff plus rendered Markdown release notes."""

    diff: ReleaseDiff
    title: str
    highlights: tuple[str, ...]
    markdown: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "diff": self.diff.to_dict(),
            "title": self.title,
            "highlights": list(self.highlights),
            "markdown": self.markdown,
        }


@dataclass(frozen=True)
class _FileEntry:
    sha256: str | None
    size_bytes: int | None


@dataclass(frozen=True)
class _Manifest:
    version: str
    files: dict[str, _FileEntry]
    modules: frozenset[str]
    commands: frozenset[str]


# --------------------------------------------------------------------------- #
# Path safety and loading
# --------------------------------------------------------------------------- #
def _has_symlink_component(path: Path) -> bool:
    """True when path or any ancestor is a symlink (checked without resolving)."""
    current = path if path.is_absolute() else Path.cwd() / path
    while True:
        if current.is_symlink():
            return True
        parent = current.parent
        if parent == current:
            return False
        current = parent


def _load_json_file(path: Path, what: str) -> Any:
    if _has_symlink_component(path):
        raise ReleaseNotesError(f"{what} path is or passes through a symlink: {path.name!r}")
    if not path.exists():
        raise ReleaseNotesError(f"{what} file does not exist: {path.name!r}")
    if not path.is_file():
        raise ReleaseNotesError(f"{what} is not a regular file: {path.name!r}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseNotesError(f"{what} file is not valid UTF-8 JSON: {path.name!r}") from exc


def _portable_rel(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise ReleaseNotesError(f"{what} must be a non-empty string")
    if "\x00" in value:
        raise ReleaseNotesError(f"{what} must not contain NUL")
    if "\\" in value:
        raise ReleaseNotesError(f"{what} must use '/' separators: {value!r}")
    if (
        value.startswith("/")
        or value.startswith("~")
        or _DRIVE_RE.match(value)
        or PureWindowsPath(value).is_absolute()
    ):
        raise ReleaseNotesError(f"{what} must be a relative path: {value!r}")
    parts = PurePosixPath(value).parts
    if not parts or any(p in ("", ".", "..") for p in parts) or "/".join(parts) != value:
        raise ReleaseNotesError(f"{what} must be a normalized relative POSIX path: {value!r}")
    return value


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _clean_label(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReleaseNotesError(f"{what} must be a non-empty string")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ReleaseNotesError(f"{what} must not contain control characters")
    return value.strip()


def _version_of(doc: Mapping[str, Any], what: str) -> str:
    for key in _VERSION_KEYS:
        if key in doc and doc[key] is not None:
            return _clean_label(doc[key], f"{what} {key}")
    version = doc.get("version")
    if isinstance(version, str):
        return _clean_label(version, f"{what} version")
    return UNSPECIFIED_VERSION


def _entry_from(value: Any, what: str) -> _FileEntry:
    if value is None:
        return _FileEntry(None, None)
    if isinstance(value, str):
        if not _SHA256_RE.match(value):
            raise ReleaseNotesError(f"{what} digest must be 64 hex characters")
        return _FileEntry(value.lower(), None)
    if not isinstance(value, Mapping):
        raise ReleaseNotesError(f"{what} must be an object, a SHA-256 string, or null")
    digest = value.get("sha256")
    if digest is not None and (not isinstance(digest, str) or not _SHA256_RE.match(digest)):
        raise ReleaseNotesError(f"{what}.sha256 must be 64 hex characters")
    size = value.get("size_bytes")
    if size is not None and (not _is_int(size) or size < 0):
        raise ReleaseNotesError(f"{what}.size_bytes must be a non-negative integer")
    return _FileEntry(digest.lower() if isinstance(digest, str) else None, size)


def _files_of(doc: Mapping[str, Any], what: str) -> dict[str, _FileEntry]:
    raw = doc.get("files", [])
    files: dict[str, _FileEntry] = {}
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            rel = _portable_rel(key, f"{what} files key")
            files[rel] = _entry_from(value, f"{what} files[{rel!r}]")
        return files
    if not isinstance(raw, list):
        raise ReleaseNotesError(f"{what} 'files' must be a list or object")
    for i, item in enumerate(raw):
        if isinstance(item, str):
            rel = _portable_rel(item, f"{what} files[{i}]")
            entry = _FileEntry(None, None)
        elif isinstance(item, Mapping):
            rel = _portable_rel(item.get("path"), f"{what} files[{i}].path")
            entry = _entry_from(item, f"{what} files[{i}]")
        else:
            raise ReleaseNotesError(f"{what} files[{i}] must be a string or object")
        if rel in files:
            raise ReleaseNotesError(f"duplicate file path in {what}: {rel!r}")
        files[rel] = entry
    return files


def _name_list(raw: Any, what: str) -> frozenset[str]:
    if not isinstance(raw, list):
        raise ReleaseNotesError(f"{what} must be a list")
    out: set[str] = set()
    for i, item in enumerate(raw):
        if isinstance(item, Mapping):
            item = item.get("name")
        out.add(_clean_label(item, f"{what}[{i}]"))
    return frozenset(out)


def _module_for_path(rel: str) -> str | None:
    parts = PurePosixPath(rel).parts
    if len(parts) < 2 or parts[0] != PACKAGE_DIR or not rel.endswith(".py"):
        return None
    mod_parts = list(parts[:-1]) + [parts[-1][: -len(".py")]]
    if mod_parts[-1] == "__init__":
        mod_parts = mod_parts[:-1]
    if not mod_parts or any(not p.isidentifier() for p in mod_parts):
        return None
    return ".".join(mod_parts)


def _modules_of(doc: Mapping[str, Any], files: Mapping[str, _FileEntry], what: str) -> frozenset[str]:
    if "modules" in doc and doc["modules"] is not None:
        return _name_list(doc["modules"], f"{what} modules")
    return frozenset(m for m in (_module_for_path(p) for p in files) if m is not None)


def _commands_of(doc: Mapping[str, Any], what: str) -> frozenset[str]:
    for key in _COMMAND_KEYS:
        if key in doc and doc[key] is not None:
            return _name_list(doc[key], f"{what} {key}")
    return frozenset()


def _coerce_manifest(value: Any, what: str) -> _Manifest:
    doc: Any = value
    if isinstance(value, (str, Path)):
        doc = _load_json_file(Path(value), what)
    elif not isinstance(value, Mapping):
        to_dict = getattr(value, "to_dict", None)
        if callable(to_dict):
            doc = to_dict()
    if not isinstance(doc, Mapping):
        raise ReleaseNotesError(f"{what} must be a mapping, manifest object, or JSON file path")
    files = _files_of(doc, what)
    return _Manifest(
        version=_version_of(doc, what),
        files=files,
        modules=_modules_of(doc, files, what),
        commands=_commands_of(doc, what),
    )


def _changed(a: _FileEntry, b: _FileEntry) -> bool:
    if a.sha256 is not None and b.sha256 is not None:
        return a.sha256 != b.sha256
    if (
        a.sha256 is None
        and b.sha256 is None
        and a.size_bytes is not None
        and b.size_bytes is not None
    ):
        return a.size_bytes != b.size_bytes
    return False


# --------------------------------------------------------------------------- #
# Diff
# --------------------------------------------------------------------------- #
def diff_release_manifests(before_manifest: Any, after_manifest: Any) -> ReleaseDiff:
    """Compare two release or snapshot manifests and return a sorted ReleaseDiff."""
    before = _coerce_manifest(before_manifest, "before manifest")
    after = _coerce_manifest(after_manifest, "after manifest")
    b_paths = set(before.files)
    a_paths = set(after.files)
    modified: list[str] = []
    unchanged = 0
    for rel in sorted(b_paths & a_paths):
        if _changed(before.files[rel], after.files[rel]):
            modified.append(rel)
        else:
            unchanged += 1
    return ReleaseDiff(
        from_version=before.version,
        to_version=after.version,
        added_files=tuple(sorted(a_paths - b_paths)),
        removed_files=tuple(sorted(b_paths - a_paths)),
        modified_files=tuple(modified),
        unchanged_count=unchanged,
        added_commands=tuple(sorted(after.commands - before.commands)),
        removed_commands=tuple(sorted(before.commands - after.commands)),
        added_modules=tuple(sorted(after.modules - before.modules)),
        removed_modules=tuple(sorted(before.modules - after.modules)),
    )


# --------------------------------------------------------------------------- #
# Markdown
# --------------------------------------------------------------------------- #
def _code(text: str) -> str:
    fence = "``" if "`" in text else "`"
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _section(lines: list[str], heading: str, items: Iterable[str]) -> None:
    lines.append(f"## {heading}")
    lines.append("")
    values = list(items)
    if values:
        lines.extend(f"- {_code(v)}" for v in values)
    else:
        lines.append("_None_")
    lines.append("")


def _default_title(diff: ReleaseDiff) -> str:
    if diff.from_version == UNSPECIFIED_VERSION and diff.to_version == UNSPECIFIED_VERSION:
        return "animepipe release notes"
    if diff.from_version == UNSPECIFIED_VERSION:
        return f"animepipe {diff.to_version} release notes"
    return f"animepipe {diff.from_version} to {diff.to_version} release notes"


def _clean_highlights(highlights: Iterable[str]) -> tuple[str, ...]:
    if isinstance(highlights, (str, bytes)):
        raise ReleaseNotesError("highlights must be an iterable of strings, not a string")
    return tuple(_clean_label(item, f"highlights[{i}]") for i, item in enumerate(highlights))


def render_release_notes_markdown(
    diff: ReleaseDiff,
    *,
    title: str | None = None,
    highlights: Iterable[str] = (),
) -> str:
    """Render deterministic Markdown release notes for a ReleaseDiff."""
    if not isinstance(diff, ReleaseDiff):
        raise ReleaseNotesError("diff must be a ReleaseDiff")
    heading = _default_title(diff) if title is None else _clean_label(title, "title")
    notes = _clean_highlights(highlights)
    lines: list[str] = [f"# {heading}", ""]
    lines.append(f"- From: {_code(diff.from_version)}")
    lines.append(f"- To: {_code(diff.to_version)}")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append("| Change | Count |")
    lines.append("| --- | ---: |")
    rows = (
        ("Added files", len(diff.added_files)),
        ("Removed files", len(diff.removed_files)),
        ("Modified files", len(diff.modified_files)),
        ("Unchanged files", diff.unchanged_count),
        ("Added modules", len(diff.added_modules)),
        ("Removed modules", len(diff.removed_modules)),
        ("Added commands", len(diff.added_commands)),
        ("Removed commands", len(diff.removed_commands)),
    )
    lines.extend(f"| {name} | {count} |" for name, count in rows)
    lines.append("")
    if notes:
        lines.append("## Highlights")
        lines.append("")
        lines.extend(f"- {h}" for h in notes)
        lines.append("")
    if not diff.has_changes:
        lines.append("No changes between the two manifests.")
        lines.append("")
    _section(lines, "Added modules", diff.added_modules)
    _section(lines, "Removed modules", diff.removed_modules)
    _section(lines, "Added commands", diff.added_commands)
    _section(lines, "Removed commands", diff.removed_commands)
    _section(lines, "Added files", diff.added_files)
    _section(lines, "Removed files", diff.removed_files)
    _section(lines, "Modified files", diff.modified_files)
    return "\n".join(lines).rstrip("\n") + "\n"


def build_release_notes(
    before_manifest: Any,
    after_manifest: Any,
    *,
    title: str | None = None,
    highlights: Iterable[str] = (),
) -> ReleaseNotes:
    """Diff two manifests and return ReleaseNotes with the diff and Markdown text.

    Each manifest may be a mapping, a manifest object with to_dict(), or a path
    to a UTF-8 JSON manifest file (symlinks refused before the file is opened).
    """
    diff = diff_release_manifests(before_manifest, after_manifest)
    heading = _default_title(diff) if title is None else _clean_label(title, "title")
    notes = _clean_highlights(highlights)
    markdown = render_release_notes_markdown(diff, title=heading, highlights=notes)
    return ReleaseNotes(diff=diff, title=heading, highlights=notes, markdown=markdown)
