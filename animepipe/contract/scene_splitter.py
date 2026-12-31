"""Scene-to-shot splitter: multi-beat BeatSheet + SequenceContract -> ShotContract JSONs.

The splitter walks a SequenceContract in playback order (optionally restricted to one
scene_id) and, for every sequence shot, emits one schema-valid ShotContract per BeatSheet
beat that names that shot. A sequence shot that no beat names is emitted once, unchanged.
Emitted shot IDs are deterministic:

- one emitted shot for a sequence shot keeps the sequence shot_id;
- N > 1 emitted shots for a sequence shot are named `<shot_id>__b01` .. `<shot_id>__bNN`
  in BeatSheet order.

Timing of a split follows the BeatSheet: beats carry no durations, so a sequence shot
named by N beats is divided into N equal frame-aligned parts whose frame counts sum
exactly to the source frame count (remainder frames go to the earliest parts). Timed
PostRecipe events (hit_stop, impact_flash) and blueprint keyframes move to the part that
contains them, re-based to that part's local time; gap_bridge_s is clamped into its part.

HeroFrame end->start continuity carry-over: between two adjacent emitted BlueprintRoute
shots that come from different sequence shots of the same scene, the end HeroFrame of the
earlier shot (blueprint.last_frame, else the keyframe at the shot end, else the last
blueprint.hero_frames entry) becomes the start HeroFrame (blueprint.image) of the later
shot. Carry-over never crosses a scene_id change. A grok_imagine image_to_video target
rejects last_frame / keyframes / reference_images, so those are cleared on the target and
reported as warnings. PuppetRoute shots have no HeroFrame slot and are skipped.

Path strings inside emitted ShotContracts stay relative to the directory of the source
ShotContract file they came from (recorded per shot in SceneSplitResult.contract_dirs),
so a carried HeroFrame is re-based from the previous contract directory to the next one.
write_scene_split() re-bases every path for the output directory.

Standard library plus jsonschema and existing animepipe modules only; offline, $0,
deterministic.
"""

from __future__ import annotations

import copy
import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from jsonschema import Draft202012Validator

from animepipe.contract.paths import KLING_PATH_KEYS, KLING_PATH_LIST_KEYS, PUPPET_PATH_KEYS
from animepipe.contract.sequence import SequenceContract
from animepipe.contract.validation_gate import ValidationGate, load_schema

_SHOT_ID_MAX_SOURCE = 240
_SPLIT_SUFFIX = "__b"
_FRAME_EPS = 1e-6
_GAP_BRIDGE_MIN_S = 0.5
_GAP_BRIDGE_MAX_S = 2.0

__all__ = [
    "HeroFrameCarry",
    "SceneSplitError",
    "SceneSplitResult",
    "SplitShot",
    "canonical_shot_json",
    "end_hero_frame",
    "split_scene_to_shots",
    "write_scene_split",
]


class SceneSplitError(ValueError):
    """Raised when inputs cannot be split into schema-valid ShotContracts."""


@dataclass(frozen=True)
class SplitShot:
    """Provenance of one emitted ShotContract."""

    shot_id: str
    source_shot_id: str
    beat_id: str | None
    scene_id: str | None
    part_index: int
    part_count: int
    source_start_frame: int
    frame_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "source_shot_id": self.source_shot_id,
            "beat_id": self.beat_id,
            "scene_id": self.scene_id,
            "part_index": self.part_index,
            "part_count": self.part_count,
            "source_start_frame": self.source_start_frame,
            "frame_count": self.frame_count,
        }


@dataclass(frozen=True)
class HeroFrameCarry:
    """One end->start HeroFrame continuity carry-over between adjacent emitted shots."""

    from_shot_id: str
    to_shot_id: str
    hero_frame: str
    previous_start_image: str | None
    applied: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_shot_id": self.from_shot_id,
            "to_shot_id": self.to_shot_id,
            "hero_frame": self.hero_frame,
            "previous_start_image": self.previous_start_image,
            "applied": self.applied,
        }


@dataclass
class SceneSplitResult:
    """Outcome of split_scene_to_shots().

    shot_contracts holds emitted ShotContract dicts in playback order. contract_dirs holds,
    at the same index, the directory that relative paths inside that contract resolve
    against (None when the source ShotContract was supplied as a dict without a base).
    """

    sequence_id: str
    beat_sheet_id: str
    shot_contracts: list[dict[str, Any]] = field(default_factory=list)
    shots: list[SplitShot] = field(default_factory=list)
    contract_dirs: list[Path | None] = field(default_factory=list)
    carries: list[HeroFrameCarry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def shot_ids(self) -> list[str]:
        return [s.shot_id for s in self.shots]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence_id": self.sequence_id,
            "beat_sheet_id": self.beat_sheet_id,
            "shot_ids": self.shot_ids,
            "shots": [s.to_dict() for s in self.shots],
            "carries": [c.to_dict() for c in self.carries],
            "warnings": list(self.warnings),
            "shot_contracts": copy.deepcopy(self.shot_contracts),
        }


def canonical_shot_json(contract: Mapping[str, Any]) -> str:
    """Deterministic JSON text for one ShotContract: sorted keys, 2-space indent, trailing newline."""
    return json.dumps(contract, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- loading
def _read_json(path: Path, label: str) -> Any:
    if not path.is_file():
        raise SceneSplitError(f"{label} file not found: {path}")
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        raise SceneSplitError(f"{label} {path} is not readable JSON: {exc}") from exc


def _load_beat_sheet(beat_sheet: Mapping[str, Any] | str | Path) -> tuple[dict[str, Any], Path | None]:
    if isinstance(beat_sheet, (str, Path)):
        path = Path(beat_sheet)
        doc = _read_json(path, "BeatSheet")
        base: Path | None = path.resolve().parent
    else:
        doc = copy.deepcopy(dict(beat_sheet)) if isinstance(beat_sheet, Mapping) else beat_sheet
        base = None
    if not isinstance(doc, dict):
        raise SceneSplitError("BeatSheet must be a JSON object")
    validator = Draft202012Validator(load_schema("beat_sheet"))
    errors = sorted(validator.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path])
    if errors:
        msgs = "; ".join(
            f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors
        )
        raise SceneSplitError(f"BeatSheet is invalid: {msgs}")
    return copy.deepcopy(doc), base


def _load_sequence(
    sequence: Mapping[str, Any] | str | Path | SequenceContract, base_dir: str | Path | None
) -> SequenceContract:
    if isinstance(sequence, SequenceContract):
        seq = SequenceContract(copy.deepcopy(sequence.doc), sequence.base_dir, sequence.source_path)
    elif isinstance(sequence, (str, Path)):
        try:
            seq = SequenceContract.load(sequence)
        except ValueError as exc:
            raise SceneSplitError(str(exc)) from exc
    elif isinstance(sequence, Mapping):
        seq = SequenceContract(copy.deepcopy(dict(sequence)), base_dir if base_dir is not None else Path.cwd())
    else:
        raise SceneSplitError("SequenceContract must be a dict, a file path, or a SequenceContract")
    res = seq.validate(check_files=False)
    schema_errors = [e for e in res.errors if e.startswith("schema:")]
    if schema_errors:
        raise SceneSplitError("SequenceContract is invalid: " + "; ".join(schema_errors))
    return seq


def _load_source_contracts(
    seq: SequenceContract, shot_contracts: Mapping[str, Mapping[str, Any]] | None
) -> tuple[dict[str, dict[str, Any]], dict[str, Path | None]]:
    contracts: dict[str, dict[str, Any]] = {}
    dirs: dict[str, Path | None] = {}
    gate = ValidationGate()
    for i, entry in enumerate(seq.doc["shots"]):
        sid = entry["shot_id"]
        cpath = Path(seq.resolved_contract_paths()[i])
        if shot_contracts is not None and sid in shot_contracts:
            doc = copy.deepcopy(dict(shot_contracts[sid]))
            cdir: Path | None = cpath.parent if cpath.is_file() else seq.base_dir
        else:
            doc = _read_json(cpath, f"ShotContract for shots[{i}] ({sid})")
            cdir = cpath.parent
        if not isinstance(doc, dict):
            raise SceneSplitError(f"ShotContract for shots[{i}] ({sid}) must be a JSON object")
        res = gate.validate_shot_contract(doc, check_files=False)
        if not res.passed:
            raise SceneSplitError(f"source ShotContract {sid!r} is invalid: " + "; ".join(res.errors))
        if doc["shot_id"] != sid:
            raise SceneSplitError(
                f"shot_id_mismatch: shots[{i}].shot_id {sid!r} != ShotContract shot_id {doc['shot_id']!r}"
            )
        if sid in contracts:
            raise SceneSplitError(f"duplicate_shot_id: sequence shot_id {sid!r} appears more than once")
        contracts[sid] = doc
        dirs[sid] = cdir
    return contracts, dirs


# --------------------------------------------------------------------------- helpers
def _is_absolute_any_os(value: str) -> bool:
    return Path(value).is_absolute() or PureWindowsPath(value).is_absolute()


def _rebase_path(value: Any, src_dir: Path | None, dst_dir: Path | None) -> Any:
    """Express a path relative to src_dir as a path relative to dst_dir (POSIX separators)."""
    if not isinstance(value, str) or not value or src_dir is None or dst_dir is None:
        return value
    if _is_absolute_any_os(value):
        absolute = Path(value)
    else:
        absolute = src_dir / value
    if src_dir.resolve() == dst_dir.resolve() and not _is_absolute_any_os(value):
        return value.replace("\\", "/")
    return Path(os.path.relpath(absolute.resolve(), dst_dir.resolve())).as_posix()


def _rebase_contract_paths(contract: dict[str, Any], src_dir: Path | None, dst_dir: Path | None) -> None:
    if src_dir is None or dst_dir is None:
        return
    if "asset_pack" in contract:
        contract["asset_pack"] = _rebase_path(contract["asset_pack"], src_dir, dst_dir)
    audio = contract.get("audio")
    if isinstance(audio, dict) and "path" in audio:
        audio["path"] = _rebase_path(audio["path"], src_dir, dst_dir)
    bp = contract.get("blueprint")
    if isinstance(bp, dict):
        for key in ("image", "last_frame", "manual_clip_path", *KLING_PATH_KEYS):
            if key in bp:
                bp[key] = _rebase_path(bp[key], src_dir, dst_dir)
        for key in ("reference_images", *KLING_PATH_LIST_KEYS):
            if isinstance(bp.get(key), list):
                bp[key] = [_rebase_path(v, src_dir, dst_dir) for v in bp[key]]
        if isinstance(bp.get("keyframes"), list):
            for kf in bp["keyframes"]:
                if isinstance(kf, dict) and "image" in kf:
                    kf["image"] = _rebase_path(kf["image"], src_dir, dst_dir)
    puppet = contract.get("puppet")
    if isinstance(puppet, dict):
        for key in sorted(PUPPET_PATH_KEYS):
            if key not in puppet:
                continue
            value = puppet[key]
            if isinstance(value, dict) and "path" in value:
                value["path"] = _rebase_path(value["path"], src_dir, dst_dir)
            else:
                puppet[key] = _rebase_path(value, src_dir, dst_dir)


def _frame_count(duration_s: float, fps: int) -> int:
    frames = duration_s * fps
    nearest = round(frames)
    if abs(frames - nearest) <= _FRAME_EPS:
        return int(nearest)
    return int(math.ceil(frames - _FRAME_EPS))


def _seconds(frames: int, fps: int) -> float:
    return round(frames / fps, 6)


def _split_frames(total: int, parts: int) -> list[int]:
    base, rem = divmod(total, parts)
    return [base + (1 if i < rem else 0) for i in range(parts)]


def _part_of(frame: float, starts: list[int], ends: list[int], inclusive_end: bool) -> int:
    """Index of the part containing a source-frame position."""
    for k in range(len(starts)):
        if frame < ends[k] - _FRAME_EPS:
            return k
        if inclusive_end and abs(frame - ends[k]) <= _FRAME_EPS and k == len(starts) - 1:
            return k
    return len(starts) - 1


def end_hero_frame(contract: Mapping[str, Any]) -> str | None:
    """End HeroFrame path of a BlueprintRoute ShotContract, or None when it declares none.

    Priority: blueprint.last_frame, then a blueprint keyframe placed at the shot end
    (timestamp_s == duration_s), then the last blueprint.hero_frames entry.
    """
    if contract.get("route") != "BlueprintRoute":
        return None
    bp = contract.get("blueprint")
    if not isinstance(bp, Mapping):
        return None
    last = bp.get("last_frame")
    if isinstance(last, str) and last:
        return last
    duration = float(contract.get("duration_s", 0))
    for kf in bp.get("keyframes") or []:
        if isinstance(kf, Mapping) and isinstance(kf.get("image"), str) and kf["image"]:
            if abs(float(kf.get("timestamp_s", -1)) - duration) <= 1e-6:
                return kf["image"]
    heroes = bp.get("hero_frames")
    if isinstance(heroes, list):
        for hero in reversed(heroes):
            if isinstance(hero, str) and hero:
                return hero
    return None


# --------------------------------------------------------------------------- splitting
def _split_contract(
    source: dict[str, Any],
    fps: int,
    parts: list[tuple[str, str | None]],
    source_shot_id: str,
    scene_id: str | None,
    warnings: list[str],
) -> list[tuple[dict[str, Any], SplitShot]]:
    n = len(parts)
    total = _frame_count(float(source["duration_s"]), fps)
    if n == 1:
        contract = copy.deepcopy(source)
        contract["shot_id"] = parts[0][0]
        meta = SplitShot(parts[0][0], source_shot_id, parts[0][1], scene_id, 0, 1, 0, total)
        return [(contract, meta)]
    if total < n:
        raise SceneSplitError(
            f"cannot split shot {source_shot_id!r} ({total} frames) into {n} beats: fewer frames than beats"
        )
    sizes = _split_frames(total, n)
    starts: list[int] = []
    ends: list[int] = []
    cursor = 0
    for size in sizes:
        starts.append(cursor)
        cursor += size
        ends.append(cursor)

    from animepipe.provider_defaults import KLING_MIN_DURATION_S, KLING_PROVIDER
    from animepipe.skinning.ingest import resolve_provider

    out: list[tuple[dict[str, Any], SplitShot]] = []
    for k, (new_id, beat_id) in enumerate(parts):
        c = copy.deepcopy(source)
        c["shot_id"] = new_id
        part_frames = sizes[k]
        part_dur = _seconds(part_frames, fps)
        c["duration_s"] = part_dur
        bp = c.get("blueprint") if isinstance(c.get("blueprint"), dict) else None
        if (
            isinstance(bp, dict)
            and resolve_provider(c) == KLING_PROVIDER
            and part_dur < KLING_MIN_DURATION_S
        ):
            warnings.append(
                f"kling_duration: {new_id} duration_s {part_dur} is under the Kling minimum 3 s"
            )
        start_s = starts[k] / fps
        post = c["post"]
        for key in ("hit_stop", "impact_flash"):
            ev = post.get(key)
            if isinstance(ev, dict):
                frame = float(ev["timestamp_s"]) * fps
                if _part_of(frame, starts, ends, inclusive_end=False) == k:
                    ev["timestamp_s"] = round(max(0.0, float(ev["timestamp_s"]) - start_s), 6)
                    if ev["timestamp_s"] >= part_dur:
                        ev["timestamp_s"] = round(max(0.0, part_dur - 1.0 / fps), 6)
                else:
                    post[key] = None
        bp = c.get("blueprint")
        if isinstance(bp, dict):
            if isinstance(bp.get("keyframes"), list):
                kept = []
                for kf in bp["keyframes"]:
                    frame = float(kf["timestamp_s"]) * fps
                    if _part_of(frame, starts, ends, inclusive_end=True) == k:
                        local = round(min(max(0.0, float(kf["timestamp_s"]) - start_s), part_dur), 6)
                        kept.append({**kf, "timestamp_s": local})
                bp["keyframes"] = kept
            gap = bp.get("gap_bridge_s")
            if gap is not None:
                new_gap = min(max(float(gap), _GAP_BRIDGE_MIN_S), _GAP_BRIDGE_MAX_S, part_dur)
                if new_gap < _GAP_BRIDGE_MIN_S:
                    bp["gap_bridge_s"] = None
                    warnings.append(
                        f"gap_bridge: {new_id} part duration {part_dur}s is below {_GAP_BRIDGE_MIN_S}s; "
                        "gap_bridge_s cleared"
                    )
                elif abs(new_gap - float(gap)) > 1e-9:
                    bp["gap_bridge_s"] = round(new_gap, 6)
                    warnings.append(
                        f"gap_bridge: {new_id} gap_bridge_s {float(gap)} clamped to {round(new_gap, 6)} "
                        "to fit the split part"
                    )
            if k > 0 and isinstance(bp.get("manual_clip_path"), str):
                warnings.append(
                    f"manual_clip: {new_id} keeps blueprint.manual_clip_path of {source_shot_id!r}; "
                    "trim the returned clip to this part before ingest"
                )
        if "audio" in c and k > 0:
            warnings.append(
                f"audio: {new_id} keeps audio.path of {source_shot_id!r}; trim the stem to this part if needed"
            )
        out.append((c, SplitShot(new_id, source_shot_id, beat_id, scene_id, k, n, starts[k], part_frames)))
    return out


def _apply_carry(
    prev: dict[str, Any],
    prev_dir: Path | None,
    nxt: dict[str, Any],
    nxt_dir: Path | None,
    warnings: list[str],
) -> HeroFrameCarry | None:
    hero = end_hero_frame(prev)
    if hero is None:
        return None
    bp = nxt.get("blueprint")
    if nxt.get("route") != "BlueprintRoute" or not isinstance(bp, dict):
        warnings.append(
            f"hero_frame_carry: {nxt['shot_id']} is PuppetRoute and has no HeroFrame slot; "
            f"end HeroFrame of {prev['shot_id']} not carried"
        )
        return HeroFrameCarry(prev["shot_id"], nxt["shot_id"], hero, None, False)
    carried = _rebase_path(hero, prev_dir, nxt_dir)
    if prev_dir is None or nxt_dir is None:
        if prev_dir != nxt_dir:
            warnings.append(
                f"hero_frame_carry: {prev['shot_id']} -> {nxt['shot_id']} path not re-based "
                "(source directory unknown)"
            )
    previous = bp.get("image") if isinstance(bp.get("image"), str) else None
    bp["image"] = carried
    from animepipe.skinning.ingest import resolve_provider

    if resolve_provider(nxt) == "grok_imagine" and bp.get("control_mode") == "image_to_video":
        for key in ("last_frame", "keyframes", "reference_images"):
            value = bp.get(key)
            if value not in (None, [], ""):
                warnings.append(
                    f"hero_frame_carry: {nxt['shot_id']} image_to_video rejects blueprint.{key}; cleared"
                )
            if key in bp:
                bp[key] = None if key == "last_frame" else []
    if resolve_provider(nxt) == "kling" and "hero_frame" in bp:
        bp["hero_frame"] = carried
    return HeroFrameCarry(prev["shot_id"], nxt["shot_id"], carried, previous, True)


def split_scene_to_shots(
    beat_sheet: Mapping[str, Any] | str | Path,
    sequence_contract: Mapping[str, Any] | str | Path | SequenceContract,
    *,
    shot_contracts: Mapping[str, Mapping[str, Any]] | None = None,
    base_dir: str | Path | None = None,
    scene_id: str | None = None,
    carry_hero_frames: bool = True,
) -> SceneSplitResult:
    """Split a multi-beat BeatSheet + SequenceContract into schema-valid ShotContract dicts.

    beat_sheet: BeatSheet dict or JSON path. sequence_contract: SequenceContract dict (paths
    resolve against base_dir, default the current directory), JSON path, or SequenceContract.
    shot_contracts: optional {sequence shot_id: ShotContract dict}; sequence shot_ids missing
    from it are loaded from their contract_path files. scene_id: restrict to sequence shots
    with that scene_id. carry_hero_frames: apply end->start HeroFrame carry-over.

    Raises SceneSplitError when inputs are invalid or cannot be split deterministically.
    """
    beats_doc, _ = _load_beat_sheet(beat_sheet)
    seq = _load_sequence(sequence_contract, base_dir)
    sources, dirs = _load_source_contracts(seq, shot_contracts)
    warnings: list[str] = []
    for e in seq.validate(check_files=False).errors:
        warnings.append(f"sequence: {e}")

    entries = seq.doc["shots"]
    if scene_id is not None:
        selected = [i for i, s in enumerate(entries) if s.get("scene_id") == scene_id]
        if not selected:
            raise SceneSplitError(f"scene_id {scene_id!r} is not used by any sequence shot")
    else:
        selected = list(range(len(entries)))
    selected_ids = [entries[i]["shot_id"] for i in selected]
    all_ids = {s["shot_id"] for s in entries}

    beats_by_shot: dict[str, list[str]] = {}
    beat_ids_seen: set[str] = set()
    order_seen: list[str] = []
    for beat in beats_doc["beats"]:
        bid, sid = beat["beat_id"], beat["shot_id"]
        if bid in beat_ids_seen:
            raise SceneSplitError(f"BeatSheet has duplicate beat_id {bid!r}")
        beat_ids_seen.add(bid)
        if sid not in all_ids:
            raise SceneSplitError(f"BeatSheet beat {bid!r} references shot_id {sid!r} not in the SequenceContract")
        if sid not in selected_ids:
            continue
        if order_seen and order_seen[-1] != sid and sid in order_seen:
            raise SceneSplitError(f"BeatSheet beats for shot_id {sid!r} are not contiguous")
        if not order_seen or order_seen[-1] != sid:
            order_seen.append(sid)
        beats_by_shot.setdefault(sid, []).append(bid)
    positions = [selected_ids.index(sid) for sid in order_seen]
    if positions != sorted(positions):
        raise SceneSplitError("BeatSheet beat order disagrees with SequenceContract shot order")

    result = SceneSplitResult(sequence_id=seq.doc["sequence_id"], beat_sheet_id=beats_doc["beat_sheet_id"])
    emitted_ids: set[str] = set()
    source_fps: dict[str, int] = {}
    for i in selected:
        entry = entries[i]
        sid = entry["shot_id"]
        source = sources[sid]
        fps = int(source.get("fps", 24))
        source_fps[sid] = fps
        beats = beats_by_shot.get(sid, [])
        if len(beats) <= 1:
            parts = [(sid, beats[0] if beats else None)]
        else:
            if len(sid) > _SHOT_ID_MAX_SOURCE:
                raise SceneSplitError(f"shot_id {sid!r} is too long to derive split shot IDs")
            parts = [(f"{sid}{_SPLIT_SUFFIX}{k + 1:02d}", bid) for k, bid in enumerate(beats)]
        for new_id, _ in parts:
            if new_id in emitted_ids or (new_id != sid and new_id in all_ids):
                raise SceneSplitError(f"derived shot_id {new_id!r} collides with another shot_id")
            emitted_ids.add(new_id)
        for contract, meta in _split_contract(source, fps, parts, sid, entry.get("scene_id"), warnings):
            result.shot_contracts.append(contract)
            result.shots.append(meta)
            result.contract_dirs.append(dirs[sid])

    if carry_hero_frames:
        for j in range(1, len(result.shots)):
            a, b = result.shots[j - 1], result.shots[j]
            if a.source_shot_id == b.source_shot_id or a.scene_id != b.scene_id:
                continue
            carry = _apply_carry(
                result.shot_contracts[j - 1],
                result.contract_dirs[j - 1],
                result.shot_contracts[j],
                result.contract_dirs[j],
                warnings,
            )
            if carry is not None:
                result.carries.append(carry)

    gate = ValidationGate()
    from animepipe.provider_defaults import KLING_MIN_DURATION_S, KLING_PROVIDER
    from animepipe.skinning.ingest import resolve_provider

    for contract in result.shot_contracts:
        res = gate.validate_shot_contract(contract, check_files=False)
        if not res.passed:
            detail = "; ".join(res.errors)
            bp = contract.get("blueprint") if isinstance(contract.get("blueprint"), dict) else {}
            duration = contract.get("duration_s")
            if (
                isinstance(bp, dict)
                and resolve_provider(contract) == KLING_PROVIDER
                and isinstance(duration, (int, float))
                and not isinstance(duration, bool)
                and float(duration) < KLING_MIN_DURATION_S
            ):
                detail += "; Kling minimum 3 s"
            raise SceneSplitError(
                f"emitted ShotContract {contract.get('shot_id')!r} is invalid: " + detail
            )
    beat_check = gate.validate_beat_sheet(
        {
            "beat_sheet_id": beats_doc["beat_sheet_id"],
            "beats": [{"beat_id": f"emitted_{k:04d}", "shot_id": c["shot_id"]} for k, c in enumerate(result.shot_contracts)],
        },
        result.shot_contracts,
    )
    for e in beat_check.errors:
        warnings.append(f"continuity: {e}")
    result.warnings = warnings
    return result


def write_scene_split(
    result: SceneSplitResult, output_dir: str | Path, *, rebase_paths: bool = True
) -> list[Path]:
    """Write each emitted ShotContract as <output_dir>/<shot_id>.json in canonical JSON.

    With rebase_paths true, relative paths inside each contract are rewritten relative to
    output_dir (from the directory recorded in result.contract_dirs). Returns written paths
    in playback order.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for contract, cdir, meta in zip(result.shot_contracts, result.contract_dirs, result.shots, strict=True):
        doc = copy.deepcopy(contract)
        if rebase_paths:
            _rebase_contract_paths(doc, cdir, out.resolve())
        path = out / f"{meta.shot_id}.json"
        path.write_text(canonical_shot_json(doc), encoding="utf-8")
        written.append(path)
    return written
