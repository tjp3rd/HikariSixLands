"""post/timeline: sequence EDL and subtitle export, plus timeline contiguity checks.

Pure standard library, deterministic, no file or network access.

Sequence entry (a dict, one per clip on the timeline, in timeline order):
  - shot_id (str): clip identifier; also the default reel name.
  - reel (str, optional): explicit reel name; overrides shot_id.
  - record_in_s / record_out_s (number, optional): timeline position in seconds.
  - source_in_s (number, optional, default 0.0): in-point inside the source clip.
  - source_out_s (number, optional, default source_in_s + duration): out-point in the source.
  - duration_s (number, optional): clip length in seconds.
  At least one of (record_in_s and record_out_s) or duration_s must be present.
  When record positions are omitted, entries are laid end to end in list order,
  starting at 0.0 s.
  When the whole timeline omits record positions, validate_timeline_contiguous
  reports only per-entry problems (a list with no positions is contiguous by
  construction). Mixing positioned and unpositioned entries is an error.

Shot with beats (a dict, one per shot, in timeline order) for subtitles:
  - duration_s (number, required): shot length in seconds.
  - start_s (number, optional): shot start on the timeline in seconds; when omitted,
    shots are laid end to end starting at 0.0 s.
  - beats (list of dicts, optional):
      - dialogue (str): the spoken line. A beat is a dialogue beat only when this
        key holds a non-empty string; every other beat is skipped.
      - start_s / end_s (number, optional): beat timing relative to the shot start.
        When omitted, the beat spans the whole shot.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

__all__ = [
    "TimelineError",
    "export_cmx3600_edl",
    "export_srt_subtitles",
    "validate_timeline_contiguous",
]

# Tolerance for comparing timeline positions given in seconds (1 microsecond).
_EPS_S = 1e-6

_REEL_MAX_LEN = 8
_REEL_FALLBACK = "AX"
_REEL_ALLOWED = re.compile(r"[^A-Z0-9_]")


class TimelineError(ValueError):
    """Raised when timeline input cannot be exported."""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _label(index: int, entry: Any) -> str:
    if isinstance(entry, dict):
        shot_id = entry.get("shot_id")
        if isinstance(shot_id, str) and shot_id:
            return f"entry {index + 1} ({shot_id})"
    return f"entry {index + 1}"


def _reel_name(entry: dict[str, Any], index: int) -> str:
    raw = entry.get("reel")
    if not (isinstance(raw, str) and raw.strip()):
        raw = entry.get("shot_id")
    if not (isinstance(raw, str) and raw.strip()):
        return f"R{index + 1:03d}" if index + 1 < 10000 else _REEL_FALLBACK
    cleaned = _REEL_ALLOWED.sub("_", raw.strip().upper())
    cleaned = cleaned[:_REEL_MAX_LEN]
    return cleaned or _REEL_FALLBACK


def _nominal_fps(fps: float) -> int:
    if not _is_number(fps) or fps <= 0:
        raise TimelineError(f"fps must be a positive finite number, got {fps!r}")
    nominal = int(math.floor(fps + 0.5))
    if nominal < 1:
        raise TimelineError(f"fps must round to at least 1 frame per second, got {fps!r}")
    return nominal


def _seconds_to_frames(seconds: float, fps: float) -> int:
    return int(math.floor(seconds * fps + 0.5))


def _timecode(frames: int, nominal: int) -> str:
    if frames < 0:
        raise TimelineError(f"negative timecode frame count: {frames}")
    ff = frames % nominal
    total_s = frames // nominal
    ss = total_s % 60
    mm = (total_s // 60) % 60
    hh = total_s // 3600
    if hh > 99:
        raise TimelineError(f"timecode exceeds 99 hours: {frames} frames")
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def _has_record(entry: dict[str, Any]) -> bool:
    return "record_in_s" in entry or "record_out_s" in entry


def _entry_problems(index: int, entry: Any) -> list[str]:
    """Per-entry structural problems (missing keys, bad types, bad durations)."""
    name = _label(index, entry)
    if not isinstance(entry, dict):
        return [f"{name}: expected a dict, got {type(entry).__name__}"]
    problems: list[str] = []
    if not (isinstance(entry.get("shot_id"), str) and entry["shot_id"]) and not (
        isinstance(entry.get("reel"), str) and entry["reel"].strip()
    ):
        problems.append(f"{name}: missing required key 'shot_id' (or 'reel')")

    has_in = "record_in_s" in entry
    has_out = "record_out_s" in entry
    has_dur = "duration_s" in entry
    if has_in != has_out:
        missing = "record_out_s" if has_in else "record_in_s"
        problems.append(f"{name}: missing required key '{missing}'")
    if not (has_in and has_out) and not has_dur:
        problems.append(
            f"{name}: missing required keys: need 'record_in_s' and 'record_out_s', or 'duration_s'"
        )

    for key in ("record_in_s", "record_out_s", "source_in_s", "source_out_s", "duration_s"):
        if key in entry and not _is_number(entry[key]):
            problems.append(f"{name}: '{key}' must be a finite number, got {entry[key]!r}")

    if has_in and has_out and _is_number(entry["record_in_s"]) and _is_number(entry["record_out_s"]):
        rec_in = float(entry["record_in_s"])
        rec_out = float(entry["record_out_s"])
        if rec_in < 0:
            problems.append(f"{name}: negative 'record_in_s' ({rec_in})")
        if rec_out - rec_in <= _EPS_S:
            if rec_out - rec_in < 0:
                problems.append(f"{name}: negative duration ({rec_out - rec_in} s)")
            else:
                problems.append(f"{name}: zero duration")
        if has_dur and _is_number(entry["duration_s"]):
            dur = float(entry["duration_s"])
            if abs(dur - (rec_out - rec_in)) > _EPS_S:
                problems.append(
                    f"{name}: 'duration_s' ({dur}) disagrees with record_out_s - record_in_s"
                    f" ({rec_out - rec_in})"
                )
    if has_dur and _is_number(entry["duration_s"]) and not (has_in and has_out):
        dur = float(entry["duration_s"])
        if dur < 0:
            problems.append(f"{name}: negative duration ({dur} s)")
        elif dur <= _EPS_S:
            problems.append(f"{name}: zero duration")

    src_in = entry.get("source_in_s", 0.0)
    if _is_number(src_in) and float(src_in) < 0:
        problems.append(f"{name}: negative 'source_in_s' ({float(src_in)})")
    if "source_out_s" in entry and _is_number(entry["source_out_s"]) and _is_number(src_in):
        if float(entry["source_out_s"]) - float(src_in) <= _EPS_S:
            problems.append(f"{name}: 'source_out_s' must be after 'source_in_s'")
    return problems


def _resolve_positions(entries: Sequence[dict[str, Any]]) -> list[tuple[float, float]]:
    """Return (record_in_s, record_out_s) per entry; lay unpositioned entries end to end."""
    positions: list[tuple[float, float]] = []
    cursor = 0.0
    for entry in entries:
        if "record_in_s" in entry and "record_out_s" in entry:
            rec_in = float(entry["record_in_s"])
            rec_out = float(entry["record_out_s"])
        else:
            rec_in = cursor
            rec_out = cursor + float(entry["duration_s"])
        positions.append((rec_in, rec_out))
        cursor = rec_out
    return positions


def validate_timeline_contiguous(sequence_entries: Sequence[dict[str, Any]]) -> list[str]:
    """Return timeline errors; an empty list means the timeline is valid and contiguous.

    Catches missing required keys, non-dict or non-numeric values, negative or zero
    durations, mixed positioned/unpositioned entries, and gaps or overlaps between
    consecutive entries (checked in list order).
    """
    if isinstance(sequence_entries, (str, bytes)) or not isinstance(sequence_entries, Sequence):
        return ["sequence_entries: expected a list of entry dicts"]
    errors: list[str] = []
    for index, entry in enumerate(sequence_entries):
        errors.extend(_entry_problems(index, entry))
    if errors:
        return errors
    if not sequence_entries:
        return []

    positioned = [_has_record(e) for e in sequence_entries]
    if any(positioned) and not all(positioned):
        for index, flag in enumerate(positioned):
            if not flag:
                errors.append(
                    f"{_label(index, sequence_entries[index])}: missing 'record_in_s' and"
                    " 'record_out_s' (other entries give record positions)"
                )
        return errors
    if not any(positioned):
        return []

    positions = _resolve_positions(sequence_entries)
    for index in range(1, len(positions)):
        prev_out = positions[index - 1][1]
        cur_in = positions[index][0]
        name = _label(index, sequence_entries[index])
        prev_name = _label(index - 1, sequence_entries[index - 1])
        delta = cur_in - prev_out
        if delta > _EPS_S:
            errors.append(f"{name}: gap of {delta:.6f} s after {prev_name}")
        elif delta < -_EPS_S:
            errors.append(f"{name}: overlap of {-delta:.6f} s with {prev_name}")
    return errors


def _clean_title(title: str) -> str:
    if not isinstance(title, str):
        raise TimelineError(f"title must be a string, got {type(title).__name__}")
    cleaned = " ".join(title.split())
    return cleaned or "ANIMEPIPE_SEQ"


def export_cmx3600_edl(
    sequence_entries: Sequence[dict[str, Any]],
    fps: float,
    title: str = "ANIMEPIPE_SEQ",
) -> str:
    """Export a CMX 3600 EDL (non-drop frame, video cuts only).

    Raises TimelineError when fps is invalid or the timeline fails
    validate_timeline_contiguous. Record out-points are exclusive, as in CMX 3600.
    Fractional rates such as 23.976 or 29.97 count frames at the rounded nominal
    rate (24 or 30) because non-drop-frame timecode is used.
    """
    nominal = _nominal_fps(fps)
    problems = validate_timeline_contiguous(sequence_entries)
    if problems:
        raise TimelineError("invalid timeline: " + "; ".join(problems))
    if len(sequence_entries) > 999:
        raise TimelineError("CMX 3600 supports at most 999 events with 3-digit event numbers")

    lines = [f"TITLE: {_clean_title(title)}", "FCM: NON-DROP FRAME", ""]
    positions = _resolve_positions(sequence_entries)
    for index, (entry, (rec_in, rec_out)) in enumerate(zip(sequence_entries, positions, strict=True)):
        src_in = float(entry.get("source_in_s", 0.0))
        if "source_out_s" in entry:
            src_out = float(entry["source_out_s"])
        else:
            src_out = src_in + (rec_out - rec_in)
        src_in_f = _seconds_to_frames(src_in, fps)
        src_out_f = _seconds_to_frames(src_out, fps)
        rec_in_f = _seconds_to_frames(rec_in, fps)
        rec_out_f = _seconds_to_frames(rec_out, fps)
        if src_out_f <= src_in_f or rec_out_f <= rec_in_f:
            raise TimelineError(
                f"{_label(index, entry)}: duration is shorter than one frame at {fps} fps"
            )
        reel = _reel_name(entry, index)
        lines.append(
            f"{index + 1:03d}  {reel:<8} V     C        "
            f"{_timecode(src_in_f, nominal)} {_timecode(src_out_f, nominal)} "
            f"{_timecode(rec_in_f, nominal)} {_timecode(rec_out_f, nominal)}"
        )
        shot_id = entry.get("shot_id")
        if isinstance(shot_id, str) and shot_id:
            lines.append(f"* FROM CLIP NAME: {' '.join(shot_id.split())}")
    return "\n".join(lines) + "\n"


def _srt_time(seconds: float) -> str:
    total_ms = int(math.floor(seconds * 1000.0 + 0.5))
    if total_ms < 0:
        raise TimelineError(f"negative subtitle time: {seconds}")
    ms = total_ms % 1000
    total_s = total_ms // 1000
    ss = total_s % 60
    mm = (total_s // 60) % 60
    hh = total_s // 3600
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def _dialogue_text(beat: dict[str, Any]) -> str | None:
    value = beat.get("dialogue")
    if isinstance(value, str) and value.strip():
        return value.strip().replace("\r\n", "\n").replace("\r", "\n")
    return None


def export_srt_subtitles(shots_with_beats: Sequence[dict[str, Any]]) -> str:
    """Export dialogue beats across sequential shots as SubRip (.srt) cues.

    Beats without a non-empty 'dialogue' string are skipped. Cue numbers start at 1
    and increase by one per emitted cue. Raises TimelineError on malformed shots or
    beats (missing/invalid duration, invalid beat timing, beat outside its shot).
    Returns an empty string when no dialogue beats exist.
    """
    if isinstance(shots_with_beats, (str, bytes)) or not isinstance(shots_with_beats, Sequence):
        raise TimelineError("shots_with_beats: expected a list of shot dicts")

    cues: list[tuple[float, float, str]] = []
    cursor = 0.0
    for s_index, shot in enumerate(shots_with_beats):
        s_name = f"shot {s_index + 1}"
        if not isinstance(shot, dict):
            raise TimelineError(f"{s_name}: expected a dict, got {type(shot).__name__}")
        if isinstance(shot.get("shot_id"), str) and shot["shot_id"]:
            s_name = f"shot {s_index + 1} ({shot['shot_id']})"
        if "duration_s" not in shot:
            raise TimelineError(f"{s_name}: missing required key 'duration_s'")
        if not _is_number(shot["duration_s"]) or float(shot["duration_s"]) <= 0:
            raise TimelineError(f"{s_name}: 'duration_s' must be a positive number")
        duration = float(shot["duration_s"])
        if "start_s" in shot:
            if not _is_number(shot["start_s"]) or float(shot["start_s"]) < 0:
                raise TimelineError(f"{s_name}: 'start_s' must be a non-negative number")
            shot_start = float(shot["start_s"])
        else:
            shot_start = cursor
        cursor = shot_start + duration

        beats = shot.get("beats", [])
        if beats is None:
            beats = []
        if not isinstance(beats, list):
            raise TimelineError(f"{s_name}: 'beats' must be a list")
        for b_index, beat in enumerate(beats):
            b_name = f"{s_name} beat {b_index + 1}"
            if not isinstance(beat, dict):
                raise TimelineError(f"{b_name}: expected a dict, got {type(beat).__name__}")
            text = _dialogue_text(beat)
            if text is None:
                continue
            has_start = "start_s" in beat
            has_end = "end_s" in beat
            if has_start != has_end:
                missing = "end_s" if has_start else "start_s"
                raise TimelineError(f"{b_name}: missing '{missing}'")
            if has_start:
                if not _is_number(beat["start_s"]) or not _is_number(beat["end_s"]):
                    raise TimelineError(f"{b_name}: 'start_s' and 'end_s' must be finite numbers")
                rel_start = float(beat["start_s"])
                rel_end = float(beat["end_s"])
            else:
                rel_start, rel_end = 0.0, duration
            if rel_start < -_EPS_S:
                raise TimelineError(f"{b_name}: negative 'start_s' ({rel_start})")
            if rel_end - rel_start <= _EPS_S:
                raise TimelineError(f"{b_name}: dialogue beat has zero or negative duration")
            if rel_end > duration + _EPS_S:
                raise TimelineError(
                    f"{b_name}: 'end_s' ({rel_end}) is past the shot duration ({duration})"
                )
            cues.append((shot_start + max(rel_start, 0.0), shot_start + min(rel_end, duration), text))

    blocks = []
    for number, (start, end, text) in enumerate(cues, start=1):
        start_tc = _srt_time(start)
        end_tc = _srt_time(end)
        if start_tc == end_tc:
            raise TimelineError(f"subtitle cue {number} is shorter than one millisecond")
        blocks.append(f"{number}\n{start_tc} --> {end_tc}\n{text}\n\n")
    return "".join(blocks)
