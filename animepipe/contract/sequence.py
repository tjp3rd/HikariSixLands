"""SequenceContract: ordered multi-shot episode/scene manifest loader and validator.

A SequenceContract lists ShotContract files in playback order. Relative paths inside
it (shot contract_path, asset_pack_refs, audio bed cue paths) resolve against the
directory that holds the SequenceContract file, using the shared path helpers in
animepipe.contract.paths.

Validation has two layers, mirroring ValidationGate:
1. JSON Schema (Draft 2020-12) structure check;
2. semantic checks that only run on a structurally valid document:
   duplicate shot_ids, missing or invalid ShotContract files, shot_id / fps /
   resolution mismatches against each ShotContract, cross-shot AssetPack
   consistency, scene break ordering, transition continuity between neighbours,
   audio bed cue references, and the $0 budget gate when allow_paid is false.

Canonical serialization is deterministic (sorted keys, fixed indent, trailing
newline) and never writes absolute paths: absolute path values are rewritten
relative to the SequenceContract directory.

Standard library plus jsonschema and existing animepipe modules only; offline, $0.
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from jsonschema import Draft202012Validator

from animepipe.contract.paths import abs_path, resolve_contract_paths
from animepipe.contract.validation_gate import BUDGET_DEFAULTS, ValidationGate, load_schema

SCHEMA_NAME = "sequence_contract"

__all__ = [
    "SCHEMA_NAME",
    "SequenceContract",
    "SequenceValidationResult",
    "canonical_sequence_json",
    "load_sequence_contract",
    "validate_sequence_contract",
]


@dataclass
class SequenceValidationResult:
    """Outcome of validating one SequenceContract."""

    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    resolved_contract_paths: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "resolved_contract_paths": list(self.resolved_contract_paths),
        }


def _is_absolute_any_os(value: str) -> bool:
    return Path(value).is_absolute() or PureWindowsPath(value).is_absolute()


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _schema_errors(doc: Any) -> list[str]:
    validator = Draft202012Validator(load_schema(SCHEMA_NAME))
    errors = sorted(validator.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path])
    out = []
    for err in errors:
        loc = "/".join(str(p) for p in err.absolute_path) or "<root>"
        out.append(f"schema:{SCHEMA_NAME}: {loc}: {err.message}")
    return out


def _pack_dir(value: str, base: Path) -> Path:
    """Resolve an AssetPack reference (pack directory or its sheet.json) to an absolute directory."""
    p = Path(abs_path(value, base))
    if p.name == "sheet.json":
        p = p.parent
    return p.resolve()


def _budget_errors(label: str, budget: Any) -> list[str]:
    """$0 gate: with allow_paid false (the default) no cost above $0 is accepted."""
    if not isinstance(budget, dict):
        return []
    merged = {**BUDGET_DEFAULTS, **budget}
    if merged["allow_paid"] is True:
        errors = []
        if float(merged["estimated_cost_usd"]) > float(merged["max_cost_usd"]):
            errors.append(
                f"budget_gate: {label} estimated_cost_usd {float(merged['estimated_cost_usd'])} "
                f"exceeds max_cost_usd {float(merged['max_cost_usd'])}"
            )
        return errors
    errors = []
    for key in ("estimated_cost_usd", "max_cost_usd"):
        if float(merged[key]) > 0:
            errors.append(
                f"budget_gate: {label} {key} {float(merged[key])} > 0 rejected because "
                "allow_paid is not true ($0 default)"
            )
    return errors


class SequenceContract:
    """Loaded SequenceContract document with its base directory for relative paths."""

    def __init__(self, doc: dict, base_dir: str | Path, source_path: str | Path | None = None) -> None:
        self.doc = doc
        self.base_dir = Path(base_dir).resolve()
        self.source_path = Path(source_path).resolve() if source_path is not None else None

    # ------------------------------------------------------------------ loading
    @classmethod
    def load(cls, path: str | Path) -> "SequenceContract":
        """Load a SequenceContract JSON file. Raises ValueError on unreadable or non-object JSON."""
        src = Path(path)
        if not src.is_file():
            raise ValueError(f"SequenceContract file not found: {src}")
        try:
            doc = _read_json(src)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            raise ValueError(f"SequenceContract {src} is not readable JSON: {exc}") from exc
        if not isinstance(doc, dict):
            raise ValueError(f"SequenceContract {src} must be a JSON object")
        return cls(doc, src.resolve().parent, src)

    # --------------------------------------------------------------- resolution
    def resolved_contract_paths(self) -> list[Path]:
        """Absolute ShotContract paths in shot order (relative entries resolved against base_dir)."""
        shots = self.doc.get("shots")
        if not isinstance(shots, list):
            return []
        out: list[Path] = []
        for shot in shots:
            if isinstance(shot, dict) and isinstance(shot.get("contract_path"), str) and shot["contract_path"]:
                out.append(Path(abs_path(shot["contract_path"], self.base_dir)))
        return out

    # --------------------------------------------------------------- validation
    def validate(self, check_files: bool = True) -> SequenceValidationResult:
        errors = _schema_errors(self.doc)
        if errors:
            # Semantic rules assume a structurally valid document.
            return SequenceValidationResult(passed=False, errors=errors)

        warnings: list[str] = []
        doc = self.doc
        shots: list[dict] = doc["shots"]
        resolved: list[str] = []

        # (1) duplicate shot_ids in the manifest
        seen: dict[str, int] = {}
        for i, shot in enumerate(shots):
            sid = shot["shot_id"]
            if sid in seen:
                errors.append(f"duplicate_shot_id: shots[{i}].shot_id {sid!r} already used by shots[{seen[sid]}]")
            else:
                seen[sid] = i

        # (2) scene break ordering: a scene_id must form one contiguous run of shots
        closed: set[str] = set()
        current_scene: str | None = None
        started = False
        for i, shot in enumerate(shots):
            scene = shot.get("scene_id")
            if started and scene != current_scene:
                if current_scene is not None:
                    closed.add(current_scene)
                if scene is not None and scene in closed:
                    errors.append(
                        f"scene_order: shots[{i}] re-enters scene_id {scene!r} after it ended; "
                        "shots of one scene must be contiguous"
                    )
            current_scene = scene
            started = True

        # (3) transition continuity between neighbouring shots
        for i in range(len(shots) - 1):
            out_t = shots[i].get("transition_out")
            in_t = shots[i + 1].get("transition_in")
            if out_t is not None and in_t is not None and out_t != in_t:
                errors.append(
                    f"transition_mismatch: shots[{i}].transition_out {out_t!r} != "
                    f"shots[{i + 1}].transition_in {in_t!r}"
                )

        # (4) budgets declared in the manifest
        errors.extend(_budget_errors("budget", doc.get("budget")))
        for i, shot in enumerate(shots):
            errors.extend(_budget_errors(f"shots[{i}].budget", shot.get("budget")))

        # (5) audio bed cues: unique cue ids, shot references exist, order of start/end
        order = {shot["shot_id"]: i for i, shot in enumerate(shots)}
        cue_lists: list[tuple[str, list]] = [("audio_bed_cues", doc.get("audio_bed_cues") or [])]
        for i, shot in enumerate(shots):
            cue_lists.append((f"shots[{i}].audio_bed_cues", shot.get("audio_bed_cues") or []))
        for label, cues in cue_lists:
            cue_ids: set[str] = set()
            for j, cue in enumerate(cues):
                where = f"{label}[{j}]"
                if cue["cue_id"] in cue_ids:
                    errors.append(f"audio_bed: {where} duplicate cue_id {cue['cue_id']!r}")
                cue_ids.add(cue["cue_id"])
                start = cue.get("start_shot_id")
                end = cue.get("end_shot_id")
                for key, ref in (("start_shot_id", start), ("end_shot_id", end)):
                    if ref is not None and ref not in order:
                        errors.append(f"audio_bed: {where}.{key} {ref!r} is not a shot_id in this sequence")
                if start in order and end in order and order[start] > order[end]:
                    errors.append(f"audio_bed: {where} start_shot_id {start!r} comes after end_shot_id {end!r}")
                if check_files:
                    bed = Path(abs_path(cue["path"], self.base_dir))
                    if not bed.is_file():
                        errors.append(f"audio_bed: {where}.path not found: {cue['path']}")

        # (6) sequence-level asset_pack_refs must exist on disk
        seq_refs = doc.get("asset_pack_refs")
        seq_ref_dirs: set[Path] | None = None
        if isinstance(seq_refs, list):
            seq_ref_dirs = set()
            for k, ref in enumerate(seq_refs):
                d = _pack_dir(ref, self.base_dir)
                seq_ref_dirs.add(d)
                if check_files and not d.is_dir():
                    errors.append(f"asset_pack_consistency: asset_pack_refs[{k}] not found: {ref}")

        # (7) per-shot ShotContract loading and cross checks
        gate = ValidationGate()
        packs_by_scene: dict[str | None, dict[Path, list[str]]] = {}
        for i, shot in enumerate(shots):
            sid = shot["shot_id"]
            cpath = Path(abs_path(shot["contract_path"], self.base_dir))
            resolved.append(str(cpath))
            shot_refs = shot.get("asset_pack_refs")
            allowed: set[Path] | None = None
            if isinstance(shot_refs, list):
                allowed = set()
                for k, ref in enumerate(shot_refs):
                    d = _pack_dir(ref, self.base_dir)
                    allowed.add(d)
                    if check_files and not d.is_dir():
                        errors.append(f"asset_pack_consistency: shots[{i}].asset_pack_refs[{k}] not found: {ref}")
                if seq_ref_dirs is not None:
                    extra = sorted(d for d in allowed if d not in seq_ref_dirs)
                    for d in extra:
                        errors.append(
                            f"asset_pack_consistency: shots[{i}].asset_pack_refs entry {d.name!r} "
                            "is not listed in sequence asset_pack_refs"
                        )
            elif seq_ref_dirs is not None:
                allowed = seq_ref_dirs

            if not check_files and not cpath.is_file():
                warnings.append(f"shot_contract: shots[{i}] ({sid}) contract file not checked: {shot['contract_path']}")
                continue
            if not cpath.is_file():
                errors.append(f"missing_contract: shots[{i}] ({sid}) contract_path not found: {shot['contract_path']}")
                continue
            try:
                contract = _read_json(cpath)
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
                errors.append(f"shot_contract: shots[{i}] ({sid}) cannot read {shot['contract_path']}: {exc}")
                continue
            if not isinstance(contract, dict):
                errors.append(f"shot_contract: shots[{i}] ({sid}) {shot['contract_path']} must be a JSON object")
                continue
            # Relative paths inside a ShotContract resolve against that contract's own directory.
            checked = resolve_contract_paths(contract, cpath.parent) if check_files else contract
            res = gate.validate_shot_contract(checked, check_files=check_files)
            if not res.passed:
                errors.extend(f"shot_contract: shots[{i}] ({sid}) {e}" for e in res.errors)
                continue
            warnings.extend(f"shot_contract: shots[{i}] ({sid}) {w}" for w in res.warnings)

            if contract["shot_id"] != sid:
                errors.append(
                    f"shot_id_mismatch: shots[{i}].shot_id {sid!r} != ShotContract shot_id {contract['shot_id']!r}"
                )
            if int(contract.get("fps", 24)) != int(doc["fps"]):
                errors.append(
                    f"format_mismatch: shots[{i}] ({sid}) ShotContract fps {contract.get('fps', 24)} "
                    f"!= sequence fps {doc['fps']}"
                )
            if contract["resolution"] != doc["resolution"]:
                errors.append(
                    f"format_mismatch: shots[{i}] ({sid}) ShotContract resolution "
                    f"{contract['resolution']['width']}x{contract['resolution']['height']} != sequence resolution "
                    f"{doc['resolution']['width']}x{doc['resolution']['height']}"
                )

            pack = _pack_dir(contract["asset_pack"], cpath.parent)
            packs_by_scene.setdefault(shot.get("scene_id"), {}).setdefault(pack, []).append(sid)
            if allowed is not None and pack not in allowed:
                errors.append(
                    f"asset_pack_consistency: shots[{i}] ({sid}) ShotContract asset_pack "
                    f"{contract['asset_pack']!r} is not in the declared asset_pack_refs"
                )
            errors.extend(_budget_errors(f"shots[{i}] ({sid}) ShotContract budget", contract.get("budget")))

        # (8) cross-shot AssetPack consistency inside one scene (only when no refs are declared)
        if seq_ref_dirs is None:
            for i, shot in enumerate(shots):
                if "asset_pack_refs" in shot:
                    break
            else:
                for scene, packs in packs_by_scene.items():
                    if len(packs) > 1:
                        label = f"scene {scene!r}" if scene is not None else "sequence"
                        detail = "; ".join(
                            f"{p.name!r} used by {', '.join(ids)}" for p, ids in sorted(packs.items(), key=lambda kv: str(kv[0]))
                        )
                        errors.append(f"asset_pack_consistency: {label} mixes AssetPacks: {detail}")

        return SequenceValidationResult(
            passed=not errors, errors=errors, warnings=warnings, resolved_contract_paths=resolved
        )

    # ------------------------------------------------------------ serialization
    def canonical_dict(self) -> dict:
        """Deep copy with absolute path values rewritten relative to base_dir (POSIX separators)."""
        doc = copy.deepcopy(self.doc)

        def rel(value: Any) -> Any:
            if isinstance(value, str) and value and _is_absolute_any_os(value):
                if PureWindowsPath(value).is_absolute() and not Path(value).is_absolute():
                    return value.replace("\\", "/")
                return Path(os.path.relpath(Path(value).resolve(), self.base_dir)).as_posix()
            if isinstance(value, str):
                return value.replace("\\", "/") if "\\" in value else value
            return value

        def fix_cues(cues: Any) -> None:
            if isinstance(cues, list):
                for cue in cues:
                    if isinstance(cue, dict) and "path" in cue:
                        cue["path"] = rel(cue["path"])

        def fix_refs(holder: dict) -> None:
            refs = holder.get("asset_pack_refs")
            if isinstance(refs, list):
                holder["asset_pack_refs"] = [rel(r) for r in refs]

        fix_cues(doc.get("audio_bed_cues"))
        fix_refs(doc)
        for shot in doc.get("shots") or []:
            if isinstance(shot, dict):
                if "contract_path" in shot:
                    shot["contract_path"] = rel(shot["contract_path"])
                fix_cues(shot.get("audio_bed_cues"))
                fix_refs(shot)
        return doc

    def canonical_json(self) -> str:
        """Deterministic JSON text: sorted keys, 2-space indent, trailing newline, no absolute paths."""
        return json.dumps(self.canonical_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def load_sequence_contract(path: str | Path) -> SequenceContract:
    return SequenceContract.load(path)


def validate_sequence_contract(
    doc_or_path: dict | str | Path, base_dir: str | Path | None = None, check_files: bool = True
) -> SequenceValidationResult:
    """Validate a SequenceContract dict (base_dir defaults to the current directory) or a file path."""
    if isinstance(doc_or_path, dict):
        seq = SequenceContract(doc_or_path, base_dir if base_dir is not None else Path.cwd())
    else:
        seq = SequenceContract.load(doc_or_path)
    return seq.validate(check_files=check_files)


def canonical_sequence_json(doc: dict, base_dir: str | Path) -> str:
    return SequenceContract(doc, base_dir).canonical_json()
