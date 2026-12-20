"""Shared ShotContract path handling for the CLI runner and the batch planner.

One source of truth for:
- the path-key tables (PuppetRoute layer keys, Kling-only blueprint inputs, and every
  contract key whose string value is a file path);
- resolving relative contract paths against the ShotContract directory;
- portable, workspace-relative names used in stage input hashes;
- the ordered list of input files whose content feeds a render stage.

Standard library only. Both animepipe.cli and animepipe.adapter.batch_planner import
from here so cache keys stay byte-identical.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any


# PuppetRoute layer / sprite path keys inside contract["puppet"] (mirrors the ValidationGate list).
PUPPET_PATH_KEYS = frozenset({
    "background_path", "background", "bg_path", "bg",
    "foreground_path", "foreground", "character_path", "sprite_path", "fg_path", "fg",
    "mouth_closed_path", "mouth_half_path", "mouth_open_path", "eyes_closed_path",
})
# Kling-only blueprint input path keys holding one string each.
KLING_PATH_KEYS = ("hero_frame", "source_video", "reference_video", "motion_video", "control_video")
# Kling-only blueprint input path keys holding a list of strings.
KLING_PATH_LIST_KEYS = ("hero_frames",)
# Contract keys whose string values are file paths (used for workspace-relative portable names).
PATH_KEYS = PUPPET_PATH_KEYS | {
    "asset_pack", "path", "image", "last_frame", "manual_clip_path", "reference_images", "hero_frame",
    "hero_frames", "source_video", "reference_video", "motion_video", "control_video",
}

__all__ = [
    "KLING_PATH_KEYS",
    "KLING_PATH_LIST_KEYS",
    "PATH_KEYS",
    "PUPPET_PATH_KEYS",
    "abs_path",
    "input_files",
    "portable_contract",
    "portable_label",
    "resolve_contract_paths",
    "stage_input_hash",
]


def abs_path(value: Any, base: Path) -> Any:
    if isinstance(value, str) and value:
        p = Path(value)
        return str(p if p.is_absolute() else (base / p).resolve())
    return value


def resolve_contract_paths(contract: dict, base: Path) -> dict:
    """Return a copy of the ShotContract with relative file paths made absolute against base."""
    c = copy.deepcopy(contract)
    if "asset_pack" in c:
        c["asset_pack"] = abs_path(c["asset_pack"], base)
    if isinstance(c.get("audio"), dict) and "path" in c["audio"]:
        c["audio"]["path"] = abs_path(c["audio"]["path"], base)
    bp = c.get("blueprint")
    if isinstance(bp, dict):
        for key in ("image", "last_frame", "manual_clip_path"):
            if key in bp:
                bp[key] = abs_path(bp[key], base)
        if isinstance(bp.get("reference_images"), list):
            bp["reference_images"] = [abs_path(p, base) for p in bp["reference_images"]]
        if isinstance(bp.get("keyframes"), list):
            for kf in bp["keyframes"]:
                if isinstance(kf, dict) and "image" in kf:
                    kf["image"] = abs_path(kf["image"], base)
        # kling-only inputs (absent on grok_imagine contracts, so a no-op there).
        for key in KLING_PATH_KEYS:
            if key in bp:
                bp[key] = abs_path(bp[key], base)
        for key in KLING_PATH_LIST_KEYS:
            if isinstance(bp.get(key), list):
                bp[key] = [abs_path(v, base) for v in bp[key]]
    puppet = c.get("puppet")
    if isinstance(puppet, dict):
        for key, value in puppet.items():
            if key not in PUPPET_PATH_KEYS:
                continue
            if isinstance(value, dict) and "path" in value:
                value["path"] = abs_path(value["path"], base)
            elif isinstance(value, str) and value:
                puppet[key] = abs_path(value, base)
    return c


def _add_existing(files: list[Path], value: Any) -> None:
    if isinstance(value, dict):
        value = value.get("path")
    if isinstance(value, str) and value and Path(value).is_file() and Path(value) not in files:
        files.append(Path(value))


def input_files(contract: dict) -> list[Path]:
    """Existing input files whose content feeds a render stage (ordered, deterministic)."""
    files: list[Path] = []
    pack = contract.get("asset_pack")
    if isinstance(pack, str) and Path(pack).is_dir():
        root = Path(pack)
        sheet = root / "sheet.json"
        if sheet.is_file():
            files.append(sheet)
        files.extend(sorted(p for p in root.rglob("*") if p.is_file() and p != sheet))
    audio = contract.get("audio")
    if isinstance(audio, dict) and isinstance(audio.get("path"), str) and Path(audio["path"]).is_file():
        files.append(Path(audio["path"]))
    bp = contract.get("blueprint")
    if isinstance(bp, dict):
        cands: list[Any] = [bp.get("image"), bp.get("last_frame"), bp.get("manual_clip_path")]
        cands += list(bp.get("reference_images") or [])
        cands += [kf.get("image") for kf in (bp.get("keyframes") or []) if isinstance(kf, dict)]
        # kling-only inputs, appended after the shared inputs (absent on grok_imagine contracts).
        cands += [bp.get(key) for key in KLING_PATH_KEYS]
        for key in KLING_PATH_LIST_KEYS:
            if isinstance(bp.get(key), list):
                cands += list(bp[key])
        for c in cands:
            _add_existing(files, c)
    puppet = contract.get("puppet")
    if isinstance(puppet, dict):
        for key in sorted(PUPPET_PATH_KEYS):
            _add_existing(files, puppet.get(key))
    return files


def portable_label(value: str, anchors: list[tuple[str, Path]]) -> str:
    """Name a path relative to the first anchor that contains it (prefixed with the anchor tag).

    Anchors are checked in order, e.g. [("contract", contract_dir), ("runs", runs_dir)].
    A path under none of them falls back to a ../-relative path from the first anchor,
    which stays stable as long as the relative layout of the inputs is unchanged.
    """
    p = Path(value)
    if not p.is_absolute():
        return p.as_posix()
    resolved = p.resolve()
    for tag, root in anchors:
        try:
            return f"{tag}:{resolved.relative_to(root).as_posix()}"
        except ValueError:
            continue
    tag, root = anchors[0]
    return f"{tag}:{Path(os.path.relpath(resolved, root)).as_posix()}"


def portable_contract(value: Any, anchors: list[tuple[str, Path]], key: str | None = None) -> Any:
    """Deep copy of a contract payload with absolute path strings under path-valued keys made portable.

    Only values held by path keys (PATH_KEYS, e.g. audio.path, blueprint.image,
    reference_images items, Kling inputs, puppet layer paths) are rewritten, so free text
    such as a blueprint.prompt that happens to start with "/" is preserved verbatim.
    """
    if isinstance(value, dict):
        return {k: portable_contract(v, anchors, k) for k, v in value.items()}
    if isinstance(value, list):
        return [portable_contract(v, anchors, key) for v in value]
    if (
        isinstance(value, str)
        and key in PATH_KEYS
        and value.startswith("/")
        and Path(value).is_absolute()
    ):
        return portable_label(value, anchors)
    return value


def stage_input_hash(stage: str, payload: dict, files: list[Path], anchors: list[tuple[str, Path]]) -> str:
    """Stage input hash that depends on content and workspace-relative names, not absolute locations."""
    labels = [portable_label(str(f), anchors) for f in files]
    from animepipe.cache.dag_cache import compute_input_hash

    return compute_input_hash(
        {"stage": stage, "contract": portable_contract(payload, anchors)}, files, path_labels=labels
    )
