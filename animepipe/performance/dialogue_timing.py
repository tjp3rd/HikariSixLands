"""Script-to-beat dialogue timing estimator for the performance library.

Turns ordered script dialogue lines into deterministically timed beats. Each line's
spoken duration is estimated from its word count at a configurable speaking rate
(default DEFAULT_WORDS_PER_MINUTE), scaled by a per-line pace, plus fixed pauses for
internal punctuation. Beat boundaries optionally snap to a frame grid.

Pure standard library, offline, and $0: no network, no subprocesses, no paid calls.
Output is deterministic: identical inputs always produce identical beats, and times
are rounded to millisecond precision (or to exact frame boundaries when fps is set).

Timeline rules:
- A line's beat starts after its pause_before_s.
- start_s / end_s bound the spoken line; duration_s == end_s - start_s.
- After end_s the line's pause_after_s (explicit, or derived from terminal
  punctuation) plus gap_s elapse before the next line's pause_before_s.
- When the speaker changes between consecutive lines, speaker_change_gap_s is added.

Each TimedBeat.to_beat_dict() emits {"dialogue", "speaker", "start_s", "end_s"},
matching the dialogue-beat keys read by the subtitle extractor.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "DialogueLine",
    "TimedBeat",
    "estimate_line_duration_s",
    "build_dialogue_timeline",
]

DEFAULT_WORDS_PER_MINUTE: float = 150.0
MIN_SPEECH_DURATION_S: float = 0.4
PACE_MULTIPLIERS: Mapping[str, float] = {
    "slow": 1.25,
    "measured": 1.1,
    "normal": 1.0,
    "brisk": 0.9,
    "fast": 0.8,
}

_INTERNAL_PAUSE_S: Mapping[str, float] = {
    ",": 0.15,
    ";": 0.2,
    ":": 0.2,
    "-": 0.2,
    "...": 0.45,
}
_TERMINAL_PAUSE_S: Mapping[str, float] = {
    ".": 0.3,
    "!": 0.35,
    "?": 0.35,
    "...": 0.5,
}
_DEFAULT_TERMINAL_PAUSE_S: float = 0.2
_EPS: float = 1e-9

_ELLIPSIS_RE = re.compile(r"\.{3,}|\u2026")
_WORD_RE = re.compile(r"[^\W_]+(?:['\u2019-][^\W_]+)*")
_INTERNAL_PUNCT_RE = re.compile(r"[,;:]|\s[\u2014\u2013-]\s|(?<=\S)[\u2014\u2013](?=\S)|\.\.\.")
_DASH_CHARS = frozenset({"\u2014", "\u2013", "-"})


class DialogueTimingError(ValueError):
    """Raised when dialogue timing input is malformed."""


# --------------------------------------------------------------------------- validation


def _is_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _check_non_negative(value: object, name: str) -> float:
    if not _is_number(value) or float(value) < 0:
        raise DialogueTimingError(f"{name} must be a finite non-negative number")
    return float(value)


def _check_positive(value: object, name: str) -> float:
    if not _is_number(value) or float(value) <= 0:
        raise DialogueTimingError(f"{name} must be a finite positive number")
    return float(value)


def _check_pace(value: object, where: str) -> str:
    if not isinstance(value, str) or value not in PACE_MULTIPLIERS:
        allowed = ", ".join(sorted(PACE_MULTIPLIERS))
        raise DialogueTimingError(f"{where}: 'pace' must be one of: {allowed}")
    return value


def _normalize_text(text: str) -> str:
    cleaned = _ELLIPSIS_RE.sub("...", text.replace("\r\n", "\n").replace("\r", "\n"))
    return " ".join(cleaned.split())


def _round_ms(value: float) -> float:
    return math.floor(value * 1000.0 + 0.5) / 1000.0


# --------------------------------------------------------------------------- models


@dataclass(frozen=True)
class DialogueLine:
    """One script dialogue line before timing.

    pause_after_s of None means the trailing pause is derived from the line's
    terminal punctuation.
    """

    text: str
    speaker: str = ""
    line_id: str = ""
    pace: str = "normal"
    pause_before_s: float = 0.0
    pause_after_s: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise DialogueTimingError("DialogueLine 'text' must be a non-empty string")
        for name in ("speaker", "line_id"):
            if not isinstance(getattr(self, name), str):
                raise DialogueTimingError(f"DialogueLine '{name}' must be a string")
        _check_pace(self.pace, "DialogueLine")
        _check_non_negative(self.pause_before_s, "DialogueLine 'pause_before_s'")
        if self.pause_after_s is not None:
            _check_non_negative(self.pause_after_s, "DialogueLine 'pause_after_s'")


@dataclass(frozen=True)
class TimedBeat:
    """One dialogue line placed on the timeline. Times are seconds."""

    index: int
    line_id: str
    speaker: str
    text: str
    start_s: float
    end_s: float
    pause_before_s: float
    pause_after_s: float
    word_count: int

    @property
    def duration_s(self) -> float:
        """Spoken duration of the line in seconds."""
        return _round_ms(self.end_s - self.start_s)

    def to_beat_dict(self) -> dict[str, Any]:
        """Return subtitle-extractor-compatible dialogue beat keys."""
        return {
            "dialogue": self.text,
            "speaker": self.speaker,
            "start_s": self.start_s,
            "end_s": self.end_s,
        }

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict of every field plus duration_s."""
        return {
            "index": self.index,
            "line_id": self.line_id,
            "speaker": self.speaker,
            "text": self.text,
            "start_s": self.start_s,
            "end_s": self.end_s,
            "duration_s": self.duration_s,
            "pause_before_s": self.pause_before_s,
            "pause_after_s": self.pause_after_s,
            "word_count": self.word_count,
        }


@dataclass(frozen=True)
class _LineEstimate:
    duration_s: float
    word_count: int
    terminal_pause_s: float
    text: str = field(default="")


_LINE_KEYS = frozenset({"text", "speaker", "line_id", "pace", "pause_before_s", "pause_after_s"})


def _coerce_line(value: object, where: str) -> DialogueLine:
    if isinstance(value, DialogueLine):
        return value
    if isinstance(value, str):
        try:
            return DialogueLine(text=value)
        except DialogueTimingError as exc:
            raise DialogueTimingError(f"{where}: {exc}") from exc
    if isinstance(value, Mapping):
        unknown = sorted(str(k) for k in value if k not in _LINE_KEYS)
        if unknown:
            raise DialogueTimingError(f"{where}: unknown key(s): {', '.join(unknown)}")
        if "text" not in value:
            raise DialogueTimingError(f"{where}: missing required key 'text'")
        kwargs = {str(k): v for k, v in value.items()}
        try:
            return DialogueLine(**kwargs)
        except (TypeError, DialogueTimingError) as exc:
            raise DialogueTimingError(f"{where}: {exc}") from exc
    raise DialogueTimingError(
        f"{where}: expected a DialogueLine, mapping, or string, got {type(value).__name__}"
    )


# --------------------------------------------------------------------------- estimation


def _terminal_pause(text: str) -> float:
    stripped = text.rstrip("\"')]}\u201d\u2019 ")
    if stripped.endswith("..."):
        return _TERMINAL_PAUSE_S["..."]
    if stripped:
        return _TERMINAL_PAUSE_S.get(stripped[-1], _DEFAULT_TERMINAL_PAUSE_S)
    return _DEFAULT_TERMINAL_PAUSE_S


def _internal_pause_total(text: str) -> float:
    body = text.rstrip("\"')]}\u201d\u2019 ")
    if body.endswith("..."):
        body = body[:-3]
    elif body and body[-1] in ".!?":
        body = body[:-1]
    total = 0.0
    for match in _INTERNAL_PUNCT_RE.finditer(body):
        token = match.group(0)
        if token in _DASH_CHARS or token.strip() in _DASH_CHARS:
            total += _INTERNAL_PAUSE_S["-"]
        else:
            total += _INTERNAL_PAUSE_S[token]
    return total


def _estimate(line: DialogueLine, words_per_minute: float, pace: str | None) -> _LineEstimate:
    text = _normalize_text(line.text)
    use_pace = line.pace if pace is None else _check_pace(pace, "estimate_line_duration_s")
    words = len(_WORD_RE.findall(text))
    spoken = words * 60.0 / words_per_minute * PACE_MULTIPLIERS[use_pace]
    if words > 0:
        spoken = max(spoken, MIN_SPEECH_DURATION_S)
    duration = spoken + _internal_pause_total(text)
    if duration <= 0:
        duration = MIN_SPEECH_DURATION_S
    return _LineEstimate(duration, words, _terminal_pause(text), text)


def estimate_line_duration_s(
    line: str | DialogueLine | Mapping[str, Any],
    *,
    words_per_minute: float = DEFAULT_WORDS_PER_MINUTE,
    pace: str | None = None,
) -> float:
    """Estimate the spoken duration in seconds of one dialogue line.

    Accepts a string, a DialogueLine, or a mapping with a "text" key. The estimate is
    word_count * 60 / words_per_minute * pace multiplier (floored at
    MIN_SPEECH_DURATION_S for any line with words), plus fixed pauses for internal
    commas, semicolons, colons, dashes, and ellipses. Leading/trailing pauses are
    not included. An explicit pace overrides the line's own pace.
    """
    wpm = _check_positive(words_per_minute, "words_per_minute")
    coerced = _coerce_line(line, "line")
    return _round_ms(_estimate(coerced, wpm, pace).duration_s)


def _snap(value: float, fps: float | None) -> float:
    if fps is None:
        return _round_ms(value)
    return math.floor(value * fps + 0.5) / fps


def build_dialogue_timeline(
    lines: Iterable[str | DialogueLine | Mapping[str, Any]],
    *,
    start_s: float = 0.0,
    words_per_minute: float = DEFAULT_WORDS_PER_MINUTE,
    gap_s: float = 0.0,
    speaker_change_gap_s: float = 0.0,
    fps: float | None = None,
) -> tuple[TimedBeat, ...]:
    """Place ordered dialogue lines on a timeline and return timed beats.

    Lines may be strings, DialogueLine objects, or mappings with a "text" key.
    Missing line_id values become "line_001", "line_002", ...; duplicate line ids are
    rejected. When fps is given, every boundary snaps to the nearest frame and each
    spoken line lasts at least one frame. Returns an empty tuple for no lines.
    """
    if isinstance(lines, (str, bytes, Mapping)) or not isinstance(lines, Iterable):
        raise DialogueTimingError("lines: expected an iterable of dialogue lines")
    start = _check_non_negative(start_s, "start_s")
    wpm = _check_positive(words_per_minute, "words_per_minute")
    gap = _check_non_negative(gap_s, "gap_s")
    change_gap = _check_non_negative(speaker_change_gap_s, "speaker_change_gap_s")
    rate: float | None = None
    if fps is not None:
        rate = _check_positive(fps, "fps")

    coerced = [_coerce_line(item, f"line {pos}") for pos, item in enumerate(lines, start=1)]
    ids: list[str] = []
    seen: set[str] = set()
    for pos, line in enumerate(coerced, start=1):
        line_id = line.line_id.strip() or f"line_{pos:03d}"
        if line_id in seen:
            raise DialogueTimingError(f"line {pos}: duplicate line_id '{line_id}'")
        seen.add(line_id)
        ids.append(line_id)

    beats: list[TimedBeat] = []
    cursor = start
    previous_speaker: str | None = None
    for pos, (line, line_id) in enumerate(zip(coerced, ids, strict=True), start=1):
        est = _estimate(line, wpm, None)
        pause_before = float(line.pause_before_s)
        pause_after = est.terminal_pause_s if line.pause_after_s is None else float(line.pause_after_s)
        if previous_speaker is not None:
            cursor += gap
            if line.speaker.strip() != previous_speaker:
                cursor += change_gap
        raw_start = cursor + pause_before
        raw_end = raw_start + est.duration_s
        beat_start = _snap(raw_start, rate)
        beat_end = _snap(raw_end, rate)
        if rate is not None:
            if beats and beat_start < beats[-1].end_s - _EPS:
                beat_start = beats[-1].end_s
            if beat_end - beat_start < 1.0 / rate - _EPS:
                beat_end = beat_start + 1.0 / rate
        beats.append(
            TimedBeat(
                index=pos,
                line_id=line_id,
                speaker=line.speaker.strip(),
                text=est.text,
                start_s=beat_start,
                end_s=beat_end,
                pause_before_s=_round_ms(pause_before),
                pause_after_s=_round_ms(pause_after),
                word_count=est.word_count,
            )
        )
        cursor = raw_end + pause_after
        previous_speaker = line.speaker.strip()
    return tuple(beats)
