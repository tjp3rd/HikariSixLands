"""Compile BeatSheet performance recipes into deterministic puppet_2d rig keyframes.

Pure standard-library module (offline). It turns the optional
performance_recipe of each BeatSheet beat (an emotion recipe id from
animepipe.performance.registry) into one RigKeyframe per output frame, using
the exact FACS codes and intensity scale of facs_and_blendshapes.json and the
recipe fields of emotion_recipes.json:

* au_weights: facial FACS Action Unit weights clamped to 0.0..1.0. Recipe
  intensities are FACS letters A-E, mapped to the midpoint of the matching
  facs_intensity_scale weight range.
* eye_gaze_xy: (x, y) in -1..1 (x > 0 looks screen-right, y > 0 looks up),
  from gaze codes AU61/AU62/AU63/AU64 or, when the recipe lists none, from its
  oculomotor gaze_pattern.
* blink_weight: 0.0 open .. 1.0 closed; eyelid-closure codes AU43/AU45 plus
  deterministic scheduled blinks seeded by seed.
* head_yaw_deg / head_pitch_deg: degrees (yaw > 0 turns right, pitch > 0 looks
  up) from head codes AU51-AU54, HEAD_MAX_DEG at weight 1.0.
* ma_hold: True on frames that belong to a Ma stillness hold.

Accepted inputs (mappings): a BeatSheet (beats list), a ShotContract, a wrapper
{"shot_contract": ..., "beat_sheet": ...}, or a single beat. Beats may add
optional compiler hints that the BeatSheet schema does not define: duration_s
or duration_frames; Ma flags ma_hold / pause_beat / include_ma (truthy) or
beat_type / kind in pause / ma / ma_hold; cadence; and explicit overrides
facs_aus (mapping code -> letter or weight, or a list of codes or
{"au", "intensity"} objects), eye_gaze_xy, blink_weight, head_yaw_deg and
head_pitch_deg.

Timing model
------------
* Timeline length: duration_s from the ShotContract, the wrapper or the beat
  sheet; else the sum of beat durations (DEFAULT_BEAT_DURATION_S per beat
  without one). total_frames = max(1, round(duration_s * fps)); frame i is
  sampled at i / fps.
* Beats split the timeline into contiguous spans proportional to their
  durations (equal shares when none are given).
* Each non-Ma span eases from the pose held at the end of the previous span to
  the beat target over a cadence-based window (on_1s 4, on_2s 6, on_3s 9,
  moving_hold 12 frames at 24 fps, scaled by fps and capped at the span
  length), then holds the target. Smoothstep easing gives zero velocity at
  both ends of each transition.
* The first beat eases in from the neutral pose unless it is a Ma hold.
* A Ma beat holds, exactly constant, its own target pose when it names a
  recipe or override; otherwise it holds the pose reached before it.
  No blink is scheduled inside a Ma hold.
* A blink starts on the first frame of each pose-changing span (blink on head
  or gaze turn). Seeded idle blinks fill gaps longer than BLINK_MAX_INTERVAL_S.
  Blinks never overlap and are skipped when the beat pose already closes the
  eyes.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from animepipe.performance.registry import (
    get_recipe,
    load_facs_data,
    validate_recipe_id,
)

__all__ = [
    "BLINK_MAX_INTERVAL_S",
    "CompiledRigTrack",
    "DEFAULT_BEAT_DURATION_S",
    "HEAD_MAX_DEG",
    "RigKeyframe",
    "compile_performance_to_rig",
]

DEFAULT_BEAT_DURATION_S: float = 2.0
HEAD_MAX_DEG: float = 30.0
BLINK_MAX_INTERVAL_S: float = 5.0

_DEFAULT_FPS: int = 24
_DEFAULT_SEED: int = 0

_BLINK_AUS: frozenset[str] = frozenset({"AU43", "AU45"})
_HEAD_YAW_LEFT, _HEAD_YAW_RIGHT = "AU51", "AU52"
_HEAD_PITCH_UP, _HEAD_PITCH_DOWN = "AU53", "AU54"
_GAZE_LEFT, _GAZE_RIGHT, _GAZE_UP, _GAZE_DOWN = "AU61", "AU62", "AU63", "AU64"
_GAZE_AUS: frozenset[str] = frozenset({_GAZE_LEFT, _GAZE_RIGHT, _GAZE_UP, _GAZE_DOWN})
_HEAD_AUS: frozenset[str] = frozenset(
    {_HEAD_YAW_LEFT, _HEAD_YAW_RIGHT, _HEAD_PITCH_UP, _HEAD_PITCH_DOWN}
)
_ROUTED_AUS: frozenset[str] = _BLINK_AUS | _GAZE_AUS | _HEAD_AUS

_PATTERN_GAZE_MAGNITUDE: float = 0.6

_TRANSITION_FRAMES_AT_24: dict[str, int] = {
    "on_1s": 4,
    "on_2s": 6,
    "on_3s": 9,
    "moving_hold": 12,
}
_DEFAULT_TRANSITION_FRAMES_AT_24: int = 6

_BLINK_DURATION_S: float = 0.25
_BLINK_MIN_INTERVAL_S: float = 2.0
_EYES_CLOSED_THRESHOLD: float = 0.5

_MA_FLAGS: tuple[str, ...] = ("ma_hold", "pause_beat", "include_ma")
_MA_TYPES: frozenset[str] = frozenset({"pause", "ma", "ma_hold"})
_OVERRIDE_KEYS: tuple[str, ...] = (
    "facs_aus",
    "eye_gaze_xy",
    "blink_weight",
    "head_yaw_deg",
    "head_pitch_deg",
)

_ROUND_DIGITS: int = 6
_ZERO_EPS: float = 1e-12


# --------------------------------------------------------------------------- #
# Validators and maths helpers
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


def _check_seed(seed: Any) -> int:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError(f"seed must be an int, got {seed!r}")
    return seed


def _clamp01(value: float) -> float:
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


def _clamp_signed(value: float) -> float:
    return -1.0 if value < -1.0 else 1.0 if value > 1.0 else value


def _smoothstep(u: float) -> float:
    u = _clamp01(u)
    return u * u * (3.0 - 2.0 * u)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _au_sort_key(code: str) -> tuple[int, str]:
    digits = code[2:] if code.startswith("AU") else ""
    return (int(digits), code) if digits.isdigit() else (10**6, code)


def _clean(value: float) -> float:
    return 0.0 if abs(value) < _ZERO_EPS else value


# --------------------------------------------------------------------------- #
# Public data types
# --------------------------------------------------------------------------- #
@dataclass
class RigKeyframe:
    """Rig parameters for one output frame."""

    frame: int
    time_sec: float
    au_weights: dict[str, float]
    eye_gaze_xy: tuple[float, float]
    blink_weight: float
    head_yaw_deg: float
    head_pitch_deg: float
    ma_hold: bool

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of this keyframe."""
        return {
            "frame": int(self.frame),
            "time_sec": round(float(self.time_sec), _ROUND_DIGITS),
            "au_weights": {
                code: round(float(weight), _ROUND_DIGITS)
                for code, weight in sorted(
                    self.au_weights.items(), key=lambda kv: _au_sort_key(kv[0])
                )
            },
            "eye_gaze_xy": [
                round(float(self.eye_gaze_xy[0]), _ROUND_DIGITS),
                round(float(self.eye_gaze_xy[1]), _ROUND_DIGITS),
            ],
            "blink_weight": round(float(self.blink_weight), _ROUND_DIGITS),
            "head_yaw_deg": round(float(self.head_yaw_deg), _ROUND_DIGITS),
            "head_pitch_deg": round(float(self.head_pitch_deg), _ROUND_DIGITS),
            "ma_hold": bool(self.ma_hold),
        }


@dataclass
class CompiledRigTrack:
    """Frame-by-frame rig track for one shot."""

    shot_id: str
    fps: int
    total_frames: int
    keyframes: list[RigKeyframe] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of the whole track."""
        return {
            "shot_id": self.shot_id,
            "fps": int(self.fps),
            "total_frames": int(self.total_frames),
            "keyframes": [kf.to_dict() for kf in self.keyframes],
        }


# --------------------------------------------------------------------------- #
# Pose model
# --------------------------------------------------------------------------- #
@dataclass
class _Pose:
    aus: dict[str, float] = field(default_factory=dict)
    gaze: tuple[float, float] = (0.0, 0.0)
    blink: float = 0.0
    yaw: float = 0.0
    pitch: float = 0.0

    def copy(self) -> _Pose:
        return _Pose(dict(self.aus), (self.gaze[0], self.gaze[1]), self.blink, self.yaw, self.pitch)


def _blend(a: _Pose, b: _Pose, t: float) -> _Pose:
    if t <= 0.0:
        return a.copy()
    if t >= 1.0:
        return b.copy()
    aus: dict[str, float] = {}
    for code in sorted(set(a.aus) | set(b.aus), key=_au_sort_key):
        w = _lerp(a.aus.get(code, 0.0), b.aus.get(code, 0.0), t)
        if w > _ZERO_EPS:
            aus[code] = w
    return _Pose(
        aus,
        (_lerp(a.gaze[0], b.gaze[0], t), _lerp(a.gaze[1], b.gaze[1], t)),
        _lerp(a.blink, b.blink, t),
        _lerp(a.yaw, b.yaw, t),
        _lerp(a.pitch, b.pitch, t),
    )


def _intensity_weights() -> dict[str, float]:
    scale = load_facs_data().get("facs_intensity_scale", {})
    out: dict[str, float] = {}
    if isinstance(scale, Mapping):
        for letter, spec in scale.items():
            if isinstance(spec, Mapping):
                rng = spec.get("weight_range")
                if isinstance(rng, (list, tuple)) and len(rng) == 2:
                    out[str(letter).upper()] = (float(rng[0]) + float(rng[1])) / 2.0
    return out or {"A": 0.105, "B": 0.3, "C": 0.5, "D": 0.7, "E": 0.9}


def _weight_of(intensity: Any, table: Mapping[str, float], label: str) -> float:
    if isinstance(intensity, str):
        letter = intensity.strip().upper()
        if letter not in table:
            raise ValueError(f"{label} has unknown FACS intensity {intensity!r}")
        return _clamp01(table[letter])
    return _clamp01(_finite(intensity, label))


def _pattern_gaze(pattern: Any) -> tuple[float, float]:
    m = _PATTERN_GAZE_MAGNITUDE
    if pattern == "gaze_aversion_down":
        return (0.0, -m)
    if pattern == "gaze_aversion_side":
        return (-m, 0.0)
    return (0.0, 0.0)


def _known_aus() -> set[str]:
    units = load_facs_data().get("facs_action_units", {})
    return {str(k) for k in units} if isinstance(units, Mapping) else set()


def _route_au(pose: _Pose, code: str, w: float) -> None:
    """Store one AU weight on the pose, routing head/gaze/blink codes to their channels."""
    if code in _BLINK_AUS:
        pose.blink = max(pose.blink, w)
    elif code == _GAZE_LEFT:
        pose.gaze = (_clamp_signed(pose.gaze[0] - w), pose.gaze[1])
    elif code == _GAZE_RIGHT:
        pose.gaze = (_clamp_signed(pose.gaze[0] + w), pose.gaze[1])
    elif code == _GAZE_UP:
        pose.gaze = (pose.gaze[0], _clamp_signed(pose.gaze[1] + w))
    elif code == _GAZE_DOWN:
        pose.gaze = (pose.gaze[0], _clamp_signed(pose.gaze[1] - w))
    elif code == _HEAD_YAW_LEFT:
        pose.yaw -= HEAD_MAX_DEG * w
    elif code == _HEAD_YAW_RIGHT:
        pose.yaw += HEAD_MAX_DEG * w
    elif code == _HEAD_PITCH_UP:
        pose.pitch += HEAD_MAX_DEG * w
    elif code == _HEAD_PITCH_DOWN:
        pose.pitch -= HEAD_MAX_DEG * w
    elif w > _ZERO_EPS:
        pose.aus[code] = max(pose.aus.get(code, 0.0), w)


def _recipe_pose(recipe_id: str) -> _Pose:
    recipe = get_recipe(recipe_id)
    table = _intensity_weights()
    weights: dict[str, float] = {}
    for idx, item in enumerate(recipe.get("facs_aus", [])):
        if not isinstance(item, Mapping) or "au" not in item:
            raise ValueError(
                f"recipe {recipe_id!r} facs_aus[{idx}] must be an object with 'au'"
            )
        code = str(item["au"])
        w = _weight_of(item.get("intensity", "C"), table, f"recipe {recipe_id!r} {code}")
        weights[code] = max(weights.get(code, 0.0), w)

    routed = _Pose()
    blink = 0.0
    for code in sorted(weights, key=_au_sort_key):
        w = weights[code]
        if code in _BLINK_AUS:
            blink = max(blink, w)
        elif code in _ROUTED_AUS:
            _route_au(routed, code, w)
        elif w > _ZERO_EPS:
            routed.aus[code] = w
    gaze = routed.gaze
    if not any(code in weights for code in _GAZE_AUS):
        gaze = _pattern_gaze(recipe.get("gaze_pattern"))
    return _Pose(routed.aus, gaze, _clamp01(blink), routed.yaw, routed.pitch)


def _override_items(spec: Any, label: str) -> list[tuple[str, Any]]:
    items: list[tuple[str, Any]] = []
    if isinstance(spec, Mapping):
        items = [(str(k), v) for k, v in spec.items()]
    elif isinstance(spec, Sequence) and not isinstance(spec, (str, bytes)):
        for idx, item in enumerate(spec):
            if isinstance(item, Mapping) and "au" in item:
                items.append(
                    (str(item["au"]), item.get("intensity", item.get("weight", "C")))
                )
            elif isinstance(item, str):
                items.append((item, "C"))
            else:
                raise ValueError(
                    f"{label}.facs_aus[{idx}] must be an AU code or an object with 'au'"
                )
    else:
        raise ValueError(f"{label}.facs_aus must be a mapping or a list")
    return items


def _apply_overrides(pose: _Pose, beat: Mapping[str, Any], label: str) -> _Pose:
    out = pose.copy()
    table = _intensity_weights()
    known = _known_aus()
    if "facs_aus" in beat:
        items = _override_items(beat["facs_aus"], label)
        codes = [code for code, _ in items]
        unknown = [c for c in codes if known and c not in known]
        if unknown:
            raise ValueError(f"{label}.facs_aus has unknown AU codes {unknown}")
        if any(c in _GAZE_AUS for c in codes):
            out.gaze = (0.0, 0.0)
        if any(c in (_HEAD_YAW_LEFT, _HEAD_YAW_RIGHT) for c in codes):
            out.yaw = 0.0
        if any(c in (_HEAD_PITCH_UP, _HEAD_PITCH_DOWN) for c in codes):
            out.pitch = 0.0
        if any(c in _BLINK_AUS for c in codes):
            out.blink = 0.0
        for code, intensity in items:
            w = _weight_of(intensity, table, f"{label}.facs_aus[{code!r}]")
            if code in _ROUTED_AUS:
                _route_au(out, code, w)
            else:
                out.aus[code] = w
        out.aus = {c: w for c, w in out.aus.items() if w > _ZERO_EPS}
    if "eye_gaze_xy" in beat:
        g = beat["eye_gaze_xy"]
        if not isinstance(g, (list, tuple)) or len(g) != 2:
            raise ValueError(f"{label}.eye_gaze_xy must be a pair of numbers")
        out.gaze = (
            _clamp_signed(_finite(g[0], f"{label}.eye_gaze_xy[0]")),
            _clamp_signed(_finite(g[1], f"{label}.eye_gaze_xy[1]")),
        )
    if "blink_weight" in beat:
        out.blink = _clamp01(_finite(beat["blink_weight"], f"{label}.blink_weight"))
    if "head_yaw_deg" in beat:
        out.yaw = _finite(beat["head_yaw_deg"], f"{label}.head_yaw_deg")
    if "head_pitch_deg" in beat:
        out.pitch = _finite(beat["head_pitch_deg"], f"{label}.head_pitch_deg")
    out.aus = {c: _clamp01(w) for c, w in out.aus.items()}
    return out


# --------------------------------------------------------------------------- #
# Input normalisation
# --------------------------------------------------------------------------- #
@dataclass
class _Beat:
    recipe_id: str | None
    ma_hold: bool
    cadence: str
    duration: float | None
    duration_is_frames: bool
    pose: _Pose
    has_pose: bool


def _is_ma(beat: Mapping[str, Any]) -> bool:
    if any(bool(beat.get(flag)) for flag in _MA_FLAGS):
        return True
    for key in ("beat_type", "kind"):
        value = beat.get(key)
        if isinstance(value, str) and value.strip().lower() in _MA_TYPES:
            return True
    return False


def _unwrap(
    source: Any,
) -> tuple[Mapping[str, Any] | None, list[Any] | None, Mapping[str, Any]]:
    if not isinstance(source, Mapping):
        raise TypeError(
            "beat_sheet_or_contract must be a BeatSheet or ShotContract mapping, got "
            f"{type(source).__name__}"
        )
    contract: Mapping[str, Any] | None = None
    beats: list[Any] | None = None
    nested_sheet = source.get("beat_sheet")
    nested_contract = source.get("shot_contract")
    if isinstance(nested_contract, Mapping):
        contract = nested_contract
    if isinstance(nested_sheet, Mapping) and isinstance(nested_sheet.get("beats"), list):
        beats = list(nested_sheet["beats"])
    if isinstance(source.get("beats"), list):
        beats = list(source["beats"])
    looks_like_contract = "duration_s" in source and (
        "route" in source or "fps" in source or "resolution" in source
    )
    if contract is None and looks_like_contract:
        contract = source
    if beats is None and contract is not None:
        nested = contract.get("beat_sheet")
        if isinstance(nested, Mapping) and isinstance(nested.get("beats"), list):
            beats = list(nested["beats"])
    return contract, beats, source


def _beat_duration(beat: Mapping[str, Any], label: str) -> tuple[float | None, bool]:
    if "duration_frames" in beat:
        frames = beat["duration_frames"]
        if isinstance(frames, bool) or not isinstance(frames, int) or frames < 1:
            raise ValueError(
                f"{label}.duration_frames must be a positive int, got {frames!r}"
            )
        return float(frames), True
    if "duration_s" in beat:
        seconds = _finite(beat["duration_s"], f"{label}.duration_s")
        if seconds <= 0.0:
            raise ValueError(f"{label}.duration_s must be > 0, got {seconds!r}")
        return seconds, False
    return None, False


def _collect_beats(
    beats: list[Any] | None,
    top: Mapping[str, Any],
    contract: Mapping[str, Any] | None,
) -> tuple[list[_Beat], list[Mapping[str, Any]]]:
    if beats is not None:
        raw_beats: list[Any] = beats
    elif "performance_recipe" in top or any(k in top for k in _OVERRIDE_KEYS):
        raw_beats = [top]
    elif contract is not None and "performance_recipe" in contract:
        raw_beats = [contract]
    else:
        raw_beats = [{}]
    out: list[_Beat] = []
    raws: list[Mapping[str, Any]] = []
    for idx, raw in enumerate(raw_beats):
        label = f"beats[{idx}]"
        if not isinstance(raw, Mapping):
            raise ValueError(f"{label} must be an object, got {type(raw).__name__}")
        recipe = raw.get("performance_recipe")
        if recipe is not None:
            if not validate_recipe_id(recipe):
                raise ValueError(f"{label} has unknown performance_recipe {recipe!r}")
            pose = _recipe_pose(recipe)
            cadence = str(get_recipe(recipe).get("cadence", "on_2s"))
        else:
            pose = _Pose()
            cadence = "on_2s"
        cadence = str(raw.get("cadence", cadence))
        pose = _apply_overrides(pose, raw, label)
        duration, in_frames = _beat_duration(raw, label)
        has_pose = recipe is not None or any(k in raw for k in _OVERRIDE_KEYS)
        out.append(_Beat(recipe, _is_ma(raw), cadence, duration, in_frames, pose, has_pose))
        raws.append(raw)
    if not out:
        raise ValueError("beat sheet has no beats")
    return out, raws


def _timeline_seconds(
    top: Mapping[str, Any],
    contract: Mapping[str, Any] | None,
    beats: list[_Beat],
    fps: int,
) -> float:
    for holder in (contract, top):
        if holder is not None and "duration_s" in holder:
            seconds = _finite(holder["duration_s"], "duration_s")
            if seconds <= 0.0:
                raise ValueError(f"duration_s must be > 0, got {seconds!r}")
            return seconds
    total = 0.0
    for beat in beats:
        if beat.duration is None:
            total += DEFAULT_BEAT_DURATION_S
        elif beat.duration_is_frames:
            total += beat.duration / fps
        else:
            total += beat.duration
    return total


def _split_frames(beats: list[_Beat], total_frames: int, fps: int) -> list[tuple[int, int]]:
    weights: list[float] = []
    for beat in beats:
        if beat.duration is None:
            weights.append(1.0)
        elif beat.duration_is_frames:
            weights.append(beat.duration)
        else:
            weights.append(beat.duration * fps)
    total_w = sum(weights)
    spans: list[tuple[int, int]] = []
    cumulative = 0.0
    start = 0
    last = len(weights) - 1
    for i, w in enumerate(weights):
        cumulative += w
        end = total_frames if i == last else int(round(total_frames * cumulative / total_w))
        end = max(start, min(total_frames, end))
        spans.append((start, end))
        start = end
    return spans


def _shot_id(
    top: Mapping[str, Any],
    contract: Mapping[str, Any] | None,
    raws: list[Mapping[str, Any]],
) -> str:
    for holder in (contract, top):
        if holder is not None and isinstance(holder.get("shot_id"), str):
            return holder["shot_id"]
    for raw in raws:
        if isinstance(raw.get("shot_id"), str):
            return raw["shot_id"]
    return ""


# --------------------------------------------------------------------------- #
# Blinks
# --------------------------------------------------------------------------- #
def _blink_envelope(k: int, length: int) -> float:
    """Blink closure k frames after the blink starts (0 <= k < length)."""
    if length <= 1:
        return 1.0
    peak = (length - 1) / 2.0
    if k <= peak:
        return _smoothstep(k / peak)
    return _smoothstep((length - 1 - k) / (length - 1 - peak))


def _schedule_blinks(
    spans: list[tuple[int, int]],
    beats: list[_Beat],
    targets: list[_Pose],
    total_frames: int,
    fps: int,
    seed: int,
) -> dict[int, float]:
    rng = random.Random(f"animepipe.rig_compiler.blink:{seed}")
    length = max(3, int(round(_BLINK_DURATION_S * fps)))
    min_gap = max(length, int(round(_BLINK_MIN_INTERVAL_S * fps)))
    max_gap = max(min_gap + 1, int(round(BLINK_MAX_INTERVAL_S * fps)))

    blocked: set[int] = set()
    for (start, end), beat, target in zip(spans, beats, targets):
        if beat.ma_hold or target.blink >= _EYES_CLOSED_THRESHOLD:
            blocked.update(range(start, end))

    turn_onsets = [
        start
        for (start, end), beat in zip(spans, beats)
        if end > start and not beat.ma_hold
    ]

    def fits(onset: int, placed: list[int]) -> bool:
        if onset < 0 or onset + length > total_frames:
            return False
        if any(f in blocked for f in range(onset, onset + length)):
            return False
        return all(abs(onset - p) >= length for p in placed)

    placed: list[int] = []
    for onset in turn_onsets:
        if fits(onset, placed) and (
            onset == 0 or all(abs(onset - p) >= min_gap for p in placed)
        ):
            placed.append(onset)

    # Seeded idle blinks across long stretches without a blink.
    placed.sort()
    cursor = 0
    filled: list[int] = []
    for point in placed + [total_frames]:
        while point - cursor > max_gap:
            gap = int(
                round(rng.uniform(_BLINK_MIN_INTERVAL_S, BLINK_MAX_INTERVAL_S) * fps)
            )
            candidate = cursor + max(min_gap, gap)
            if candidate + length > point:
                break
            if fits(candidate, placed + filled):
                filled.append(candidate)
            cursor = candidate
        cursor = point
    placed = sorted(set(placed + filled))

    track: dict[int, float] = {}
    for onset in placed:
        for k in range(length):
            f = onset + k
            track[f] = max(track.get(f, 0.0), _blink_envelope(k, length))
    return track


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def compile_performance_to_rig(
    beat_sheet_or_contract: Mapping[str, Any],
    *,
    fps: int = _DEFAULT_FPS,
    seed: int = _DEFAULT_SEED,
) -> CompiledRigTrack:
    """Compile BeatSheet performance recipes into frame-by-frame rig keyframes.

    Args:
        beat_sheet_or_contract: A BeatSheet, ShotContract, wrapper or single
            beat mapping (see the module docstring).
        fps: Output frames per second (positive int).
        seed: Seed for deterministic blink placement.

    Returns:
        A CompiledRigTrack with exactly total_frames keyframes.

    Raises:
        TypeError: If the input is not a mapping.
        ValueError: On invalid fps/seed, unknown recipes, or malformed beats.
    """
    fps = _check_fps(fps)
    seed = _check_seed(seed)
    contract, raw_beats, top = _unwrap(beat_sheet_or_contract)
    beats, raws = _collect_beats(raw_beats, top, contract)
    shot_id = _shot_id(top, contract, raws)

    seconds = _timeline_seconds(top, contract, beats, fps)
    total_frames = max(1, int(round(seconds * fps)))
    spans = _split_frames(beats, total_frames, fps)

    targets: list[_Pose] = []
    previous = _Pose()
    for beat in beats:
        target = beat.pose if (beat.has_pose or not beat.ma_hold) else previous.copy()
        targets.append(target)
        previous = target

    blinks = _schedule_blinks(spans, beats, targets, total_frames, fps, seed)

    poses: list[tuple[_Pose, bool] | None] = [None] * total_frames
    start_pose = _Pose()
    for index, ((start, end), beat, target) in enumerate(zip(spans, beats, targets)):
        length = end - start
        if index == 0 and beat.ma_hold:
            start_pose = target.copy()
        if beat.ma_hold:
            held = target if beat.has_pose else start_pose
            for frame in range(start, end):
                poses[frame] = (held.copy(), True)
            start_pose = held.copy()
            continue
        base = _TRANSITION_FRAMES_AT_24.get(beat.cadence, _DEFAULT_TRANSITION_FRAMES_AT_24)
        window = min(max(1, int(round(base * fps / _DEFAULT_FPS))), max(1, length))
        for offset in range(length):
            if offset < window:
                u = 1.0 if window == 1 else (offset + 1) / window
                pose = _blend(start_pose, target, _smoothstep(u))
            else:
                pose = target.copy()
            poses[start + offset] = (pose, False)
        if length > 0:
            start_pose = target.copy()

    keyframes: list[RigKeyframe] = []
    carry = _Pose()
    carry_ma = False
    for frame in range(total_frames):
        entry = poses[frame]
        if entry is None:
            pose, ma = carry.copy(), carry_ma
        else:
            pose, ma = entry
            carry, carry_ma = pose, ma
        blink = _clamp01(pose.blink)
        if not ma:
            blink = max(blink, blinks.get(frame, 0.0))
        keyframes.append(
            RigKeyframe(
                frame=frame,
                time_sec=frame / fps,
                au_weights={c: _clamp01(w) for c, w in pose.aus.items() if w > _ZERO_EPS},
                eye_gaze_xy=(
                    _clean(_clamp_signed(pose.gaze[0])),
                    _clean(_clamp_signed(pose.gaze[1])),
                ),
                blink_weight=blink,
                head_yaw_deg=_clean(pose.yaw),
                head_pitch_deg=_clean(pose.pitch),
                ma_hold=ma,
            )
        )

    return CompiledRigTrack(
        shot_id=shot_id, fps=fps, total_frames=total_frames, keyframes=keyframes
    )
