"""Reproducible release bundle and SHA256SUMS packager.

build_release_package(release_id, artifacts, out_dir, archive=False) copies the
given artifact files into out_dir/<safe_release_id>/ and writes two integrity
files beside them:

- release_manifest.json: deterministic JSON (sorted keys, 2-space indent,
  trailing newline) listing the release id, the safe id, and every artifact
  with its package-relative POSIX path, SHA-256 digest and byte size.
- SHA256SUMS: coreutils-compatible lines "<sha256>  <path>", sorted by path,
  covering every artifact and release_manifest.json (never itself).

When archive=True a <safe_release_id>.tar.gz is written in out_dir next to the
package directory. Its members live under <safe_release_id>/, are sorted by
name, and carry fixed metadata (mtime=0, uid=0, gid=0, uname="", gname="",
mode 0o644); the gzip header uses mtime=0 and an empty file name, so repeated
builds of identical inputs are bit-identical.

Artifacts may be given as:

- a mapping of package-relative destination path to source file path;
- a sequence of source file paths, or of (destination, source) pairs.

Sequence sources are stored under their file name when absolute, or under
their normalized relative path when relative. A source that is a directory is
expanded recursively (sorted, symlinks refused) and keeps its internal
structure below the destination prefix.

Guarantees:
- Containment: safe_release_id() reduces any id to one filesystem-safe path
  component, and the resolved package directory is checked to be a direct
  child of the resolved out_dir.
- Portable paths only: manifest and SHA256SUMS paths are package-relative POSIX
  paths; result paths are relative to out_dir. Absolute paths, drive letters,
  backslashes, NUL and ".." components are rejected.
- Rebuilds replace the previous package of the same id, so stale files never
  linger; staging directories are removed on failure.
- Verification never raises for a bad package: it returns a report with
  "passed" and a sorted list of errors.

Standard library only, offline, deterministic, and free of network access.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

MANIFEST_NAME = "release_manifest.json"
SUMS_NAME = "SHA256SUMS"
ARCHIVE_SUFFIX = ".tar.gz"
MANIFEST_FORMAT = "animepipe-release-package"
MANIFEST_VERSION = 1
DEFAULT_RELEASE_ID = "release"
MAX_RELEASE_ID_LENGTH = 128

_RESERVED_NAMES = frozenset({MANIFEST_NAME, SUMS_NAME})
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SUMS_LINE_RE = re.compile(r"^([0-9a-f]{64}) [ *](.+)$")

__all__ = [
    "PackageResult",
    "ReleaseManifest",
    "build_release_package",
    "safe_release_id",
    "verify_release_package",
]


class ReleasePackageError(ValueError):
    """Raised when a release package input, path, or artifact is invalid."""


@dataclass(frozen=True)
class ReleaseManifest:
    """Contents of release_manifest.json. All file paths are package-relative POSIX paths."""

    release_id: str
    safe_release_id: str
    files: tuple[dict[str, Any], ...]
    total_bytes: int

    @property
    def file_count(self) -> int:
        return len(self.files)

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_count": len(self.files),
            "files": [dict(f) for f in self.files],
            "format": MANIFEST_FORMAT,
            "release_id": self.release_id,
            "safe_release_id": self.safe_release_id,
            "sha256sums": SUMS_NAME,
            "total_bytes": self.total_bytes,
            "version": MANIFEST_VERSION,
        }


@dataclass(frozen=True)
class PackageResult:
    """Result of build_release_package. All paths are relative to out_dir (POSIX)."""

    release_id: str
    safe_release_id: str
    package_dir: str
    manifest_path: str
    sha256sums_path: str
    archive_path: str | None
    archive_sha256: str | None
    files: tuple[str, ...]
    total_bytes: int

    @property
    def file_count(self) -> int:
        return len(self.files)

    def to_dict(self) -> dict[str, Any]:
        return {
            "release_id": self.release_id,
            "safe_release_id": self.safe_release_id,
            "package_dir": self.package_dir,
            "manifest_path": self.manifest_path,
            "sha256sums_path": self.sha256sums_path,
            "archive_path": self.archive_path,
            "archive_sha256": self.archive_sha256,
            "files": list(self.files),
            "file_count": len(self.files),
            "total_bytes": self.total_bytes,
        }


# --------------------------------------------------------------------------- #
# Identifiers and paths
# --------------------------------------------------------------------------- #
def safe_release_id(release_id: Any) -> str:
    """Filesystem-safe single path component for a release id (no separators or '..')."""
    raw = "" if release_id is None else str(release_id)
    cleaned = "".join(c if (c.isascii() and (c.isalnum() or c in "-_.")) else "_" for c in raw)
    cleaned = cleaned.strip("._-")
    cleaned = cleaned[:MAX_RELEASE_ID_LENGTH].strip("._-")
    if not cleaned or set(cleaned) <= {"."}:
        return DEFAULT_RELEASE_ID
    return cleaned


def _portable_rel(value: Any, what: str) -> str:
    if isinstance(value, Path):
        value = value.as_posix()
    if not isinstance(value, str) or not value.strip():
        raise ReleasePackageError(f"{what} must be a non-empty string")
    if "\x00" in value:
        raise ReleasePackageError(f"{what} must not contain NUL")
    if "\\" in value:
        raise ReleasePackageError(f"{what} must use '/' separators: {value!r}")
    if (
        value.startswith("/")
        or value.startswith("~")
        or _DRIVE_RE.match(value)
        or PureWindowsPath(value).is_absolute()
    ):
        raise ReleasePackageError(f"{what} must be a relative path: {value!r}")
    parts: list[str] = []
    for part in PurePosixPath(value).parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise ReleasePackageError(f"{what} must not contain '..': {value!r}")
        parts.append(part)
    if not parts:
        raise ReleasePackageError(f"{what} must name a file: {value!r}")
    rel = "/".join(parts)
    if len(parts) == 1 and parts[0] in _RESERVED_NAMES:
        raise ReleasePackageError(f"{what} uses a reserved name: {rel!r}")
    return rel


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


# --------------------------------------------------------------------------- #
# Artifact collection
# --------------------------------------------------------------------------- #
def _default_dest(source: Path, raw: str) -> str:
    if source.is_absolute() or PureWindowsPath(raw).is_absolute() or raw.startswith("~"):
        return source.name
    return raw


def _expand_source(source: Path, dest_prefix: str, out_res: Path) -> dict[str, Path]:
    if source.is_symlink():
        raise ReleasePackageError(f"refusing symlink artifact: {source.name!r}")
    if source.is_file():
        return {dest_prefix: source}
    if source.is_dir():
        if _is_within(out_res, source.resolve()):
            raise ReleasePackageError(f"artifact directory contains the output directory: {source.name!r}")
        found: dict[str, Path] = {}
        for dirpath, dirnames, filenames in os.walk(source):
            dirnames.sort()
            for d in dirnames:
                if Path(dirpath, d).is_symlink():
                    raise ReleasePackageError(f"refusing symlink inside artifact directory: {d!r}")
            for name in sorted(filenames):
                p = Path(dirpath, name)
                if p.is_symlink():
                    raise ReleasePackageError(f"refusing symlink inside artifact directory: {name!r}")
                if not p.is_file():
                    raise ReleasePackageError(f"artifact is not a regular file: {name!r}")
                inner = p.relative_to(source).as_posix()
                found[f"{dest_prefix}/{inner}"] = p
        return found
    if not source.exists():
        raise ReleasePackageError(f"artifact does not exist: {source.name!r}")
    raise ReleasePackageError(f"artifact is not a regular file: {source.name!r}")


def _iter_entries(artifacts: Any) -> list[tuple[Any, Any]]:
    if isinstance(artifacts, (str, Path)):
        return [(None, artifacts)]
    entries: list[tuple[Any, Any]] = []
    if isinstance(artifacts, Mapping):
        for dest, source in artifacts.items():
            entries.append((dest, source))
        return entries
    if isinstance(artifacts, Iterable):
        for item in artifacts:
            if isinstance(item, (tuple, list)):
                if len(item) != 2:
                    raise ReleasePackageError("artifact pairs must be (destination, source)")
                entries.append((item[0], item[1]))
            else:
                entries.append((None, item))
        return entries
    raise ReleasePackageError("artifacts must be a mapping or a sequence of paths")


def _collect(artifacts: Any, out_res: Path) -> dict[str, Path]:
    collected: dict[str, Path] = {}
    for dest, source in _iter_entries(artifacts):
        if not isinstance(source, (str, Path)) or not str(source):
            raise ReleasePackageError("artifact source must be a non-empty path")
        src = Path(source)
        if dest is None:
            raw = str(source)
            prefix_raw = _default_dest(src, raw)
            if src.is_dir() and not src.is_symlink():
                prefix_raw = prefix_raw.rstrip("/") or src.name
            prefix = _portable_rel(prefix_raw, "artifact destination")
        else:
            prefix = _portable_rel(dest, "artifact destination")
        for rel, path in _expand_source(src, prefix, out_res).items():
            rel = _portable_rel(rel, "artifact destination")
            if rel in collected and collected[rel].resolve() != path.resolve():
                raise ReleasePackageError(f"duplicate artifact destination: {rel!r}")
            collected[rel] = path
    return collected


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #
def _json_text(doc: Any) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _sums_text(digests: Mapping[str, str]) -> str:
    return "".join(f"{digests[name]}  {name}\n" for name in sorted(digests))


def _tar_gz_bytes(members: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name in sorted(members):
            data = members[name]
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mode = 0o644
            info.type = tarfile.REGTYPE
            tar.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0, compresslevel=9) as gz:
        gz.write(buf.getvalue())
    return out.getvalue()


def _replace_dir(staging: Path, target: Path) -> None:
    backup: Path | None = None
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_dir():
            raise ReleasePackageError(f"package path exists and is not a directory: {target.name!r}")
        backup = Path(tempfile.mkdtemp(prefix=".release-old-", dir=str(target.parent)))
        backup.rmdir()
        os.replace(target, backup)
    try:
        os.replace(staging, target)
    except BaseException:
        if backup is not None:
            os.replace(backup, target)
        raise
    if backup is not None:
        shutil.rmtree(backup)


def _stage_members(staging: Path, safe: str) -> dict[str, bytes]:
    members: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(staging):
        dirnames.sort()
        for name in sorted(filenames):
            p = Path(dirpath, name)
            members[f"{safe}/{p.relative_to(staging).as_posix()}"] = p.read_bytes()
    return members


def _normalize_packaged_provenance_ledgers(
    staging: Path,
    digests: dict[str, str],
    packaged_meta: dict[str, tuple[str, int]],
) -> None:
    """Rewrite flat provenance.json entry paths to package-relative paths when packaged nested."""
    for rel in sorted(packaged_meta):
        if rel != "provenance.json" and not rel.endswith("/provenance.json"):
            continue
        dst = staging.joinpath(*rel.split("/"))
        try:
            data = json.loads(dst.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            continue
        changed = False
        other_rels = [k for k in sorted(packaged_meta) if k != rel]
        for entry in data["entries"]:
            if not isinstance(entry, dict):
                continue
            raw_path = entry.get("path")
            if not isinstance(raw_path, str) or not raw_path or raw_path in packaged_meta:
                continue
            norm_path = PurePosixPath(raw_path.replace("\\", "/")).as_posix()
            if norm_path in packaged_meta:
                entry["path"] = norm_path
                changed = True
                continue
            suffix = f"/{norm_path}"
            suffix_matches = [k for k in other_rels if k.endswith(suffix)]
            sha = entry.get("sha256")
            size = entry.get("size_bytes")
            matched: str | None = None
            if len(suffix_matches) == 1:
                matched = suffix_matches[0]
            elif len(suffix_matches) > 1 and isinstance(sha, str) and isinstance(size, int):
                exact = [k for k in suffix_matches if packaged_meta[k] == (sha.lower(), size)]
                if len(exact) == 1:
                    matched = exact[0]
            elif not suffix_matches and isinstance(sha, str) and isinstance(size, int):
                exact = [k for k in other_rels if packaged_meta[k] == (sha.lower(), size)]
                if len(exact) == 1:
                    matched = exact[0]
            if matched is not None:
                entry["path"] = matched
                changed = True
        if changed:
            data["entries"].sort(key=lambda e: str(e.get("path", "")) if isinstance(e, dict) else "")
            dst.write_text(_json_text(data), encoding="utf-8")
            new_digest = _sha256_file(dst)
            new_size = dst.stat().st_size
            digests[rel] = new_digest
            packaged_meta[rel] = (new_digest, new_size)


def build_release_package(
    release_id: Any,
    artifacts: Any,
    out_dir: str | Path,
    archive: bool = False,
) -> PackageResult:
    """Build a reproducible release package under out_dir/<safe_release_id>/."""
    if not isinstance(archive, bool):
        raise ReleasePackageError("archive must be a boolean")
    safe = safe_release_id(release_id)
    rid = "" if release_id is None else str(release_id)
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    if not out_root.is_dir():
        raise ReleasePackageError("out_dir exists and is not a directory")
    out_res = out_root.resolve()
    target = out_root / safe
    if target.is_symlink():
        raise ReleasePackageError(f"package path is a symlink: {safe!r}")
    target_res = target.resolve()
    if target_res.parent != out_res or target_res == out_res:
        raise ReleasePackageError(f"release id escapes out_dir: {safe!r}")

    collected = _collect(artifacts, out_res)

    staging = Path(tempfile.mkdtemp(prefix=".release-staging-", dir=str(out_root)))
    archive_tmp: Path | None = None
    archive_name: str | None = None
    archive_sha: str | None = None
    total = 0
    try:
        files: list[dict[str, Any]] = []
        digests: dict[str, str] = {}
        packaged_meta: dict[str, tuple[str, int]] = {}
        for rel in sorted(collected):
            src = collected[rel]
            dst = staging.joinpath(*rel.split("/"))
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            digest = _sha256_file(dst)
            size = dst.stat().st_size
            digests[rel] = digest
            packaged_meta[rel] = (digest, size)

        _normalize_packaged_provenance_ledgers(staging, digests, packaged_meta)

        for rel in sorted(collected):
            digest, size = packaged_meta[rel]
            total += size
            files.append({"path": rel, "sha256": digest, "size_bytes": size})

        manifest = ReleaseManifest(
            release_id=rid,
            safe_release_id=safe,
            files=tuple(files),
            total_bytes=total,
        )
        manifest_path = staging / MANIFEST_NAME
        manifest_path.write_text(_json_text(manifest.to_dict()), encoding="utf-8")
        digests[MANIFEST_NAME] = _sha256_file(manifest_path)
        (staging / SUMS_NAME).write_text(_sums_text(digests), encoding="utf-8")

        if archive:
            data = _tar_gz_bytes(_stage_members(staging, safe))
            archive_name = f"{safe}{ARCHIVE_SUFFIX}"
            fd, tmp = tempfile.mkstemp(prefix=".release-archive-", suffix=".tmp", dir=str(out_root))
            archive_tmp = Path(tmp)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            archive_sha = hashlib.sha256(data).hexdigest()
            final_archive = out_root / archive_name
            if final_archive.is_dir() and not final_archive.is_symlink():
                raise ReleasePackageError(f"archive path is a directory: {archive_name!r}")

        _replace_dir(staging, target)
        if archive_tmp is not None and archive_name is not None:
            os.replace(archive_tmp, out_root / archive_name)
            archive_tmp = None
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if archive_tmp is not None and archive_tmp.exists():
            archive_tmp.unlink()

    return PackageResult(
        release_id=rid,
        safe_release_id=safe,
        package_dir=safe,
        manifest_path=f"{safe}/{MANIFEST_NAME}",
        sha256sums_path=f"{safe}/{SUMS_NAME}",
        archive_path=archive_name,
        archive_sha256=archive_sha,
        files=tuple(sorted(collected)),
        total_bytes=total,
    )


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #
def _list_package_files(root: Path, errors: list[str]) -> set[str]:
    found: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for d in list(dirnames):
            if Path(dirpath, d).is_symlink():
                errors.append(f"symlink directory in package: {Path(dirpath, d).relative_to(root).as_posix()}")
                dirnames.remove(d)
        for name in sorted(filenames):
            p = Path(dirpath, name)
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                errors.append(f"symlink in package: {rel}")
                continue
            if not p.is_file():
                errors.append(f"not a regular file: {rel}")
                continue
            found.add(rel)
    return found


def _check_listed_path(value: Any, errors: list[str], where: str) -> str | None:
    if value == MANIFEST_NAME:
        return MANIFEST_NAME
    try:
        return _portable_rel(value, where)
    except ReleasePackageError as exc:
        errors.append(str(exc))
        return None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def verify_release_package(package_dir: str | Path) -> dict[str, Any]:
    """Verify a release package directory against its manifest and SHA256SUMS."""
    root = Path(package_dir)
    errors: list[str] = []
    report: dict[str, Any] = {
        "passed": False,
        "release_id": None,
        "safe_release_id": None,
        "checked_files": 0,
        "errors": errors,
    }
    if root.is_symlink() or not root.is_dir():
        errors.append("package directory does not exist or is not a directory")
        return report

    manifest_path = root / MANIFEST_NAME
    sums_path = root / SUMS_NAME
    manifest: dict[str, Any] | None = None
    if manifest_path.is_symlink() or not manifest_path.is_file():
        errors.append(f"missing {MANIFEST_NAME}")
    else:
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            loaded = None
            errors.append(f"{MANIFEST_NAME} is not valid UTF-8 JSON")
        if loaded is not None and not isinstance(loaded, dict):
            errors.append(f"{MANIFEST_NAME} must be a JSON object")
        elif isinstance(loaded, dict):
            manifest = loaded

    listed: dict[str, dict[str, Any]] = {}
    if manifest is not None:
        report["release_id"] = manifest.get("release_id")
        report["safe_release_id"] = manifest.get("safe_release_id")
        if manifest.get("format") != MANIFEST_FORMAT:
            errors.append(f"{MANIFEST_NAME} has an unknown format")
        safe = manifest.get("safe_release_id")
        if not isinstance(safe, str) or safe_release_id(safe) != safe:
            errors.append(f"{MANIFEST_NAME} safe_release_id is not filesystem-safe")
        entries = manifest.get("files")
        if not isinstance(entries, list):
            errors.append(f"{MANIFEST_NAME} files must be a list")
            entries = []
        order: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                errors.append(f"{MANIFEST_NAME} file entry must be an object")
                continue
            rel = _check_listed_path(entry.get("path"), errors, "manifest path")
            if rel is None:
                continue
            if rel in _RESERVED_NAMES:
                errors.append(f"manifest lists reserved file: {rel}")
                continue
            if rel in listed:
                errors.append(f"manifest lists duplicate path: {rel}")
                continue
            digest = entry.get("sha256")
            if not isinstance(digest, str) or not _SHA256_RE.match(digest):
                errors.append(f"manifest has invalid sha256 for {rel}")
            size = entry.get("size_bytes")
            if not _is_int(size) or size < 0:
                errors.append(f"manifest has invalid size_bytes for {rel}")
            listed[rel] = entry
            order.append(rel)
        if order != sorted(order):
            errors.append(f"{MANIFEST_NAME} files are not sorted by path")
        if manifest.get("file_count") != len(entries):
            errors.append(f"{MANIFEST_NAME} file_count does not match files")

    present = _list_package_files(root, errors)
    checked = 0
    total = 0
    for rel in sorted(listed):
        path = root.joinpath(*rel.split("/"))
        if rel not in present:
            errors.append(f"missing file: {rel}")
            continue
        if not _is_within(path.resolve(), root.resolve()):
            errors.append(f"file escapes package directory: {rel}")
            continue
        checked += 1
        actual = _sha256_file(path)
        size = path.stat().st_size
        total += size
        if listed[rel].get("sha256") != actual:
            errors.append(f"sha256 mismatch: {rel}")
        if listed[rel].get("size_bytes") != size:
            errors.append(f"size mismatch: {rel}")
    if manifest is not None and manifest.get("total_bytes") != total:
        errors.append(f"{MANIFEST_NAME} total_bytes does not match files")
    report["checked_files"] = checked

    expected_present = set(listed) | {MANIFEST_NAME, SUMS_NAME}
    for rel in sorted(present - expected_present):
        errors.append(f"unexpected file in package: {rel}")

    if sums_path.is_symlink() or not sums_path.is_file():
        errors.append(f"missing {SUMS_NAME}")
    else:
        try:
            text: str | None = sums_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = None
            errors.append(f"{SUMS_NAME} is not valid UTF-8")
        if text is not None:
            sums: dict[str, str] = {}
            sum_order: list[str] = []
            for lineno, line in enumerate(text.splitlines(), start=1):
                match = _SUMS_LINE_RE.match(line)
                if match is None:
                    errors.append(f"{SUMS_NAME} line {lineno} is malformed")
                    continue
                digest, raw_path = match.group(1), match.group(2)
                rel = _check_listed_path(raw_path, errors, f"{SUMS_NAME} path")
                if rel is None:
                    continue
                if rel == SUMS_NAME:
                    errors.append(f"{SUMS_NAME} lists itself")
                    continue
                if rel in sums:
                    errors.append(f"{SUMS_NAME} lists duplicate path: {rel}")
                    continue
                sums[rel] = digest
                sum_order.append(rel)
            if sum_order != sorted(sum_order):
                errors.append(f"{SUMS_NAME} is not sorted by path")
            expected_sums = set(listed) | {MANIFEST_NAME}
            for rel in sorted(expected_sums - set(sums)):
                errors.append(f"{SUMS_NAME} missing entry: {rel}")
            for rel in sorted(set(sums) - expected_sums):
                errors.append(f"{SUMS_NAME} unexpected entry: {rel}")
            for rel in sorted(set(sums) & present):
                if _sha256_file(root.joinpath(*rel.split("/"))) != sums[rel]:
                    errors.append(f"{SUMS_NAME} sha256 mismatch: {rel}")
            for rel in sorted(set(sums) & set(listed)):
                if listed[rel].get("sha256") != sums[rel]:
                    errors.append(f"{SUMS_NAME} disagrees with manifest: {rel}")

    errors.sort()
    report["passed"] = not errors
    return report
