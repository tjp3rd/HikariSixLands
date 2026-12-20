"""Deterministic chapter marker track contract and FFMETADATA1 / YouTube timestamp exporters.

A ChapterTrack is an ordered, gap-free list of ChapterMarker entries covering the timeline from
0 to duration_s. Each marker has a non-empty single-line title and a start_s; its end_s is the
next marker's start (or duration_s for the last marker).

Exports:
- export_ffmetadata_chapters writes an FFmpeg ';FFMETADATA1' document with one [CHAPTER] block
  per marker (TIMEBASE=1/1000, integer millisecond START/END).
- export_youtube_chapters writes one 'M:SS Title' (or 'H:MM:SS Title') line per marker.

Times are quantised to whole milliseconds with round-half-up, so output is identical across runs
and platforms. YouTube export enforces the platform chapter rules (first chapter at 0:00, at least
three chapters, every chapter at least 10 seconds).

Standard library only; offline, deterministic, and free of network access.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any, Iterable, Mapping

CHAPTER_TRACK_VERSION = "1.0"
YOUTUBE_MIN_CHAPTERS = 3
YOUTUBE_MIN_CHAPTER_S = 10.0
_MS = 1000

__all__ = [
    "ChapterMarker",
    "ChapterTrack",
    "build_chapter_track",
    "validate_chapter_track",
    "export_ffmetadata_chapters",
    "export_youtube_chapters",
]


class ChapterTrackError(ValueError):
    """Raised when chapter input is invalid or a track cannot be exported."""


@dataclass(frozen=True)
class ChapterMarker:
    """One chapter: a title and its start/end time in seconds."""

    title: str
    start_s: float
    end_s: float

    def to_dict(self) -> dict[str, Any]:
        return {"end_s": self.end_s, "start_s": self.start_s, "title": self.title}


@dataclass(frozen=True)
class ChapterTrack:
    """Ordered chapter markers covering the whole timeline."""

    markers: tuple[ChapterMarker, ...]
    duration_s: float
    track_id: str = "chapters"

    def to_dict(self) -> dict[str, Any]:
        return {
            "chapters": [m.to_dict() for m in self.markers],
            "duration_s": self.duration_s,
            "track_id": self.track_id,
            "track_version": CHAPTER_TRACK_VERSION,
        }


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ChapterTrackError(f"{label} must be a number")
    out = float(value)
    if not math.isfinite(out):
        raise ChapterTrackError(f"{label} must be finite")
    return out


def _title(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ChapterTrackError(f"{label} must be a string")
    cleaned = " ".join(value.split())
    if not cleaned:
        raise ChapterTrackError(f"{label} must not be empty")
    return cleaned


def _to_ms(seconds: float) -> int:
    return int((Decimal(repr(seconds)) * _MS).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def build_chapter_track(
    chapters: Iterable[Mapping[str, Any] | ChapterMarker],
    duration_s: float,
    track_id: str = "chapters",
) -> ChapterTrack:
    """Build a validated, start-sorted ChapterTrack.

    Each item is a mapping with 'title' and 'start_s' (any 'end_s' is ignored and derived),
    or a ChapterMarker. The first chapter must start at 0. Items are sorted by start time
    (ties keep input order, then fail the strictly-increasing check).
    Raises ChapterTrackError on invalid input.
    """
    duration = _number(duration_s, "duration_s")
    if duration <= 0:
        raise ChapterTrackError("duration_s must be positive")
    tid = _title(track_id, "track_id")
    if isinstance(chapters, (str, bytes, Mapping)):
        raise ChapterTrackError("chapters must be an iterable of chapter mappings")
    try:
        items = list(chapters)
    except TypeError as exc:
        raise ChapterTrackError("chapters must be an iterable of chapter mappings") from exc
    parsed: list[tuple[float, int, str]] = []
    for idx, item in enumerate(items):
        if isinstance(item, ChapterMarker):
            title: Any = item.title
            start: Any = item.start_s
        elif isinstance(item, Mapping):
            if "title" not in item or "start_s" not in item:
                raise ChapterTrackError(f"chapter {idx}: needs 'title' and 'start_s'")
            title, start = item["title"], item["start_s"]
        else:
            raise ChapterTrackError(f"chapter {idx}: must be a mapping or ChapterMarker")
        t = _title(title, f"chapter {idx} title")
        s = _number(start, f"chapter {idx} start_s")
        if s < 0 or s >= duration:
            raise ChapterTrackError(f"chapter {idx}: start_s must be in [0, duration_s)")
        parsed.append((s, idx, t))
    if not parsed:
        raise ChapterTrackError("at least one chapter is required")
    parsed.sort(key=lambda p: (p[0], p[1]))
    starts_ms = [_to_ms(p[0]) for p in parsed]
    if starts_ms[0] != 0:
        raise ChapterTrackError("first chapter must start at 0")
    for i in range(1, len(starts_ms)):
        if starts_ms[i] <= starts_ms[i - 1]:
            raise ChapterTrackError(
                f"chapter starts must be strictly increasing (at {parsed[i][0]})"
            )
    end_ms = _to_ms(duration)
    if end_ms <= starts_ms[-1]:
        raise ChapterTrackError("duration_s must be after the last chapter start")
    markers = tuple(
        ChapterMarker(
            title=p[2],
            start_s=starts_ms[i] / _MS,
            end_s=(starts_ms[i + 1] if i + 1 < len(starts_ms) else end_ms) / _MS,
        )
        for i, p in enumerate(parsed)
    )
    track = ChapterTrack(markers=markers, duration_s=end_ms / _MS, track_id=tid)
    issues = validate_chapter_track(track)
    if issues:
        raise ChapterTrackError("; ".join(issues))
    return track


def _is_num(v: Any) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def validate_chapter_track(track: Any) -> list[str]:
    """Return a list of problems with track (empty list means valid). Never raises."""
    issues: list[str] = []
    if not isinstance(track, ChapterTrack):
        return ["track must be a ChapterTrack"]
    if not isinstance(track.track_id, str) or not track.track_id.strip():
        issues.append("track_id must be a non-empty string")
    dur = track.duration_s
    if not _is_num(dur) or dur <= 0:
        issues.append("duration_s must be a positive finite number")
        return issues
    if not isinstance(track.markers, tuple) or not track.markers:
        issues.append("markers must be a non-empty tuple")
        return issues
    prev_end: float | None = None
    for i, m in enumerate(track.markers):
        if not isinstance(m, ChapterMarker):
            issues.append(f"marker {i}: must be a ChapterMarker")
            return issues
        if (
            not isinstance(m.title, str)
            or not m.title.strip()
            or m.title != " ".join(m.title.split())
        ):
            issues.append(f"marker {i}: title must be a non-empty single-line string")
        if not _is_num(m.start_s) or not _is_num(m.end_s):
            issues.append(f"marker {i}: start_s and end_s must be finite numbers")
            continue
        if m.end_s <= m.start_s:
            issues.append(f"marker {i}: end_s must be after start_s")
        if i == 0 and _to_ms(m.start_s) != 0:
            issues.append("first chapter must start at 0")
        if prev_end is not None and _to_ms(m.start_s) != _to_ms(prev_end):
            issues.append(f"marker {i}: must start where the previous chapter ends")
        prev_end = m.end_s
    last = track.markers[-1]
    if isinstance(last, ChapterMarker) and _is_num(last.end_s) and _to_ms(last.end_s) != _to_ms(dur):
        issues.append("last chapter must end at duration_s")
    return issues


def _require_valid(track: Any) -> ChapterTrack:
    issues = validate_chapter_track(track)
    if issues:
        raise ChapterTrackError("; ".join(issues))
    return track


def _ffmeta_escape(text: str) -> str:
    out: list[str] = []
    for ch in text:
        if ch in ("=", ";", "#", "\\"):
            out.append("\\")
        out.append(ch)
    return "".join(out)


def export_ffmetadata_chapters(track: ChapterTrack) -> str:
    """Render track as an FFmpeg ';FFMETADATA1' chapter metadata document."""
    t = _require_valid(track)
    lines = [";FFMETADATA1", "title=" + _ffmeta_escape(t.track_id)]
    for m in t.markers:
        lines.extend(
            [
                "",
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={_to_ms(m.start_s)}",
                f"END={_to_ms(m.end_s)}",
                "title=" + _ffmeta_escape(m.title),
            ]
        )
    return "\n".join(lines) + "\n"


def _youtube_timestamp(seconds: float, use_hours: bool) -> str:
    total = int(Decimal(repr(seconds)).quantize(Decimal(1), rounding=ROUND_FLOOR))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if use_hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{hours * 60 + minutes}:{secs:02d}"


def export_youtube_chapters(track: ChapterTrack, strict: bool = True) -> str:
    """Render track as YouTube description chapter lines.

    With strict=True (default) the platform rules are enforced: first chapter at 0:00, at
    least three chapters, and each chapter at least 10 seconds long.
    """
    t = _require_valid(track)
    if strict:
        problems: list[str] = []
        if len(t.markers) < YOUTUBE_MIN_CHAPTERS:
            problems.append(f"YouTube chapters need at least {YOUTUBE_MIN_CHAPTERS} chapters")
        for i, m in enumerate(t.markers):
            if m.end_s - m.start_s < YOUTUBE_MIN_CHAPTER_S:
                problems.append(f"chapter {i}: shorter than {YOUTUBE_MIN_CHAPTER_S:g} seconds")
        if problems:
            raise ChapterTrackError("; ".join(problems))
    use_hours = t.duration_s >= 3600
    lines = [f"{_youtube_timestamp(m.start_s, use_hours)} {m.title}" for m in t.markers]
    return "\n".join(lines) + "\n"
