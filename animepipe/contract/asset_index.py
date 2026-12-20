"""Content-addressed SHA-256 asset library and deduplication index.

index_asset_directory(root_dir) walks a directory tree deterministically and
returns an AssetLibraryIndex listing every regular file by its root-relative
POSIX path, together with its SHA-256 digest, byte size, media type and tags.
Files are hashed in streaming chunks. Symlinks are refused (the root and every
child are checked with is_symlink() before anything is resolved), and no
absolute path, host path, timestamp or permission bit is recorded, so two
copies of the same tree at different locations produce identical indexes.

find_duplicate_assets(index) groups records that share the same SHA-256 (two
or more files), sorted by hash and rel_path, and reports reclaimable bytes
(the bytes held by every copy after the first one in each group).

lookup_asset_by_hash(index, sha256_prefix_or_full) returns the records for an
exact 64-character SHA-256, or for an unambiguous lowercase/uppercase hex
prefix of at least 4 characters. Ambiguous or invalid input raises
AssetIndexError (a ValueError).

Tags are derived deterministically: the directory components of the relative
path followed by the extension-derived media category (for example "image").

Standard library only, offline, deterministic, and free of network access.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

ASSET_INDEX_FORMAT = "animepipe-asset-library-index"
ASSET_INDEX_VERSION = 1
MIN_PREFIX_LENGTH = 4
_CHUNK = 1 << 20
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX_RE = re.compile(r"^[0-9a-f]+$")

_MEDIA_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".svg": "image/svg+xml",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".json": "application/json",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".srt": "application/x-subrip",
    ".vtt": "text/vtt",
    ".ass": "text/x-ssa",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".toml": "application/toml",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}
DEFAULT_MEDIA_TYPE = "application/octet-stream"

__all__ = [
    "ASSET_INDEX_FORMAT",
    "ASSET_INDEX_VERSION",
    "AssetIndexError",
    "AssetLibraryIndex",
    "AssetRecord",
    "DuplicateAssetGroup",
    "DuplicateAssetReport",
    "find_duplicate_assets",
    "index_asset_directory",
    "lookup_asset_by_hash",
]


class AssetIndexError(ValueError):
    """Raised when an asset root, path, index document, or hash lookup is invalid."""


# --------------------------------------------------------------------------- #
# Dataclasses
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class AssetRecord:
    """One indexed asset. rel_path is a root-relative POSIX path."""

    rel_path: str
    sha256: str
    size_bytes: int
    media_type: str
    tags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "media_type": self.media_type,
            "rel_path": self.rel_path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class AssetLibraryIndex:
    """Sorted asset records plus hash lookup table and byte totals."""

    root_label: str
    records: tuple[AssetRecord, ...]
    by_hash: tuple[tuple[str, tuple[str, ...]], ...]
    total_bytes: int
    unique_bytes: int
    duplicate_bytes: int

    @property
    def record_count(self) -> int:
        return len(self.records)

    @property
    def unique_hash_count(self) -> int:
        return len(self.by_hash)

    def hash_map(self) -> dict[str, tuple[str, ...]]:
        """Return by_hash as a plain dict (sha256 -> sorted rel_paths)."""
        return {h: tuple(paths) for h, paths in self.by_hash}

    def to_dict(self) -> dict[str, Any]:
        return {
            "by_hash": {h: list(paths) for h, paths in self.by_hash},
            "duplicate_bytes": self.duplicate_bytes,
            "format": ASSET_INDEX_FORMAT,
            "record_count": len(self.records),
            "records": [r.to_dict() for r in self.records],
            "root_label": self.root_label,
            "total_bytes": self.total_bytes,
            "unique_bytes": self.unique_bytes,
            "unique_hash_count": len(self.by_hash),
            "version": ASSET_INDEX_VERSION,
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> AssetLibraryIndex:
        """Rebuild and validate an index from its to_dict() form."""
        return _index_from_mapping(doc)


@dataclass(frozen=True)
class DuplicateAssetGroup:
    """Two or more records sharing one SHA-256."""

    sha256: str
    records: tuple[AssetRecord, ...]
    reclaimable_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "copy_count": len(self.records),
            "reclaimable_bytes": self.reclaimable_bytes,
            "records": [r.to_dict() for r in self.records],
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class DuplicateAssetReport:
    """Duplicate groups (sorted by hash) and reclaimable byte totals."""

    groups: tuple[DuplicateAssetGroup, ...]
    duplicate_file_count: int
    reclaimable_bytes: int

    @property
    def has_duplicates(self) -> bool:
        return bool(self.groups)

    def to_dict(self) -> dict[str, Any]:
        return {
            "duplicate_file_count": self.duplicate_file_count,
            "duplicate_group_count": len(self.groups),
            "groups": [g.to_dict() for g in self.groups],
            "has_duplicates": self.has_duplicates,
            "reclaimable_bytes": self.reclaimable_bytes,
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


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _portable_rel(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise AssetIndexError(f"{what} must be a non-empty string")
    if "\x00" in value:
        raise AssetIndexError(f"{what} must not contain NUL")
    if "\\" in value:
        raise AssetIndexError(f"{what} must use '/' separators: {value!r}")
    if (
        value.startswith("/")
        or value.startswith("~")
        or _DRIVE_RE.match(value)
        or PureWindowsPath(value).is_absolute()
    ):
        raise AssetIndexError(f"{what} must be a relative path: {value!r}")
    parts = PurePosixPath(value).parts
    if not parts or any(p in ("", ".", "..") for p in parts) or "/".join(parts) != value:
        raise AssetIndexError(f"{what} must be a normalized relative POSIX path: {value!r}")
    return value


def _label(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise AssetIndexError(f"{what} must be a non-empty string")
    if "/" in value or "\\" in value or value in (".", "..") or "\x00" in value:
        raise AssetIndexError(f"{what} must be a plain name: {value!r}")
    return value


def media_type_for(name: str) -> str:
    """Return the deterministic media type for a file name (extension based)."""
    return _MEDIA_TYPES.get(PurePosixPath(name).suffix.lower(), DEFAULT_MEDIA_TYPE)


def _media_category(media_type: str) -> str:
    head = media_type.split("/", 1)[0]
    if head in ("image", "audio", "video", "text", "font"):
        return head
    if media_type in ("application/json", "application/yaml", "application/toml"):
        return "data"
    if media_type in ("application/x-subrip",):
        return "text"
    return "binary"


def _derive_tags(rel: str, media_type: str) -> tuple[str, ...]:
    parts = PurePosixPath(rel).parts
    tags = [p.lower() for p in parts[:-1]]
    tags.append(_media_category(media_type))
    out: list[str] = []
    for t in tags:
        if t and t not in out:
            out.append(t)
    return tuple(out)


def _extension_set(values: Iterable[str] | None) -> frozenset[str] | None:
    if values is None:
        return None
    if isinstance(values, (str, bytes)):
        raise AssetIndexError("extensions must be an iterable of extensions, not a string")
    out: set[str] = set()
    for v in values:
        if not isinstance(v, str) or not v:
            raise AssetIndexError(f"extensions entries must be non-empty strings: {v!r}")
        ext = v if v.startswith(".") else "." + v
        if len(ext) < 2 or "/" in ext or "\\" in ext or ext != ext.strip():
            raise AssetIndexError(f"extensions entries must look like '.ext' or 'ext': {v!r}")
        out.add(ext.lower())
    if not out:
        raise AssetIndexError("extensions must not be empty when provided")
    return frozenset(out)


def _make_index(root_label: str, records: Iterable[AssetRecord]) -> AssetLibraryIndex:
    recs = tuple(sorted(records, key=lambda r: r.rel_path))
    groups: dict[str, list[str]] = {}
    for r in recs:
        groups.setdefault(r.sha256, []).append(r.rel_path)
    by_hash = tuple((h, tuple(sorted(groups[h]))) for h in sorted(groups))
    total = sum(r.size_bytes for r in recs)
    seen: set[str] = set()
    unique = 0
    for r in recs:
        if r.sha256 not in seen:
            seen.add(r.sha256)
            unique += r.size_bytes
    return AssetLibraryIndex(
        root_label=root_label,
        records=recs,
        by_hash=by_hash,
        total_bytes=total,
        unique_bytes=unique,
        duplicate_bytes=total - unique,
    )


def _coerce_index(value: Any) -> AssetLibraryIndex:
    if isinstance(value, AssetLibraryIndex):
        return _index_from_mapping(value.to_dict())
    if isinstance(value, Mapping):
        return _index_from_mapping(value)
    raise AssetIndexError("index must be an AssetLibraryIndex or its dict form")


# --------------------------------------------------------------------------- #
# Index
# --------------------------------------------------------------------------- #
def index_asset_directory(
    root_dir: str | Path,
    *,
    extensions: Iterable[str] | None = None,
    ignore_hidden: bool = True,
    root_label: str | None = None,
) -> AssetLibraryIndex:
    """Build a deterministic content-addressed index of the files under root_dir.

    extensions, when given, keeps only files whose suffix (case-insensitive)
    matches one of the entries ('.png' or 'png'). When ignore_hidden is True,
    files and directories whose name starts with '.' are skipped. Symlinks
    (including hidden ones) and non-regular files are refused with
    AssetIndexError. root_label defaults to the root directory's name.
    """
    exts = _extension_set(extensions)
    if not isinstance(ignore_hidden, bool):
        raise AssetIndexError("ignore_hidden must be a boolean")
    base = Path(root_dir)
    if base.is_symlink():
        raise AssetIndexError(f"refusing symlink asset root: {base.name!r}")
    if not base.exists():
        raise AssetIndexError(f"asset root does not exist: {base.name!r}")
    if not base.is_dir():
        raise AssetIndexError(f"asset root is not a directory: {base.name!r}")
    label = _label(root_label, "root_label") if root_label is not None else (base.name or "assets")
    _label(label, "root_label")

    found: list[AssetRecord] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if Path(dirpath, d).is_symlink():
                rel = Path(dirpath, d).relative_to(base).as_posix()
                raise AssetIndexError(f"refusing symlink directory in assets: {rel!r}")
            if ignore_hidden and d.startswith("."):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            p = Path(dirpath, name)
            rel = p.relative_to(base).as_posix()
            if p.is_symlink():
                raise AssetIndexError(f"refusing symlink in assets: {rel!r}")
            if ignore_hidden and name.startswith("."):
                continue
            if not p.is_file():
                raise AssetIndexError(f"asset entry is not a regular file: {rel!r}")
            if exts is not None and p.suffix.lower() not in exts:
                continue
            _portable_rel(rel, "asset path")
            mtype = media_type_for(name)
            found.append(
                AssetRecord(
                    rel_path=rel,
                    sha256=_sha256_file(p),
                    size_bytes=p.stat().st_size,
                    media_type=mtype,
                    tags=_derive_tags(rel, mtype),
                )
            )
    return _make_index(label, found)


# --------------------------------------------------------------------------- #
# Deserialize
# --------------------------------------------------------------------------- #
def _record_from_mapping(item: Any, i: int) -> AssetRecord:
    if not isinstance(item, Mapping):
        raise AssetIndexError(f"index records[{i}] must be an object")
    rel = _portable_rel(item.get("rel_path"), f"index records[{i}].rel_path")
    digest = item.get("sha256")
    if not isinstance(digest, str) or not _SHA256_RE.match(digest):
        raise AssetIndexError(f"index records[{i}].sha256 must be 64 lowercase hex chars")
    size = item.get("size_bytes")
    if not _is_int(size) or size < 0:
        raise AssetIndexError(f"index records[{i}].size_bytes must be a non-negative integer")
    mtype = item.get("media_type")
    if not isinstance(mtype, str) or not mtype:
        raise AssetIndexError(f"index records[{i}].media_type must be a non-empty string")
    raw_tags = item.get("tags", [])
    if not isinstance(raw_tags, list) or not all(isinstance(t, str) and t for t in raw_tags):
        raise AssetIndexError(f"index records[{i}].tags must be a list of non-empty strings")
    return AssetRecord(
        rel_path=rel, sha256=digest, size_bytes=size, media_type=mtype, tags=tuple(raw_tags)
    )


def _index_from_mapping(doc: Mapping[str, Any]) -> AssetLibraryIndex:
    if not isinstance(doc, Mapping):
        raise AssetIndexError("index document must be an object")
    fmt = doc.get("format", ASSET_INDEX_FORMAT)
    if fmt != ASSET_INDEX_FORMAT:
        raise AssetIndexError(f"unsupported index format: {fmt!r}")
    version = doc.get("version", ASSET_INDEX_VERSION)
    if version != ASSET_INDEX_VERSION:
        raise AssetIndexError(f"unsupported index version: {version!r}")
    label = _label(doc.get("root_label"), "index root_label")
    raw = doc.get("records")
    if not isinstance(raw, list):
        raise AssetIndexError("index 'records' must be a list")
    records: list[AssetRecord] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        rec = _record_from_mapping(item, i)
        if rec.rel_path in seen:
            raise AssetIndexError(f"duplicate index path: {rec.rel_path!r}")
        seen.add(rec.rel_path)
        records.append(rec)
    paths = [r.rel_path for r in records]
    if paths != sorted(paths):
        raise AssetIndexError("index records must be sorted by rel_path")
    sizes: dict[str, int] = {}
    for r in records:
        if sizes.setdefault(r.sha256, r.size_bytes) != r.size_bytes:
            raise AssetIndexError(f"records sharing sha256 {r.sha256} disagree on size_bytes")
    idx = _make_index(label, records)
    declared_by_hash = doc.get("by_hash")
    if declared_by_hash is not None:
        if not isinstance(declared_by_hash, Mapping):
            raise AssetIndexError("index 'by_hash' must be an object")
        normalized = {
            str(k): tuple(v) if isinstance(v, list) else v for k, v in declared_by_hash.items()
        }
        if normalized != idx.hash_map():
            raise AssetIndexError("by_hash does not match the index records")
    for key, actual in (
        ("record_count", len(idx.records)),
        ("unique_hash_count", len(idx.by_hash)),
        ("total_bytes", idx.total_bytes),
        ("unique_bytes", idx.unique_bytes),
        ("duplicate_bytes", idx.duplicate_bytes),
    ):
        declared = doc.get(key)
        if declared is not None and declared != actual:
            raise AssetIndexError(f"{key} does not match the index records")
    return idx


# --------------------------------------------------------------------------- #
# Duplicates
# --------------------------------------------------------------------------- #
def find_duplicate_assets(index: AssetLibraryIndex | Mapping[str, Any]) -> DuplicateAssetReport:
    """Group records sharing a SHA-256 (two or more files).

    Groups are sorted by sha256 and records inside a group by rel_path.
    reclaimable_bytes is the sum over groups of size_bytes * (copies - 1).
    """
    idx = _coerce_index(index)
    by_path = {r.rel_path: r for r in idx.records}
    groups: list[DuplicateAssetGroup] = []
    dup_files = 0
    reclaim = 0
    for h, paths in idx.by_hash:
        if len(paths) < 2:
            continue
        recs = tuple(by_path[p] for p in sorted(paths))
        group_reclaim = recs[0].size_bytes * (len(recs) - 1)
        groups.append(DuplicateAssetGroup(sha256=h, records=recs, reclaimable_bytes=group_reclaim))
        dup_files += len(recs)
        reclaim += group_reclaim
    return DuplicateAssetReport(
        groups=tuple(groups), duplicate_file_count=dup_files, reclaimable_bytes=reclaim
    )


# --------------------------------------------------------------------------- #
# Lookup
# --------------------------------------------------------------------------- #
def lookup_asset_by_hash(
    index: AssetLibraryIndex | Mapping[str, Any], sha256_prefix_or_full: str
) -> tuple[AssetRecord, ...]:
    """Return records matching a full SHA-256 or an unambiguous hex prefix.

    Prefixes must be at least MIN_PREFIX_LENGTH hex characters. Raises
    AssetIndexError on invalid hex, too-short prefixes, ambiguous prefixes, or
    no match. Results are sorted by rel_path.
    """
    idx = _coerce_index(index)
    if not isinstance(sha256_prefix_or_full, str):
        raise AssetIndexError("hash lookup key must be a string")
    key = sha256_prefix_or_full.strip().lower()
    if not key or not _HEX_RE.match(key) or len(key) > 64:
        raise AssetIndexError(f"hash lookup key must be 1-64 hex characters: {sha256_prefix_or_full!r}")
    if len(key) < 64 and len(key) < MIN_PREFIX_LENGTH:
        raise AssetIndexError(
            f"hash prefix must be at least {MIN_PREFIX_LENGTH} hex characters: {key!r}"
        )
    matches = [h for h, _ in idx.by_hash if h.startswith(key)]
    if not matches:
        raise AssetIndexError(f"no asset matches hash {key!r}")
    if len(matches) > 1:
        raise AssetIndexError(f"ambiguous hash prefix {key!r} matches {len(matches)} hashes")
    target = matches[0]
    by_path = {r.rel_path: r for r in idx.records}
    paths = idx.hash_map()[target]
    return tuple(by_path[p] for p in sorted(paths))
