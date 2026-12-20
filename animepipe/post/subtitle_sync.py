"""post/subtitle_sync: deterministic SRT / WebVTT timecode shift, speed-scale and overlap fix.

Pure standard library, deterministic, offline ($0, no network). All times are
integer milliseconds.

Supported input:
  - SubRip (.srt) blocks: optional numeric index line, then
    "HH:MM:SS,mmm --> HH:MM:SS,mmm" (a "." millisecond separator is tolerated),
    then one or more text lines.
  - WebVTT (.vtt): a leading "WEBVTT" header line (optionally followed by
    header text), optional NOTE / STYLE / REGION blocks (skipped), optional cue
    identifier lines, and timings "HH:MM:SS.mmm --> HH:MM:SS.mmm" or
    "MM:SS.mmm --> MM:SS.mmm", optionally followed by cue settings.

Transform rules (shift_subtitles):
  - new_time = round_half_up(old_time * speed_factor + offset_ms).
  - A negative computed start is clamped to 0; a cue whose computed end is at or
    below 0 is placed at [0, min_duration_ms]; every cue ends at least
    min_duration_ms after its start.
  - shifted_count counts cues whose final times differ from their input times.
  - clamped_count counts cues whose computed start was negative or whose
    computed end was at or below 0.

Overlap rules (fix_cue_overlaps):
  - Cues are sorted by (start_ms, original position), so ties keep input order.
  - When a cue ends later than next.start_ms - min_gap_ms, its end is trimmed to
    that limit if the trimmed cue still lasts at least min_duration_ms.
  - Otherwise the later cue (and, preserving order, the cues after it) is moved
    later so it starts at previous.end_ms + min_gap_ms, keeping its duration.
  - overlaps_fixed counts every cue whose times changed.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "SubtitleCue",
    "SubtitleSyncError",
    "SubtitleSyncResult",
    "fix_cue_overlaps",
    "format_srt",
    "format_vtt",
    "parse_subtitles",
    "shift_subtitles",
]

_TIME = r"(?:(\d{1,6}):)?(\d{1,2}):(\d{2})([.,])(\d{3})"
_TIMING_RE = re.compile(
    r"^\s*" + _TIME + r"\s*-->\s*" + _TIME + r"(?:\s+(.*?))?\s*$"
)
_INDEX_RE = re.compile(r"^\d+$")
_VTT_SKIP_PREFIXES = ("NOTE", "STYLE", "REGION")


class SubtitleSyncError(ValueError):
    """Raised when subtitle text or sync parameters are malformed."""


@dataclass(frozen=True)
class SubtitleCue:
    """One subtitle cue with integer-millisecond timing."""

    index: int
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class SubtitleSyncResult:
    """Outcome of a subtitle sync operation."""

    cues: tuple[SubtitleCue, ...]
    shifted_count: int
    clamped_count: int
    overlaps_fixed: int
    source_format: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict representation."""
        return {
            "cues": [
                {
                    "index": cue.index,
                    "start_ms": cue.start_ms,
                    "end_ms": cue.end_ms,
                    "text": cue.text,
                }
                for cue in self.cues
            ],
            "shifted_count": self.shifted_count,
            "clamped_count": self.clamped_count,
            "overlaps_fixed": self.overlaps_fixed,
            "source_format": self.source_format,
        }


# --------------------------------------------------------------------------- validation


def _check_int(value: object, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SubtitleSyncError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise SubtitleSyncError(f"{name} must be >= {minimum}")
    return value


def _check_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SubtitleSyncError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise SubtitleSyncError(f"{name} must be a finite number")
    return number


def _check_speed(value: object) -> float:
    speed = _check_number(value, "speed_factor")
    if speed <= 0:
        raise SubtitleSyncError("speed_factor must be a positive finite number")
    return speed


def _check_cues(cues: object) -> list[SubtitleCue]:
    if isinstance(cues, (str, bytes, Mapping)) or not isinstance(cues, Iterable):
        raise SubtitleSyncError("cues: expected an iterable of SubtitleCue")
    out: list[SubtitleCue] = []
    for pos, cue in enumerate(cues, start=1):
        if not isinstance(cue, SubtitleCue):
            raise SubtitleSyncError(f"cue {pos}: expected a SubtitleCue, got {type(cue).__name__}")
        _check_int(cue.index, f"cue {pos}: 'index'")
        start = _check_int(cue.start_ms, f"cue {pos}: 'start_ms'", minimum=0)
        end = _check_int(cue.end_ms, f"cue {pos}: 'end_ms'", minimum=0)
        if end <= start:
            raise SubtitleSyncError(f"cue {pos}: 'end_ms' must be greater than 'start_ms'")
        if not isinstance(cue.text, str) or not cue.text.strip():
            raise SubtitleSyncError(f"cue {pos}: 'text' must be a non-empty string")
        out.append(cue)
    return out


def _round_half_up(value: float) -> int:
    return int(math.floor(value + 0.5))


# --------------------------------------------------------------------------- parsing


def _normalize(text: str) -> str:
    text = text.lstrip("\ufeff")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _to_ms(hours: str | None, minutes: str, seconds: str, millis: str) -> int:
    if int(seconds) > 59 or int(minutes) > 59:
        raise SubtitleSyncError("timecode minutes and seconds must be below 60")
    total = int(minutes) * 60_000 + int(seconds) * 1000 + int(millis)
    if hours is not None:
        total += int(hours) * 3_600_000
    return total


def _is_vtt_skip_block(first_line: str) -> bool:
    for prefix in _VTT_SKIP_PREFIXES:
        if first_line == prefix or first_line.startswith(prefix + " ") or first_line.startswith(prefix + "\t"):
            return True
    return False


def parse_subtitles(text: str) -> list[SubtitleCue]:
    """Parse SRT or WebVTT text into SubtitleCue objects, in file order.

    Cue indexes are re-numbered sequentially from 1. Raises SubtitleSyncError
    on malformed input.
    """
    if not isinstance(text, str):
        raise SubtitleSyncError("text must be a string")
    body = _normalize(text)
    lines = body.split("\n")
    pos = 0
    is_vtt = False
    while pos < len(lines) and not lines[pos].strip():
        pos += 1
    if pos < len(lines):
        header = lines[pos].strip()
        if header == "WEBVTT" or header.startswith("WEBVTT ") or header.startswith("WEBVTT\t"):
            is_vtt = True
            pos += 1
            while pos < len(lines) and lines[pos].strip():
                pos += 1
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines[pos:]:
        if line.strip():
            current.append(line.rstrip())
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)

    cues: list[SubtitleCue] = []
    for block in blocks:
        if is_vtt and _is_vtt_skip_block(block[0].strip()):
            continue
        timing_at = None
        for i, line in enumerate(block[:2]):
            if "-->" in line:
                timing_at = i
                break
        if timing_at is None:
            raise SubtitleSyncError(f"subtitle block {len(cues) + 1}: missing timing line")
        if timing_at == 1:
            ident = block[0].strip()
            if not is_vtt and not _INDEX_RE.match(ident):
                raise SubtitleSyncError(f"subtitle block {len(cues) + 1}: invalid index line")
        match = _TIMING_RE.match(block[timing_at])
        if match is None:
            raise SubtitleSyncError(f"subtitle block {len(cues) + 1}: malformed timing line")
        s_h, s_m, s_s, s_sep, s_ms, e_h, e_m, e_s, e_sep, e_ms, settings = match.groups()
        if not is_vtt and (s_h is None or e_h is None):
            raise SubtitleSyncError(f"subtitle block {len(cues) + 1}: SRT timing needs hours")
        if settings and not is_vtt and s_sep == "," and e_sep == ",":
            raise SubtitleSyncError(f"subtitle block {len(cues) + 1}: unexpected text after timing")
        try:
            start = _to_ms(s_h, s_m, s_s, s_ms)
            end = _to_ms(e_h, e_m, e_s, e_ms)
        except SubtitleSyncError as exc:
            raise SubtitleSyncError(f"subtitle block {len(cues) + 1}: {exc}") from exc
        if end <= start:
            raise SubtitleSyncError(f"subtitle block {len(cues) + 1}: end must be after start")
        cue_text = "\n".join(block[timing_at + 1:]).strip("\n")
        if not cue_text.strip():
            raise SubtitleSyncError(f"subtitle block {len(cues) + 1}: empty cue text")
        cues.append(SubtitleCue(len(cues) + 1, start, end, cue_text))
    return cues


def _detect_format(text: str) -> str:
    body = _normalize(text).lstrip()
    if body.startswith("WEBVTT"):
        return "vtt"
    for line in body.split("\n"):
        if "-->" in line:
            match = _TIMING_RE.match(line)
            if match is not None and match.group(4) == ".":
                return "vtt"
            return "srt"
    return "srt"


def _coerce_input(cues_or_text: object) -> tuple[list[SubtitleCue], str]:
    if isinstance(cues_or_text, str):
        return parse_subtitles(cues_or_text), _detect_format(cues_or_text)
    return _check_cues(cues_or_text), "cues"


# --------------------------------------------------------------------------- operations


def shift_subtitles(
    cues_or_text: str | Iterable[SubtitleCue],
    *,
    offset_ms: int = 0,
    speed_factor: float = 1.0,
    min_duration_ms: int = 100,
) -> SubtitleSyncResult:
    """Shift and/or speed-scale every cue; clamp negative starts to 0.

    Accepts SRT / WebVTT text or an iterable of SubtitleCue. Returns a
    SubtitleSyncResult whose cues are re-numbered from 1 in input order.
    """
    offset = _check_number(offset_ms, "offset_ms")
    speed = _check_speed(speed_factor)
    min_dur = _check_int(min_duration_ms, "min_duration_ms", minimum=1)
    cues, source_format = _coerce_input(cues_or_text)

    out: list[SubtitleCue] = []
    shifted = 0
    clamped = 0
    for pos, cue in enumerate(cues, start=1):
        start = _round_half_up(cue.start_ms * speed + offset)
        end = _round_half_up(cue.end_ms * speed + offset)
        was_clamped = False
        if end <= 0:
            start, end = 0, min_dur
            was_clamped = True
        elif start < 0:
            start = 0
            was_clamped = True
        if end - start < min_dur:
            end = start + min_dur
        if was_clamped:
            clamped += 1
        if (start, end) != (cue.start_ms, cue.end_ms):
            shifted += 1
        out.append(SubtitleCue(pos, start, end, cue.text))
    return SubtitleSyncResult(tuple(out), shifted, clamped, 0, source_format)


def fix_cue_overlaps(
    cues: str | Iterable[SubtitleCue],
    *,
    min_gap_ms: int = 0,
    min_duration_ms: int = 100,
) -> SubtitleSyncResult:
    """Sort cues by start and resolve overlaps deterministically.

    Accepts SRT / WebVTT text or an iterable of SubtitleCue. Returned cues are
    sorted by start time and re-numbered from 1.
    """
    gap = _check_int(min_gap_ms, "min_gap_ms", minimum=0)
    min_dur = _check_int(min_duration_ms, "min_duration_ms", minimum=1)
    parsed, source_format = _coerce_input(cues)
    ordered = sorted(enumerate(parsed), key=lambda item: (item[1].start_ms, item[0]))
    work: list[list[Any]] = [[cue, (cue.start_ms, cue.end_ms)] for _, cue in ordered]

    for i in range(len(work) - 1):
        cur_start, cur_end = work[i][1]
        nxt_start, nxt_end = work[i + 1][1]
        limit = nxt_start - gap
        if cur_end <= limit:
            continue
        if limit - cur_start >= min_dur:
            work[i][1] = (cur_start, limit)
            continue
        if cur_end - cur_start < min_dur:
            cur_end = cur_start + min_dur
            work[i][1] = (cur_start, cur_end)
        new_start = cur_end + gap
        duration = max(nxt_end - nxt_start, min_dur)
        work[i + 1][1] = (new_start, new_start + duration)

    out: list[SubtitleCue] = []
    fixed = 0
    for pos, (cue, (start, end)) in enumerate(work, start=1):
        if (start, end) != (cue.start_ms, cue.end_ms):
            fixed += 1
        out.append(SubtitleCue(pos, start, end, cue.text))
    return SubtitleSyncResult(tuple(out), 0, 0, fixed, source_format)


# --------------------------------------------------------------------------- formatting


def _format_time(ms: int, sep: str) -> str:
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{sep}{millis:03d}"


def _format(cues: object, sep: str) -> list[str]:
    checked = _check_cues(cues)
    blocks = []
    for pos, cue in enumerate(checked, start=1):
        blocks.append(
            f"{pos}\n{_format_time(cue.start_ms, sep)} --> {_format_time(cue.end_ms, sep)}\n{cue.text.strip()}\n"
        )
    return blocks


def format_srt(cues: Iterable[SubtitleCue]) -> str:
    """Render cues as sequential 1-based SRT with 'HH:MM:SS,mmm' timecodes."""
    blocks = _format(cues, ",")
    return "\n".join(blocks)


def format_vtt(cues: Iterable[SubtitleCue]) -> str:
    """Render cues as WebVTT with a 'WEBVTT' header and 'HH:MM:SS.mmm' timecodes."""
    blocks = _format(cues, ".")
    return "WEBVTT\n\n" + "\n".join(blocks)
