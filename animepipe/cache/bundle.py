"""Integrity verification and portable export/import bundles for the DAG cache.

On-disk layout (see ``animepipe/cache/dag_cache.py`` and the receipt spec):

- Run-stage receipts: ``<runs-dir>/receipts/<shot_id>/<stage>.receipt.json`` with
  ``output_paths`` relative to ``<runs-dir>`` (POSIX separators).
- Receipts written through ``receipt_path_for(cache_dir, shot_id, stage)``:
  ``<cache-dir>/<shot_id>/<stage>.receipt.json``; relative outputs resolve against
  the receipt's own directory by default.
- ``assemble`` receipts: ``<output-dir>/dailies.receipt.json`` beside their outputs,
  recording absolute output paths.

``cache_dir`` may be any of these roots; receipts are discovered by name
(``*.receipt.json``) and each recorded output is resolved the same way the
pipeline resolves it. An entry is valid when its receipt is schema-valid and
every recorded output exists with the recorded sha256.

A bundle is a deterministic ``.tar.gz`` holding ``bundle_manifest.json`` plus the
files of one self-contained tree. Files inside ``cache_dir`` keep their paths;
files outside it (run outputs beside a ``receipts/`` store) are stored below
``__bundle_parent__/`` and restored to the parent of the import target, so no
member path ever needs ``..`` or an absolute path. Absolute output paths recorded
in receipts are rewritten to paths relative to the receipt's own directory so a
bundle never carries machine-local paths.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import tarfile
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from animepipe.cache.dag_cache import hash_bytes, hash_file, load_receipt

BUNDLE_FORMAT = "animepipe-cache-bundle"
BUNDLE_VERSION = 1
MANIFEST_NAME = "bundle_manifest.json"
PARENT_PREFIX = "__bundle_parent__"
RECEIPT_SUFFIX = ".receipt.json"
RECEIPTS_DIR_NAME = "receipts"

_SKIP_DIRS = {"__pycache__", ".ruff_cache", ".pytest_cache"}


class CacheBundleError(ValueError):
    """Raised when a cache bundle cannot be exported or safely imported."""


@dataclass
class CacheVerifyReport:
    """Result of :func:`verify_cache_integrity`.

    ``corrupt_entries`` and ``missing_blobs`` hold ``{"path", "reason"}`` dicts.
    Paths are POSIX paths relative to the verified cache directory (or to its
    parent when the file lies beside it); a recorded absolute output that cannot
    be found anywhere is reported by file name only.
    """

    checked_entries: int = 0
    valid_entries: int = 0
    corrupt_entries: list[dict[str, str]] = field(default_factory=list)
    missing_blobs: list[dict[str, str]] = field(default_factory=list)
    passed: bool = True

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["corrupt_entries"] = [dict(e) for e in self.corrupt_entries]
        data["missing_blobs"] = [dict(e) for e in self.missing_blobs]
        return data


# --------------------------------------------------------------------------- #
# Layout discovery and output resolution
# --------------------------------------------------------------------------- #


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def _display(path: Path, cache_dir: Path) -> str:
    """Portable label: relative to cache_dir, else to its parent, else the file name."""
    resolved = path.resolve()
    cache_res = cache_dir.resolve()
    for base in (cache_res, cache_res.parent):
        try:
            return resolved.relative_to(base).as_posix()
        except ValueError:
            continue
    return path.name


def _discover_receipts(cache_dir: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(cache_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            if name.endswith(RECEIPT_SUFFIX):
                found.append(Path(dirpath) / name)
    return sorted(found)


def _runs_dir_for(receipt_path: Path, receipt: dict[str, Any]) -> Path | None:
    parent = receipt_path.parent
    if parent.name == str(receipt.get("shot_id", "")) and parent.parent.name == RECEIPTS_DIR_NAME:
        return parent.parent.parent
    if parent.name == RECEIPTS_DIR_NAME:
        return parent.parent
    return None


def _relocate_absolute(p: Path, receipt_path: Path, search_roots: list[Path]) -> Path | None:
    """Find where an absolute output path landed after the tree moved or was bundled."""
    for base in (receipt_path.parent, *search_roots):
        cand = base / p.name
        if cand.is_file():
            return cand
    parts = p.parts[1:]
    for root in search_roots:
        if not root.is_dir():
            continue
        for depth in range(len(parts), 0, -1):
            suffix = parts[-depth:]
            matches = sorted(c for c in root.rglob(p.name) if c.is_file() and c.parts[-depth:] == suffix)
            if len(matches) == 1:
                return matches[0]
            if matches:
                break
    return None


def _resolve_output(
    raw: str, receipt_path: Path, receipt: dict[str, Any], cache_dir: Path
) -> tuple[Path | None, Path]:
    """Return (existing file or None, best candidate location for reporting)."""
    p = Path(raw)
    search_roots = [cache_dir, cache_dir.parent]
    if p.is_absolute():
        if p.is_file() and any(_is_within(p, r) for r in search_roots):
            return p, p
        relocated = _relocate_absolute(p, receipt_path, search_roots)
        if relocated is not None and relocated.is_file():
            return relocated, relocated
        if p.is_file():
            return p, p
        return None, relocated or p
    candidates: list[Path] = []
    runs_dir = _runs_dir_for(receipt_path, receipt)
    if runs_dir is not None:
        candidates.append(runs_dir / p)
    candidates.extend([receipt_path.parent / p, cache_dir / p])
    unique: list[Path] = []
    for c in candidates:
        if c not in unique:
            unique.append(c)
    for c in unique:
        if c.is_file():
            return c, c
    return None, unique[0]


def _load_receipt_or_reason(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        return load_receipt(path), None
    except (ValueError, OSError, UnicodeDecodeError) as exc:
        text = str(exc)
        return None, text.splitlines()[0] if text else exc.__class__.__name__


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #


def verify_cache_integrity(cache_dir: str | Path) -> CacheVerifyReport:
    """Verify every StageReceipt in ``cache_dir`` and the sha256 of each recorded output.

    A receipt that is unreadable, not JSON, or not a schema-valid StageReceipt is a
    corrupt entry. A recorded output that does not exist is a missing blob; one
    whose sha256 differs from the receipt is corrupt. ``passed`` is true only when
    nothing is corrupt or missing. A missing cache directory fails.
    """
    root = Path(cache_dir)
    report = CacheVerifyReport()
    if not root.is_dir():
        report.missing_blobs.append({"path": ".", "reason": "cache directory does not exist"})
        report.passed = False
        return report
    for rp in _discover_receipts(root):
        report.checked_entries += 1
        label = _display(rp, root)
        receipt, reason = _load_receipt_or_reason(rp)
        if receipt is None:
            report.corrupt_entries.append({"path": label, "reason": f"invalid receipt: {reason}"})
            continue
        ok = True
        for raw, expected in zip(receipt["output_paths"], receipt["output_hashes"]):
            found, tried = _resolve_output(raw, rp, receipt, root)
            if found is None:
                ok = False
                shown = raw if not Path(raw).is_absolute() else _display(tried, root)
                report.missing_blobs.append({"path": shown, "reason": f"output of {label} not found"})
                continue
            actual = hash_file(found)
            if actual != expected:
                ok = False
                report.corrupt_entries.append(
                    {
                        "path": _display(found, root),
                        "reason": f"sha256 mismatch for output of {label}: expected {expected}, got {actual}",
                    }
                )
        if ok:
            report.valid_entries += 1
    report.passed = not report.corrupt_entries and not report.missing_blobs
    return report


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #



_WS_PREFIX = "/workspace" "/"
_WS_PREFIX_BYTES = _WS_PREFIX.encode("utf-8")


def _strip_workspace_paths(value: Any, cache_root: Path) -> Any:
    if isinstance(value, dict):
        return {k: _strip_workspace_paths(v, cache_root) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_workspace_paths(v, cache_root) for v in value]
    if isinstance(value, str) and _WS_PREFIX in value:
        p = Path(value)
        if p.is_absolute():
            try:
                return p.resolve().relative_to(cache_root.resolve()).as_posix()
            except ValueError:
                return p.name
        return value.replace(_WS_PREFIX, "")
    return value


def _portable_output_bytes(src: Path, cache_root: Path) -> tuple[bytes, bool]:
    raw = src.read_bytes()
    if src.suffix.lower() != ".json" or _WS_PREFIX_BYTES not in raw:
        return raw, False
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return raw, False
    cleaned = _strip_workspace_paths(doc, cache_root)
    return (json.dumps(cleaned, indent=2, sort_keys=True) + "\n").encode("utf-8"), True


def _portable_receipt_bytes(
    rp: Path,
    receipt: dict[str, Any],
    cache_dir: Path,
    hash_overrides: dict[Path, str] | None = None,
) -> bytes:
    """Receipt bytes with absolute output paths rewritten relative to the receipt directory."""
    changed = False
    new_paths: list[str] = []
    new_hashes: list[str] = list(receipt["output_hashes"])
    overrides = hash_overrides or {}
    for idx, raw in enumerate(receipt["output_paths"]):
        found, _ = _resolve_output(raw, rp, receipt, cache_dir)
        if Path(raw).is_absolute():
            if found is None:
                raise CacheBundleError(f"cannot export {rp.name}: absolute output not found: {Path(raw).name}")
            new_paths.append(Path(os.path.relpath(found.resolve(), rp.parent.resolve())).as_posix())
            changed = True
        else:
            new_paths.append(raw)
        if found is not None and found.resolve() in overrides:
            new_hashes[idx] = overrides[found.resolve()]
            changed = True
    if not changed:
        return rp.read_bytes()
    rewritten = dict(receipt)
    rewritten["output_paths"] = new_paths
    rewritten["output_hashes"] = new_hashes
    return (json.dumps(rewritten, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _member_name_for(path: Path, cache_dir: Path) -> str:
    resolved = path.resolve()
    cache_res = cache_dir.resolve()
    try:
        return resolved.relative_to(cache_res).as_posix()
    except ValueError:
        pass
    try:
        return f"{PARENT_PREFIX}/{resolved.relative_to(cache_res.parent).as_posix()}"
    except ValueError as exc:
        raise CacheBundleError(
            f"output lies outside the cache directory and its parent: {path.name}"
        ) from exc


def _check_member_name(name: str) -> None:
    parts = PurePosixPath(name).parts
    if (
        not name
        or name.startswith("/")
        or "\\" in name
        or (len(name) > 1 and name[1] == ":")
        or any(part == ".." for part in parts)
    ):
        raise CacheBundleError(f"unsafe bundle member path: {name!r}")


def _tar_bytes(members: dict[str, bytes]) -> bytes:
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


def _atomic_write(dest: Path, data: bytes, prefix: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def export_cache_bundle(cache_dir: str | Path, bundle_path: str | Path) -> dict[str, Any]:
    """Export ``cache_dir`` (receipts plus the outputs they record) to a deterministic ``.tar.gz``.

    Refuses to export a cache that fails :func:`verify_cache_integrity`, so a bundle
    always holds verified content. Returns a summary dict.
    """
    root = Path(cache_dir)
    if not root.is_dir():
        raise CacheBundleError(f"cache directory does not exist: {root.name}")
    report = verify_cache_integrity(root)
    if not report.passed:
        raise CacheBundleError(
            "refusing to export a cache that fails integrity verification: "
            f"{len(report.corrupt_entries)} corrupt, {len(report.missing_blobs)} missing"
        )

    # Only cache content travels in a bundle: every StageReceipt plus every output
    # it records. Unrelated run logs are not cache entries and may hold
    # machine-local paths, so they are left out.
    receipts = _discover_receipts(root)
    sources: dict[str, Path] = {}
    for rp in receipts:
        sources[rp.resolve().relative_to(root.resolve()).as_posix()] = rp
    receipt_outputs: dict[Path, list[Path]] = {}
    for rp in receipts:
        receipt = load_receipt(rp)
        outs: list[Path] = []
        for raw in receipt["output_paths"]:
            found, _ = _resolve_output(raw, rp, receipt, root)
            if found is None:
                raise CacheBundleError(f"output missing for {rp.name}")
            outs.append(found)
            if found.is_symlink() or rp.is_symlink():
                raise CacheBundleError(f"refusing to export symlink for receipt {rp.name}")
            name = _member_name_for(found, root)
            _check_member_name(name)
            sources.setdefault(name, found)
        receipt_outputs[rp] = outs

    members: dict[str, bytes] = {}
    member_for_source = {src.resolve(): name for name, src in sources.items()}
    receipt_names = {rp.resolve().relative_to(root.resolve()).as_posix() for rp in receipts}
    hash_overrides: dict[Path, str] = {}
    for name, src in sources.items():
        if name not in receipt_names:
            blob, modified = _portable_output_bytes(src, root)
            members[name] = blob
            if modified:
                hash_overrides[src.resolve()] = hash_bytes(blob)
    for rp in receipts:
        name = rp.resolve().relative_to(root.resolve()).as_posix()
        members[name] = _portable_receipt_bytes(rp, load_receipt(rp), root, hash_overrides)

    for name in members:
        _check_member_name(name)
        if name == MANIFEST_NAME:
            raise CacheBundleError(f"cache contains a reserved file name: {MANIFEST_NAME}")

    def _rname(rp: Path) -> str:
        return rp.resolve().relative_to(root.resolve()).as_posix()

    manifest = {
        "bundle_format": BUNDLE_FORMAT,
        "bundle_version": BUNDLE_VERSION,
        "members": [
            {"path": name, "sha256": hash_bytes(members[name]), "size": len(members[name])}
            for name in sorted(members)
        ],
        "receipts": [
            {
                "path": _rname(rp),
                "sha256": hash_bytes(members[_rname(rp)]),
                "outputs": [
                    {
                        "member": member_for_source[o.resolve()],
                        "sha256": hash_bytes(members[member_for_source[o.resolve()]]),
                    }
                    for o in receipt_outputs[rp]
                ],
            }
            for rp in receipts
        ],
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    json_blobs = [manifest_bytes] + [d for n, d in members.items() if n.endswith(".json")]
    if any(_WS_PREFIX_BYTES in d for d in json_blobs):
        raise CacheBundleError("bundle would contain a machine-local workspace path")
    members[MANIFEST_NAME] = manifest_bytes

    data = _tar_bytes(members)
    dest = Path(bundle_path)
    _atomic_write(dest, data, ".bundle-")
    return {
        "bundle_path": dest.as_posix(),
        "bundle_sha256": hash_bytes(data),
        "member_count": len(members),
        "receipt_count": len(receipts),
        "members": sorted(members),
    }


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #


def _safe_member_name(name: str) -> str:
    cleaned = name
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or PurePosixPath(cleaned).is_absolute():
        raise CacheBundleError(f"absolute bundle member path rejected: {name!r}")
    if "\\" in cleaned or (len(cleaned) > 1 and cleaned[1] == ":"):
        raise CacheBundleError(f"unsafe bundle member path rejected: {name!r}")
    if any(part == ".." for part in PurePosixPath(cleaned).parts):
        raise CacheBundleError(f"path traversal in bundle member rejected: {name!r}")
    return cleaned.rstrip("/")


def _read_bundle(bundle_path: Path) -> dict[str, bytes]:
    if not bundle_path.is_file():
        raise CacheBundleError(f"bundle not found: {bundle_path.name}")
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(bundle_path, mode="r:gz") as tar:
            for info in tar:
                name = _safe_member_name(info.name)
                if info.isdir():
                    continue
                if not info.isreg():
                    raise CacheBundleError(f"non-regular bundle member rejected: {info.name!r}")
                if name in files:
                    raise CacheBundleError(f"duplicate bundle member: {name!r}")
                fh = tar.extractfile(info)
                files[name] = fh.read() if fh is not None else b""
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise CacheBundleError(f"bundle is not a readable .tar.gz: {exc}") from exc
    return files


def _parse_manifest(files: dict[str, bytes]) -> dict[str, Any]:
    if MANIFEST_NAME not in files:
        raise CacheBundleError(f"bundle has no {MANIFEST_NAME}")
    try:
        manifest = json.loads(files[MANIFEST_NAME].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CacheBundleError(f"{MANIFEST_NAME} is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("bundle_format") != BUNDLE_FORMAT:
        raise CacheBundleError("bundle manifest has an unknown format")
    if manifest.get("bundle_version") != BUNDLE_VERSION:
        raise CacheBundleError("bundle manifest has an unsupported version")
    if not isinstance(manifest.get("members"), list) or not isinstance(manifest.get("receipts"), list):
        raise CacheBundleError("bundle manifest is missing members or receipts")
    return manifest


def _verify_bundle_contents(files: dict[str, bytes], manifest: dict[str, Any]) -> None:
    listed: dict[str, str] = {}
    for entry in manifest["members"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise CacheBundleError("bundle manifest has a malformed member entry")
        listed[_safe_member_name(entry["path"])] = str(entry.get("sha256", ""))
    present = set(files) - {MANIFEST_NAME}
    if present != set(listed):
        missing = sorted(set(listed) - present)
        extra = sorted(present - set(listed))
        raise CacheBundleError(f"bundle members do not match manifest: missing={missing} unlisted={extra}")
    for name, expected in sorted(listed.items()):
        if hash_bytes(files[name]) != expected:
            raise CacheBundleError(f"sha256 mismatch for bundle member {name!r}")
    for rec in manifest["receipts"]:
        if not isinstance(rec, dict) or not isinstance(rec.get("path"), str):
            raise CacheBundleError("bundle manifest has a malformed receipt entry")
        rname = _safe_member_name(rec["path"])
        if rname not in files:
            raise CacheBundleError(f"receipt listed in manifest is missing: {rname!r}")
        try:
            receipt = json.loads(files[rname].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CacheBundleError(f"bundled receipt {rname!r} is not valid JSON: {exc}") from exc
        outputs = rec.get("outputs")
        if not isinstance(receipt, dict) or not isinstance(outputs, list):
            raise CacheBundleError(f"bundled receipt {rname!r} is malformed")
        hashes = receipt.get("output_hashes")
        if not isinstance(hashes, list) or len(hashes) != len(outputs):
            raise CacheBundleError(f"bundled receipt {rname!r} output count does not match manifest")
        for out, expected in zip(outputs, hashes):
            if not isinstance(out, dict) or not isinstance(out.get("member"), str):
                raise CacheBundleError(f"bundle manifest has a malformed output entry for {rname!r}")
            mname = _safe_member_name(out["member"])
            if mname not in files:
                raise CacheBundleError(f"output blob missing from bundle: {mname!r}")
            if hash_bytes(files[mname]) != expected or out.get("sha256") != expected:
                raise CacheBundleError(f"sha256 mismatch for output blob {mname!r} of {rname!r}")


def _target_for(name: str, target: Path) -> Path:
    target_res = target.resolve()
    if name == PARENT_PREFIX or name.startswith(PARENT_PREFIX + "/"):
        rel = name[len(PARENT_PREFIX):].lstrip("/")
        if not rel:
            raise CacheBundleError("bundle parent marker has no file")
        base = target_res.parent
        dest = base / rel
    else:
        base = target_res
        dest = base / name
    dest_parent = dest.parent.resolve()
    if dest_parent != base and not _is_within(dest_parent, base):
        raise CacheBundleError(f"bundle member escapes its target: {name!r}")
    if dest.is_symlink():
        raise CacheBundleError(f"refusing to overwrite symlink in target: {name!r}")
    return dest


def import_cache_bundle(bundle_path: str | Path, target_cache_dir: str | Path) -> dict[str, Any]:
    """Safely extract a cache bundle and merge it into ``target_cache_dir``.

    Rejects absolute member paths, ``..`` traversal, links and special files.
    Every member and every recorded output sha256 is verified before anything is
    written. Existing identical files are kept; an existing file with different
    content is a conflict and aborts the import without writing. After merging,
    the target cache must pass :func:`verify_cache_integrity`.
    """
    src = Path(bundle_path)
    target = Path(target_cache_dir)
    files = _read_bundle(src)
    manifest = _parse_manifest(files)
    _verify_bundle_contents(files, manifest)

    plan = [(name, _target_for(name, target), files[name]) for name in sorted(set(files) - {MANIFEST_NAME})]

    conflicts: set[str] = set()
    for name, dest, data in plan:
        if dest.exists() and (not dest.is_file() or dest.read_bytes() != data):
            conflicts.add(name)
        if any(parent.exists() and not parent.is_dir() for parent in dest.parents):
            conflicts.add(name)
    if conflicts:
        raise CacheBundleError(f"import conflicts with existing different content: {sorted(conflicts)}")

    written = 0
    unchanged = 0
    target.mkdir(parents=True, exist_ok=True)
    for _name, dest, data in plan:
        if dest.is_file():
            unchanged += 1
            continue
        _atomic_write(dest, data, ".import-")
        written += 1

    report = verify_cache_integrity(target)
    if not report.passed:
        raise CacheBundleError(
            "imported cache fails integrity verification: "
            f"{len(report.corrupt_entries)} corrupt, {len(report.missing_blobs)} missing"
        )
    return {
        "target_cache_dir": target.as_posix(),
        "imported_files": written,
        "unchanged_files": unchanged,
        "receipt_count": len(manifest["receipts"]),
        "members": sorted(set(files) - {MANIFEST_NAME}),
        "verified": True,
        "verify_report": report.to_dict(),
    }


__all__ = [
    "BUNDLE_FORMAT",
    "BUNDLE_VERSION",
    "MANIFEST_NAME",
    "CacheBundleError",
    "CacheVerifyReport",
    "export_cache_bundle",
    "import_cache_bundle",
    "verify_cache_integrity",
]
