"""post/edl_export: CMX 3600 EDL and clean-room OpenTimelineIO JSON sequence export.

Pure standard library, deterministic, offline. Reads the same sequence entry dicts
as post/timeline.py (shot_id, reel, record_in_s / record_out_s or duration_s,
source_in_s, source_out_s) and adds optional per-entry fields:

  - transition (str or dict, optional): the transition INTO this entry from the
    previous entry. A string is "cut" or "dissolve" ("dissolve" needs a length, so
    use the dict form). A dict holds:
      - type (str): "cut" or "dissolve" (aliases "d" and "cross_dissolve").
      - duration_frames (int) or duration_s (number): dissolve length.
    The first entry cannot have a dissolve.
  - media_path (str, optional): portable relative media path for OTIO (aliases
    "source_path", "clip_path", "path", "file"). Absolute paths, drive letters,
    "~" paths, backslashes and ".." segments are rejected. When omitted, the
    target is "<shot_id>.mp4" (or "<reel>.mp4").

Dissolves are centred on the cut point between two entries. Each side must have at
least half of the dissolve length available as source handle. The incoming side is
checked against the incoming cut's source in-point; the outgoing side is checked
when the previous entry gives "source_available_frames". Otherwise the outgoing
handle check is left to the editing application.

EDL record times follow the post/timeline.py convention: entries keep their record
positions and out-points are exclusive. The dissolve is written as the two-line
CMX 3600 form: an outgoing line with transition "C" followed by an incoming line
with transition "D" and the dissolve length in frames.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from animepipe.post.timeline import (
    TimelineError,
    _reel_name,
    _resolve_positions,
    validate_timeline_contiguous,
)

__all__ = [
    "DEFAULT_FPS",
    "Cut",
    "EdlExportError",
    "Transition",
    "duration_frames",
    "export_cmx3600_edl",
    "export_otio_json",
    "format_timecode",
    "frames_to_seconds",
    "seconds_to_frames",
    "timecode_to_frames",
]

DEFAULT_FPS = 24
DEFAULT_TITLE = "ANIMEPIPE_SEQ"
DEFAULT_MEDIA_SUFFIX = ".mp4"

_EPS_S = 1e-6
_TIMECODE_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2}):(\d{2})$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_DISSOLVE_ALIASES = {"dissolve": "dissolve", "d": "dissolve", "cross_dissolve": "dissolve"}
_CUT_ALIASES = {"cut": "cut", "c": "cut"}
_MEDIA_KEYS = ("media_path", "source_path", "clip_path", "path", "file")


class EdlExportError(ValueError):
    """Raised when cuts cannot be exported to an EDL or OTIO timeline."""


# --------------------------------------------------------------------------- frame math


def _check_fps(fps: float) -> None:
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not math.isfinite(fps):
        raise EdlExportError(f"fps must be a positive finite number, got {fps!r}")
    if fps <= 0:
        raise EdlExportError(f"fps must be a positive finite number, got {fps!r}")


def _fps_fraction(fps: float) -> Fraction:
    _check_fps(fps)
    return Fraction(fps).limit_denominator(100000)


def _nominal_fps(fps: float) -> int:
    """Frames counted per timecode second (23.976 -> 24, 29.97 -> 30)."""
    _check_fps(fps)
    nominal = int(math.floor(fps + 0.5))
    if nominal < 1:
        raise EdlExportError(f"fps must round to at least 1 frame per second, got {fps!r}")
    return nominal


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def seconds_to_frames(seconds: float, fps: float = DEFAULT_FPS) -> int:
    """Convert seconds to a frame count, rounding half away from zero.

    Uses the same float rounding as post/timeline.py (floor(x + 0.5)), so both
    exporters agree on every frame boundary.
    """
    if not _is_number(seconds):
        raise EdlExportError(f"seconds must be a finite number, got {seconds!r}")
    _check_fps(fps)
    return int(math.floor(seconds * fps + 0.5))


def frames_to_seconds(frames: int, fps: float = DEFAULT_FPS) -> float:
    """Convert a frame count to seconds."""
    if isinstance(frames, bool) or not isinstance(frames, int):
        raise EdlExportError(f"frames must be an integer, got {frames!r}")
    return float(Fraction(frames) / _fps_fraction(fps))


def duration_frames(start_s: float, end_s: float, fps: float = DEFAULT_FPS) -> int:
    """Frame length between two positions in seconds (each rounded to a frame)."""
    return seconds_to_frames(end_s, fps) - seconds_to_frames(start_s, fps)


def format_timecode(frames: int, fps: float = DEFAULT_FPS) -> str:
    """Format a non-negative frame count as non-drop-frame SMPTE timecode HH:MM:SS:FF."""
    if isinstance(frames, bool) or not isinstance(frames, int):
        raise EdlExportError(f"frames must be an integer, got {frames!r}")
    if frames < 0:
        raise EdlExportError(f"negative timecode frame count: {frames}")
    nominal = _nominal_fps(fps)
    ff = frames % nominal
    total_s = frames // nominal
    hh = total_s // 3600
    if hh > 99:
        raise EdlExportError(f"timecode exceeds 99 hours: {frames} frames")
    mm = (total_s // 60) % 60
    ss = total_s % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def timecode_to_frames(timecode: str, fps: float = DEFAULT_FPS) -> int:
    """Parse a non-drop-frame timecode HH:MM:SS:FF into a frame count."""
    if not isinstance(timecode, str):
        raise EdlExportError(f"timecode must be a string, got {timecode!r}")
    match = _TIMECODE_RE.match(timecode)
    if not match:
        raise EdlExportError(f"timecode must look like HH:MM:SS:FF, got {timecode!r}")
    nominal = _nominal_fps(fps)
    hh, mm, ss, ff = (int(part) for part in match.groups())
    if mm > 59 or ss > 59:
        raise EdlExportError(f"timecode minutes and seconds must be below 60, got {timecode!r}")
    if ff >= nominal:
        raise EdlExportError(f"timecode frames must be below {nominal}, got {timecode!r}")
    return ((hh * 60 + mm) * 60 + ss) * nominal + ff


# --------------------------------------------------------------------------- cut model


@dataclass(frozen=True)
class Transition:
    """Transition into a cut: kind is "cut" or "dissolve"; frames is the dissolve length."""

    kind: str = "cut"
    frames: int = 0


@dataclass(frozen=True)
class Cut:
    """One normalized clip on the timeline, in frames."""

    index: int
    shot_id: str
    reel: str
    clip_name: str
    media_path: str
    source_in: int
    source_out: int
    record_in: int
    record_out: int
    transition: Transition

    @property
    def duration(self) -> int:
        return self.record_out - self.record_in


def _label(index: int, entry: Any) -> str:
    if isinstance(entry, Mapping):
        shot_id = entry.get("shot_id")
        if isinstance(shot_id, str) and shot_id:
            return f"cut {index + 1} ({shot_id})"
    return f"cut {index + 1}"


def _clean_text(value: str) -> str:
    return " ".join(value.split())


def _portable_media_path(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise EdlExportError(f"{label}: media path must be a non-empty string, got {raw!r}")
    path = raw.strip()
    if "\\" in path:
        raise EdlExportError(f"{label}: media path must use '/' separators, got {raw!r}")
    if path.startswith("/") or _DRIVE_RE.match(path) or path.startswith("~"):
        raise EdlExportError(f"{label}: media path must be relative, got {raw!r}")
    if "://" in path:
        raise EdlExportError(f"{label}: media path must be a relative path, not a URL, got {raw!r}")
    parts = path.split("/")
    if ".." in parts:
        raise EdlExportError(f"{label}: media path must not contain '..', got {raw!r}")
    cleaned = "/".join(part for part in parts if part not in ("", "."))
    if not cleaned:
        raise EdlExportError(f"{label}: media path is empty after cleaning, got {raw!r}")
    return cleaned


def _default_media_path(entry: Mapping[str, Any], reel: str) -> str:
    shot_id = entry.get("shot_id")
    stem = shot_id.strip() if isinstance(shot_id, str) and shot_id.strip() else reel
    stem = stem.replace("\\", "_").replace("/", "_")
    if stem in (".", ".."):
        stem = reel
    return _portable_media_path(stem + DEFAULT_MEDIA_SUFFIX, "default media path")


def _transition_frames(spec: Mapping[str, Any], fps: float, label: str) -> int:
    has_frames = "duration_frames" in spec
    has_seconds = "duration_s" in spec
    if has_frames == has_seconds:
        raise EdlExportError(
            f"{label}: dissolve needs exactly one of 'duration_frames' or 'duration_s'"
        )
    if has_frames:
        value = spec["duration_frames"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise EdlExportError(f"{label}: 'duration_frames' must be an integer, got {value!r}")
        frames = value
    else:
        value = spec["duration_s"]
        if not _is_number(value):
            raise EdlExportError(f"{label}: 'duration_s' must be a finite number, got {value!r}")
        frames = seconds_to_frames(value, fps)
    if frames < 1:
        raise EdlExportError(f"{label}: dissolve length must be at least 1 frame, got {frames}")
    return frames


def _parse_transition(raw: Any, fps: float, label: str) -> Transition:
    if raw is None:
        return Transition()
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in _CUT_ALIASES:
            return Transition()
        if key in _DISSOLVE_ALIASES:
            raise EdlExportError(
                f"{label}: dissolve needs a length; use {{'type': 'dissolve', 'duration_frames': N}}"
            )
        raise EdlExportError(f"{label}: unknown transition {raw!r}")
    if isinstance(raw, Mapping):
        kind_raw = raw.get("type", "cut")
        if not isinstance(kind_raw, str):
            raise EdlExportError(f"{label}: transition 'type' must be a string, got {kind_raw!r}")
        key = kind_raw.strip().lower()
        if key in _CUT_ALIASES:
            return Transition()
        if key in _DISSOLVE_ALIASES:
            return Transition("dissolve", _transition_frames(raw, fps, label))
        raise EdlExportError(f"{label}: unknown transition type {kind_raw!r}")
    raise EdlExportError(f"{label}: transition must be a string or dict, got {type(raw).__name__}")


def _normalize(cuts: Sequence[Mapping[str, Any]], fps: float) -> list[Cut]:
    _check_fps(fps)
    if isinstance(cuts, (str, bytes)) or not isinstance(cuts, Sequence):
        raise EdlExportError("cuts: expected a list of cut dicts")
    entries = list(cuts)
    try:
        problems = validate_timeline_contiguous(entries)
    except (TypeError, AttributeError) as exc:
        raise EdlExportError(f"cuts: invalid input ({exc})") from exc
    if problems:
        raise EdlExportError("invalid cuts: " + "; ".join(problems))

    positions = _resolve_positions(entries)
    result: list[Cut] = []
    for index, (entry, (rec_in_s, rec_out_s)) in enumerate(zip(entries, positions, strict=True)):
        label = _label(index, entry)
        if not isinstance(entry, Mapping):
            raise EdlExportError(f"{label}: expected a dict, got {type(entry).__name__}")
        src_in_s = float(entry.get("source_in_s", 0.0))
        if "source_out_s" in entry:
            src_out_s = float(entry["source_out_s"])
        else:
            src_out_s = src_in_s + (rec_out_s - rec_in_s)

        src_in = seconds_to_frames(src_in_s, fps)
        src_out = seconds_to_frames(src_out_s, fps)
        rec_in = seconds_to_frames(rec_in_s, fps)
        rec_out = seconds_to_frames(rec_out_s, fps)
        if src_out <= src_in or rec_out <= rec_in:
            raise EdlExportError(f"{label}: duration is shorter than one frame at {fps} fps")
        if (src_out - src_in) != (rec_out - rec_in):
            raise EdlExportError(
                f"{label}: source length ({src_out - src_in} frames) differs from record length"
                f" ({rec_out - rec_in} frames) after rounding to frames; retimes are not supported"
            )

        try:
            reel = _reel_name(dict(entry), index)
        except TimelineError as exc:
            raise EdlExportError(f"{label}: {exc}") from exc

        shot_id = entry.get("shot_id")
        clip_name = _clean_text(shot_id) if isinstance(shot_id, str) and shot_id.strip() else reel

        media_raw = None
        for key in _MEDIA_KEYS:
            if key in entry and entry[key] is not None:
                media_raw = entry[key]
                break
        media_path = (
            _portable_media_path(media_raw, label)
            if media_raw is not None
            else _default_media_path(entry, reel)
        )

        transition = _parse_transition(entry.get("transition"), fps, label)
        if transition.kind == "dissolve":
            if index == 0:
                raise EdlExportError(f"{label}: the first cut cannot have a dissolve")
            prev = result[index - 1]
            if prev.transition.kind == "dissolve":
                prev_half_out = prev.transition.frames - prev.transition.frames // 2
            else:
                prev_half_out = 0
            half_in = transition.frames // 2
            half_out = transition.frames - half_in
            if half_in + prev_half_out > prev.duration:
                raise EdlExportError(
                    f"{label}: dissolve of {transition.frames} frames does not fit in the"
                    f" previous cut ({prev.duration} frames)"
                )
            if half_out > rec_out - rec_in:
                raise EdlExportError(
                    f"{label}: dissolve of {transition.frames} frames does not fit in this cut"
                    f" ({rec_out - rec_in} frames)"
                )
            if src_in < half_in:
                raise EdlExportError(
                    f"{label}: dissolve needs {half_in} frames of incoming handle but this"
                    f" cut starts at source frame {src_in}"
                )
            prev_available = entries[index - 1].get("source_available_frames")
            if prev_available is not None:
                if (
                    isinstance(prev_available, bool)
                    or not isinstance(prev_available, int)
                    or prev_available < 0
                ):
                    raise EdlExportError(
                        f"{_label(index - 1, entries[index - 1])}: 'source_available_frames'"
                        " must be a non-negative integer"
                    )
                if prev.source_out + half_out > prev_available:
                    raise EdlExportError(
                        f"{label}: dissolve needs {half_out} frames of outgoing handle beyond"
                        f" source frame {prev.source_out}, but only {prev_available} frames"
                        " are available"
                    )

        result.append(
            Cut(
                index=index,
                shot_id=shot_id if isinstance(shot_id, str) else "",
                reel=reel,
                clip_name=clip_name,
                media_path=media_path,
                source_in=src_in,
                source_out=src_out,
                record_in=rec_in,
                record_out=rec_out,
                transition=transition,
            )
        )
    return result


def _clean_title(title: Any, default: str, what: str) -> str:
    if title is None:
        return default
    if not isinstance(title, str):
        raise EdlExportError(f"{what} must be a string, got {type(title).__name__}")
    return _clean_text(title) or default


def _write_text(output_path: Any, text: str) -> None:
    if output_path is None:
        return
    if not isinstance(output_path, (str, os.PathLike)):
        raise EdlExportError(f"output_path must be a path, got {type(output_path).__name__}")
    path = Path(output_path)
    if path.parent and not path.parent.exists():
        raise EdlExportError(f"output directory does not exist: {path.parent}")
    path.write_text(text, encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------- CMX 3600


def _event_line(
    number: int,
    reel: str,
    transition: str,
    dissolve_frames: int | None,
    src_in: int,
    src_out: int,
    rec_in: int,
    rec_out: int,
    nominal: int,
) -> str:
    if dissolve_frames is None:
        field = f"{transition}        "
    else:
        if dissolve_frames > 999:
            raise EdlExportError("CMX 3600 dissolve length is limited to 999 frames")
        field = f"{transition}    {dissolve_frames:03d} "
    return (
        f"{number:03d}  {reel:<8} V     {field}"
        f"{format_timecode(src_in, nominal)} {format_timecode(src_out, nominal)} "
        f"{format_timecode(rec_in, nominal)} {format_timecode(rec_out, nominal)}"
    )


def export_cmx3600_edl(
    cuts: Sequence[Mapping[str, Any]],
    title: str = DEFAULT_TITLE,
    fps: float = DEFAULT_FPS,
    output_path: str | os.PathLike[str] | None = None,
) -> str:
    """Export cuts as CMX 3600 EDL text (non-drop frame, video track).

    Returns the EDL text and, when output_path is given, also writes it there.
    Raises EdlExportError on invalid input.
    """
    nominal = _nominal_fps(fps)
    clean_title = _clean_title(title, DEFAULT_TITLE, "title")
    items = _normalize(cuts, fps)
    if len(items) > 999:
        raise EdlExportError("CMX 3600 supports at most 999 events with 3-digit event numbers")

    lines = [f"TITLE: {clean_title}", "FCM: NON-DROP FRAME", ""]
    for item in items:
        number = item.index + 1
        trans = item.transition
        if trans.kind == "dissolve":
            prev = items[item.index - 1]
            half_in = trans.frames // 2
            half_out = trans.frames - half_in
            lines.append(
                _event_line(
                    number,
                    prev.reel,
                    "C",
                    None,
                    prev.source_out - half_in,
                    prev.source_out + half_out,
                    item.record_in - half_in,
                    item.record_in + half_out,
                    nominal,
                )
            )
            lines.append(f"* FROM CLIP NAME: {prev.clip_name}")
            lines.append(
                _event_line(
                    number,
                    item.reel,
                    "D",
                    trans.frames,
                    item.source_in - half_in,
                    item.source_out,
                    item.record_in - half_in,
                    item.record_out,
                    nominal,
                )
            )
        else:
            lines.append(
                _event_line(
                    number,
                    item.reel,
                    "C",
                    None,
                    item.source_in,
                    item.source_out,
                    item.record_in,
                    item.record_out,
                    nominal,
                )
            )
        lines.append(f"* FROM CLIP NAME: {item.clip_name}")
    text = "\n".join(lines) + "\n"
    _write_text(output_path, text)
    return text


# --------------------------------------------------------------------------- OTIO JSON


def _rational(frames: int, fps: float) -> dict[str, Any]:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": float(fps), "value": float(frames)}


def _time_range(start: int, length: int, fps: float) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "TimeRange.1",
        "duration": _rational(length, fps),
        "start_time": _rational(start, fps),
    }


def _otio_clip(item: Cut, fps: float) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "Clip.2",
        "metadata": {},
        "name": item.clip_name,
        "source_range": _time_range(item.source_in, item.duration, fps),
        "effects": [],
        "markers": [],
        "enabled": True,
        "media_references": {
            "DEFAULT_MEDIA": {
                "OTIO_SCHEMA": "ExternalReference.1",
                "metadata": {},
                "name": "",
                "available_range": None,
                "available_image_bounds": None,
                "target_url": item.media_path,
            }
        },
        "active_media_reference_key": "DEFAULT_MEDIA",
    }


def _otio_transition(item: Cut, fps: float) -> dict[str, Any]:
    half_in = item.transition.frames // 2
    half_out = item.transition.frames - half_in
    return {
        "OTIO_SCHEMA": "Transition.1",
        "metadata": {},
        "name": "",
        "transition_type": "SMPTE_Dissolve",
        "in_offset": _rational(half_in, fps),
        "out_offset": _rational(half_out, fps),
    }


def export_otio_json(
    cuts: Sequence[Mapping[str, Any]],
    name: str = DEFAULT_TITLE,
    fps: float = DEFAULT_FPS,
    output_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Export cuts as a clean-room OpenTimelineIO-compatible timeline dict.

    The dict has one video Track.1 inside a Stack.1. Dissolves become Transition.1
    items between clips. Media references use portable relative target_url values.
    When output_path is given, the timeline is also written as JSON (2-space indent,
    fixed key order, trailing newline). Raises EdlExportError on invalid input.
    """
    _check_fps(fps)
    clean_name = _clean_title(name, DEFAULT_TITLE, "name")
    items = _normalize(cuts, fps)

    children: list[dict[str, Any]] = []
    for item in items:
        if item.transition.kind == "dissolve":
            children.append(_otio_transition(item, fps))
        children.append(_otio_clip(item, fps))

    timeline: dict[str, Any] = {
        "OTIO_SCHEMA": "Timeline.1",
        "metadata": {},
        "name": clean_name,
        "global_start_time": None,
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "metadata": {},
            "name": "tracks",
            "source_range": None,
            "effects": [],
            "markers": [],
            "enabled": True,
            "children": [
                {
                    "OTIO_SCHEMA": "Track.1",
                    "metadata": {},
                    "name": "V1",
                    "source_range": None,
                    "effects": [],
                    "markers": [],
                    "enabled": True,
                    "children": children,
                    "kind": "Video",
                }
            ],
        },
    }
    if output_path is not None:
        _write_text(output_path, json.dumps(timeline, indent=2, ensure_ascii=True) + "\n")
    return timeline
