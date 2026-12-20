"""Rhubarb Lip Sync cue importer and per-frame mouth-shape timeline (PuppetRoute v1).

Pure standard-library module. It reads Rhubarb Lip Sync output files (JSON or
TSV) that were produced ahead of time and turns their mouth cues into a
per-frame list of mouth shapes. No `rhubarb` binary is required or invoked.

Timing rule: frame `i` is sampled at its start time `i / fps`. A cue covers the
half-open interval `[start_s, end_s)`, so a cue that ends exactly on a frame
boundary does not leak into the next frame. When several cues cover one frame,
the cue that starts latest wins.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from animepipe.performance import viseme_to_puppet

RHUBARB_VISEMES: tuple[str, ...] = ("A", "B", "C", "D", "E", "F", "G", "H", "X")
REST_VISEME: str = "X"

_TIME_EPS: float = 1e-9


@dataclass(frozen=True)
class MouthCue:
    """One mouth cue: viseme `viseme` is shown from `start_s` up to `end_s` seconds."""

    start_s: float
    end_s: float
    viseme: str


def _as_time(value: Any, what: str) -> float:
    """Coerce a cue time to a finite, non-negative float or raise ValueError."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{what} must be a number, got {value!r}")
    try:
        seconds = float(value)
    except ValueError as exc:
        raise ValueError(f"{what} must be a number, got {value!r}") from exc
    if not math.isfinite(seconds) or seconds < 0.0:
        raise ValueError(f"{what} must be a finite, non-negative number, got {value!r}")
    return seconds


def _as_viseme(value: Any, what: str) -> str:
    """Normalise a Rhubarb viseme code (A-H, X; case-insensitive) or raise ValueError."""
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a viseme string, got {value!r}")
    code = value.strip().upper()
    if code not in RHUBARB_VISEMES:
        raise ValueError(
            f"{what} has unknown viseme {value!r}; expected one of "
            f"{', '.join(RHUBARB_VISEMES)}"
        )
    return code


def _parse_json(text: str, source: Path) -> list[MouthCue]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid Rhubarb JSON in {source.name}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("mouthCues"), list):
        raise ValueError(
            f"Rhubarb JSON in {source.name} must be an object with a 'mouthCues' list"
        )
    cues: list[MouthCue] = []
    for idx, item in enumerate(data["mouthCues"]):
        where = f"mouthCues[{idx}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be an object")
        for field in ("start", "end", "value"):
            if field not in item:
                raise ValueError(f"{where} is missing '{field}'")
        start = _as_time(item["start"], f"{where}.start")
        end = _as_time(item["end"], f"{where}.end")
        if end < start:
            raise ValueError(f"{where}.end ({end}) is before {where}.start ({start})")
        cues.append(MouthCue(start, end, _as_viseme(item["value"], f"{where}.value")))
    cues.sort(key=lambda cue: cue.start_s)
    return cues


def _parse_tsv(text: str, source: Path) -> list[MouthCue]:
    """Parse `start<TAB>value` lines; each cue ends where the next one starts."""
    rows: list[tuple[float, str]] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 2:
            raise ValueError(
                f"Rhubarb TSV line {lineno} in {source.name} must be 'start<TAB>value', "
                f"got {raw!r}"
            )
        start = _as_time(parts[0], f"TSV line {lineno} start")
        rows.append((start, _as_viseme(parts[1], f"TSV line {lineno} value")))
    rows.sort(key=lambda row: row[0])
    cues: list[MouthCue] = []
    for idx, (start, viseme) in enumerate(rows):
        end = rows[idx + 1][0] if idx + 1 < len(rows) else math.inf
        cues.append(MouthCue(start, end, viseme))
    return cues


def load_rhubarb_cues(path: str | Path) -> list[MouthCue]:
    """Load mouth cues from a Rhubarb Lip Sync JSON or TSV file, sorted by start time.

    JSON format: `{"mouthCues": [{"start": 0.0, "end": 0.14, "value": "X"}, ...]}`.
    TSV format: one `start<TAB>value` row per cue; each cue ends at the next
    row's start time and the last cue stays open (`end_s = inf`).

    The format is detected from the content (a leading `{` means JSON), so the
    file extension does not matter. Raise `FileNotFoundError` if `path` does not
    exist and `ValueError` for malformed content or unknown viseme codes.
    """
    source = Path(path)
    text = source.read_text(encoding="utf-8-sig")
    if text.lstrip().startswith("{"):
        return _parse_json(text, source)
    return _parse_tsv(text, source)


def _validate_cue(cue: MouthCue, idx: int) -> MouthCue:
    if not isinstance(cue, MouthCue):
        raise TypeError(f"cues[{idx}] must be a MouthCue, got {type(cue).__name__}")
    start = _as_time(cue.start_s, f"cues[{idx}].start_s")
    end = cue.end_s
    if isinstance(end, bool) or not isinstance(end, (int, float)) or math.isnan(end):
        raise ValueError(f"cues[{idx}].end_s must be a number, got {end!r}")
    if float(end) < start:
        raise ValueError(f"cues[{idx}].end_s ({end}) is before cues[{idx}].start_s ({start})")
    return MouthCue(start, float(end), _as_viseme(cue.viseme, f"cues[{idx}].viseme"))


def cues_to_frame_shapes(
    cues: Sequence[MouthCue],
    fps: float,
    total_frames: int,
    collapse_to_3shape: bool = True,
) -> list[str]:
    """Return exactly `total_frames` mouth shapes, one per frame.

    Frame `i` is sampled at `i / fps` and takes the viseme of the cue covering
    that time (half-open `[start_s, end_s)`; latest-starting cue wins on
    overlap). Frames not covered by any cue use the rest viseme `"X"`.

    With `collapse_to_3shape=True` (default) each viseme is mapped through
    `animepipe.performance.viseme_to_puppet` to `"closed"`, `"half"` or
    `"open"` (rest frames become `"closed"`). With `False`, the raw uppercase
    Rhubarb viseme codes (A-H, X) are returned.
    """
    if isinstance(cues, (str, bytes)) or not isinstance(cues, Sequence):
        raise TypeError(f"cues must be a sequence of MouthCue, got {type(cues).__name__}")
    if isinstance(fps, bool) or not isinstance(fps, (int, float)):
        raise TypeError(f"fps must be a number, got {type(fps).__name__}")
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError(f"fps must be a finite number > 0, got {fps!r}")
    if isinstance(total_frames, bool) or not isinstance(total_frames, int):
        raise TypeError(f"total_frames must be an int, got {type(total_frames).__name__}")
    if total_frames < 0:
        raise ValueError(f"total_frames must be >= 0, got {total_frames}")
    if not isinstance(collapse_to_3shape, bool):
        raise TypeError(
            f"collapse_to_3shape must be a bool, got {type(collapse_to_3shape).__name__}"
        )

    ordered = sorted(
        (_validate_cue(cue, idx) for idx, cue in enumerate(cues)),
        key=lambda cue: cue.start_s,
    )

    shapes: list[str] = []
    for frame_idx in range(total_frames):
        t = frame_idx / float(fps)
        viseme = REST_VISEME
        for cue in ordered:
            if cue.start_s > t + _TIME_EPS:
                break
            if cue.start_s - _TIME_EPS <= t < cue.end_s - _TIME_EPS:
                viseme = cue.viseme
        shapes.append(viseme_to_puppet(viseme) if collapse_to_3shape else viseme)
    return shapes


__all__ = [
    "REST_VISEME",
    "RHUBARB_VISEMES",
    "MouthCue",
    "cues_to_frame_shapes",
    "load_rhubarb_cues",
]
