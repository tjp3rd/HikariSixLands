"""Extended mouth-set loading and manifest approval enforcement for PuppetRoute (W2-A).

Implements C10-2 (architecture lock C10-2):
- First-consumer enforcement of LEO's look approval before any mouth pack is used.
- Requires approval.status == "approved", approval.approved_by == "LEO", non-empty record_ref,
  matching lip_sync.mouth_set_manifest_sha256, every file hash in mouth_set.json and pack-level
  manifest.json, template_sha256, and a matching passed production render receipt.
- Rejects missing/pending/rejected approval, approval by anyone other than LEO, tampered files,
  symlinks, and test-mode packs/receipts (fails closed in all modes).
- Provides 3-shape default mapping via animepipe.performance.viseme_to_puppet and loads the
  extended Rhubarb A-H+X set only when its optional paths exist.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from animepipe.lipsync._json_io import LipsyncDataError, read_json
from animepipe.mouthset import pack_writer
from animepipe.mouthset.post import PostError, read_rgba_png, sha256_bytes
from animepipe.performance import viseme_to_puppet

BASIC_SHAPES: tuple[str, ...] = ("closed", "half", "open")
EXTENDED_SHAPES: tuple[str, ...] = ("A", "B", "C", "D", "E", "F", "G", "H", "X")
REST_SHAPE_BASIC = "closed"
REST_SHAPE_EXTENDED = "X"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class MouthSetApprovalError(ValueError):
    """Raised when a mouth-set pack fails approval, hash, or receipt verification."""


@dataclass(frozen=True)
class VerifiedMouthPack:
    """An approved, hash- and receipt-verified mouth pack ready for PuppetRoute."""

    manifest_path: Path
    manifest_sha256: str
    manifest: dict[str, Any]
    pack_dir: Path
    receipt_path: Path
    sprites: dict[str, np.ndarray]
    mic_mask: np.ndarray | None = None

    @property
    def is_extended(self) -> bool:
        return all(shape in self.sprites for shape in EXTENDED_SHAPES)


def _reject_symlink_chain(root: Path, target: Path) -> None:
    cur = target
    root_resolved = root.resolve()
    while True:
        if cur.is_symlink():
            raise MouthSetApprovalError(f"symbolic link not allowed in mouth pack: {cur}")
        if cur == root or cur.parent == cur:
            break
        try:
            if cur.resolve() == root_resolved:
                break
        except OSError:
            pass
        cur = cur.parent


def verify_approved_mouth_set(
    manifest_path: str | Path,
    *,
    expected_manifest_sha256: str | None,
    pack_dir: str | Path | None = None,
    receipt_path: str | Path | None = None,
) -> VerifiedMouthPack:
    """Verify a mouth pack's LEO approval, file hashes, template hash, and production receipt."""
    if not isinstance(expected_manifest_sha256, str) or not _HEX64.match(expected_manifest_sha256):
        raise MouthSetApprovalError(
            "lip_sync.mouth_set_manifest_sha256 is required (64-char lowercase hex) when using a mouth set"
        )
    mp = Path(manifest_path)
    if mp.is_symlink() or not mp.is_file():
        raise MouthSetApprovalError(f"mouth_set.json is not a regular file: {mp}")

    try:
        pack = Path(pack_dir) if pack_dir is not None else pack_writer.find_pack_dir(mp)
    except pack_writer.PackWriteError as exc:
        raise MouthSetApprovalError(str(exc)) from exc
    _reject_symlink_chain(pack, mp)

    manifest_bytes = mp.read_bytes()
    actual_sha = sha256_bytes(manifest_bytes)
    if actual_sha != expected_manifest_sha256:
        raise MouthSetApprovalError(
            f"mouth_set.json sha256 mismatch: expected {expected_manifest_sha256}, got {actual_sha}"
        )

    try:
        manifest = read_json(mp)
    except LipsyncDataError as exc:
        raise MouthSetApprovalError(f"mouth_set.json unreadable: {exc}") from exc
    if not isinstance(manifest, dict):
        raise MouthSetApprovalError("mouth_set.json root must be an object")

    schema_errs = pack_writer.manifest_errors(manifest)
    if schema_errs:
        raise MouthSetApprovalError("mouth_set.json schema invalid: " + "; ".join(schema_errs))

    approval = manifest.get("approval")
    if not isinstance(approval, Mapping):
        raise MouthSetApprovalError("mouth_set.json has no approval record (unapproved)")
    status = approval.get("status")
    if status != "approved":
        raise MouthSetApprovalError(
            f"mouth_set.json approval status must be 'approved', got {status!r}"
        )
    approved_by = approval.get("approved_by")
    if approved_by != "LEO":
        raise MouthSetApprovalError(
            f"mouth_set.json must be approved by 'LEO', got {approved_by!r}"
        )
    record_ref = approval.get("record_ref")
    if not isinstance(record_ref, str) or not record_ref.strip():
        raise MouthSetApprovalError("mouth_set.json approval is missing a non-empty record_ref")

    template_sha = manifest.get("template_sha256")
    if not isinstance(template_sha, str) or not _HEX64.match(template_sha):
        raise MouthSetApprovalError("mouth_set.json is missing a valid template_sha256")
    char_sha = manifest.get("character_sha256")
    if char_sha is not None and char_sha != template_sha:
        raise MouthSetApprovalError("mouth_set.json character_sha256 disagrees with template_sha256")

    pack_manifest_path = pack / pack_writer.PACK_MANIFEST
    if pack_manifest_path.is_symlink() or not pack_manifest_path.is_file():
        raise MouthSetApprovalError(f"pack manifest.json is not a regular file: {pack_manifest_path}")
    try:
        pack_doc = read_json(pack_manifest_path)
    except LipsyncDataError as exc:
        raise MouthSetApprovalError(f"pack manifest.json unreadable: {exc}") from exc
    if not isinstance(pack_doc, dict):
        raise MouthSetApprovalError("pack manifest.json root must be an object")
    if pack_doc.get("run_mode") == "test" or pack_doc.get("test_only") is True:
        raise MouthSetApprovalError("refusing test-mode mouth-set pack (test_only)")

    pack_files = pack_doc.get("files")
    if not isinstance(pack_files, Mapping):
        raise MouthSetApprovalError("pack manifest.json is missing a valid 'files' hash table")

    pack_resolved = pack.resolve()
    mp_resolved = mp.resolve()
    try:
        manifest_rel = mp_resolved.relative_to(pack_resolved).as_posix()
    except ValueError as exc:
        raise MouthSetApprovalError("mouth_set.json is outside the pack directory") from exc
    pm_entry = pack_files.get(manifest_rel)
    if not isinstance(pm_entry, Mapping) or pm_entry.get("sha256") != actual_sha:
        raise MouthSetApprovalError(
            f"pack manifest.json hash for {manifest_rel} does not match mouth_set.json"
        )

    sprites: dict[str, np.ndarray] = {}
    patch_wh: tuple[int, int] | None = None
    for entry in manifest["files"]:
        name = entry["name"]
        shape = entry["shape"]
        expected_sha = entry["sha256"]
        size_info = entry["size"]
        fp = mp.parent / name
        _reject_symlink_chain(pack, fp)
        if not fp.is_file():
            raise MouthSetApprovalError(f"mouth shape file missing: {name}")
        raw = fp.read_bytes()
        if len(raw) != int(size_info["bytes"]):
            raise MouthSetApprovalError(f"{name}: byte length mismatch")
        digest = sha256_bytes(raw)
        if digest != expected_sha:
            raise MouthSetApprovalError(f"{name}: sha256 mismatch against mouth_set.json")
        rel = fp.resolve().relative_to(pack_resolved).as_posix()
        pf_entry = pack_files.get(rel)
        if not isinstance(pf_entry, Mapping) or pf_entry.get("sha256") != digest:
            raise MouthSetApprovalError(f"{name}: sha256 mismatch against pack manifest.json")
        try:
            arr = read_rgba_png(fp)
        except PostError as exc:
            raise MouthSetApprovalError(f"{name}: {exc}") from exc
        expected_wh = (int(size_info["width"]), int(size_info["height"]))
        if (arr.shape[1], arr.shape[0]) != expected_wh:
            raise MouthSetApprovalError(
                f"{name}: dimensions {arr.shape[1]}x{arr.shape[0]} differ from manifest {expected_wh[0]}x{expected_wh[1]}"
            )
        patch_wh = expected_wh
        sprites[shape] = arr

    try:
        rpath, rec = pack_writer.find_matching_production_receipt(
            pack, mp, manifest, receipt_path=receipt_path
        )
    except pack_writer.PackWriteError as exc:
        raise MouthSetApprovalError(str(exc)) from exc

    mic_mask: np.ndarray | None = None
    if manifest.get("mic_variant") is True:
        mask_path = mp.parent / pack_writer.MIC_MASK_NAME
        mask_rel = (mp_resolved.parent / pack_writer.MIC_MASK_NAME).relative_to(pack_resolved).as_posix()
        rec_outs = {
            o.get("path"): o.get("sha256")
            for o in rec.get("outputs", ())
            if isinstance(o, Mapping) and isinstance(o.get("path"), str)
        }
        in_pack = mask_rel in pack_files
        in_rec = mask_rel in rec_outs
        if mask_path.exists() or in_pack or in_rec:
            _reject_symlink_chain(pack, mask_path)
            if not mask_path.is_file():
                raise MouthSetApprovalError(f"mic mask missing: {mask_rel}")
            mask_sha = sha256_bytes(mask_path.read_bytes())
            pm_mask = pack_files.get(mask_rel)
            if not isinstance(pm_mask, Mapping) or pm_mask.get("sha256") != mask_sha:
                raise MouthSetApprovalError(f"mic mask sha256 mismatch against pack manifest.json")
            if in_rec and rec_outs.get(mask_rel) != mask_sha:
                raise MouthSetApprovalError(f"mic mask sha256 mismatch against production receipt")
            try:
                mask_arr = read_rgba_png(mask_path)
            except PostError as exc:
                raise MouthSetApprovalError(f"mic mask invalid PNG: {exc}") from exc
            if patch_wh is not None and (mask_arr.shape[1], mask_arr.shape[0]) != patch_wh:
                raise MouthSetApprovalError(
                    f"mic mask size {mask_arr.shape[1]}x{mask_arr.shape[0]} differs from patch {patch_wh[0]}x{patch_wh[1]}"
                )
            mic_mask = mask_arr

    return VerifiedMouthPack(
        manifest_path=mp,
        manifest_sha256=actual_sha,
        manifest=manifest,
        pack_dir=pack,
        receipt_path=rpath,
        sprites=sprites,
        mic_mask=mic_mask,
    )


def rhubarb_to_mouth_shape(rhubarb_shape: str, *, use_extended: bool) -> str:
    """Map a Rhubarb shape (A-H or X) to either extended or 3-shape default."""
    if use_extended:
        if rhubarb_shape not in EXTENDED_SHAPES:
            raise ValueError(f"unknown Rhubarb shape {rhubarb_shape!r}")
        return rhubarb_shape
    return viseme_to_puppet(rhubarb_shape)


def rest_mouth_shape(*, use_extended: bool) -> str:
    return REST_SHAPE_EXTENDED if use_extended else REST_SHAPE_BASIC


def apply_mic_mask_to_patch(sprite: np.ndarray, mic_mask: np.ndarray | None) -> np.ndarray:
    """Apply a separate microphone mask deterministically to a mouth patch.

    Pixels where mic_mask[..., 0] >= 128 are marked occluded by the
    microphone and have their mouth-patch alpha set to 0 so the microphone
    region is preserved cleanly.
    """
    if mic_mask is None:
        return sprite
    if sprite.shape[:2] != mic_mask.shape[:2]:
        raise ValueError(
            f"mic_mask size {mic_mask.shape[1]}x{mic_mask.shape[0]} differs from sprite "
            f"{sprite.shape[1]}x{sprite.shape[0]}"
        )
    out = sprite.copy()
    occluded = mic_mask[..., 0] >= 128
    out[occluded, 3] = 0
    return out


def _resolve_optional_path(raw: str, base_dir: Path | None) -> Path:
    p = Path(raw)
    if p.is_absolute() or base_dir is None:
        return p
    return base_dir / p


def load_mouth_sprites(
    cfg: Mapping[str, Any],
    lip_sync: Mapping[str, Any],
    base_dir: Path | None,
) -> tuple[dict[str, np.ndarray], bool, VerifiedMouthPack | None]:
    """Load mouth sprites and decide 3-shape default vs extended Rhubarb A-H+X set.

    Rules (BUILD-WAVES W2-A, 3-shape default, C10-2):
    - If lip_sync.mouth_set_manifest is given, enforce full LEO approval,
      hash, template, and production receipt verification before use.
    - Extended set (A-H+X) is used only when its optional paths exist (either via
      an approved mouth pack or explicit mouth_<shape>_path entries) and
      detail_level is not "basic_3".
    - If detail_level == "extended" is requested without a complete extended
      set, fail closed.
    """
    detail_level = lip_sync.get("detail_level")
    if detail_level is not None and detail_level not in ("basic_3", "extended"):
        raise MouthSetApprovalError(
            f"lip_sync.detail_level must be 'basic_3' or 'extended', got {detail_level!r}"
        )

    manifest_ref = lip_sync.get("mouth_set_manifest")
    if manifest_ref is not None:
        if not isinstance(manifest_ref, str) or not manifest_ref.strip():
            raise MouthSetApprovalError("lip_sync.mouth_set_manifest must be a non-empty path string")
        mp = _resolve_optional_path(manifest_ref, base_dir)
        verified = verify_approved_mouth_set(
            mp,
            expected_manifest_sha256=lip_sync.get("mouth_set_manifest_sha256"),
        )
        if detail_level == "extended":
            if not verified.is_extended:
                missing = [s for s in EXTENDED_SHAPES if s not in verified.sprites]
                raise MouthSetApprovalError(
                    "extended mouth set requested, but approved pack is missing shapes: "
                    + ", ".join(missing)
                )
            return dict(verified.sprites), True, verified
        if detail_level == "basic_3":
            if all(s in verified.sprites for s in BASIC_SHAPES):
                return {s: verified.sprites[s] for s in BASIC_SHAPES}, False, verified
            # Load optional 3-shape cfg sprites if the approved pack only holds extended shapes
            sprites: dict[str, np.ndarray] = {}
            for s in BASIC_SHAPES:
                p = cfg.get(f"mouth_{s}_path")
                if p:
                    sprites[s] = read_rgba_png(_resolve_optional_path(str(p), base_dir))
            return sprites, False, verified
        # detail_level omitted: extended only if the approved pack has all extended shapes
        if verified.is_extended:
            return dict(verified.sprites), True, verified
        return dict(verified.sprites), False, verified

    # No mouth_set_manifest: check optional extended paths in puppet cfg
    ext_paths: dict[str, Path] = {}
    for shape in EXTENDED_SHAPES:
        raw = cfg.get(f"mouth_{shape}_path")
        if raw:
            p = _resolve_optional_path(str(raw), base_dir)
            if p.is_file() and not p.is_symlink():
                ext_paths[shape] = p
    has_full_extended = len(ext_paths) == len(EXTENDED_SHAPES)

    if detail_level == "extended":
        if not has_full_extended:
            missing = [s for s in EXTENDED_SHAPES if s not in ext_paths]
            raise MouthSetApprovalError(
                "detail_level 'extended' requires an approved mouth_set_manifest or all extended "
                "mouth_<shape>_path files; missing: " + ", ".join(missing)
            )
        return {s: read_rgba_png(ext_paths[s]) for s in EXTENDED_SHAPES}, True, None

    if detail_level is None and has_full_extended:
        return {s: read_rgba_png(ext_paths[s]) for s in EXTENDED_SHAPES}, True, None

    basic_sprites: dict[str, np.ndarray] = {}
    for shape in BASIC_SHAPES:
        raw = cfg.get(f"mouth_{shape}_path")
        if raw:
            basic_sprites[shape] = read_rgba_png(_resolve_optional_path(str(raw), base_dir))
    return basic_sprites, False, None
