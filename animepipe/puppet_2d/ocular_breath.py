"""Deterministic blink, eye-head saccade and breath curves for PuppetRoute (animepipe v1.1).

Produces per-frame secondary-motion curves that keep a 2D puppet subtly alive:

* generate_blink_curve - seeded, cadence-dependent blink schedule with a
  realistic close / hold / open eyelid envelope (0.0 = eyes open, 1.0 = closed).
* generate_eye_head_saccade - horizontal eye-head gaze-shift model in the
  style of Fang et al. (2015), "Eye-Head Coordination for Visual Cognitive
  Processing", PLoS ONE 10(3): e0121035 (CC BY 4.0): the eyes start the saccade
  first and the head follows after a short lead of roughly 40-80 ms that grows
  with gaze amplitude. While the head turns, the eyes counter-rotate in the
  head (vestibulo-ocular stabilisation, VOR) so the gaze stays on the target.
  Timing constants are engineering choices inside those ranges, not fitted
  values from the paper.
* generate_breath_curve - subtle chest / shoulder rise-fall (0.0..1.0)
  that dampens smoothly toward its mid level during Ma stillness windows.
* OcularBreathTrack - the three curves bundled for downstream
  PuppetRoute consumption, serialisable with to_dict().

Conventions
-----------
* Frame i is sampled at its start time i / fps seconds.
* Angles are horizontal degrees; positive values point to screen right.
  gaze = head + eye (eye = eye-in-head angle).
* Ma windows are half-open frame ranges [start_frame, end_frame).
* All outputs are pure functions of their inputs: the only randomness is a
  private random.Random(seed) instance, never the global RNG state.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

BLINK_CADENCES: tuple[str, ...] = ("calm", "tense", "alert")

# Mean / spread (seconds) of the interval between blink onsets per cadence.
_BLINK_INTERVALS_S: dict[str, tuple[float, float]] = {
    "calm": (4.0, 1.2),
    "tense": (2.2, 0.6),
    "alert": (5.5, 1.5),
}
_BLINK_MIN_INTERVAL_S = 0.6
# Close / hold / open durations (seconds) of one blink.
_BLINK_CLOSE_S = 0.08
_BLINK_HOLD_S = 0.05
_BLINK_OPEN_S = 0.12

# Eye-head coordination timing.
EYE_LEAD_MIN_S = 0.040
EYE_LEAD_MAX_S = 0.080
_LEAD_FULL_AMPLITUDE_DEG = 60.0
_HEAD_GAIN_SMALL = 0.2
_HEAD_GAIN_LARGE = 0.75
_HEAD_GAIN_FULL_AMPLITUDE_DEG = 60.0
_EYE_SACCADE_BASE_S = 0.030
_EYE_SACCADE_PER_DEG_S = 0.002
_EYE_SACCADE_MAX_S = 0.100
_HEAD_MOVE_BASE_S = 0.150
_HEAD_MOVE_PER_DEG_S = 0.006
_HEAD_MOVE_MAX_S = 0.700

# Breath shape: fraction of the cycle spent inhaling, and the level the curve
# settles toward when fully damped by a Ma window.
_INHALE_FRACTION = 0.4
_BREATH_REST_LEVEL = 0.5
MA_DAMPING = 0.35
_MA_RAMP_S = 0.40

__all__ = [
    "BLINK_CADENCES",
    "EYE_LEAD_MAX_S",
    "EYE_LEAD_MIN_S",
    "MA_DAMPING",
    "EyeHeadSaccade",
    "OcularBreathTrack",
    "build_ocular_breath_track",
    "generate_blink_curve",
    "generate_breath_curve",
    "generate_eye_head_saccade",
]


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _check_int(name: str, value: Any, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if ivalue < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {ivalue}")
    return ivalue


def _check_float(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.floating, np.integer)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return fvalue


def _check_positive(name: str, value: Any) -> float:
    fvalue = _check_float(name, value)
    if fvalue <= 0.0:
        raise ValueError(f"{name} must be > 0, got {fvalue}")
    return fvalue


def _smoothstep(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3.0 - 2.0 * x)


def _clamp01(x: float) -> float:
    return float(min(1.0, max(0.0, x)))


# --------------------------------------------------------------------------- #
# Blink curve
# --------------------------------------------------------------------------- #
def _blink_envelope(u: float) -> float:
    """Eyelid closure at u seconds after blink onset (close, hold, open)."""
    if u < 0.0:
        return 0.0
    if u < _BLINK_CLOSE_S:
        # Fast closing: ease-out (quick start, soft landing on the closed lid).
        x = u / _BLINK_CLOSE_S
        return 1.0 - (1.0 - x) * (1.0 - x)
    u -= _BLINK_CLOSE_S
    if u < _BLINK_HOLD_S:
        return 1.0
    u -= _BLINK_HOLD_S
    if u < _BLINK_OPEN_S:
        # Slower opening: smoothstep back to fully open.
        return 1.0 - _smoothstep(u / _BLINK_OPEN_S)
    return 0.0


def generate_blink_curve(
    total_frames: int, fps: int = 24, seed: int = 0, cadence: str = "calm"
) -> list[float]:
    """Return per-frame eyelid closure in [0.0, 1.0] (0.0 open, 1.0 closed).

    Blink onsets are drawn from a seeded normal distribution whose mean and
    spread depend on cadence (calm; tense = more frequent; alert = wide-eyed,
    less frequent). The same arguments always give the same curve,
    independent of the global random state.
    """
    n = _check_int("total_frames", total_frames, minimum=0)
    rate = _check_positive("fps", fps)
    rng_seed = _check_int("seed", seed, minimum=-(2**63))
    if not isinstance(cadence, str) or cadence not in BLINK_CADENCES:
        raise ValueError(
            f"unsupported cadence {cadence!r}; expected one of {list(BLINK_CADENCES)}"
        )
    if n == 0:
        return []
    mean_s, spread_s = _BLINK_INTERVALS_S[cadence]
    rng = random.Random(rng_seed)
    duration_s = n / rate
    onsets: list[float] = []
    t = max(_BLINK_MIN_INTERVAL_S, rng.gauss(mean_s, spread_s))
    while t < duration_s:
        onsets.append(t)
        t += max(_BLINK_MIN_INTERVAL_S, rng.gauss(mean_s, spread_s))
    curve: list[float] = []
    for i in range(n):
        ti = i / rate
        value = 0.0
        for onset in onsets:
            if onset > ti:
                break
            value = max(value, _blink_envelope(ti - onset))
        curve.append(_clamp01(value))
    return curve


# --------------------------------------------------------------------------- #
# Eye-head saccade
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EyeHeadSaccade:
    """Per-frame horizontal eye-head gaze-shift curves (degrees)."""

    total_frames: int
    fps: float
    gaze_deg: tuple[float, ...]
    head_deg: tuple[float, ...]
    eye_deg: tuple[float, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of the curves."""
        return {
            "total_frames": self.total_frames,
            "fps": self.fps,
            "gaze_deg": list(self.gaze_deg),
            "head_deg": list(self.head_deg),
            "eye_deg": list(self.eye_deg),
        }


def _parse_gaze_targets(gaze_targets: Any, n: int, fps: float) -> list[tuple[int, float]]:
    if gaze_targets is None:
        return []
    if isinstance(gaze_targets, (str, bytes)) or not isinstance(gaze_targets, Sequence):
        raise ValueError(f"gaze_targets must be a sequence, got {gaze_targets!r}")
    parsed: list[tuple[int, float]] = []
    for k, item in enumerate(gaze_targets):
        label = f"gaze_targets[{k}]"
        if isinstance(item, Mapping):
            if "frame" in item:
                frame = _check_int(f"{label}['frame']", item["frame"], minimum=0)
            elif "time_s" in item:
                frame = int(round(_check_float(f"{label}['time_s']", item["time_s"]) * fps))
                if frame < 0:
                    raise ValueError(f"{label}['time_s'] must be >= 0")
            else:
                raise ValueError(f"{label} must contain 'frame' or 'time_s'")
            key = next((c for c in ("target_deg", "gaze_deg", "target") if c in item), None)
            if key is None:
                raise ValueError(f"{label} must contain 'target_deg'")
            target = _check_float(f"{label}[{key!r}]", item[key])
        elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)) and len(item) == 2:
            frame = _check_int(f"{label}[0]", item[0], minimum=0)
            target = _check_float(f"{label}[1]", item[1])
        else:
            raise ValueError(f"{label} must be a (frame, target_deg) pair or a mapping")
        if frame >= n:
            raise ValueError(f"{label} frame {frame} is outside [0, {n})")
        parsed.append((frame, target))
    parsed.sort(key=lambda ft: ft[0])  # stable: later entries at one frame win
    deduped: dict[int, float] = {}
    for frame, target in parsed:
        deduped[frame] = target
    return sorted(deduped.items())


@dataclass(frozen=True)
class _Shift:
    onset_s: float
    gaze_from: float
    target: float
    eye_dur_s: float
    head_start_s: float
    head_from: float
    head_to: float
    head_dur_s: float

    def gaze_at(self, t: float) -> float:
        if t <= self.onset_s:
            return self.gaze_from
        p = (t - self.onset_s) / self.eye_dur_s
        return self.gaze_from + (self.target - self.gaze_from) * _smoothstep(p)

    def head_at(self, t: float) -> float:
        if t <= self.head_start_s:
            return self.head_from
        p = (t - self.head_start_s) / self.head_dur_s
        return self.head_from + (self.head_to - self.head_from) * _smoothstep(p)


def generate_eye_head_saccade(
    gaze_targets: Sequence[Any] | None, total_frames: int, fps: int = 24
) -> EyeHeadSaccade:
    """Model horizontal eye-head gaze shifts toward gaze_targets.

    gaze_targets items are (frame, target_deg) pairs or mappings with
    frame (or time_s) and target_deg. Each shift: the gaze (driven by a fast
    eye saccade) starts at the target frame; the head starts lead seconds
    later, where lead grows linearly from EYE_LEAD_MIN_S (0 deg) to
    EYE_LEAD_MAX_S (60 deg or more), and turns smoothly toward the target by an
    amplitude-dependent share of the shift. eye = gaze - head gives the VOR
    counter-rotation while the head catches up. A shift interrupted by a later
    target continues from the positions reached so far.
    """
    n = _check_int("total_frames", total_frames, minimum=0)
    rate = _check_positive("fps", fps)
    targets = _parse_gaze_targets(gaze_targets, n, rate)
    shifts: list[_Shift] = []
    prev: _Shift | None = None
    for frame, target in targets:
        onset = frame / rate
        gaze_now = 0.0 if prev is None else prev.gaze_at(onset)
        head_now = 0.0 if prev is None else prev.head_at(onset)
        amplitude = abs(target - gaze_now)
        frac = min(amplitude / _LEAD_FULL_AMPLITUDE_DEG, 1.0)
        lead = EYE_LEAD_MIN_S + (EYE_LEAD_MAX_S - EYE_LEAD_MIN_S) * frac
        eye_dur = min(
            _EYE_SACCADE_MAX_S, _EYE_SACCADE_BASE_S + _EYE_SACCADE_PER_DEG_S * amplitude
        )
        gain_frac = min(amplitude / _HEAD_GAIN_FULL_AMPLITUDE_DEG, 1.0)
        gain = _HEAD_GAIN_SMALL + (_HEAD_GAIN_LARGE - _HEAD_GAIN_SMALL) * gain_frac
        head_to = head_now + gain * (target - gaze_now)
        head_amp = abs(head_to - head_now)
        head_dur = min(_HEAD_MOVE_MAX_S, _HEAD_MOVE_BASE_S + _HEAD_MOVE_PER_DEG_S * head_amp)
        prev = _Shift(
            onset_s=onset,
            gaze_from=gaze_now,
            target=target,
            eye_dur_s=eye_dur,
            head_start_s=onset + lead,
            head_from=head_now,
            head_to=head_to,
            head_dur_s=head_dur,
        )
        shifts.append(prev)

    gaze: list[float] = []
    head: list[float] = []
    eye: list[float] = []
    for i in range(n):
        t = i / rate
        active: _Shift | None = None
        for shift in shifts:
            if shift.onset_s <= t + 1e-12:
                active = shift
            else:
                break
        if active is None:
            g, h = 0.0, 0.0
        else:
            g, h = active.gaze_at(t), active.head_at(t)
        gaze.append(float(g))
        head.append(float(h))
        eye.append(float(g - h))
    return EyeHeadSaccade(
        total_frames=n,
        fps=rate,
        gaze_deg=tuple(gaze),
        head_deg=tuple(head),
        eye_deg=tuple(eye),
    )


# --------------------------------------------------------------------------- #
# Breath curve
# --------------------------------------------------------------------------- #
def _parse_ma_windows(ma_windows: Any, n: int) -> list[tuple[int, int]]:
    if ma_windows is None:
        return []
    if isinstance(ma_windows, (str, bytes)) or not isinstance(ma_windows, Sequence):
        raise ValueError(f"ma_windows must be a sequence, got {ma_windows!r}")
    out: list[tuple[int, int]] = []
    for k, item in enumerate(ma_windows):
        label = f"ma_windows[{k}]"
        if isinstance(item, Mapping):
            if "start_frame" not in item or "end_frame" not in item:
                raise ValueError(f"{label} must contain 'start_frame' and 'end_frame'")
            start, end = item["start_frame"], item["end_frame"]
        elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)) and len(item) == 2:
            start, end = item[0], item[1]
        else:
            raise ValueError(f"{label} must be a (start_frame, end_frame) pair or a mapping")
        s = _check_int(f"{label} start_frame", start, minimum=0)
        e = _check_int(f"{label} end_frame", end, minimum=0)
        if e < s:
            raise ValueError(f"{label} end_frame must be >= start_frame, got {e} < {s}")
        if s < n and e > s:
            out.append((s, min(e, n)))
    return out


def _breath_shape(phase: float) -> float:
    """Rise-fall over one cycle: 0.0 (exhaled) -> 1.0 (inhaled) -> 0.0."""
    phase = phase % 1.0
    if phase < _INHALE_FRACTION:
        return _smoothstep(phase / _INHALE_FRACTION)
    return 1.0 - _smoothstep((phase - _INHALE_FRACTION) / (1.0 - _INHALE_FRACTION))


def generate_breath_curve(
    total_frames: int,
    fps: int = 24,
    bpm: float = 14.0,
    ma_windows: Sequence[Any] | None = None,
) -> list[float]:
    """Return a per-frame chest / shoulder breath curve in [0.0, 1.0].

    The cycle starts exhaled (0.0) at frame 0, inhales over the first 40% of
    the cycle and exhales over the rest. Inside each Ma window the curve is
    scaled toward 0.5 by MA_DAMPING, with a smooth ramp of about 0.4 s at each
    window edge, so the motion stays faintly alive without a jump.
    """
    n = _check_int("total_frames", total_frames, minimum=0)
    rate = _check_positive("fps", fps)
    breaths = _check_positive("bpm", bpm)
    windows = _parse_ma_windows(ma_windows, n)
    hz = breaths / 60.0
    ramp_frames = max(1.0, _MA_RAMP_S * rate)
    curve: list[float] = []
    for i in range(n):
        base = _breath_shape(i / rate * hz)
        damp = 0.0  # 0 = full breath, 1 = fully damped
        for start, end in windows:
            if start <= i < end:
                inside = 1.0
            elif i < start:
                gap = start - i
                inside = _smoothstep(1.0 - gap / ramp_frames) if gap < ramp_frames else 0.0
            else:
                gap = i - (end - 1)
                inside = _smoothstep(1.0 - gap / ramp_frames) if gap < ramp_frames else 0.0
            damp = max(damp, inside)
        scale = 1.0 - (1.0 - MA_DAMPING) * damp
        value = _BREATH_REST_LEVEL + (base - _BREATH_REST_LEVEL) * scale
        curve.append(_clamp01(value))
    return curve


# --------------------------------------------------------------------------- #
# Combined track
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class OcularBreathTrack:
    """Blink, eye-head saccade and breath curves for one shot."""

    total_frames: int
    fps: float
    seed: int
    cadence: str
    bpm: float
    blink: tuple[float, ...]
    breath: tuple[float, ...]
    gaze_deg: tuple[float, ...]
    head_deg: tuple[float, ...]
    eye_deg: tuple[float, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict for downstream PuppetRoute use."""
        return {
            "schema": "ocular_breath_track",
            "schema_version": "1.1",
            "total_frames": self.total_frames,
            "fps": self.fps,
            "seed": self.seed,
            "cadence": self.cadence,
            "bpm": self.bpm,
            "blink": list(self.blink),
            "breath": list(self.breath),
            "gaze_deg": list(self.gaze_deg),
            "head_deg": list(self.head_deg),
            "eye_deg": list(self.eye_deg),
        }


def build_ocular_breath_track(
    total_frames: int,
    fps: int = 24,
    seed: int = 0,
    cadence: str = "calm",
    bpm: float = 14.0,
    ma_windows: Sequence[Any] | None = None,
    gaze_targets: Sequence[Any] | None = None,
) -> OcularBreathTrack:
    """Build the combined blink / saccade / breath track for one shot."""
    blink = generate_blink_curve(total_frames, fps=fps, seed=seed, cadence=cadence)
    breath = generate_breath_curve(total_frames, fps=fps, bpm=bpm, ma_windows=ma_windows)
    saccade = generate_eye_head_saccade(gaze_targets, total_frames, fps=fps)
    return OcularBreathTrack(
        total_frames=int(total_frames),
        fps=float(fps),
        seed=int(seed),
        cadence=cadence,
        bpm=float(bpm),
        blink=tuple(blink),
        breath=tuple(breath),
        gaze_deg=saccade.gaze_deg,
        head_deg=saccade.head_deg,
        eye_deg=saccade.eye_deg,
    )
