"""Deterministic multi-shot manual-handoff exporter for Skinning (animepipe v1.1).

``export_batch_handoff`` takes an ordered episode/scene list of ShotContract JSON
files and writes one self-contained manual-handoff directory:

* ``shots/<NNN>_<shot_id>/`` per BlueprintRoute shot (the "prompt pack"):
  ``prompt.txt`` (exact prompt), ``handoff_spec.json`` (provider handoff spec with
  pack-relative media paths) and ``references/`` (byte copies of every media input
  the spec references, so the pack is portable as a unit);
* ``manifest.json`` at the top level: sorted keys, SHA-256 digest of every written
  file and every source ShotContract, portable relative paths only;
* ``upload_checklist.csv`` at the top level with the columns ``shot_id``,
  ``provider``, ``control_mode``, ``duration_sec``, ``reference_count``,
  ``prompt_file``, ``status``.

PuppetRoute shots need no Skinning handoff; they are listed (in order) in the
manifest and checklist with status ``not_applicable`` and no prompt pack.

Safety: ``$0`` only. Any ShotContract with ``budget.allow_paid`` true, a
``budget.estimated_cost_usd`` above zero, or ``blueprint.execution_mode`` other
than ``manual_handoff`` is rejected with ``PermissionError`` before anything is
written. No network, no timestamps, no absolute paths in any output, so re-runs
(also from another working directory or another copy of the project) are
byte-identical.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

from animepipe.contract import ValidationGate
from animepipe.contract.paths import resolve_contract_paths
from animepipe.skinning.kling_provider import KlingProvider
from animepipe.skinning.provider import GrokImagineProvider
from animepipe.skinning.runway_provider import RunwayProvider
from animepipe.skinning.seedance_provider import SeedanceProvider

MANIFEST_FILENAME = "manifest.json"
CHECKLIST_FILENAME = "upload_checklist.csv"
SHOTS_DIR_NAME = "shots"
REFERENCES_DIR_NAME = "references"
PROMPT_FILENAME = "prompt.txt"
SPEC_FILENAME = "handoff_spec.json"
PACK_MARKER_FILENAME = ".batch_handoff_pack"
PACK_MARKER_TEXT = "animepipe batch handoff pack\n"
MANIFEST_SCHEMA = "animepipe.batch_handoff.v1"

CHECKLIST_COLUMNS = (
    "shot_id", "provider", "control_mode", "duration_sec", "reference_count", "prompt_file", "status",
)
STATUS_AWAITING = "awaiting_manual_handoff"
STATUS_CLIP_PRESENT = "manual_clip_present"
STATUS_NOT_APPLICABLE = "not_applicable"

_GATE = ValidationGate()
_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")

__all__ = [
    "CHECKLIST_COLUMNS",
    "CHECKLIST_FILENAME",
    "MANIFEST_FILENAME",
    "SHOTS_DIR_NAME",
    "export_batch_handoff",
]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _json_text(doc: Any) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _portable_label(path: Path) -> str:
    """Error-message label that never leaks an absolute location."""
    p = Path(path)
    if not p.is_absolute():
        return p.as_posix()
    return Path(os.path.relpath(p.resolve(), Path.cwd().resolve())).as_posix()


def _safe_component(shot_id: str) -> str:
    cleaned = _SAFE_ID.sub("_", shot_id).strip("._")
    return cleaned or "shot"


def _format_duration(value: Any) -> str:
    if value is None:
        return ""
    f = float(value)
    if f.is_integer():
        return str(int(f))
    return format(f, ".6f").rstrip("0").rstrip(".")


def _as_path(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("path")
    if isinstance(value, (str, Path)) and str(value):
        return str(value)
    return None


def _enforce_free(doc: dict, label: str) -> None:
    budget = doc.get("budget")
    if isinstance(budget, dict):
        if budget.get("allow_paid", False) is not False:
            raise PermissionError(
                f"{label}: batch manual handoff is $0 only; budget.allow_paid must be false"
            )
        est = budget.get("estimated_cost_usd", 0)
        if isinstance(est, (int, float)) and not isinstance(est, bool) and float(est) > 0:
            raise PermissionError(
                f"{label}: batch manual handoff is $0 only; budget.estimated_cost_usd must be 0"
            )
    bp = doc.get("blueprint")
    if isinstance(bp, dict):
        mode = bp.get("execution_mode", "manual_handoff")
        if mode != "manual_handoff":
            raise PermissionError(
                f"{label}: batch manual handoff requires blueprint.execution_mode 'manual_handoff', "
                f"got {mode!r}"
            )


def _load_contract(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"ShotContract not found: {_portable_label(path)}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"ShotContract is not valid JSON: {_portable_label(path)}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"ShotContract must be a JSON object: {_portable_label(path)}")
    return doc


# --------------------------------------------------------------------------- #
# Media collection and packing
# --------------------------------------------------------------------------- #
def _spec_media_paths(spec: dict) -> list[str]:
    """Ordered unique media path strings referenced by a provider handoff spec."""
    found: list[str] = []

    def add(value: Any) -> None:
        p = _as_path(value)
        if p is not None and p not in found:
            found.append(p)

    for key in ("image_path", "last_frame_path", "start_frame_path", "end_frame_path",
                "first_frame_path", "source_video_path"):
        add(spec.get(key))
    for key in ("images", "keyframes", "reference_images", "assets"):
        for item in spec.get(key) or []:
            if isinstance(item, dict) and "image" in item and "path" not in item:
                add(item.get("image"))
            else:
                add(item)
    return found


def _locate_media(spec_path: str, contract_dir: Path, resolved: dict) -> Path:
    """Find the source file for a media path emitted by a provider spec."""
    p = Path(spec_path)
    candidates = [p] if p.is_absolute() else [contract_dir / p, Path.cwd() / p]
    for c in candidates:
        if c.is_file():
            return c
    # Kling specs may reduce an out-of-tree absolute path to its file name; match it
    # against the resolved contract inputs by name.
    name = p.name
    pool: list[str] = []
    bp = resolved.get("blueprint") or {}
    for key in ("image", "last_frame", "hero_frame", "source_video", "reference_video",
                "motion_video", "control_video"):
        v = _as_path(bp.get(key))
        if v:
            pool.append(v)
    for key in ("reference_images", "hero_frames"):
        for v in bp.get(key) or []:
            s = _as_path(v)
            if s:
                pool.append(s)
    for kf in bp.get("keyframes") or []:
        s = _as_path(kf.get("image")) if isinstance(kf, dict) and "image" in kf else _as_path(kf)
        if s:
            pool.append(s)
    matches = sorted({Path(s) for s in pool if Path(s).name == name and Path(s).is_file()})
    if len(matches) == 1:
        return matches[0]
    raise FileNotFoundError(
        f"handoff media not found: {PurePosixPath(spec_path.replace(chr(92), '/')).name}"
    )


def _rewrite_media(value: Any, mapping: dict[str, str], key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {k: _rewrite_media(v, mapping, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_rewrite_media(v, mapping, key) for v in value]
    if isinstance(value, str) and value in mapping and key not in ("prompt", "instructions"):
        return mapping[value]
    return value


def _compile_spec(resolved: dict, provider_name: str, contract_dir: Path) -> dict:
    if provider_name == "kling":
        return KlingProvider().compile_handoff_spec(resolved, base_dir=contract_dir)
    if provider_name == "grok_imagine":
        return GrokImagineProvider().compile_handoff_spec(resolved)
    if provider_name == "seedance":
        return SeedanceProvider().compile_handoff_manifest(resolved, base_dir=contract_dir)
    if provider_name == "runway":
        return RunwayProvider().compile_handoff_manifest(resolved, base_dir=contract_dir)
    raise ValueError(f"unsupported SkinProvider {provider_name!r} for batch manual handoff")


# --------------------------------------------------------------------------- #
# Exporter
# --------------------------------------------------------------------------- #
def export_batch_handoff(
    contract_paths: Sequence[str | Path],
    output_dir: str | Path,
) -> dict[str, Any]:
    """Write a deterministic manual-handoff pack for ordered ShotContracts.

    Returns the manifest dict that was written to ``<output_dir>/manifest.json``.
    Raises ``PermissionError`` for any paid/non-manual ShotContract, ``ValueError``
    for invalid or duplicate ShotContracts, and ``FileNotFoundError`` for missing
    inputs. Nothing is written when validation fails.
    """
    out = Path(output_dir)
    if out.exists() and not out.is_dir():
        raise ValueError(f"output path is not a directory: {_portable_label(out)}")
    if out.is_dir() and any(out.iterdir()) and not (out / PACK_MARKER_FILENAME).is_file():
        raise ValueError(
            f"output directory is not empty and is not a batch handoff pack: {_portable_label(out)}"
        )

    loaded: list[tuple[Path, dict, dict]] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(contract_paths):
        cpath = Path(raw)
        doc = _load_contract(cpath)
        label = f"{_portable_label(cpath)}"
        _enforce_free(doc, label)
        contract_dir = cpath.resolve().parent
        resolved = resolve_contract_paths(doc, contract_dir)
        gate = _GATE.validate_shot_contract(resolved, check_files=True).to_dict()
        if not gate["passed"]:
            raise ValueError(f"{label}: ShotContract failed validation: " + "; ".join(
                str(e) for e in gate["errors"]))
        shot_id = doc.get("shot_id")
        if not isinstance(shot_id, str) or not shot_id:
            raise ValueError(f"{label}: ShotContract has no shot_id")
        if shot_id in seen:
            raise ValueError(f"duplicate shot_id {shot_id!r} (first at index {seen[shot_id]})")
        seen[shot_id] = index
        loaded.append((cpath, doc, resolved))

    staging = out.parent / f".{out.name}.batch_handoff_tmp"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        manifest = _build(loaded, staging)
        _write_text(staging / PACK_MARKER_FILENAME, PACK_MARKER_TEXT)
        if out.exists():
            shutil.rmtree(out)
        os.replace(staging, out)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return manifest


def _build(loaded: list[tuple[Path, dict, dict]], staging: Path) -> dict[str, Any]:
    shots: list[dict[str, Any]] = []
    rows: list[list[str]] = []
    written: list[Path] = []

    for index, (cpath, doc, resolved) in enumerate(loaded):
        shot_id = str(doc["shot_id"])
        route = doc.get("route")
        entry: dict[str, Any] = {
            "index": index,
            "shot_id": shot_id,
            "route": route,
            "contract_file": cpath.name,
            "contract_sha256": _sha256_file(cpath),
        }
        if route != "BlueprintRoute":
            entry.update({
                "provider": None, "control_mode": None,
                "duration_sec": float(doc["duration_s"]) if doc.get("duration_s") is not None else None,
                "reference_count": 0, "prompt_file": "", "pack_dir": "", "files": [],
                "status": STATUS_NOT_APPLICABLE,
            })
            shots.append(entry)
            rows.append([shot_id, "", "", _format_duration(entry["duration_sec"]), "0", "",
                         STATUS_NOT_APPLICABLE])
            continue

        from animepipe.skinning.ingest import resolve_provider

        bp = resolved.get("blueprint") or {}
        provider_name = resolve_provider(resolved)
        contract_dir = cpath.resolve().parent
        spec = _compile_spec(resolved, provider_name, contract_dir)

        pack_rel = f"{SHOTS_DIR_NAME}/{index + 1:03d}_{_safe_component(shot_id)}"
        pack = staging / pack_rel
        pack.mkdir(parents=True, exist_ok=True)

        mapping: dict[str, str] = {}
        refs: list[dict[str, str]] = []
        for n, media in enumerate(_spec_media_paths(spec)):
            src = _locate_media(media, contract_dir, resolved)
            suffix = src.suffix.lower()
            dest_rel = f"{pack_rel}/{REFERENCES_DIR_NAME}/{n:02d}_{_safe_component(src.stem)}{suffix}"
            dest = staging / dest_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            written.append(dest)
            mapping[media] = dest_rel
            refs.append({"path": dest_rel, "sha256": _sha256_file(dest)})

        spec = _rewrite_media(spec, mapping)
        spec["execution_mode"] = "manual_handoff"
        spec["cost_usd"] = 0.0
        spec["allow_paid"] = False

        prompt = str(spec.get("prompt") or "")
        prompt_text = prompt if prompt.endswith("\n") or prompt == "" else prompt + "\n"
        prompt_rel = f"{pack_rel}/{PROMPT_FILENAME}"
        spec_rel = f"{pack_rel}/{SPEC_FILENAME}"
        _write_text(staging / prompt_rel, prompt_text)
        _write_text(staging / spec_rel, _json_text(spec))
        written.extend([staging / prompt_rel, staging / spec_rel])

        duration = spec.get("duration_s")
        if duration is None:
            duration = doc.get("duration_s")
        clip = _as_path(bp.get("manual_clip_path"))
        status = STATUS_CLIP_PRESENT if clip is not None and Path(clip).is_file() else STATUS_AWAITING
        control_mode = str(spec.get("control_mode") or "")
        ref_count = len(refs)

        files = [{"path": prompt_rel, "sha256": _sha256_file(staging / prompt_rel)},
                 {"path": spec_rel, "sha256": _sha256_file(staging / spec_rel)}]
        files.extend(refs)
        entry.update({
            "provider": provider_name,
            "control_mode": control_mode,
            "duration_sec": float(duration) if duration is not None else None,
            "reference_count": ref_count,
            "prompt_file": prompt_rel,
            "handoff_spec_file": spec_rel,
            "pack_dir": pack_rel,
            "references": refs,
            "files": files,
            "status": status,
        })
        shots.append(entry)
        rows.append([shot_id, provider_name, control_mode, _format_duration(duration),
                     str(ref_count), prompt_rel, status])

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CHECKLIST_COLUMNS)
    writer.writerows(rows)
    _write_text(staging / CHECKLIST_FILENAME, buf.getvalue())

    all_files = [staging / CHECKLIST_FILENAME, *written]
    manifest: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "execution_mode": "manual_handoff",
        "allow_paid": False,
        "cost_usd": 0.0,
        "shot_count": len(shots),
        "handoff_shot_count": sum(1 for s in shots if s["route"] == "BlueprintRoute"),
        "checklist_file": CHECKLIST_FILENAME,
        "shots": shots,
        "files": sorted(
            ({"path": p.relative_to(staging).as_posix(), "sha256": _sha256_file(p)} for p in all_files),
            key=lambda f: f["path"],
        ),
    }
    _write_text(staging / MANIFEST_FILENAME, _json_text(manifest))
    return manifest
