"""Read-only drop-folder ingest with SHA-256 dedup for the Fan Agent Lean MVP.

Pure standard library. ``ingest_drop_batch`` only ever *reads* ``source_dir``
(immediate children, never following symlinks) and copies new, unique media
files into ``config.inbox_dir / batch_id /``. Re-pulling the same drop is
idempotent: content already seen (tracked in the non-hidden
``config.inbox_dir / dedup_index.json``) is skipped and counted.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from fan_agent_mvp.config import ConfigError, FanAgentConfig, validate_durable_path
from fan_agent_mvp.schemas import DropBatch, SchemaError

__all__ = [
    "ALLOWED_MEDIA_EXTENSIONS",
    "BATCH_MANIFEST_NAME",
    "DEDUP_INDEX_NAME",
    "SHA256SUMS_NAME",
    "InboxError",
    "compute_sha256",
    "ingest_drop_batch",
    "verify_sha256sums",
    "write_sha256sums",
]

ALLOWED_MEDIA_EXTENSIONS = frozenset({".mp4", ".mov", ".png", ".jpg", ".jpeg", ".webp"})

SHA256SUMS_NAME = "SHA256SUMS"
BATCH_MANIFEST_NAME = "batch_manifest.json"
DEDUP_INDEX_NAME = "dedup_index.json"
DEDUP_INDEX_VERSION = 1
CHUNK_SIZE = 64 * 1024

_SOURCE_ORIGINS = ("local_fixture", "windows_pull")
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SUMS_LINE_RE = re.compile(r"([0-9a-f]{64}) [ *](.+)")
_RESERVED_BATCH_IDS = frozenset({DEDUP_INDEX_NAME, SHA256SUMS_NAME, BATCH_MANIFEST_NAME})


class InboxError(ValueError):
    """Raised when ingest, hashing or SHA256SUMS handling is unsafe or invalid."""


# ---------------------------------------------------------------------------
# Hashing and SHA256SUMS
# ---------------------------------------------------------------------------


def compute_sha256(path: Path) -> str:
    """Return the lowercase hex SHA-256 of a regular, non-symlink file (64 KiB chunks)."""
    target = Path(path)
    if target.is_symlink():
        raise InboxError(f"refusing to hash symlink {str(target)!r}")
    if not target.is_file():
        raise InboxError(f"not a regular file: {str(target)!r}")
    digest = hashlib.sha256()
    try:
        with open(target, "rb") as fh:
            while chunk := fh.read(CHUNK_SIZE):
                digest.update(chunk)
    except OSError as exc:
        raise InboxError(f"cannot read {str(target)!r}: {exc.strerror}") from exc
    return digest.hexdigest()


def _durable(path: Path, label: str) -> Path:
    try:
        return validate_durable_path(path)
    except ConfigError as exc:
        raise InboxError(f"{label}: {exc}") from exc


def _safe_relative(rel: str) -> bool:
    if not rel or "\\" in rel or "\n" in rel or "\r" in rel or "\x00" in rel:
        return False
    pure = PurePosixPath(rel)
    if pure.is_absolute():
        return False
    return all(part not in {"..", ".", ""} for part in pure.parts)


def _atomic_write_text(target: Path, text: str) -> None:
    tmp = target.with_name(f"{target.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except OSError as exc:
        if tmp.exists():
            tmp.unlink()
        raise InboxError(f"cannot write {str(target)!r}: {exc.strerror}") from exc


def _collect_files(directory: Path) -> list[str]:
    found: list[str] = []
    for current, dirnames, filenames in os.walk(directory, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not (Path(current) / d).is_symlink())
        for name in filenames:
            candidate = Path(current) / name
            if candidate.is_symlink() or not candidate.is_file():
                continue
            rel = candidate.relative_to(directory).as_posix()
            if rel == SHA256SUMS_NAME:
                continue
            found.append(rel)
    return found


def write_sha256sums(directory: Path, filenames: list[str] | None = None) -> Path:
    """Write ``directory/SHA256SUMS`` in standard ``<hex>  <relpath>`` format.

    When ``filenames`` is None every regular non-symlink file under
    ``directory`` (recursive) is listed, except ``SHA256SUMS`` itself.
    Entries are sorted by relative POSIX path.
    """
    base = _durable(Path(directory), "SHA256SUMS directory")
    if not base.is_dir():
        raise InboxError(f"SHA256SUMS directory does not exist: {str(base)!r}")

    if filenames is None:
        rels = _collect_files(base)
    else:
        if isinstance(filenames, str):
            raise InboxError("filenames must be a list of relative paths, not a string")
        rels = []
        for name in filenames:
            if not isinstance(name, str | Path):
                raise InboxError(f"filename must be a string or Path, got {type(name).__name__}")
            rel = Path(name).as_posix()
            if not _safe_relative(rel):
                raise InboxError(f"unsafe relative path in filenames: {rel!r}")
            if rel == SHA256SUMS_NAME:
                continue
            candidate = base / rel
            if candidate.is_symlink():
                raise InboxError(f"refusing to list symlink {rel!r} in SHA256SUMS")
            if not candidate.is_file():
                raise InboxError(f"listed file missing: {rel!r}")
            _durable(candidate, f"listed file {rel!r}")
            rels.append(rel)

    lines = [f"{compute_sha256(base / rel)}  {rel}\n" for rel in sorted(set(rels))]
    sums_path = base / SHA256SUMS_NAME
    if sums_path.is_symlink():
        raise InboxError(f"refusing to overwrite symlink {str(sums_path)!r}")
    _atomic_write_text(sums_path, "".join(lines))
    return sums_path


def _symlink_in_parents(base: Path, rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    return any(base.joinpath(*parts[:i]).is_symlink() for i in range(1, len(parts)))


def verify_sha256sums(sums_path: Path) -> tuple[bool, list[str]]:
    """Verify every entry of a SHA256SUMS file; return ``(ok, errors)``.

    Each listed path must be a safe relative path, exist as a regular file,
    not be (or be reached through) a symlink, and match its recorded SHA-256.
    """
    sums = Path(sums_path)
    if sums.is_symlink():
        return False, [f"SHA256SUMS is a symlink: {str(sums)!r}"]
    if not sums.is_file():
        return False, [f"SHA256SUMS not found: {str(sums)!r}"]
    try:
        text = sums.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return False, [f"cannot read SHA256SUMS: {exc}"]

    base = sums.parent
    errors: list[str] = []
    seen: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        match = _SUMS_LINE_RE.fullmatch(line)
        if match is None:
            errors.append(f"line {lineno}: malformed SHA256SUMS entry")
            continue
        expected, rel = match.group(1), match.group(2)
        if not _safe_relative(rel):
            errors.append(f"line {lineno}: unsafe path {rel!r}")
            continue
        if rel in seen:
            errors.append(f"{rel}: duplicate entry")
            continue
        seen.add(rel)
        target = base / rel
        if target.is_symlink() or _symlink_in_parents(base, rel):
            errors.append(f"{rel}: is a symlink or reached through a symlink")
            continue
        if not target.exists():
            errors.append(f"{rel}: missing")
            continue
        if not target.is_file():
            errors.append(f"{rel}: not a regular file")
            continue
        actual = compute_sha256(target)
        if actual != expected:
            errors.append(f"{rel}: sha256 mismatch (expected {expected}, got {actual})")
    return (not errors), errors


# ---------------------------------------------------------------------------
# Dedup index
# ---------------------------------------------------------------------------


def _load_dedup_index(index_path: Path) -> dict[str, dict[str, str]]:
    if index_path.is_symlink():
        raise InboxError(f"dedup index is a symlink: {str(index_path)!r}")
    if not index_path.exists():
        return {}
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InboxError(f"dedup index {str(index_path)!r} is unreadable or corrupt") from exc
    if not isinstance(data, dict) or not isinstance(data.get("hashes"), dict):
        raise InboxError(f"dedup index {str(index_path)!r} has an invalid format")
    hashes: dict[str, dict[str, str]] = {}
    for digest, record in data["hashes"].items():
        if not re.fullmatch(r"[0-9a-f]{64}", str(digest)) or not isinstance(record, dict):
            raise InboxError(f"dedup index {str(index_path)!r} has an invalid entry")
        hashes[digest] = {str(k): str(v) for k, v in record.items()}
    return hashes


def _save_dedup_index(index_path: Path, hashes: dict[str, dict[str, str]]) -> None:
    payload = {"version": DEDUP_INDEX_VERSION, "hashes": hashes}
    _atomic_write_text(index_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")


# ---------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------


def _validate_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InboxError(f"{label} must be a non-empty string")
    if _ID_RE.fullmatch(value) is None or ".." in value:
        raise InboxError(
            f"{label} {value!r} is invalid: use letters, digits, '.', '_' or '-' "
            "(must start alphanumeric, no '..', no path separators)"
        )
    return value


def _snapshot_source(source_dir: Path) -> dict[str, tuple[int, int, str]]:
    """Read-only fingerprint of the source's immediate children."""
    snap: dict[str, tuple[int, int, str]] = {}
    for entry in sorted(source_dir.iterdir(), key=lambda p: p.name):
        st = entry.lstat()
        if entry.is_symlink():
            kind = "symlink"
        elif entry.is_file():
            kind = "file"
        else:
            kind = "other"
        snap[entry.name] = (st.st_size, st.st_mtime_ns, kind)
    return snap


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _unique_dest_name(batch_dir: Path, name: str, digest: str) -> str:
    candidate = batch_dir / name
    if not candidate.exists() and not candidate.is_symlink():
        return name
    if candidate.is_file() and not candidate.is_symlink() and compute_sha256(candidate) == digest:
        return name
    stem, suffix = Path(name).stem, Path(name).suffix
    for length in (8, 12, 16, 64):
        alt = f"{stem}-{digest[:length]}{suffix}"
        target = batch_dir / alt
        if not target.exists() and not target.is_symlink():
            return alt
        if target.is_file() and not target.is_symlink() and compute_sha256(target) == digest:
            return alt
    raise InboxError(f"cannot find a free destination name for {name!r}")


def _load_previous_files(manifest_path: Path) -> list[dict[str, Any]]:
    if manifest_path.is_symlink():
        raise InboxError(f"batch manifest is a symlink: {str(manifest_path)!r}")
    if not manifest_path.exists():
        return []
    try:
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = previous["files"]
        if not isinstance(files, list) or not all(isinstance(f, dict) for f in files):
            raise TypeError("files must be a list of objects")
        return [dict(f) for f in files]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise InboxError(f"existing batch manifest {str(manifest_path)!r} is corrupt") from exc


def ingest_drop_batch(
    source_dir: Path,
    config: FanAgentConfig,
    *,
    drop_id: str,
    batch_id: str | None = None,
    source_origin: str = "local_fixture",
) -> DropBatch:
    """Copy new, unique media from ``source_dir`` into ``inbox_dir / batch_id``.

    ``source_dir`` is strictly read-only. Symlinks and disallowed extensions are
    skipped and recorded in ``batch_manifest.json``. Files whose SHA-256 was
    already ingested (in this or any earlier batch) are skipped and counted in
    ``dedup_skipped``. Re-using a ``batch_id`` merges new files into that
    batch's manifest, so history is never dropped.
    """
    if not isinstance(config, FanAgentConfig):
        raise InboxError("config must be a FanAgentConfig")
    drop_id = _validate_id(drop_id, "drop_id")
    if batch_id is None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        batch_id = f"{drop_id}-{stamp}"
    batch_id = _validate_id(batch_id, "batch_id")
    if batch_id in _RESERVED_BATCH_IDS:
        raise InboxError(f"batch_id {batch_id!r} is reserved")
    if source_origin not in _SOURCE_ORIGINS:
        raise InboxError(f"source_origin must be one of {', '.join(_SOURCE_ORIGINS)}")

    source = Path(source_dir)
    if source.is_symlink():
        raise InboxError(f"source_dir is a symlink; refusing to follow it: {str(source)!r}")
    if not source.exists():
        raise InboxError(f"source_dir does not exist: {str(source)!r}")
    if not source.is_dir():
        raise InboxError(f"source_dir is not a directory: {str(source)!r}")
    source_resolved = source.resolve(strict=True)

    if config.inbox_dir is None:
        raise InboxError("inbox_dir is not configured")
    inbox_dir = _durable(Path(config.inbox_dir), "inbox_dir")
    batch_dir = _durable(inbox_dir / batch_id, "batch destination")
    if batch_dir.exists() and not batch_dir.is_dir():
        raise InboxError(f"batch destination exists and is not a directory: {str(batch_dir)!r}")
    if batch_dir == source_resolved or source_resolved in batch_dir.parents:
        raise InboxError("batch destination must not be inside source_dir (source is read-only)")
    if batch_dir in source_resolved.parents:
        raise InboxError("source_dir must not be inside the batch destination")

    index_path = _durable(inbox_dir / DEDUP_INDEX_NAME, "dedup index")
    index = _load_dedup_index(index_path)

    before = _snapshot_source(source)

    candidates: list[tuple[str, Path, str, int]] = []
    skipped: list[dict[str, str]] = []
    duplicates: list[dict[str, str]] = []
    seen_in_batch: set[str] = set()
    dedup_skipped = 0

    for entry in sorted(source.iterdir(), key=lambda p: p.name):
        name = entry.name
        if entry.is_symlink():
            skipped.append({"name": name, "reason": "symlink"})
            continue
        if entry.is_dir():
            skipped.append({"name": name, "reason": "directory_not_scanned"})
            continue
        if not entry.is_file():
            skipped.append({"name": name, "reason": "not_a_regular_file"})
            continue
        if entry.suffix.lower() not in ALLOWED_MEDIA_EXTENSIONS:
            skipped.append({"name": name, "reason": "disallowed_extension"})
            continue
        digest = compute_sha256(entry)
        if digest in index or digest in seen_in_batch:
            dedup_skipped += 1
            duplicates.append({"name": name, "sha256": digest, "reason": "duplicate_sha256"})
            continue
        seen_in_batch.add(digest)
        candidates.append((name, entry, digest, entry.stat().st_size))

    inbox_dir.mkdir(parents=True, exist_ok=True)
    batch_dir.mkdir(parents=True, exist_ok=True)
    previous_files = _load_previous_files(batch_dir / BATCH_MANIFEST_NAME)

    new_files: list[dict[str, Any]] = []
    for name, src, digest, size in candidates:
        stored = _unique_dest_name(batch_dir, name, digest)
        dest = batch_dir / stored
        try:
            shutil.copyfile(src, dest, follow_symlinks=False)
        except OSError as exc:
            raise InboxError(f"cannot copy {name!r}: {exc.strerror}") from exc
        if compute_sha256(dest) != digest:
            dest.unlink(missing_ok=True)
            raise InboxError(f"copied file {stored!r} does not match source hash")
        new_files.append(
            {"path": stored, "source_name": name, "sha256": digest, "size_bytes": size}
        )
        index[digest] = {"batch_id": batch_id, "path": stored, "drop_id": drop_id}

    known = {f.get("path") for f in previous_files}
    all_files = previous_files + [f for f in new_files if f["path"] not in known]
    all_files.sort(key=lambda f: str(f.get("path")))

    try:
        batch = DropBatch(
            batch_id=batch_id,
            drop_id=drop_id,
            created_at_utc=_utc_now(),
            source_origin=source_origin,
            files=all_files,
            dedup_skipped=dedup_skipped,
        )
    except SchemaError as exc:
        raise InboxError(f"invalid drop batch: {exc}") from exc

    manifest = batch.to_dict()
    manifest.update(
        {
            "source_dir": str(source_resolved),
            "new_files_this_pull": [f["path"] for f in new_files],
            "duplicates": duplicates,
            "skipped": skipped,
        }
    )
    _atomic_write_text(
        batch_dir / BATCH_MANIFEST_NAME, json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    )
    write_sha256sums(batch_dir, [str(f["path"]) for f in all_files] + [BATCH_MANIFEST_NAME])
    _save_dedup_index(index_path, index)

    if _snapshot_source(source) != before:
        raise InboxError("source_dir changed during ingest; source must remain read-only")
    return batch
