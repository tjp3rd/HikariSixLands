"""Box-side verifier and archive helpers for Send to Filmora bundles.

Mirrors the laptop checks in PLAN-v3 section 4.11 ("Verification on the laptop",
steps 1-5) on the Linux box: join archive parts, check the archive sha256,
reject unsafe archive entries, check manifest.json against its recorded sha256,
check every listed file's sha256 and size, fail on missing, changed or
unexpected files, check that every media reference in the portable XML points
to a verified file, and refuse to place a bundle where its revision exists.

Path and name rules come from PLAN-v3 section 4.11 "Checks before leaving the
box": relative paths with forward slashes; reject absolute paths, drive
letters, parent-directory segments and symlinks; short ASCII names; reject the
characters Windows does not allow, reserved Windows device names, trailing
dots and spaces, and names that differ only by letter case.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from xml.etree import ElementTree

# "Split the ZIP into numbered parts of at most 90 MiB" (PLAN-v3 section 4.11, delivery option A, large bundle).
MIB = 1024 * 1024
MAX_PART_BYTES = 90 * MIB
PART_SUFFIX_DIGITS = 3  # OPEN: the part-name format is not specified; ".partNNN" is this implementation's choice.

MANIFEST_NAME = "manifest.json"
PORTABLE_XML_NAME = "timeline_relative.xml"

# "reject characters Windows does not allow in names (angle brackets, colon, double quote,
# slashes, vertical bar, question mark, asterisk)" (PLAN-v3 section 4.11).
WINDOWS_INVALID_CHARS = frozenset('<>:"/\\|?*')
# Reserved Windows device names (PLAN-v3 section 4.11). The base list is the documented set.
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
_DRIVE = re.compile(r"^[A-Za-z]:")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class FilmoraBundleError(RuntimeError):
    """A bundle input, path, name or verification check failed. Any failure stops the send."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def name_problem(name: str) -> str | None:
    """Return why one path component is not a safe Windows/portable name, or None."""
    if not name:
        return "empty name"
    if name in (".", ".."):
        return "dot or parent-directory segment"
    try:
        name.encode("ascii")
    except UnicodeEncodeError:
        return "non-ASCII character"
    bad = sorted({c for c in name if c in WINDOWS_INVALID_CHARS or ord(c) < 32})
    if bad:
        return "character Windows does not allow: " + " ".join(repr(c) for c in bad)
    if name[-1] in ". ":
        return "trailing dot or space"
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    if stem in WINDOWS_RESERVED_NAMES:
        return f"reserved Windows device name {stem}"
    return None


def relative_path_problem(value: object) -> str | None:
    """Return why a bundle-relative path is unsafe, or None."""
    if not isinstance(value, str) or not value:
        return "empty path"
    if "\\" in value:
        return "backslash (forward slashes required)"
    if value.startswith("/"):
        return "absolute path"
    if _DRIVE.match(value):
        return "drive letter"
    if "://" in value:
        return "URL scheme"
    for part in value.split("/"):
        if part == "..":
            return "parent-directory segment"
        problem = name_problem(part)
        if problem:
            return f"{part!r}: {problem}"
    return None


def check_relative_path(value: object, label: str) -> str:
    problem = relative_path_problem(value)
    if problem:
        raise FilmoraBundleError(f"{label}: unsafe path {value!r}: {problem}")
    return str(value)


def check_name_set(paths: list[str], label: str) -> None:
    """Reject names that differ only by letter case (PLAN-v3 section 4.11)."""
    seen: dict[str, str] = {}
    for p in paths:
        key = p.lower()
        if key in seen and seen[key] != p:
            raise FilmoraBundleError(f"{label}: names differ only by letter case: {seen[key]!r} and {p!r}")
        seen[key] = p


def reject_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise FilmoraBundleError(f"{label}: symlink rejected: {path.name}")


# --------------------------------------------------------------------------- #
# Deterministic ZIP, split and rejoin
# --------------------------------------------------------------------------- #
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)


def write_deterministic_zip(bundle_dir: Path, zip_path: Path, root_name: str) -> list[str]:
    """Zip the bundle folder with fixed timestamps and sorted entries; entries start with root_name/."""
    check_relative_path(root_name, "zip root name")
    files = sorted(p for p in bundle_dir.rglob("*") if p.is_file() or p.is_symlink())
    names: list[str] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in files:
            reject_symlink(p, "bundle file")
            rel = p.relative_to(bundle_dir).as_posix()
            check_relative_path(rel, "bundle file")
            arc = f"{root_name}/{rel}"
            info = zipfile.ZipInfo(arc, date_time=_FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            info.create_system = 3
            zf.writestr(info, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            names.append(arc)
    check_name_set(names, "zip entries")
    return names


def split_archive(zip_path: Path, parts_dir: Path, max_part_bytes: int = MAX_PART_BYTES) -> list[dict[str, Any]]:
    """Split the ZIP into numbered parts of at most max_part_bytes; return name, bytes, sha256 per part."""
    if type(max_part_bytes) is not int or not 0 < max_part_bytes <= MAX_PART_BYTES:
        raise FilmoraBundleError(f"max_part_bytes must be an integer in 1..{MAX_PART_BYTES}")
    parts_dir.mkdir(parents=True, exist_ok=True)
    data = zip_path.read_bytes()
    chunks = [data[i:i + max_part_bytes] for i in range(0, len(data), max_part_bytes)] or [b""]
    out = []
    for i, chunk in enumerate(chunks, 1):
        name = f"{zip_path.name}.part{i:0{PART_SUFFIX_DIGITS}d}"
        (parts_dir / name).write_bytes(chunk)
        out.append({"name": name, "bytes": len(chunk), "sha256": sha256_bytes(chunk)})
    return out


def join_parts(part_paths: list[Path], dest: Path, expected_parts: list[dict[str, Any]] | None = None) -> str:
    """Join numbered parts in order (laptop step 1) and return the joined archive sha256."""
    if not part_paths:
        raise FilmoraBundleError("no archive parts to join")
    ordered = sorted(part_paths, key=lambda p: p.name)
    if expected_parts is not None:
        if [p["name"] for p in expected_parts] != [p.name for p in ordered]:
            raise FilmoraBundleError("archive parts do not match the recorded part list")
        for rec, p in zip(expected_parts, ordered, strict=True):
            if sha256_file(p) != rec["sha256"] or p.stat().st_size != rec["bytes"]:
                raise FilmoraBundleError(f"archive part changed: {p.name}")
    with open(dest, "wb") as out:
        for p in ordered:
            out.write(p.read_bytes())
    return sha256_file(dest)


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #
def archive_entry_problem(info: zipfile.ZipInfo) -> str | None:
    mode = info.external_attr >> 16
    if stat.S_ISLNK(mode):
        return "symlink entry"
    name = info.filename
    if name.endswith("/"):
        name = name[:-1]
    return relative_path_problem(name)


def check_archive_entries(zip_path: Path) -> list[str]:
    """Reject archive entries with unsafe paths (laptop step 2)."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as exc:
        raise FilmoraBundleError(f"archive is not a valid ZIP: {exc}") from exc
    names = []
    for info in infos:
        problem = archive_entry_problem(info)
        if problem:
            raise FilmoraBundleError(f"unsafe archive entry {info.filename!r}: {problem}")
        names.append(info.filename)
    if len(set(names)) != len(names):
        raise FilmoraBundleError("archive has duplicate entries")
    check_name_set(names, "archive entries")
    return names


def extract_checked(zip_path: Path, staging: Path) -> None:
    check_archive_entries(zip_path)
    if staging.exists():
        raise FilmoraBundleError(f"staging folder already exists: {staging.name}")
    staging.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            target = staging / PurePosixPath(info.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def xml_media_references(xml_path: Path) -> list[str]:
    try:
        root = ElementTree.parse(xml_path).getroot()
    except ElementTree.ParseError as exc:
        raise FilmoraBundleError(f"{xml_path.name}: XML does not parse: {exc}") from exc
    if root.tag != "xmeml":
        raise FilmoraBundleError(f"{xml_path.name}: root element is {root.tag!r}, expected 'xmeml'")
    return [(e.text or "") for e in root.iter("pathurl")]


def verify_bundle_dir(bundle_dir: Path, expected_manifest_sha256: str) -> dict[str, Any]:
    """Laptop steps 3-4 on an extracted bundle folder. Returns a report; raises on any failure."""
    bundle_dir = Path(bundle_dir)
    errors: list[str] = []
    manifest_path = bundle_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise FilmoraBundleError("manifest.json is missing")
    if not _SHA256.match(expected_manifest_sha256 or ""):
        raise FilmoraBundleError("expected manifest sha256 is not a sha256 hex digest")
    got = sha256_file(manifest_path)
    if got != expected_manifest_sha256:
        raise FilmoraBundleError("manifest.json sha256 does not match the value recorded on the box")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    listed: dict[str, dict[str, Any]] = {}
    for entry in manifest.get("files", []):
        rel = check_relative_path(entry.get("path"), "manifest file path")
        if rel == MANIFEST_NAME:
            raise FilmoraBundleError("manifest must not list itself")
        listed[rel] = entry
    check_name_set(list(listed), "manifest")
    present: set[str] = set()
    for p in sorted(bundle_dir.rglob("*")):
        if p.is_symlink():
            errors.append(f"symlink in bundle: {p.relative_to(bundle_dir).as_posix()}")
            continue
        if p.is_file():
            present.add(p.relative_to(bundle_dir).as_posix())
    for rel in sorted(present - set(listed) - {MANIFEST_NAME}):
        errors.append(f"unexpected file: {rel}")
    for rel, entry in sorted(listed.items()):
        p = bundle_dir / rel
        if rel not in present:
            errors.append(f"missing file: {rel}")
            continue
        if p.stat().st_size != entry.get("bytes"):
            errors.append(f"size changed: {rel}")
        if sha256_file(p) != entry.get("sha256"):
            errors.append(f"sha256 changed: {rel}")
    xml_path = bundle_dir / PORTABLE_XML_NAME
    refs: list[str] = []
    if not xml_path.is_file():
        errors.append(f"{PORTABLE_XML_NAME} is missing")
    else:
        refs = xml_media_references(xml_path)
        for ref in refs:
            problem = relative_path_problem(ref)
            if problem:
                errors.append(f"XML media reference {ref!r}: {problem}")
            elif ref not in listed:
                errors.append(f"XML media reference {ref!r} is not a verified manifest file")
    if errors:
        raise FilmoraBundleError("bundle verification failed: " + "; ".join(errors))
    return {"passed": True, "files_checked": len(listed), "xml_references": len(refs),
            "manifest_sha256": got}


def place_revision(staging_bundle: Path, inbox_project_dir: Path, revision: str) -> Path:
    """Laptop step 5: move to the revision folder only if it does not exist; never overwrite."""
    problem = name_problem(revision)
    if problem:
        raise FilmoraBundleError(f"revision {revision!r}: {problem}")
    dest = Path(inbox_project_dir) / revision
    if dest.exists() or dest.is_symlink():
        raise FilmoraBundleError(f"revision {revision} already exists; refusing to overwrite")
    Path(inbox_project_dir).mkdir(parents=True, exist_ok=True)
    os.rename(staging_bundle, dest)
    return dest


def verify_delivery(
    parts: list[Path],
    work_dir: Path,
    *,
    expected_zip_sha256: str,
    expected_manifest_sha256: str,
    expected_parts: list[dict[str, Any]] | None = None,
    inbox_project_dir: Path | None = None,
    revision: str | None = None,
) -> dict[str, Any]:
    """Run laptop steps 1-5 on the box: join, hash, safe-extract, verify, optional no-overwrite placement."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    joined = work_dir / "joined.zip"
    if joined.exists():
        joined.unlink()
    zip_sha = join_parts([Path(p) for p in parts], joined, expected_parts)
    if zip_sha != expected_zip_sha256:
        raise FilmoraBundleError("archive sha256 does not match the value recorded on the box")
    staging = work_dir / "staging"
    extract_checked(joined, staging)
    roots = sorted(staging.iterdir())
    bundle_dir = roots[0] if len(roots) == 1 and roots[0].is_dir() else staging
    report = verify_bundle_dir(bundle_dir, expected_manifest_sha256)
    report["zip_sha256"] = zip_sha
    if inbox_project_dir is not None and revision is not None:
        report["placed_at"] = str(place_revision(bundle_dir, Path(inbox_project_dir), revision))
    return report


__all__ = [
    "MAX_PART_BYTES",
    "FilmoraBundleError",
    "check_archive_entries",
    "check_name_set",
    "check_relative_path",
    "join_parts",
    "name_problem",
    "place_revision",
    "relative_path_problem",
    "sha256_file",
    "split_archive",
    "verify_bundle_dir",
    "verify_delivery",
    "write_deterministic_zip",
]
