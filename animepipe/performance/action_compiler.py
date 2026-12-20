"""Compile sakuga action timing and impact-frame plans into a deterministic timeline.

Pure standard-library module (offline, no randomness, no I/O). It turns an
ordered list of action phases into per-output-frame timing records with
animation cadence, phase markers, hit-stop holds, and a deterministic
camera-shake envelope that is serialisable as JSON.

Phases (ACTION_PHASES), in the usual order of one strike:

* anticipation: wind-up before the move (default cadence on_3s).
* action: the travel or clash itself (default cadence on_2s).
* smear: a stretched in-between frame that sells speed (default on_1s).
* impact: the contact frame (default on_1s); hit-stop holds attach here.
* follow_through: motion continuing past contact (default on_2s).
* settle: return to rest (default on_3s).

Accepted inputs (mappings): {"action_beats": [...]}, a BeatSheet ({"beats":
[...]}), a wrapper {"shot_contract": ..., "beat_sheet": ...}, a ShotContract
holding a nested beat_sheet, or a single beat. A plain sequence of beat
mappings is also accepted. Each beat names its phase with "phase" (or
"action_phase"); a beat without a phase is an "action" beat. Optional beat
keys: beat_id, cadence (on_1s / on_2s / on_3s), duration_s or
duration_frames, hit_stop_frames (impact beats only, 2 or 3), impact_flash
(impact beats only, bool), shake_px (impact beats only), shake_decay_s
(impact beats only) and direction_deg (impact beats only).

Timing model
------------
* Source length: duration_s from the ShotContract, the wrapper or the beat
  sheet; else the sum of beat durations (DEFAULT_PHASE_FRAMES_AT_24 per
  phase for beats without one). source_frames = max(1, round(duration_s * fps)).
* Beats split the source frames into contiguous spans proportional to their
  durations.
* Cadence: a drawing is held for CADENCE_HOLD_FRAMES_AT_24 frames at 24 fps
  (on_1s 1, on_2s 2, on_3s 3), scaled by fps; holds are anchored at the start
  of each beat span, so every beat starts on a new drawing.
* Hit-stop: an impact beat repeats its contact drawing for hit_stop_frames
  extra output frames inserted right after the contact frame, matching the
  PostRecipe hit_stop rule (hold_frames 2 or 3). Inserted frames extend the
  output timeline: total_frames = source_frames + sum(hit_stop_frames).
* Markers: one marker per beat at the beat's first output frame, plus
  impact_frame (contact), hit_stop (first held frame), hit_stop_end (last held
  frame) and impact_flash (contact frame) markers where they apply.
* Camera shake: each impact contributes an impulse starting on its contact
  output frame: amplitude_px * exp(-k / tau) * cos(2*pi*SHAKE_HZ*k/fps) along
  direction_deg, where k counts output frames since contact and tau is
  shake_decay_s * fps. Overlapping impulses add; the vector is clamped to
  max_amplitude_px. The envelope is a pure function of its inputs.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ACTION_PHASES",
    "ActionBeat",
    "ActionFrame",
    "ActionMarker",
    "ActionTimeline",
    "CADENCES",
    "CADENCE_HOLD_FRAMES_AT_24",
    "DEFAULT_PHASE_CADENCE",
    "DEFAULT_PHASE_FRAMES_AT_24",
    "DEFAULT_SHAKE_DECAY_S",
    "DEFAULT_SHAKE_PX",
    "HIT_STOP_HOLD_FRAMES",
    "MARKER_KINDS",
    "SHAKE_HZ",
    "camera_shake_envelope_json",
    "compile_action_timing",
    "post_recipe_hints",
]

ACTION_PHASES: tuple[str, ...] = (
    "anticipation",
    "action",
    "smear",
    "impact",
    "follow_through",
    "settle",
)
CADENCES: tuple[str, ...] = ("on_1s", "on_2s", "on_3s")
CADENCE_HOLD_FRAMES_AT_24: dict[str, int] = {"on_1s": 1, "on_2s": 2, "on_3s": 3}
DEFAULT_PHASE_CADENCE: dict[str, str] = {
    "anticipation": "on_3s",
    "action": "on_2s",
    "smear": "on_1s",
    "impact": "on_1s",
    "follow_through": "on_2s",
    "settle": "on_3s",
}
DEFAULT_PHASE_FRAMES_AT_24: dict[str, int] = {
    "anticipation": 6,
    "action": 6,
    "smear": 2,
    "impact": 2,
    "follow_through": 6,
    "settle": 6,
}
HIT_STOP_HOLD_FRAMES: tuple[int, ...] = (2, 3)
MARKER_KINDS: tuple[str, ...] = (
    "anticipation",
    "action",
    "smear",
    "impact",
    "follow_through",
    "settle",
    "impact_frame",
    "impact_flash",
    "hit_stop",
    "hit_stop_end",
)
DEFAULT_SHAKE_PX: float = 6.0
DEFAULT_SHAKE_DECAY_S: float = 0.25
SHAKE_HZ: float = 12.0

_DEFAULT_FPS: int = 24
_DEFAULT_DIRECTION_DEG: float = 0.0
_SHAKE_CUTOFF: float = 0.01
_ROUND_DIGITS: int = 6
_PHASE_ALIASES: dict[str, str] = {
    "impact_frame": "impact",
    "contact": "impact",
    "follow-through": "follow_through",
    "followthrough": "follow_through",
    "wind_up": "anticipation",
    "windup": "anticipation",
    "recovery": "settle",
}


# --------------------------------------------------------------------------- #
# Validators
# --------------------------------------------------------------------------- #
def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float))


def _finite(value: Any, label: str) -> float:
    if not _is_number(value):
        raise ValueError(f"{label} must be a number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{label} must be finite, got {value!r}")
    return out


def _check_fps(fps: Any) -> int:
    if isinstance(fps, bool) or not isinstance(fps, int) or fps < 1:
        raise ValueError(f"fps must be a positive int, got {fps!r}")
    return fps


def _round(value: float) -> float:
    out = round(float(value), _ROUND_DIGITS)
    return 0.0 if out == 0.0 else out


def _phase_of(raw: Mapping[str, Any], label: str) -> str:
    value = raw.get("phase", raw.get("action_phase", "action"))
    if not isinstance(value, str):
        raise ValueError(f"{label}.phase must be a string, got {value!r}")
    key = value.strip().lower()
    key = _PHASE_ALIASES.get(key, key)
    if key not in ACTION_PHASES:
        raise ValueError(
            f"{label}.phase {value!r} is unknown; expected one of {list(ACTION_PHASES)}"
        )
    return key


# --------------------------------------------------------------------------- #
# Public data types
# --------------------------------------------------------------------------- #
@dataclass
class ActionBeat:
    """One compiled action phase span on the output timeline."""

    beat_id: str
    phase: str
    cadence: str
    start_frame: int
    end_frame: int
    source_start: int
    source_end: int
    cadence_step: int
    hit_stop_frames: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of this beat."""
        return {
            "beat_id": self.beat_id,
            "phase": self.phase,
            "cadence": self.cadence,
            "start_frame": int(self.start_frame),
            "end_frame": int(self.end_frame),
            "source_start": int(self.source_start),
            "source_end": int(self.source_end),
            "cadence_step": int(self.cadence_step),
            "hit_stop_frames": int(self.hit_stop_frames),
        }


@dataclass
class ActionFrame:
    """Timing record for one output frame."""

    frame: int
    time_sec: float
    source_frame: int
    beat_id: str
    phase: str
    cadence: str
    drawing_index: int
    held: bool
    hit_stop: bool
    impact_frame: bool
    impact_flash: bool

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of this frame record."""
        return {
            "frame": int(self.frame),
            "time_sec": _round(self.time_sec),
            "source_frame": int(self.source_frame),
            "beat_id": self.beat_id,
            "phase": self.phase,
            "cadence": self.cadence,
            "drawing_index": int(self.drawing_index),
            "held": bool(self.held),
            "hit_stop": bool(self.hit_stop),
            "impact_frame": bool(self.impact_frame),
            "impact_flash": bool(self.impact_flash),
        }


@dataclass
class ActionMarker:
    """A named timing marker on one output frame."""

    kind: str
    frame: int
    time_sec: float
    beat_id: str
    phase: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of this marker."""
        return {
            "kind": self.kind,
            "frame": int(self.frame),
            "time_sec": _round(self.time_sec),
            "beat_id": self.beat_id,
            "phase": self.phase,
        }


@dataclass
class ActionTimeline:
    """Compiled action timing for one shot."""

    shot_id: str
    fps: int
    source_frames: int
    total_frames: int
    beats: list[ActionBeat] = field(default_factory=list)
    markers: list[ActionMarker] = field(default_factory=list)
    frames: list[ActionFrame] = field(default_factory=list)
    camera_shake_envelope: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of the whole timeline."""
        return {
            "shot_id": self.shot_id,
            "fps": int(self.fps),
            "source_frames": int(self.source_frames),
            "total_frames": int(self.total_frames),
            "beats": [b.to_dict() for b in self.beats],
            "markers": [m.to_dict() for m in self.markers],
            "frames": [f.to_dict() for f in self.frames],
            "camera_shake_envelope": json.loads(
                json.dumps(self.camera_shake_envelope, sort_keys=True)
            ),
        }

    def to_json(self) -> str:
        """Return the canonical JSON text of the whole timeline."""
        return json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"


# --------------------------------------------------------------------------- #
# Input parsing
# --------------------------------------------------------------------------- #
@dataclass
class _RawBeat:
    beat_id: str
    phase: str
    cadence: str
    weight: float
    hit_stop_frames: int
    impact_flash: bool
    shake_px: float
    shake_decay_s: float
    direction_deg: float


def _unwrap(
    source: Any,
) -> tuple[Mapping[str, Any], Mapping[str, Any] | None, list[Any]]:
    if isinstance(source, Mapping):
        top: Mapping[str, Any] = source
        contract: Mapping[str, Any] | None = None
        nested_contract = source.get("shot_contract")
        if isinstance(nested_contract, Mapping):
            contract = nested_contract
        elif "duration_s" in source and (
            "route" in source or "fps" in source or "resolution" in source
        ):
            contract = source
        beats: list[Any] | None = None
        for holder in (source, contract):
            if holder is None:
                continue
            if isinstance(holder.get("action_beats"), list):
                beats = list(holder["action_beats"])
                break
            if isinstance(holder.get("beats"), list):
                beats = list(holder["beats"])
                break
            nested_sheet = holder.get("beat_sheet")
            if isinstance(nested_sheet, Mapping):
                for key in ("action_beats", "beats"):
                    if isinstance(nested_sheet.get(key), list):
                        beats = list(nested_sheet[key])
                        break
            if beats is not None:
                break
        if beats is None:
            beats = [source]
        return top, contract, beats
    if isinstance(source, Sequence) and not isinstance(source, (str, bytes)):
        return {}, None, list(source)
    raise TypeError(
        "source must be a mapping or a sequence of beat mappings, got "
        f"{type(source).__name__}"
    )


def _beat_weight(raw: Mapping[str, Any], phase: str, fps: int, label: str) -> float:
    if "duration_frames" in raw:
        frames = raw["duration_frames"]
        if isinstance(frames, bool) or not isinstance(frames, int) or frames < 1:
            raise ValueError(
                f"{label}.duration_frames must be a positive int, got {frames!r}"
            )
        return float(frames)
    if "duration_s" in raw:
        seconds = _finite(raw["duration_s"], f"{label}.duration_s")
        if seconds <= 0.0:
            raise ValueError(f"{label}.duration_s must be > 0, got {seconds!r}")
        return seconds * fps
    return float(DEFAULT_PHASE_FRAMES_AT_24[phase]) * fps / _DEFAULT_FPS


def _parse_hit_stop(raw: Mapping[str, Any], phase: str, label: str) -> int:
    if "hit_stop_frames" not in raw or raw["hit_stop_frames"] is None:
        return 0
    if phase != "impact":
        raise ValueError(f"{label}.hit_stop_frames is only valid on an impact beat")
    hold = raw["hit_stop_frames"]
    if isinstance(hold, bool) or not isinstance(hold, int) or hold not in HIT_STOP_HOLD_FRAMES:
        raise ValueError(
            f"{label}.hit_stop_frames must be 2 or 3, got {hold!r}"
        )
    return hold


def _impact_only(raw: Mapping[str, Any], key: str, phase: str, label: str) -> bool:
    present = key in raw and raw[key] is not None
    if present and phase != "impact":
        raise ValueError(f"{label}.{key} is only valid on an impact beat")
    return present


def _parse_beats(
    beats: list[Any], fps: int, default_shake_px: float, default_decay_s: float
) -> list[_RawBeat]:
    if not beats:
        raise ValueError("action beat list is empty")
    out: list[_RawBeat] = []
    seen: set[str] = set()
    for idx, raw in enumerate(beats):
        label = f"action_beats[{idx}]"
        if not isinstance(raw, Mapping):
            raise ValueError(f"{label} must be an object, got {type(raw).__name__}")
        phase = _phase_of(raw, label)
        beat_id = raw.get("beat_id", f"a{idx + 1}")
        if not isinstance(beat_id, str) or not beat_id:
            raise ValueError(f"{label}.beat_id must be a non-empty string, got {beat_id!r}")
        if beat_id in seen:
            raise ValueError(f"{label}.beat_id {beat_id!r} is duplicated")
        seen.add(beat_id)
        cadence = raw.get("cadence", DEFAULT_PHASE_CADENCE[phase])
        if not isinstance(cadence, str) or cadence not in CADENCES:
            raise ValueError(
                f"{label}.cadence {cadence!r} is unknown; expected one of {list(CADENCES)}"
            )
        hold = _parse_hit_stop(raw, phase, label)
        flash = False
        if _impact_only(raw, "impact_flash", phase, label):
            if not isinstance(raw["impact_flash"], bool):
                raise ValueError(f"{label}.impact_flash must be a bool")
            flash = raw["impact_flash"]
        shake_px = default_shake_px
        if _impact_only(raw, "shake_px", phase, label):
            shake_px = _finite(raw["shake_px"], f"{label}.shake_px")
            if shake_px < 0.0:
                raise ValueError(f"{label}.shake_px must be >= 0, got {shake_px!r}")
        decay = default_decay_s
        if _impact_only(raw, "shake_decay_s", phase, label):
            decay = _finite(raw["shake_decay_s"], f"{label}.shake_decay_s")
            if decay <= 0.0:
                raise ValueError(f"{label}.shake_decay_s must be > 0, got {decay!r}")
        direction = _DEFAULT_DIRECTION_DEG
        if _impact_only(raw, "direction_deg", phase, label):
            direction = _finite(raw["direction_deg"], f"{label}.direction_deg")
        out.append(
            _RawBeat(
                beat_id=beat_id,
                phase=phase,
                cadence=cadence,
                weight=_beat_weight(raw, phase, fps, label),
                hit_stop_frames=hold,
                impact_flash=flash,
                shake_px=shake_px,
                shake_decay_s=decay,
                direction_deg=direction,
            )
        )
    return out


def _source_seconds(
    top: Mapping[str, Any], contract: Mapping[str, Any] | None, beats: list[_RawBeat], fps: int
) -> float:
    for holder in (contract, top):
        if holder is not None and "duration_s" in holder:
            seconds = _finite(holder["duration_s"], "duration_s")
            if seconds <= 0.0:
                raise ValueError(f"duration_s must be > 0, got {seconds!r}")
            return seconds
    return sum(b.weight for b in beats) / fps


def _split_frames(beats: list[_RawBeat], total: int) -> list[tuple[int, int]]:
    total_w = sum(b.weight for b in beats)
    spans: list[tuple[int, int]] = []
    cumulative = 0.0
    start = 0
    last = len(beats) - 1
    for i, beat in enumerate(beats):
        cumulative += beat.weight
        end = total if i == last else int(round(total * cumulative / total_w))
        end = max(start, min(total, end))
        spans.append((start, end))
        start = end
    return spans


def _shot_id(top: Mapping[str, Any], contract: Mapping[str, Any] | None, beats: list[Any]) -> str:
    holders: list[Mapping[str, Any]] = [h for h in (contract, top) if h is not None]
    nested = top.get("beat_sheet")
    if isinstance(nested, Mapping):
        holders.append(nested)
    for holder in holders:
        value = holder.get("shot_id")
        if isinstance(value, str) and value:
            return value
    for raw in beats:
        if isinstance(raw, Mapping) and isinstance(raw.get("shot_id"), str):
            return raw["shot_id"]
    return ""


# --------------------------------------------------------------------------- #
# Camera shake envelope
# --------------------------------------------------------------------------- #
@dataclass
class _Impulse:
    beat_id: str
    start: int
    amplitude_px: float
    tau_frames: float
    direction_deg: float


def _build_envelope(
    impulses: list[_Impulse], total_frames: int, fps: int, max_amplitude_px: float
) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    peak = 0.0
    for frame in range(total_frames):
        dx = 0.0
        dy = 0.0
        active: list[str] = []
        for impulse in impulses:
            k = frame - impulse.start
            if k < 0 or impulse.amplitude_px == 0.0:
                continue
            decay = math.exp(-k / impulse.tau_frames)
            if decay < _SHAKE_CUTOFF:
                continue
            osc = math.cos(2.0 * math.pi * SHAKE_HZ * k / fps)
            mag = impulse.amplitude_px * decay * osc
            rad = math.radians(impulse.direction_deg)
            dx += mag * math.cos(rad)
            dy += mag * math.sin(rad)
            active.append(impulse.beat_id)
        length = math.hypot(dx, dy)
        if length > max_amplitude_px and length > 0.0:
            scale = max_amplitude_px / length
            dx *= scale
            dy *= scale
            length = max_amplitude_px
        peak = max(peak, length)
        samples.append(
            {
                "frame": frame,
                "time_sec": _round(frame / fps),
                "dx_px": _round(dx),
                "dy_px": _round(dy),
                "amplitude_px": _round(length),
                "active_impacts": active,
            }
        )
    return {
        "fps": int(fps),
        "total_frames": int(total_frames),
        "max_amplitude_px": _round(max_amplitude_px),
        "peak_amplitude_px": _round(peak),
        "frequency_hz": SHAKE_HZ,
        "impulses": [
            {
                "beat_id": imp.beat_id,
                "start_frame": int(imp.start),
                "amplitude_px": _round(imp.amplitude_px),
                "decay_frames": _round(imp.tau_frames),
                "direction_deg": _round(imp.direction_deg),
            }
            for imp in impulses
        ],
        "samples": samples,
    }


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def compile_action_timing(
    source: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    fps: int = _DEFAULT_FPS,
    default_shake_px: float = DEFAULT_SHAKE_PX,
    shake_decay_s: float = DEFAULT_SHAKE_DECAY_S,
    max_shake_px: float | None = None,
) -> ActionTimeline:
    """Compile sakuga action beats into a deterministic frame-by-frame timeline.

    Args:
        source: Action beats, a BeatSheet, a ShotContract, a wrapper, a single
            beat, or a sequence of beat mappings (see the module docstring).
        fps: Output frames per second (positive int).
        default_shake_px: Shake amplitude of an impact that gives no shake_px.
        shake_decay_s: Default shake decay time constant in seconds (> 0).
        max_shake_px: Clamp for the combined shake vector; defaults to the
            largest single impulse amplitude (0.0 when there is no impact).

    Returns:
        An ActionTimeline with exactly total_frames frame records.

    Raises:
        TypeError: If the input has the wrong container type.
        ValueError: On invalid fps, phases, cadences, durations or options.
    """
    fps = _check_fps(fps)
    default_shake_px = _finite(default_shake_px, "default_shake_px")
    if default_shake_px < 0.0:
        raise ValueError(f"default_shake_px must be >= 0, got {default_shake_px!r}")
    shake_decay_s = _finite(shake_decay_s, "shake_decay_s")
    if shake_decay_s <= 0.0:
        raise ValueError(f"shake_decay_s must be > 0, got {shake_decay_s!r}")
    if max_shake_px is not None:
        max_shake_px = _finite(max_shake_px, "max_shake_px")
        if max_shake_px < 0.0:
            raise ValueError(f"max_shake_px must be >= 0, got {max_shake_px!r}")

    top, contract, raw_beats = _unwrap(source)
    beats = _parse_beats(raw_beats, fps, default_shake_px, shake_decay_s)
    shot_id = _shot_id(top, contract, raw_beats)
    source_frames = max(1, int(round(_source_seconds(top, contract, beats, fps) * fps)))
    spans = _split_frames(beats, source_frames)

    out_beats: list[ActionBeat] = []
    markers: list[ActionMarker] = []
    frames: list[ActionFrame] = []
    impulses: list[_Impulse] = []
    drawing_index = -1
    shift = 0
    contact_source: dict[str, int] = {}

    for beat, (src_start, src_end) in zip(beats, spans):
        step = max(1, int(round(CADENCE_HOLD_FRAMES_AT_24[beat.cadence] * fps / _DEFAULT_FPS)))
        start_out = src_start + shift
        has_contact = beat.phase == "impact" and src_end > src_start
        for src in range(src_start, src_end):
            offset = src - src_start
            new_drawing = offset % step == 0
            if new_drawing:
                drawing_index += 1
            is_contact = has_contact and offset == 0
            frames.append(
                ActionFrame(
                    frame=-1,
                    time_sec=0.0,
                    source_frame=src,
                    beat_id=beat.beat_id,
                    phase=beat.phase,
                    cadence=beat.cadence,
                    drawing_index=drawing_index,
                    held=not new_drawing,
                    hit_stop=False,
                    impact_frame=is_contact,
                    impact_flash=is_contact and beat.impact_flash,
                )
            )
            if is_contact:
                contact_source[beat.beat_id] = src
                for _ in range(beat.hit_stop_frames):
                    frames.append(
                        ActionFrame(
                            frame=-1,
                            time_sec=0.0,
                            source_frame=src,
                            beat_id=beat.beat_id,
                            phase=beat.phase,
                            cadence=beat.cadence,
                            drawing_index=drawing_index,
                            held=True,
                            hit_stop=True,
                            impact_frame=False,
                            impact_flash=False,
                        )
                    )
                shift += beat.hit_stop_frames
        out_beats.append(
            ActionBeat(
                beat_id=beat.beat_id,
                phase=beat.phase,
                cadence=beat.cadence,
                start_frame=start_out,
                end_frame=src_end + shift,
                source_start=src_start,
                source_end=src_end,
                cadence_step=step,
                hit_stop_frames=beat.hit_stop_frames if has_contact else 0,
            )
        )

    for index, record in enumerate(frames):
        record.frame = index
        record.time_sec = index / fps
    total_frames = len(frames)

    out_index: dict[int, int] = {}
    for record in frames:
        if not record.hit_stop and record.source_frame not in out_index:
            out_index[record.source_frame] = record.frame

    for beat in out_beats:
        if beat.source_end <= beat.source_start:
            continue
        start_out = out_index[beat.source_start]
        markers.append(
            ActionMarker(beat.phase, start_out, start_out / fps, beat.beat_id, beat.phase)
        )
        if beat.beat_id not in contact_source:
            continue
        contact_out = out_index[contact_source[beat.beat_id]]
        raw = next(b for b in beats if b.beat_id == beat.beat_id)
        markers.append(
            ActionMarker("impact_frame", contact_out, contact_out / fps, beat.beat_id, beat.phase)
        )
        if raw.impact_flash:
            markers.append(
                ActionMarker("impact_flash", contact_out, contact_out / fps, beat.beat_id, beat.phase)
            )
        impulses.append(
            _Impulse(
                beat_id=beat.beat_id,
                start=contact_out,
                amplitude_px=raw.shake_px,
                tau_frames=max(raw.shake_decay_s * fps, 1e-9),
                direction_deg=raw.direction_deg,
            )
        )
        if beat.hit_stop_frames:
            first_hold = contact_out + 1
            last_hold = contact_out + beat.hit_stop_frames
            markers.append(
                ActionMarker("hit_stop", first_hold, first_hold / fps, beat.beat_id, beat.phase)
            )
            markers.append(
                ActionMarker("hit_stop_end", last_hold, last_hold / fps, beat.beat_id, beat.phase)
            )

    if max_shake_px is None:
        max_shake_px = max((imp.amplitude_px for imp in impulses), default=0.0)
    envelope = _build_envelope(impulses, total_frames, fps, max_shake_px)
    markers.sort(key=lambda m: (m.frame, MARKER_KINDS.index(m.kind)))
    return ActionTimeline(
        shot_id=shot_id,
        fps=fps,
        source_frames=source_frames,
        total_frames=total_frames,
        beats=out_beats,
        markers=markers,
        frames=frames,
        camera_shake_envelope=envelope,
    )


def camera_shake_envelope_json(timeline: ActionTimeline) -> str:
    """Return the canonical JSON text of a timeline's camera-shake envelope."""
    return json.dumps(timeline.camera_shake_envelope, sort_keys=True, indent=2) + "\n"


def post_recipe_hints(timeline: ActionTimeline) -> dict[str, Any]:
    """Return PostRecipe-shaped hints for the first impact (or None values).

    PostRecipe supports a single hit_stop, so only the first impact beat that
    carries a hit-stop is reported; the full set stays in timeline.markers.
    """
    hit_stop: dict[str, Any] | None = None
    flash: dict[str, Any] | None = None
    for beat in timeline.beats:
        if beat.phase != "impact":
            continue
        contact = beat.start_frame
        if hit_stop is None and beat.hit_stop_frames:
            hit_stop = {
                "timestamp_s": _round(contact / timeline.fps),
                "hold_frames": int(beat.hit_stop_frames),
            }
        if flash is None and any(
            m.kind == "impact_flash" and m.beat_id == beat.beat_id for m in timeline.markers
        ):
            flash = {"timestamp_s": _round(contact / timeline.fps)}
    shake: dict[str, Any] | None = None
    impulses = timeline.camera_shake_envelope.get("impulses", [])
    if impulses:
        peak = float(timeline.camera_shake_envelope.get("max_amplitude_px", 0.0))
        shake = {
            "max_shake_px": _round(peak),
            "crop_margin_px": int(math.ceil(peak)),
        }
    return {"hit_stop": hit_stop, "impact_flash": flash, "camera_shake": shake}
