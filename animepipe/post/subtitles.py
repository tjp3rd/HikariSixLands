"""post/subtitles: dialogue cue extraction and SRT / ASS subtitle rendering.

Pure standard library, deterministic, offline. Files are written only by the
explicit write_srt() / write_ass() helpers.

Dialogue beat shape (the same shape used by post/timeline.export_srt_subtitles):
  - dialogue (str): the spoken line. A beat is a dialogue beat only when this
    key holds a non-empty string; every other beat is skipped.
  - start_s / end_s (number, optional): beat timing relative to the shot start.
    Both must be present or both absent. When absent, the beat spans the whole
    shot (the shot then needs a positive duration_s).
  - speaker (str, optional): speaker name, exported to the ASS Name field.
  - style (str, optional): ASS style name (default "Default").

Accepted inputs for extract_dialogue_cues():
  1. A ShotContract (dict with "shot_id" / "duration_s"), optionally carrying a
     "beats" list (as the QA sequence path attaches BeatSheet beats to it).
  2. A list of ShotContracts / shots with beats, in timeline order. A shot may
     carry "start_s" (its timeline start); otherwise shots are laid end to end.
     A list entry may also be a {"contract": ShotContract, "beats": [...]} pair.
  3. A BeatSheet (dict with "beat_sheet_id" and "beats"). Its beats name their
     shot through "shot_id" but carry no shot durations, so a BeatSheet is
     accepted only when it can be timed without guessing:
       - no dialogue beats -> no cues;
       - every dialogue beat timed and all dialogue beats belong to one shot ->
         timed relative to that shot, placed at shot_offset_sec;
       - otherwise -> SubtitleError (pass the BeatSheet with its ShotContracts).
  4. A BeatSheet together with its ShotContracts:
     {"beat_sheet": BeatSheet, "contracts": [ShotContract, ...]} ("shots" or
     "shot_contracts" are accepted aliases for "contracts"). Contracts are in
     timeline order. Beats are attached to the contract with the same shot_id
     unless that contract already carries its own "beats" list.
"""

from __future__ import annotations

import math
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "DialogueCue",
    "SubtitleError",
    "build_burnin_filter",
    "escape_ass_text",
    "extract_dialogue_cues",
    "render_ass",
    "render_srt",
    "write_ass",
    "write_srt",
]

_EPS_S = 1e-9
_ZWSP = "\u200b"
_DEFAULT_STYLE = "Default"
_ASS_FILTER_SUFFIXES = (".ass", ".ssa")


class SubtitleError(ValueError):
    """Raised when subtitle input is malformed or cannot be timed."""


@dataclass(frozen=True)
class DialogueCue:
    """One subtitle cue. Times are seconds on the output timeline."""

    index: int
    start_sec: float
    end_sec: float
    text: str
    speaker: str = ""
    style: str = _DEFAULT_STYLE


# --------------------------------------------------------------------------- validation


def _is_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _check_offset(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0:
        raise SubtitleError("shot_offset_sec must be a finite non-negative number")
    return float(value)


def _check_cues(cues: Iterable[DialogueCue]) -> list[DialogueCue]:
    if isinstance(cues, (str, bytes, Mapping)) or not isinstance(cues, Iterable):
        raise SubtitleError("cues: expected an iterable of DialogueCue")
    out: list[DialogueCue] = []
    for pos, cue in enumerate(cues, start=1):
        if not isinstance(cue, DialogueCue):
            raise SubtitleError(f"cue {pos}: expected a DialogueCue, got {type(cue).__name__}")
        if isinstance(cue.index, bool) or not isinstance(cue.index, int) or cue.index < 1:
            raise SubtitleError(f"cue {pos}: 'index' must be an integer >= 1")
        for name in ("start_sec", "end_sec"):
            if not _is_number(getattr(cue, name)):
                raise SubtitleError(f"cue {pos}: '{name}' must be a finite number")
        if cue.start_sec < 0:
            raise SubtitleError(f"cue {pos}: negative 'start_sec' ({cue.start_sec})")
        if cue.end_sec - cue.start_sec <= _EPS_S:
            raise SubtitleError(f"cue {pos}: 'end_sec' must be greater than 'start_sec'")
        if not isinstance(cue.text, str) or not cue.text.strip():
            raise SubtitleError(f"cue {pos}: 'text' must be a non-empty string")
        if not isinstance(cue.speaker, str):
            raise SubtitleError(f"cue {pos}: 'speaker' must be a string")
        if not isinstance(cue.style, str):
            raise SubtitleError(f"cue {pos}: 'style' must be a string")
        out.append(cue)
    return out


def _normalize_lines(text: str) -> str:
    return text.strip().replace("\r\n", "\n").replace("\r", "\n")


# --------------------------------------------------------------------------- extraction


def _dialogue_text(beat: Mapping[str, Any]) -> str | None:
    value = beat.get("dialogue")
    if isinstance(value, str) and value.strip():
        return _normalize_lines(value)
    return None


def _optional_str(beat: Mapping[str, Any], key: str, default: str, where: str) -> str:
    if key not in beat or beat[key] is None:
        return default
    value = beat[key]
    if not isinstance(value, str):
        raise SubtitleError(f"{where}: '{key}' must be a string")
    value = value.strip()
    return value if value else default


def _beat_timing(
    beat: Mapping[str, Any], duration: float | None, where: str
) -> tuple[float, float]:
    has_start = "start_s" in beat
    has_end = "end_s" in beat
    if has_start != has_end:
        missing = "end_s" if has_start else "start_s"
        raise SubtitleError(f"{where}: missing '{missing}'")
    if has_start:
        if not _is_number(beat["start_s"]) or not _is_number(beat["end_s"]):
            raise SubtitleError(f"{where}: 'start_s' and 'end_s' must be finite numbers")
        rel_start = float(beat["start_s"])
        rel_end = float(beat["end_s"])
    else:
        if duration is None:
            raise SubtitleError(
                f"{where}: untimed dialogue beat needs the shot 'duration_s'"
            )
        rel_start, rel_end = 0.0, duration
    if rel_start < -_EPS_S:
        raise SubtitleError(f"{where}: negative 'start_s' ({rel_start})")
    if rel_end - rel_start <= _EPS_S:
        raise SubtitleError(f"{where}: dialogue beat has zero or negative duration")
    if duration is not None and rel_end > duration + _EPS_S:
        raise SubtitleError(
            f"{where}: 'end_s' ({rel_end}) is past the shot duration ({duration})"
        )
    rel_start = max(rel_start, 0.0)
    if duration is not None:
        rel_end = min(rel_end, duration)
    return rel_start, rel_end


def _beats_list(value: object, where: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SubtitleError(f"{where}: 'beats' must be a list")
    return value


def _shot_duration(shot: Mapping[str, Any], where: str, required: bool) -> float | None:
    if "duration_s" not in shot:
        if required:
            raise SubtitleError(f"{where}: missing required key 'duration_s'")
        return None
    if not _is_number(shot["duration_s"]) or float(shot["duration_s"]) <= 0:
        raise SubtitleError(f"{where}: 'duration_s' must be a positive number")
    return float(shot["duration_s"])


def _unwrap_shot(entry: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(entry, Mapping):
        raise SubtitleError(f"{where}: expected a dict, got {type(entry).__name__}")
    if "contract" in entry and isinstance(entry["contract"], Mapping):
        shot = dict(entry["contract"])
        if "beats" in entry:
            shot["beats"] = entry["beats"]
        if "start_s" in entry and "start_s" not in shot:
            shot["start_s"] = entry["start_s"]
        return shot
    return entry


def _is_beat_sheet(doc: Mapping[str, Any]) -> bool:
    return "beat_sheet_id" in doc or (
        "beats" in doc and "shot_id" not in doc and "duration_s" not in doc
    )


def _shots_from_sequence(entries: Sequence[Any], offset: float) -> list[dict[str, Any]]:
    shots: list[dict[str, Any]] = []
    cursor = offset
    for i, raw in enumerate(entries):
        where = f"shot {i + 1}"
        shot = _unwrap_shot(raw, where)
        if isinstance(shot.get("shot_id"), str) and shot["shot_id"]:
            where = f"shot {i + 1} ({shot['shot_id']})"
        beats = _beats_list(shot.get("beats"), where)
        has_dialogue = any(
            isinstance(b, Mapping) and _dialogue_text(b) is not None for b in beats
        )
        duration = _shot_duration(shot, where, required=True)
        if "start_s" in shot:
            if not _is_number(shot["start_s"]) or float(shot["start_s"]) < 0:
                raise SubtitleError(f"{where}: 'start_s' must be a non-negative number")
            start = offset + float(shot["start_s"])
        else:
            start = cursor
        assert duration is not None
        cursor = start + float(duration)
        shots.append({"where": where, "start": start, "duration": duration,
                      "beats": beats, "has_dialogue": has_dialogue})
    return shots


def _shots_from_bundle(doc: Mapping[str, Any], offset: float) -> list[dict[str, Any]]:
    sheet = doc["beat_sheet"]
    if not isinstance(sheet, Mapping):
        raise SubtitleError("beat_sheet: expected a dict")
    keys = [k for k in ("contracts", "shot_contracts", "shots") if k in doc]
    if not keys:
        raise SubtitleError("beat_sheet requires 'contracts' (a list of ShotContracts)")
    contracts = doc[keys[0]]
    if isinstance(contracts, (str, bytes)) or not isinstance(contracts, Sequence):
        raise SubtitleError(f"'{keys[0]}' must be a list of ShotContracts")
    beats = _beats_list(sheet.get("beats"), "beat_sheet")
    by_shot: dict[str, list[Any]] = {}
    for b_index, beat in enumerate(beats):
        if not isinstance(beat, Mapping):
            raise SubtitleError(
                f"beat_sheet beat {b_index + 1}: expected a dict, got {type(beat).__name__}"
            )
        sid = beat.get("shot_id")
        if not isinstance(sid, str) or not sid:
            raise SubtitleError(f"beat_sheet beat {b_index + 1}: missing 'shot_id'")
        by_shot.setdefault(sid, []).append(beat)
    merged: list[Any] = []
    known: set[str] = set()
    for c_index, contract in enumerate(contracts):
        shot = _unwrap_shot(contract, f"contract {c_index + 1}")
        sid = shot.get("shot_id")
        if isinstance(sid, str):
            known.add(sid)
        if "beats" not in shot and isinstance(sid, str) and sid in by_shot:
            shot = {**shot, "beats": by_shot[sid]}
        merged.append(shot)
    for sid, shot_beats in by_shot.items():
        if sid not in known and any(
            isinstance(b, Mapping) and _dialogue_text(b) is not None for b in shot_beats
        ):
            raise SubtitleError(
                f"beat_sheet: dialogue beat references unknown shot_id {sid!r}"
            )
    return _shots_from_sequence(merged, offset)


def _shots_from_beat_sheet(sheet: Mapping[str, Any], offset: float) -> list[dict[str, Any]]:
    beats = _beats_list(sheet.get("beats"), "beat_sheet")
    dialogue: list[Mapping[str, Any]] = []
    for b_index, beat in enumerate(beats):
        if not isinstance(beat, Mapping):
            raise SubtitleError(
                f"beat_sheet beat {b_index + 1}: expected a dict, got {type(beat).__name__}"
            )
        if _dialogue_text(beat) is not None:
            dialogue.append(beat)
    if not dialogue:
        return []
    shot_ids = {b.get("shot_id") for b in dialogue}
    timed = all(
        "start_s" in b and "end_s" in b for b in dialogue
    )
    if not timed or len(shot_ids) > 1:
        raise SubtitleError(
            "beat_sheet: dialogue beats cannot be placed on the timeline without shot "
            "durations; pass {'beat_sheet': ..., 'contracts': [...]} instead"
        )
    return [{"where": "beat_sheet", "start": offset, "duration": None,
             "beats": list(dialogue), "has_dialogue": True}]


def extract_dialogue_cues(
    beat_sheet_or_contract: Any, *, shot_offset_sec: float = 0.0
) -> list[DialogueCue]:
    """Collect dialogue beats as DialogueCue objects with timeline times.

    See the module docstring for the accepted input shapes. shot_offset_sec is
    added to every cue time (for example the start of this shot, or of this
    sequence, on a longer timeline). Cue indexes start at 1 and follow input
    order. Beats without a non-empty 'dialogue' string are skipped. Raises
    SubtitleError on malformed input or when timing cannot be determined.
    """
    offset = _check_offset(shot_offset_sec)
    doc = beat_sheet_or_contract
    if isinstance(doc, Mapping):
        if "beat_sheet" in doc:
            shots = _shots_from_bundle(doc, offset)
        elif _is_beat_sheet(doc):
            shots = _shots_from_beat_sheet(doc, offset)
        else:
            shots = _shots_from_sequence([doc], offset)
    elif isinstance(doc, Sequence) and not isinstance(doc, (str, bytes)):
        shots = _shots_from_sequence(doc, offset)
    else:
        raise SubtitleError(
            "beat_sheet_or_contract: expected a BeatSheet, a ShotContract, or a list of shots"
        )

    cues: list[DialogueCue] = []
    for shot in shots:
        for b_index, beat in enumerate(shot["beats"]):
            where = f"{shot['where']} beat {b_index + 1}"
            if not isinstance(beat, Mapping):
                raise SubtitleError(f"{where}: expected a dict, got {type(beat).__name__}")
            text = _dialogue_text(beat)
            if text is None:
                continue
            rel_start, rel_end = _beat_timing(beat, shot["duration"], where)
            start = shot["start"] + rel_start
            end = shot["start"] + rel_end
            cues.append(
                DialogueCue(
                    index=len(cues) + 1,
                    start_sec=start,
                    end_sec=end,
                    text=text,
                    speaker=_optional_str(beat, "speaker", "", where),
                    style=_optional_str(beat, "style", _DEFAULT_STYLE, where),
                )
            )
    return cues


# --------------------------------------------------------------------------- SRT


def _round_units(seconds: float, per_second: int) -> int:
    return int(math.floor(seconds * per_second + 0.5))


def _srt_time(seconds: float) -> str:
    total_ms = _round_units(seconds, 1000)
    ms = total_ms % 1000
    total_s = total_ms // 1000
    return f"{total_s // 3600:02d}:{total_s // 60 % 60:02d}:{total_s % 60:02d},{ms:03d}"


def _srt_text(text: str) -> str:
    # A blank line terminates an SRT cue, so collapse blank lines inside the text.
    lines = [line.rstrip() for line in _normalize_lines(text).split("\n")]
    return "\n".join(line for line in lines if line.strip())


def render_srt(cues: Iterable[DialogueCue]) -> str:
    """Render cues as SubRip (.srt) text: 'HH:MM:SS,mmm' times, LF line ends.

    Cue numbers come from DialogueCue.index. Returns "" for no cues.
    """
    checked = _check_cues(cues)
    blocks = []
    for cue in checked:
        start_tc = _srt_time(cue.start_sec)
        end_tc = _srt_time(cue.end_sec)
        if start_tc == end_tc:
            raise SubtitleError(f"subtitle cue {cue.index} is shorter than one millisecond")
        blocks.append(f"{cue.index}\n{start_tc} --> {end_tc}\n{_srt_text(cue.text)}\n\n")
    return "".join(blocks)


def _write_text(content: str, output_path: str | os.PathLike[str]) -> Path:
    if not isinstance(output_path, (str, os.PathLike)):
        raise SubtitleError("output_path must be a path")
    path = Path(output_path)
    if path.is_dir():
        raise SubtitleError(f"output_path is a directory: {path}")
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


def write_srt(cues: Iterable[DialogueCue], output_path: str | os.PathLike[str]) -> Path:
    """Write render_srt(cues) as UTF-8 to output_path and return the path."""
    return _write_text(render_srt(cues), output_path)


# --------------------------------------------------------------------------- ASS


def _ass_time(seconds: float) -> str:
    total_cs = _round_units(seconds, 100)
    cs = total_cs % 100
    total_s = total_cs // 100
    return f"{total_s // 3600:d}:{total_s // 60 % 60:02d}:{total_s % 60:02d}.{cs:02d}"


def escape_ass_text(text: str) -> str:
    """Escape cue text so libass shows it literally.

    '{' and '}' are escaped as '\\{' and '\\}'; line breaks become '\\N'. A literal
    backslash is followed by U+200B ZERO WIDTH SPACE, because libass treats
    '\\N', '\\n' and '\\h' as line-break / hard-space commands and has no escape
    for a literal backslash.
    """
    out: list[str] = []
    for ch in _normalize_lines(text):
        if ch == "\\":
            out.append("\\" + _ZWSP)
        elif ch in "{}":
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\N")
        else:
            out.append(ch)
    return "".join(out)


def _ass_field(value: str, default: str, name: str, cue_index: int) -> str:
    value = value.strip() or default
    if "," in value or "\n" in value or "\r" in value:
        raise SubtitleError(
            f"cue {cue_index}: '{name}' must not contain commas or line breaks for ASS"
        )
    return value


def _check_dimension(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SubtitleError(f"{name} must be an integer >= 1")
    return value


def render_ass(
    cues: Iterable[DialogueCue],
    *,
    title: str = "animepipe",
    play_res_x: int = 1920,
    play_res_y: int = 1080,
) -> str:
    """Render cues as an ASS (v4.00+) script with one Default style.

    Event times use 'H:MM:SS.cc'. Styles referenced by cues other than Default
    are written as copies of the Default style so every event has a style.
    With no cues, the script still contains the header, style, and event format.
    """
    checked = _check_cues(cues)
    if not isinstance(title, str):
        raise SubtitleError("title must be a string")
    rx = _check_dimension(play_res_x, "play_res_x")
    ry = _check_dimension(play_res_y, "play_res_y")
    safe_title = " ".join(title.split()) or "animepipe"

    style_fmt = (
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding"
    )
    style_tail = "Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,40,1"
    styles = [_DEFAULT_STYLE]
    events = []
    for cue in checked:
        start_tc = _ass_time(cue.start_sec)
        end_tc = _ass_time(cue.end_sec)
        if start_tc == end_tc:
            raise SubtitleError(f"subtitle cue {cue.index} is shorter than one centisecond")
        style = _ass_field(cue.style, _DEFAULT_STYLE, "style", cue.index)
        speaker = _ass_field(cue.speaker, "", "speaker", cue.index) if cue.speaker else ""
        if style not in styles:
            styles.append(style)
        events.append(
            f"Dialogue: 0,{start_tc},{end_tc},{style},{speaker},0,0,0,,"
            f"{escape_ass_text(cue.text)}"
        )

    lines = [
        "[Script Info]",
        f"Title: {safe_title}",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        f"PlayResX: {rx}",
        f"PlayResY: {ry}",
        "",
        "[V4+ Styles]",
        style_fmt,
        *[f"Style: {s},{style_tail}" for s in styles],
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
    ]
    return "\n".join(lines) + "\n"


def write_ass(
    cues: Iterable[DialogueCue],
    output_path: str | os.PathLike[str],
    *,
    title: str = "animepipe",
    play_res_x: int = 1920,
    play_res_y: int = 1080,
) -> Path:
    """Write render_ass(cues, ...) as UTF-8 to output_path and return the path."""
    content = render_ass(cues, title=title, play_res_x=play_res_x, play_res_y=play_res_y)
    return _write_text(content, output_path)


# --------------------------------------------------------------------------- burn-in


def _escape_filter_option(value: str) -> str:
    """Apply FFmpeg's two filtergraph escaping levels to one option value.

    Level 1 (option value) escapes '\\', "'" and ':'. Level 2 (filtergraph
    description) escapes '\\', "'", '[', ']', ',' and ';'. Shell quoting is left
    to the caller (pass the filter as one argv element).
    """
    level1 = "".join("\\" + ch if ch in "\\':" else ch for ch in value)
    return "".join("\\" + ch if ch in "\\'[],;" else ch for ch in level1)


def build_burnin_filter(
    subtitle_path: str | os.PathLike[str], *, force_style: str | None = None
) -> str:
    """Return an FFmpeg filter spec that burns subtitle_path into the video.

    Uses 'ass=' for .ass/.ssa files and 'subtitles=' otherwise. The path (and
    force_style, when given) are escaped for use inside a filtergraph. The
    returned string does not include shell quoting.
    """
    if not isinstance(subtitle_path, (str, os.PathLike)):
        raise SubtitleError("subtitle_path must be a path")
    raw = os.fspath(subtitle_path)
    if isinstance(raw, bytes):
        raise SubtitleError("subtitle_path must be a text path")
    if not raw.strip():
        raise SubtitleError("subtitle_path must not be empty")
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise SubtitleError("subtitle_path must not contain NUL or line breaks")
    name = "ass" if raw.lower().endswith(_ASS_FILTER_SUFFIXES) else "subtitles"
    spec = f"{name}=filename={_escape_filter_option(raw)}"
    if force_style is not None:
        if not isinstance(force_style, str):
            raise SubtitleError("force_style must be a string or None")
        if "\x00" in force_style or "\n" in force_style or "\r" in force_style:
            raise SubtitleError("force_style must not contain NUL or line breaks")
        if force_style.strip():
            spec += f":force_style={_escape_filter_option(force_style)}"
    return spec
