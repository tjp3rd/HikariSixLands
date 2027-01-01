"""Write one mouth set into a PuppetRoute pack.

Layout (mouth-set research note section 6), relative to the pack directory::

    mouths/<character>/<angle>/mouth_closed.png
    mouths/<character>/<angle>/mouth_half.png
    mouths/<character>/<angle>/mouth_open.png
    mouths/<character>/<angle>/mouth_rhubarb_A.png ... mouth_rhubarb_H.png, mouth_rhubarb_X.png
    mouths/<character>/<angle>/mic/mouth_*.png        (microphone-in-front set)
    mouths/<character>/<angle>/mouth_set.json        (mouthset_manifest)
    mouths/<character>/<angle>/mic/mouth_set.json    (mouthset_manifest, mic set)
    receipts/mouth_set_<backend>_<job_id>.json

``mouth_set.json`` is the mouth-set manifest and validates against the frozen
``mouthset_manifest.schema.json``. File names inside it are relative to the
directory that holds it. The pack-level ``manifest.json`` (audit-pack hash
table) gains entries for the written files; entries for other files are kept.
An existing ``sheet.json`` is never created or modified.

One character-angle set (and its mic variant) is owned by one backend: writing
a set made by a different backend over an existing one is refused.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from animepipe.contract.validation_gate import load_schema
from animepipe.lipsync._json_io import LipsyncDataError, read_json
from animepipe.mouthset.backend_base import BACKEND_NAMES
from animepipe.mouthset.mapping import BASIC_SHAPES, SHAPES
from animepipe.mouthset.post import sha256_bytes

ANGLES: tuple[str, ...] = ("front", "three_quarter", "profile")
MANIFEST_NAME = "mouth_set.json"
MIC_MASK_NAME = "mic_mask.png"
PACK_MANIFEST = "manifest.json"
PACK_MANIFEST_NAME = "manifest.json"
SHEET_NAME = "sheet.json"
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(?![\s\S])")


class PackWriteError(ValueError):
    """The pack cannot be written safely."""


class BackendMixError(PackWriteError):
    """Writing would mix backends within one character-angle set."""


def shape_filename(shape: str) -> str:
    if shape in BASIC_SHAPES:
        return f"mouth_{shape}.png"
    if shape in SHAPES:
        return f"mouth_rhubarb_{shape}.png"
    raise PackWriteError(f"unknown shape {shape!r}")


def shape_order(shape: str) -> int:
    return SHAPES.index(shape) if shape in BASIC_SHAPES else len(BASIC_SHAPES) + SHAPES.index(shape)


def set_dir(pack_dir: str | Path, character_id: str, angle: str, mic_variant: bool = False) -> Path:
    if not isinstance(character_id, str) or not _ID_RE.fullmatch(character_id):
        raise PackWriteError(f"invalid character_id {character_id!r}")
    if angle not in ANGLES:
        raise PackWriteError(f"invalid angle {angle!r}")
    base = Path(pack_dir) / "mouths" / character_id / angle
    return base / "mic" if mic_variant else base


def _reject_symlink_chain(root: Path, target: Path) -> None:
    root_abs = Path(os.path.abspath(root))
    target_abs = Path(os.path.abspath(target))
    if root_abs.is_symlink():
        raise PackWriteError(f"pack directory is a symbolic link: {str(root_abs)!r}")
    try:
        rel = target_abs.relative_to(root_abs)
    except ValueError as exc:
        raise PackWriteError(f"path {str(target)!r} escapes pack {str(root)!r}") from exc
    cur = root_abs
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise PackWriteError(f"symbolic link not allowed in pack path: {str(cur)!r}")


def _atomic_write(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise PackWriteError(f"symbolic link not allowed: {str(path)!r}")
    if path.parent.is_symlink():
        raise PackWriteError(f"symbolic link directory not allowed: {str(path.parent)!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mouthset-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def dump_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def manifest_errors(manifest: Mapping[str, Any]) -> list[str]:
    validator = Draft202012Validator(load_schema("mouthset_manifest"))
    return [
        f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
        for e in sorted(validator.iter_errors(dict(manifest)), key=lambda e: list(map(str, e.absolute_path)))
    ]


def _existing_backends(pack: Path, character_id: str, angle: str) -> dict[str, str]:
    """Backends recorded by existing manifests of this character-angle set."""
    found: dict[str, str] = {}
    for mic in (False, True):
        manifest_path = set_dir(pack, character_id, angle, mic) / MANIFEST_NAME
        if not manifest_path.exists():
            continue
        label = "mic" if mic else "main"
        try:
            doc = read_json(manifest_path)
        except LipsyncDataError as exc:
            raise PackWriteError(f"existing {manifest_path.name} ({label}) unreadable: {exc}") from exc
        if not isinstance(doc, Mapping) or doc.get("backend") not in BACKEND_NAMES:
            raise PackWriteError(
                f"existing mouth_set.json ({label}) for {character_id}/{angle} has no backend; refusing to overwrite"
            )
        found[label] = str(doc["backend"])
    return found


def _update_pack_manifest(
    pack: Path,
    entries: Mapping[str, str],
    license_ref: str | None,
    *,
    removed: tuple[str, ...] = (),
    run_mode: str = "production",
) -> Path:
    path = pack / PACK_MANIFEST_NAME
    if path.is_symlink():
        raise PackWriteError(f"symbolic link not allowed: {str(path)!r}")
    doc: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = read_json(path)
        except LipsyncDataError as exc:
            raise PackWriteError(f"existing manifest.json unreadable: {exc}") from exc
        if not isinstance(loaded, dict):
            raise PackWriteError("existing manifest.json root must be an object")
        doc = loaded
    files = doc.get("files")
    if files is None and not any(k in doc for k in ("sha256", "hashes")):
        files = {}
    if not isinstance(files, dict):
        raise PackWriteError(
            "existing manifest.json file table is not an object keyed by path; refusing to rewrite it"
        )
    files = dict(files)
    for stale_rel in removed:
        files.pop(stale_rel, None)
    for rel in sorted(entries):
        old = files.get(rel)
        entry = dict(old) if isinstance(old, dict) else {}
        entry["sha256"] = entries[rel]
        files[rel] = entry
    doc["files"] = {k: files[k] for k in sorted(files)}
    if license_ref and "license_ref" not in doc and "license" not in doc:
        doc["license_ref"] = license_ref
    if run_mode == "test":
        doc["run_mode"] = "test"
        doc["test_only"] = True
    _atomic_write(path, dump_json(doc))
    return path


@dataclass(frozen=True)
class PackWriteResult:
    set_dir: Path
    manifest_path: Path
    pack_manifest_path: Path
    files: tuple[dict[str, Any], ...]
    manifest: dict[str, Any]


def write_mouth_set(
    pack_dir: str | Path,
    *,
    character_id: str,
    angle: str,
    backend: str,
    patches: Mapping[str, bytes],
    patch_size: tuple[int, int],
    anchors: Mapping[str, Any],
    mic_variant: bool = False,
    backend_requested: str | None = None,
    fallback_reason: str | None = None,
    character_sha256: str | None = None,
    template_sha256: str | None = None,
    mapping_sha256: str | None = None,
    license_ref: str | None = None,
    camera_id: str | None = None,
    approval: Mapping[str, Any] | None = None,
    run_mode: str = "production",
    mic_mask: bytes | None = None,
) -> PackWriteResult:
    """Write patches and the manifest for one character-angle set.

    ``patches`` maps shape -> encoded RGBA PNG bytes, all ``patch_size``.
    """
    if backend not in BACKEND_NAMES:
        raise PackWriteError(f"backend {backend!r} is not a mouth-set backend")
    if not patches:
        raise PackWriteError("no patches to write")
    unknown = sorted(set(patches) - set(SHAPES))
    if unknown:
        raise PackWriteError("unknown shapes: " + ", ".join(unknown))
    pack = Path(pack_dir)
    target = set_dir(pack, character_id, angle, mic_variant)
    for label, existing in _existing_backends(pack, character_id, angle).items():
        if existing != backend:
            raise BackendMixError(
                f"{character_id}/{angle} ({label}) was made by {existing}; "
                f"refusing to write a {backend} set (never mix backends within one character-angle set)"
            )

    import io

    from PIL import Image

    pw, ph = int(patch_size[0]), int(patch_size[1])
    file_entries: list[dict[str, Any]] = []
    pack_entries: dict[str, str] = {}
    ordered = sorted(patches, key=shape_order)
    for shape in ordered:
        data = patches[shape]
        with Image.open(io.BytesIO(data)) as img:
            if img.format != "PNG" or img.mode != "RGBA":
                raise PackWriteError(f"{shape}: patch must be an RGBA PNG")
            if img.size != (pw, ph):
                raise PackWriteError(
                    f"{shape}: patch size {img.size[0]}x{img.size[1]} differs from {pw}x{ph}"
                )
    if mic_mask is not None:
        if not mic_variant:
            raise PackWriteError("mic_mask is only allowed for mic_variant=True sets")
        with Image.open(io.BytesIO(mic_mask)) as img:
            if img.format != "PNG" or img.mode != "RGBA":
                raise PackWriteError("mic_mask: must be an RGBA PNG")
            if img.size != (pw, ph):
                raise PackWriteError(
                    f"mic_mask: size {img.size[0]}x{img.size[1]} differs from {pw}x{ph}"
                )
    _reject_symlink_chain(pack, target)
    _reject_symlink_chain(pack, target / MANIFEST_NAME)
    if mic_mask is not None:
        _reject_symlink_chain(pack, target / MIC_MASK_NAME)
    expected_names: set[str] = set()
    for shape in ordered:
        data = patches[shape]
        name = shape_filename(shape)
        expected_names.add(name)
        _reject_symlink_chain(pack, target / name)
        digest = sha256_bytes(data)
        entry: dict[str, Any] = {
            "name": name,
            "shape": shape,
            "sha256": digest,
            "size": {"width": pw, "height": ph, "bytes": len(data)},
            "alpha": True,
        }
        if mic_variant:
            entry["mic_variant"] = True
        file_entries.append(entry)
        pack_entries[(target / name).relative_to(pack).as_posix()] = digest

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "character_id": character_id,
        "angle": angle,
        "source": "mouth_set_renderer",
        "backend": backend,
        "files": file_entries,
        "anchors": dict(anchors),
    }
    if mic_variant:
        manifest["mic_variant"] = True
    if backend_requested is not None:
        manifest["backend_requested"] = backend_requested
    if fallback_reason:
        manifest["fallback_reason"] = fallback_reason
    if character_sha256:
        manifest["character_sha256"] = character_sha256
    if template_sha256:
        manifest["template_sha256"] = template_sha256
    manifest["approval"] = dict(approval) if approval is not None else {"status": "pending"}
    if mapping_sha256:
        manifest["mapping_sha256"] = mapping_sha256
    if license_ref:
        manifest["license_ref"] = license_ref
    if camera_id:
        manifest["camera_id"] = camera_id
    # Validate mouth_set.json BEFORE writing any patch PNGs so a failed run
    # leaves zero partial PNGs on disk.
    errors = manifest_errors(manifest)
    if errors:
        raise PackWriteError("mouth_set.json fails mouthset_manifest schema: " + "; ".join(errors))

    owned_names = {shape_filename(s) for s in SHAPES}
    removed_rels: list[str] = []
    if target.is_dir():
        for existing in list(target.iterdir()):
            if existing.name in owned_names and existing.name not in expected_names:
                if existing.is_symlink():
                    raise PackWriteError(f"symbolic link not allowed in pack: {str(existing)!r}")
                existing.unlink()
                removed_rels.append(existing.relative_to(pack).as_posix())

    for shape in ordered:
        _atomic_write(target / shape_filename(shape), patches[shape])
    if mic_mask is not None:
        mask_path = target / MIC_MASK_NAME
        _atomic_write(mask_path, mic_mask)
        pack_entries[mask_path.relative_to(pack).as_posix()] = sha256_bytes(mic_mask)
    elif mic_variant and (target / MIC_MASK_NAME).exists():
        stale_mask = target / MIC_MASK_NAME
        if stale_mask.is_symlink():
            raise PackWriteError(f"symbolic link not allowed in pack: {str(stale_mask)!r}")
        stale_mask.unlink()
        removed_rels.append(stale_mask.relative_to(pack).as_posix())
    manifest_path = target / MANIFEST_NAME
    manifest_bytes = dump_json(manifest)
    _atomic_write(manifest_path, manifest_bytes)
    pack_entries[manifest_path.relative_to(pack).as_posix()] = sha256_bytes(manifest_bytes)
    pack_manifest = _update_pack_manifest(pack, pack_entries, license_ref, removed=tuple(removed_rels), run_mode=run_mode)
    return PackWriteResult(
        set_dir=target,
        manifest_path=manifest_path,
        pack_manifest_path=pack_manifest,
        files=tuple(file_entries),
        manifest=manifest,
    )
def find_pack_dir(manifest_path: str | Path) -> Path:
    """Locate the AssetPack root holding 'manifest.json' above 'mouth_set.json'."""
    mp = Path(manifest_path)
    cur = mp.parent
    for _ in range(7):
        candidate = cur / PACK_MANIFEST
        if candidate.is_symlink():
            raise PackWriteError(f"symbolic link not allowed in pack: {str(candidate)!r}")
        if candidate.is_file():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    raise PackWriteError(f"could not locate pack-level {PACK_MANIFEST} above {mp}")


def find_matching_production_receipt(
    pack_dir: Path,
    manifest_path: Path,
    manifest: Mapping[str, Any],
    *,
    receipt_path: str | Path | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Find a passed production render receipt matching 'manifest' backend, template and files.

    Renderer receipts are never rewritten when LEO records approval (PLAN-v3:179;
    architecture lock C10-2), so the receipt's shape PNG hashes, template hash,
    backend, and manifest relative path must all match, while the receipt's
    pre-approval 'mouth_set.json' hash is intentionally left unchanged.
    """
    from animepipe.mouthset import receipt as receipt_mod

    pack = pack_dir.resolve()
    mp = manifest_path.resolve()
    try:
        manifest_rel = mp.relative_to(pack).as_posix()
    except ValueError as exc:
        raise PackWriteError("mouth_set.json is outside the pack directory") from exc

    backend = manifest.get("backend")
    template_sha = manifest.get("template_sha256")
    char_sha = manifest.get("character_sha256")
    if not isinstance(template_sha, str) or len(template_sha) != 64:
        raise PackWriteError("mouth_set.json is missing a valid template_sha256")
    if char_sha is not None and char_sha != template_sha:
        raise PackWriteError("mouth_set.json character_sha256 disagrees with template_sha256")

    expected_shapes: dict[str, str] = {}
    for entry in manifest.get("files", ()):
        name = entry.get("name")
        digest = entry.get("sha256")
        if not isinstance(name, str) or not isinstance(digest, str):
            raise PackWriteError("mouth_set.json has a malformed file entry")
        file_path = (mp.parent / name).resolve()
        try:
            rel = file_path.relative_to(pack).as_posix()
        except ValueError as exc:
            raise PackWriteError(f"mouth file {name!r} escapes pack directory") from exc
        expected_shapes[rel] = digest

    candidates: list[Path]
    if receipt_path is not None:
        rp = Path(receipt_path)
        if rp.is_symlink() or not rp.is_file():
            raise PackWriteError(f"receipt is not a regular file: {rp}")
        candidates = [rp]
    else:
        rdir = pack / receipt_mod.RECEIPT_DIR
        if rdir.is_symlink() or not rdir.is_dir():
            raise PackWriteError(f"production receipts directory missing: {rdir}")
        candidates = sorted(
            p for p in rdir.iterdir()
            if p.name.startswith(f"mouth_set_{backend}_") and p.suffix == ".json"
        )

    saw_test_receipt = False
    for cand in candidates:
        if cand.is_symlink() or not cand.is_file():
            continue
        try:
            rec = read_json(cand)
        except LipsyncDataError:
            continue
        if not isinstance(rec, dict):
            continue
        if rec.get("passed") is not True or rec.get("backend_used") != backend:
            continue
        outs = rec.get("outputs")
        if not isinstance(outs, list):
            continue
        out_map = {
            o.get("path"): o.get("sha256")
            for o in outs
            if isinstance(o, dict) and isinstance(o.get("path"), str) and isinstance(o.get("sha256"), str)
        }
        if manifest_rel not in out_map:
            continue
        if not all(out_map.get(rel) == digest for rel, digest in expected_shapes.items()):
            continue
        if rec.get("character_sha256") != template_sha:
            continue
        if rec.get("run_mode") != "production" or rec.get("test_only") is not False:
            saw_test_receipt = True
            continue
        return cand, rec

    if saw_test_receipt:
        raise PackWriteError(
            "mouth set was rendered in test mode (test_only); production receipt required"
        )
    raise PackWriteError(
        f"no matching passed production render receipt found for {manifest_rel}"
    )


def record_mouth_set_approval(
    manifest_path: str | Path,
    *,
    approved_by: str,
    record_ref: str,
    pack_dir: str | Path | None = None,
    receipt_path: str | Path | None = None,
) -> tuple[dict[str, Any], str]:
    """Record LEO's look approval in 'mouth_set.json' and update pack 'manifest.json'.

    Per architecture lock C10-2 (C10-2) and PLAN-v3:179:
    - Only approved_by == "LEO" with a non-empty record_ref is accepted.
    - Test-mode packs, tampered files, or sets without a matching production receipt fail closed.
    - Renderer receipts are left untouched; only 'mouth_set.json' and pack-level
      'manifest.json' are updated, returning (manifest, new_manifest_sha256).
    """
    if approved_by != "LEO":
        raise PackWriteError(
            f"mouth-set approval requires approved_by == 'LEO', got {approved_by!r}"
        )
    if not isinstance(record_ref, str) or not record_ref.strip():
        raise PackWriteError("mouth-set approval requires a non-empty record_ref")
    mp = Path(manifest_path)
    if mp.is_symlink() or not mp.is_file():
        raise PackWriteError(f"mouth_set.json is not a regular file: {mp}")
    pack = Path(pack_dir) if pack_dir is not None else find_pack_dir(mp)
    _reject_symlink_chain(pack, mp)
    pack_manifest_path = pack / PACK_MANIFEST
    if pack_manifest_path.is_symlink() or not pack_manifest_path.is_file():
        raise PackWriteError(f"pack manifest.json is not a regular file: {pack_manifest_path}")
    try:
        pack_doc = read_json(pack_manifest_path)
    except LipsyncDataError as exc:
        raise PackWriteError(f"pack manifest.json unreadable: {exc}") from exc
    if not isinstance(pack_doc, dict):
        raise PackWriteError("pack manifest.json root must be an object")
    if pack_doc.get("run_mode") == "test" or pack_doc.get("test_only") is True:
        raise PackWriteError("refusing to approve a test-mode mouth-set pack")

    try:
        manifest = read_json(mp)
    except LipsyncDataError as exc:
        raise PackWriteError(f"mouth_set.json unreadable: {exc}") from exc
    if not isinstance(manifest, dict):
        raise PackWriteError("mouth_set.json root must be an object")
    errs = manifest_errors(manifest)
    if errs:
        raise PackWriteError("mouth_set.json schema invalid: " + "; ".join(errs))

    for entry in manifest["files"]:
        fp = mp.parent / entry["name"]
        if fp.is_symlink() or not fp.is_file():
            raise PackWriteError(f"missing or symlinked mouth file: {entry['name']}")
        if sha256_bytes(fp.read_bytes()) != entry["sha256"]:
            raise PackWriteError(f"mouth file hash mismatch for {entry['name']}")

    find_matching_production_receipt(pack, mp, manifest, receipt_path=receipt_path)

    updated = dict(manifest)
    updated["approval"] = {
        "status": "approved",
        "approved_by": "LEO",
        "record_ref": record_ref.strip(),
    }
    errs = manifest_errors(updated)
    if errs:
        raise PackWriteError("approved mouth_set.json schema invalid: " + "; ".join(errs))
    manifest_bytes = dump_json(updated)
    new_sha = sha256_bytes(manifest_bytes)
    _atomic_write(mp, manifest_bytes)
    rel = mp.resolve().relative_to(pack.resolve()).as_posix()
    _update_pack_manifest(pack, {rel: new_sha}, license_ref=None, removed=(), run_mode="production")
    return updated, new_sha
