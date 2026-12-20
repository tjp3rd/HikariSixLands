"""qa/hook_pacing: deterministic first-3-second hook and retention pacing analyzer.

Pure, offline math over a list of shot durations (seconds), laid end to end on a
timeline that may start with intro silence and end with outro silence.

Timeline model:
  [0, intro_silence_s)                      intro silence
  then each shot in order                  picture
  then outro_silence_s                     outro silence
  A cut is the boundary between two consecutive shots. The start of the first shot
  and the end of the last shot are not cuts.

Metrics (PacingMetrics):
  - cuts_per_minute: internal cuts per minute of total runtime (including silence).
  - average / min / max shot duration.
  - dead_air_ratio: (intro + outro silence) / total runtime.
  - first_3s_cut_count: cuts that occur at or before 3.0 s on the timeline.
  - retention_rhythm_variance: population variance of shot durations (s^2); low
    values mean a steady rhythm, high values mean uneven pacing.
  - longest_shot_s and longest_shot_start_s: the longest stretch without a cut.

evaluate_hook_strength(metrics, format_kind) compares the metrics with a format
preset ("short", "teaser", "episode") and returns a PacingReport with a 0-100
hook score, a strength label ("strong", "moderate", "weak"), a pass flag, and
actionable warnings. Both dataclasses expose to_dict() with a fixed key order and
rounded floats, so identical inputs always produce identical JSON.

The module performs no file or network I/O.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from numbers import Real
from types import MappingProxyType
from typing import Any

__all__ = [
    "PacingMetrics",
    "PacingReport",
    "analyze_shot_pacing",
    "evaluate_hook_strength",
]

# Opening window (seconds) used for the first-3-second hook measurement.
HOOK_WINDOW_S = 3.0

_DECIMALS = 6
_SCORE_DECIMALS = 2
_TIME_EPS = 1e-9

STRENGTH_STRONG = "strong"
STRENGTH_MODERATE = "moderate"
STRENGTH_WEAK = "weak"
_STRONG_MIN_SCORE = 80.0
_MODERATE_MIN_SCORE = 55.0

# Warning codes (stable identifiers for downstream tooling).
WARN_WEAK_OPENING = "weak_opening_hook"
WARN_INTRO_SILENCE = "intro_silence_too_long"
WARN_DEAD_AIR = "dead_air_too_high"
WARN_SLOW_CUTS = "cut_rate_too_low"
WARN_FRANTIC_CUTS = "cut_rate_too_high"
WARN_LONG_SHOTS = "average_shot_too_long"
WARN_LONG_STRETCH = "long_shot_without_cut"
WARN_UNEVEN_RHYTHM = "uneven_rhythm"

# Score component weights (sum to 1.0).
_WEIGHTS: dict[str, float] = {
    "opening": 0.35,
    "cut_rate": 0.20,
    "dead_air": 0.15,
    "shot_length": 0.15,
    "intro_silence": 0.10,
    "rhythm": 0.05,
}


@dataclass(frozen=True)
class FormatPreset:
    """Thresholds for one delivery format."""

    name: str
    min_cuts_per_minute: float
    max_cuts_per_minute: float
    max_dead_air_ratio: float
    min_first_3s_cuts: int
    max_avg_shot_s: float
    max_single_shot_s: float
    max_intro_silence_s: float
    max_rhythm_variance: float

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "name": self.name,
            "min_cuts_per_minute": _round(self.min_cuts_per_minute),
            "max_cuts_per_minute": _round(self.max_cuts_per_minute),
            "max_dead_air_ratio": _round(self.max_dead_air_ratio),
            "min_first_3s_cuts": int(self.min_first_3s_cuts),
            "max_avg_shot_s": _round(self.max_avg_shot_s),
            "max_single_shot_s": _round(self.max_single_shot_s),
            "max_intro_silence_s": _round(self.max_intro_silence_s),
            "max_rhythm_variance": _round(self.max_rhythm_variance),
        }


_PRESETS: dict[str, FormatPreset] = {
    "short": FormatPreset(
        name="short",
        min_cuts_per_minute=18.0,
        max_cuts_per_minute=60.0,
        max_dead_air_ratio=0.05,
        min_first_3s_cuts=1,
        max_avg_shot_s=3.5,
        max_single_shot_s=6.0,
        max_intro_silence_s=0.4,
        max_rhythm_variance=4.0,
    ),
    "teaser": FormatPreset(
        name="teaser",
        min_cuts_per_minute=24.0,
        max_cuts_per_minute=72.0,
        max_dead_air_ratio=0.03,
        min_first_3s_cuts=2,
        max_avg_shot_s=2.5,
        max_single_shot_s=4.0,
        max_intro_silence_s=0.25,
        max_rhythm_variance=3.0,
    ),
    "episode": FormatPreset(
        name="episode",
        min_cuts_per_minute=6.0,
        max_cuts_per_minute=30.0,
        max_dead_air_ratio=0.12,
        min_first_3s_cuts=0,
        max_avg_shot_s=8.0,
        max_single_shot_s=20.0,
        max_intro_silence_s=2.0,
        max_rhythm_variance=16.0,
    ),
}

FORMAT_PRESETS: Mapping[str, FormatPreset] = MappingProxyType(_PRESETS)
FORMAT_KINDS: tuple[str, ...] = tuple(_PRESETS)


class HookPacingError(ValueError):
    """Raised when pacing inputs are missing, malformed, or out of range."""


def _round(value: float, decimals: int = _DECIMALS) -> float:
    return round(float(value), decimals) + 0.0


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise HookPacingError(f"{label} must be a real number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise HookPacingError(f"{label} must be finite, got {value!r}")
    return out


def _silence(value: Any, label: str) -> float:
    out = _number(value, label)
    if out < 0.0:
        raise HookPacingError(f"{label} must be >= 0, got {value!r}")
    return out


# --------------------------------------------------------------------------- metrics


@dataclass(frozen=True)
class PacingMetrics:
    """Deterministic pacing measurements for one cut sequence."""

    shot_durations_s: tuple[float, ...]
    shot_count: int
    cut_count: int
    intro_silence_s: float
    outro_silence_s: float
    picture_duration_s: float
    total_duration_s: float
    cuts_per_minute: float
    avg_shot_duration_s: float
    min_shot_duration_s: float
    max_shot_duration_s: float
    dead_air_s: float
    dead_air_ratio: float
    first_3s_cut_count: int
    retention_rhythm_variance: float
    longest_shot_start_s: float

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "shot_durations_s": [_round(d) for d in self.shot_durations_s],
            "shot_count": int(self.shot_count),
            "cut_count": int(self.cut_count),
            "intro_silence_s": _round(self.intro_silence_s),
            "outro_silence_s": _round(self.outro_silence_s),
            "picture_duration_s": _round(self.picture_duration_s),
            "total_duration_s": _round(self.total_duration_s),
            "cuts_per_minute": _round(self.cuts_per_minute),
            "avg_shot_duration_s": _round(self.avg_shot_duration_s),
            "min_shot_duration_s": _round(self.min_shot_duration_s),
            "max_shot_duration_s": _round(self.max_shot_duration_s),
            "dead_air_s": _round(self.dead_air_s),
            "dead_air_ratio": _round(self.dead_air_ratio),
            "hook_window_s": _round(HOOK_WINDOW_S),
            "first_3s_cut_count": int(self.first_3s_cut_count),
            "retention_rhythm_variance": _round(self.retention_rhythm_variance),
            "longest_shot_start_s": _round(self.longest_shot_start_s),
        }

    def to_json(self) -> str:
        """Return deterministic JSON text for the metrics."""
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"


def analyze_shot_pacing(
    shot_durations_s: Sequence[float],
    intro_silence_s: float = 0.0,
    outro_silence_s: float = 0.0,
) -> PacingMetrics:
    """Measure pacing of a sequence of shot durations (seconds).

    shot_durations_s must be a non-empty, non-string sequence of finite positive
    real numbers. intro_silence_s and outro_silence_s must be finite and >= 0.
    Raises HookPacingError (a ValueError) on invalid input.
    """
    if isinstance(shot_durations_s, (str, bytes, bytearray)) or not isinstance(
        shot_durations_s, Sequence
    ):
        raise HookPacingError("shot_durations_s must be a sequence of durations in seconds")
    if len(shot_durations_s) == 0:
        raise HookPacingError("shot_durations_s must contain at least one shot duration")
    durations: list[float] = []
    for index, raw in enumerate(shot_durations_s):
        value = _number(raw, f"shot_durations_s[{index}]")
        if value <= 0.0:
            raise HookPacingError(f"shot_durations_s[{index}] must be > 0, got {raw!r}")
        durations.append(value)
    intro = _silence(intro_silence_s, "intro_silence_s")
    outro = _silence(outro_silence_s, "outro_silence_s")

    shot_count = len(durations)
    cut_count = shot_count - 1
    picture = math.fsum(durations)
    total = intro + picture + outro

    avg = picture / shot_count
    variance = math.fsum((d - avg) ** 2 for d in durations) / shot_count

    # Walk the timeline to count cuts inside the opening hook window and locate
    # the longest shot (first occurrence wins ties).
    cursor = intro
    first_3s_cuts = 0
    longest = durations[0]
    longest_start = cursor
    for index, duration in enumerate(durations):
        if duration > longest + _TIME_EPS:
            longest = duration
            longest_start = cursor
        cursor += duration
        if index < shot_count - 1 and cursor <= HOOK_WINDOW_S + _TIME_EPS:
            first_3s_cuts += 1

    dead_air = intro + outro
    return PacingMetrics(
        shot_durations_s=tuple(durations),
        shot_count=shot_count,
        cut_count=cut_count,
        intro_silence_s=intro,
        outro_silence_s=outro,
        picture_duration_s=picture,
        total_duration_s=total,
        cuts_per_minute=cut_count * 60.0 / total,
        avg_shot_duration_s=avg,
        min_shot_duration_s=min(durations),
        max_shot_duration_s=max(durations),
        dead_air_s=dead_air,
        dead_air_ratio=dead_air / total,
        first_3s_cut_count=first_3s_cuts,
        retention_rhythm_variance=variance,
        longest_shot_start_s=longest_start,
    )


# --------------------------------------------------------------------------- report


@dataclass(frozen=True)
class PacingReport:
    """Hook-strength evaluation of pacing metrics against one format preset."""

    format_kind: str
    preset: FormatPreset
    metrics: PacingMetrics
    hook_score: float
    hook_strength: str
    passed: bool
    component_scores: tuple[tuple[str, float], ...]
    warnings: tuple[str, ...]
    warning_codes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "format_kind": self.format_kind,
            "preset": self.preset.to_dict(),
            "metrics": self.metrics.to_dict(),
            "hook_score": _round(self.hook_score, _SCORE_DECIMALS),
            "hook_strength": self.hook_strength,
            "passed": bool(self.passed),
            "component_scores": {name: _round(score) for name, score in self.component_scores},
            "warnings": list(self.warnings),
            "warning_codes": list(self.warning_codes),
        }

    def to_json(self) -> str:
        """Return deterministic JSON text for the report."""
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"


def _resolve_format(format_kind: Any) -> FormatPreset:
    if not isinstance(format_kind, str):
        raise HookPacingError(f"format_kind must be a string, got {format_kind!r}")
    key = format_kind.strip().lower()
    preset = _PRESETS.get(key)
    if preset is None:
        raise HookPacingError(
            f"unknown format_kind {format_kind!r}; expected one of {', '.join(FORMAT_KINDS)}"
        )
    return preset


def _coerce_metrics(metrics: Any) -> PacingMetrics:
    if isinstance(metrics, PacingMetrics):
        return metrics
    if isinstance(metrics, Mapping):
        if "shot_durations_s" not in metrics:
            raise HookPacingError("metrics mapping must contain 'shot_durations_s'")
        return analyze_shot_pacing(
            metrics["shot_durations_s"],
            metrics.get("intro_silence_s", 0.0),
            metrics.get("outro_silence_s", 0.0),
        )
    raise HookPacingError(
        "metrics must be a PacingMetrics or a mapping with 'shot_durations_s', "
        f"got {type(metrics).__name__}"
    )


def _ratio_score(limit: float, value: float) -> float:
    """1.0 when value <= limit, decaying as limit / value above it."""
    if value <= limit + _TIME_EPS:
        return 1.0
    if value <= 0.0:
        return 1.0
    return max(0.0, limit / value)


def _fmt(value: float) -> str:
    return f"{value:.2f}"


def evaluate_hook_strength(metrics: Any, format_kind: str = "short") -> PacingReport:
    """Score the opening hook and retention pacing for a delivery format.

    metrics is a PacingMetrics, or a mapping holding "shot_durations_s" and
    optionally "intro_silence_s" / "outro_silence_s" (re-analyzed from scratch, so
    a tampered metrics dict cannot change the result). format_kind is one of
    "short", "teaser", "episode" (case-insensitive).
    """
    preset = _resolve_format(format_kind)
    m = _coerce_metrics(metrics)
    name = preset.name
    warnings: list[str] = []
    codes: list[str] = []

    def warn(code: str, text: str) -> None:
        codes.append(code)
        warnings.append(text)

    # Opening hook: cuts inside the first 3 s, plus intro silence.
    required = preset.min_first_3s_cuts
    if required > 0:
        opening = min(1.0, m.first_3s_cut_count / required)
    else:
        opening = 1.0
    if m.first_3s_cut_count < required:
        warn(
            WARN_WEAK_OPENING,
            f"Opening hook is weak: {m.first_3s_cut_count} cut(s) in the first "
            f"{HOOK_WINDOW_S:.1f} s; {name} format expects at least {required}. "
            "Add an earlier cut or open on a stronger visual change.",
        )
    intro_score = 1.0
    if m.intro_silence_s > preset.max_intro_silence_s + _TIME_EPS:
        intro_score = (
            preset.max_intro_silence_s / m.intro_silence_s if m.intro_silence_s > 0 else 1.0
        )
        opening *= max(0.0, intro_score)
        warn(
            WARN_INTRO_SILENCE,
            f"Intro silence is {_fmt(m.intro_silence_s)} s; {name} format expects at most "
            f"{_fmt(preset.max_intro_silence_s)} s. Trim the silent lead-in so the hook "
            "lands inside the first 3 s.",
        )

    # Cut rate.
    cpm = m.cuts_per_minute
    if cpm < preset.min_cuts_per_minute - _TIME_EPS:
        cut_score = cpm / preset.min_cuts_per_minute if preset.min_cuts_per_minute > 0 else 1.0
        warn(
            WARN_SLOW_CUTS,
            f"Cut rate is {_fmt(cpm)} cuts/min; {name} format expects at least "
            f"{_fmt(preset.min_cuts_per_minute)}. Split long shots to keep retention up.",
        )
    elif cpm > preset.max_cuts_per_minute + _TIME_EPS:
        cut_score = preset.max_cuts_per_minute / cpm
        warn(
            WARN_FRANTIC_CUTS,
            f"Cut rate is {_fmt(cpm)} cuts/min; {name} format allows at most "
            f"{_fmt(preset.max_cuts_per_minute)}. Merge very short shots so viewers can "
            "follow the action.",
        )
    else:
        cut_score = 1.0

    # Dead air.
    dead_score = _ratio_score(preset.max_dead_air_ratio, m.dead_air_ratio)
    if m.dead_air_ratio > preset.max_dead_air_ratio + _TIME_EPS:
        warn(
            WARN_DEAD_AIR,
            f"Dead air (intro + outro silence) is {m.dead_air_ratio * 100:.1f}% of runtime; "
            f"{name} format allows at most {preset.max_dead_air_ratio * 100:.1f}%. "
            "Trim silence at the head or tail.",
        )

    # Shot length.
    avg_score = _ratio_score(preset.max_avg_shot_s, m.avg_shot_duration_s)
    if m.avg_shot_duration_s > preset.max_avg_shot_s + _TIME_EPS:
        warn(
            WARN_LONG_SHOTS,
            f"Average shot duration is {_fmt(m.avg_shot_duration_s)} s; {name} format expects "
            f"at most {_fmt(preset.max_avg_shot_s)} s. Use tighter shots or insert cutaways.",
        )
    stretch_score = _ratio_score(preset.max_single_shot_s, m.max_shot_duration_s)
    if m.max_shot_duration_s > preset.max_single_shot_s + _TIME_EPS:
        warn(
            WARN_LONG_STRETCH,
            f"Longest shot runs {_fmt(m.max_shot_duration_s)} s starting at "
            f"{_fmt(m.longest_shot_start_s)} s; {name} format allows at most "
            f"{_fmt(preset.max_single_shot_s)} s without a cut. Break it up with a cut or "
            "camera change.",
        )
    shot_score = min(avg_score, stretch_score)

    # Rhythm.
    rhythm_score = _ratio_score(preset.max_rhythm_variance, m.retention_rhythm_variance)
    if m.retention_rhythm_variance > preset.max_rhythm_variance + _TIME_EPS:
        warn(
            WARN_UNEVEN_RHYTHM,
            f"Shot rhythm variance is {_fmt(m.retention_rhythm_variance)} s^2; {name} format "
            f"allows at most {_fmt(preset.max_rhythm_variance)}. Even out very short and very "
            "long shots for a steadier rhythm.",
        )

    components = {
        "opening": opening,
        "cut_rate": cut_score,
        "dead_air": dead_score,
        "shot_length": shot_score,
        "intro_silence": intro_score,
        "rhythm": rhythm_score,
    }
    score = 100.0 * math.fsum(_WEIGHTS[k] * max(0.0, min(1.0, v)) for k, v in components.items())
    score = _round(score, _SCORE_DECIMALS)
    if score >= _STRONG_MIN_SCORE:
        strength = STRENGTH_STRONG
    elif score >= _MODERATE_MIN_SCORE:
        strength = STRENGTH_MODERATE
    else:
        strength = STRENGTH_WEAK

    return PacingReport(
        format_kind=name,
        preset=preset,
        metrics=m,
        hook_score=score,
        hook_strength=strength,
        passed=not warnings,
        component_scores=tuple((k, components[k]) for k in _WEIGHTS),
        warnings=tuple(warnings),
        warning_codes=tuple(codes),
    )
