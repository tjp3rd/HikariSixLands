"""Foley / SFX cue-sheet contract and deterministic CMX 3600 EDL marker exporter.

An SfxCueSheet lists timed sound cues (foley, ambience, impact, ui, magic) for one
timeline. Each SfxCue has a stable cue_id, a category, a start and duration in whole
milliseconds, a gain in dB, a track name, an optional asset reference and optional notes.

Guarantees:
- validate_sfx_cue_sheet reports every problem as a string and never raises on bad
  data: non-empty ids, positive finite fps, non-negative start_ms, positive
  duration_ms, cues ending within total_duration_ms, gain_db within the safe range
  [GAIN_DB_MIN, GAIN_DB_MAX], unique cue_ids and deterministic ordering
  (sorted by start_ms, then track, then cue_id);
- export_sfx_edl_markers writes CMX 3600 text (TITLE / FCM: NON-DROP FRAME) with one
  audio event per cue and comment lines naming the cue, its category, asset and notes.
  Timecodes are non-drop-frame SMPTE HH:MM:SS:FF derived from sheet.fps; millisecond
  to frame conversion rounds half up. The same sheet always yields the same text;
- to_dict / from_dict round-trip through JSON without loss.

Standard library only; offline, deterministic, $0.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Mapping

SFX_CUE_SHEET_VERSION = "1.0"
SFX_CATEGORIES: tuple[str, ...] = ("foley", "ambience", "impact", "ui", "magic")
GAIN_DB_MIN = -60.0
GAIN_DB_MAX = 12.0
DEFAULT_EDL_TITLE = "SFX_CUES"
MAX_EDL_EVENTS = 999
_MAX_TIMECODE_HOURS = 99
_MS = 1000
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_CUE_KEYS = ("cue_id", "category", "start_ms", "duration_ms", "gain_db", "track", "asset_ref", "notes")
_SHEET_KEYS = frozenset({"sheet_version", "sheet_id", "fps", "total_duration_ms", "cues"})

__all__ = [
    "DEFAULT_EDL_TITLE",
    "GAIN_DB_MAX",
    "GAIN_DB_MIN",
    "MAX_EDL_EVENTS",
    "SFX_CATEGORIES",
    "SFX_CUE_SHEET_VERSION",
    "SfxCue",
    "SfxCueSheet",
    "SfxCueSheetError",
    "export_sfx_edl_markers",
    "ms_to_timecode",
    "validate_sfx_cue_sheet",
]


class SfxCueSheetError(ValueError):
    """Raised when an SFX cue sheet cannot be parsed or exported."""


# --------------------------------------------------------------------------- helpers


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _nominal_fps(fps: float) -> int:
    """Frames counted per timecode second (23.976 -> 24, 29.97 -> 30)."""
    nominal = int(math.floor(fps + 0.5))
    if nominal < 1:
        raise SfxCueSheetError(f"fps must round to at least 1 frame per second, got {fps!r}")
    return nominal


def _ms_to_frames(ms: int, fps: float) -> int:
    frames = Decimal(ms) * Decimal(repr(float(fps))) / Decimal(_MS)
    return int(frames.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def ms_to_timecode(ms: int, fps: float) -> str:
    """Convert a non-negative millisecond position to non-drop-frame SMPTE HH:MM:SS:FF.

    Raises SfxCueSheetError on invalid input or a position beyond 99 hours.
    """
    if not _is_int(ms) or ms < 0:
        raise SfxCueSheetError(f"ms must be a non-negative integer, got {ms!r}")
    if not _is_number(fps) or fps <= 0:
        raise SfxCueSheetError(f"fps must be a positive finite number, got {fps!r}")
    nominal = _nominal_fps(fps)
    frames = _ms_to_frames(ms, fps)
    ff = frames % nominal
    total_s = frames // nominal
    hh = total_s // 3600
    if hh > _MAX_TIMECODE_HOURS:
        raise SfxCueSheetError(f"timecode exceeds 99 hours: {ms} ms")
    mm = (total_s // 60) % 60
    ss = total_s % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


# --------------------------------------------------------------------------- model


@dataclass(frozen=True)
class SfxCue:
    """One timed sound cue on a track."""

    cue_id: str
    category: str
    start_ms: int
    duration_ms: int
    gain_db: float = 0.0
    track: str = "SFX"
    asset_ref: str | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_ref": self.asset_ref,
            "category": self.category,
            "cue_id": self.cue_id,
            "duration_ms": self.duration_ms,
            "gain_db": self.gain_db,
            "notes": self.notes,
            "start_ms": self.start_ms,
            "track": self.track,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SfxCue":
        """Build an SfxCue from a mapping (raises SfxCueSheetError on structural errors)."""
        if not isinstance(data, Mapping):
            raise SfxCueSheetError(f"cue must be a mapping, got {type(data).__name__}")
        if not all(isinstance(k, str) for k in data):
            raise SfxCueSheetError("cue keys must be strings")
        unknown = sorted(set(data) - set(_CUE_KEYS))
        if unknown:
            raise SfxCueSheetError(f"cue has unknown keys: {', '.join(unknown)}")
        for key in ("cue_id", "category", "start_ms", "duration_ms"):
            if key not in data:
                raise SfxCueSheetError(f"cue missing required key {key!r}")
        return cls(
            cue_id=data["cue_id"],
            category=data["category"],
            start_ms=data["start_ms"],
            duration_ms=data["duration_ms"],
            gain_db=data.get("gain_db", 0.0),
            track=data.get("track", "SFX"),
            asset_ref=data.get("asset_ref"),
            notes=data.get("notes", ""),
        )


@dataclass(frozen=True)
class SfxCueSheet:
    """An ordered list of SFX cues for one timeline."""

    sheet_id: str
    fps: float
    total_duration_ms: int
    cues: tuple[SfxCue, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "cues": [c.to_dict() for c in self.cues],
            "fps": self.fps,
            "sheet_id": self.sheet_id,
            "sheet_version": SFX_CUE_SHEET_VERSION,
            "total_duration_ms": self.total_duration_ms,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SfxCueSheet":
        """Build an SfxCueSheet from a mapping (raises SfxCueSheetError on structural errors)."""
        if not isinstance(data, Mapping):
            raise SfxCueSheetError(f"cue sheet must be a mapping, got {type(data).__name__}")
        if not all(isinstance(k, str) for k in data):
            raise SfxCueSheetError("cue sheet keys must be strings")
        unknown = sorted(set(data) - _SHEET_KEYS)
        if unknown:
            raise SfxCueSheetError(f"cue sheet has unknown keys: {', '.join(unknown)}")
        version = data.get("sheet_version", SFX_CUE_SHEET_VERSION)
        if version != SFX_CUE_SHEET_VERSION:
            raise SfxCueSheetError(f"unsupported sheet_version {version!r}")
        for key in ("sheet_id", "fps", "total_duration_ms"):
            if key not in data:
                raise SfxCueSheetError(f"cue sheet missing required key {key!r}")
        raw_cues = data.get("cues", [])
        if not isinstance(raw_cues, (list, tuple)):
            raise SfxCueSheetError("cues must be a list")
        cues: list[SfxCue] = []
        for idx, raw in enumerate(raw_cues):
            if isinstance(raw, SfxCue):
                cues.append(raw)
                continue
            try:
                cues.append(SfxCue.from_dict(raw))
            except SfxCueSheetError as exc:
                raise SfxCueSheetError(f"cues[{idx}]: {exc}") from exc
        return cls(
            sheet_id=data["sheet_id"],
            fps=data["fps"],
            total_duration_ms=data["total_duration_ms"],
            cues=tuple(cues),
        )


# --------------------------------------------------------------------------- validation


def _order_key(cue: SfxCue) -> tuple[int, str, str]:
    return (cue.start_ms, cue.track, cue.cue_id)


def _validate_cue(cue: Any, idx: int, total: Any, errors: list[str]) -> None:
    label = f"cues[{idx}]"
    if not isinstance(cue, SfxCue):
        errors.append(f"{label} must be an SfxCue")
        return
    if isinstance(cue.cue_id, str) and cue.cue_id:
        label = f"cue {cue.cue_id!r}"
    if not isinstance(cue.cue_id, str) or not cue.cue_id.strip():
        errors.append(f"{label}: cue_id must be a non-empty string")
    elif not _ID_RE.match(cue.cue_id):
        errors.append(f"{label}: cue_id must match {_ID_RE.pattern}")
    if not isinstance(cue.category, str) or cue.category not in SFX_CATEGORIES:
        errors.append(f"{label}: category must be one of {', '.join(SFX_CATEGORIES)}")
    start_ok = _is_int(cue.start_ms) and cue.start_ms >= 0
    if not start_ok:
        errors.append(f"{label}: start_ms must be a non-negative integer")
    dur_ok = _is_int(cue.duration_ms) and cue.duration_ms > 0
    if not dur_ok:
        errors.append(f"{label}: duration_ms must be a positive integer")
    if start_ok and dur_ok and _is_int(total) and cue.start_ms + cue.duration_ms > total:
        errors.append(f"{label}: cue ends after total_duration_ms ({total})")
    if not _is_number(cue.gain_db):
        errors.append(f"{label}: gain_db must be a finite number")
    elif not GAIN_DB_MIN <= cue.gain_db <= GAIN_DB_MAX:
        errors.append(f"{label}: gain_db must be within [{GAIN_DB_MIN}, {GAIN_DB_MAX}]")
    if not isinstance(cue.track, str) or not cue.track.strip():
        errors.append(f"{label}: track must be a non-empty string")
    if cue.asset_ref is not None and (not isinstance(cue.asset_ref, str) or not cue.asset_ref.strip()):
        errors.append(f"{label}: asset_ref must be null or a non-empty string")
    if not isinstance(cue.notes, str):
        errors.append(f"{label}: notes must be a string")


def validate_sfx_cue_sheet(sheet: Any) -> list[str]:
    """Return a list of problems with an SfxCueSheet (or its dict form); [] means valid."""
    if isinstance(sheet, Mapping):
        try:
            sheet = SfxCueSheet.from_dict(sheet)
        except SfxCueSheetError as exc:
            return [str(exc)]
    if not isinstance(sheet, SfxCueSheet):
        return [f"sheet must be an SfxCueSheet or mapping, got {type(sheet).__name__}"]

    errors: list[str] = []
    if not isinstance(sheet.sheet_id, str) or not sheet.sheet_id.strip():
        errors.append("sheet_id must be a non-empty string")
    elif not _ID_RE.match(sheet.sheet_id):
        errors.append(f"sheet_id must match {_ID_RE.pattern}")
    fps_ok = _is_number(sheet.fps) and sheet.fps > 0
    if not fps_ok:
        errors.append("fps must be a positive finite number")
    elif math.floor(sheet.fps + 0.5) < 1:
        errors.append("fps must round to at least 1 frame per second")
    if not _is_int(sheet.total_duration_ms) or sheet.total_duration_ms <= 0:
        errors.append("total_duration_ms must be a positive integer")
    if not isinstance(sheet.cues, (list, tuple)):
        errors.append("cues must be a list or tuple of SfxCue")
        return errors

    for idx, cue in enumerate(sheet.cues):
        _validate_cue(cue, idx, sheet.total_duration_ms, errors)

    typed = [c for c in sheet.cues if isinstance(c, SfxCue)]
    ids = [c.cue_id for c in typed if isinstance(c.cue_id, str)]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        errors.append(f"duplicate cue_id {dup!r}")

    sortable = all(
        _is_int(c.start_ms) and isinstance(c.track, str) and isinstance(c.cue_id, str) for c in typed
    )
    if sortable and len(typed) == len(sheet.cues):
        keys = [_order_key(c) for c in typed]
        if keys != sorted(keys):
            errors.append("cues must be ordered by start_ms, then track, then cue_id")
    return errors


def _require_valid(sheet: Any) -> SfxCueSheet:
    if isinstance(sheet, Mapping):
        sheet = SfxCueSheet.from_dict(sheet)
    errors = validate_sfx_cue_sheet(sheet)
    if errors:
        raise SfxCueSheetError("invalid SFX cue sheet: " + "; ".join(errors))
    return sheet


# --------------------------------------------------------------------------- EDL export


def _reel(track: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", _one_line(track)).upper()
    return (cleaned or "SFX")[:8]


def _comment(text: str) -> str:
    return _one_line(text).replace("*", "")


def export_sfx_edl_markers(sheet: Any, *, title: str | None = None) -> str:
    """Export a valid SFX cue sheet as deterministic CMX 3600 EDL marker text.

    Each cue becomes one audio event (source and record ranges equal the cue span,
    at least one frame long) followed by '* FROM CLIP NAME', '* COMMENT' (category,
    cue_id, gain and notes) and '* LOC' marker lines. title defaults to the sheet_id.
    Raises SfxCueSheetError when the sheet is invalid or title is not a string.
    """
    valid = _require_valid(sheet)
    if title is None:
        clean_title = _comment(valid.sheet_id).upper() or DEFAULT_EDL_TITLE
    elif isinstance(title, str):
        clean_title = _comment(title) or DEFAULT_EDL_TITLE
    else:
        raise SfxCueSheetError(f"title must be a string or null, got {type(title).__name__}")
    if len(valid.cues) > MAX_EDL_EVENTS:
        raise SfxCueSheetError("CMX 3600 supports at most 999 events with 3-digit event numbers")

    fps = valid.fps
    lines = [f"TITLE: {clean_title}", "FCM: NON-DROP FRAME", ""]
    for number, cue in enumerate(valid.cues, start=1):
        start_f = _ms_to_frames(cue.start_ms, fps)
        end_f = max(_ms_to_frames(cue.start_ms + cue.duration_ms, fps), start_f + 1)
        tc_in = ms_to_timecode(cue.start_ms, fps)
        nominal = _nominal_fps(fps)
        ff = end_f % nominal
        total_s = end_f // nominal
        if total_s // 3600 > _MAX_TIMECODE_HOURS:
            raise SfxCueSheetError(f"timecode exceeds 99 hours for cue {cue.cue_id!r}")
        tc_out = f"{total_s // 3600:02d}:{(total_s // 60) % 60:02d}:{total_s % 60:02d}:{ff:02d}"
        reel = _reel(cue.track)
        lines.append(f"{number:03d}  {reel:<8} A     C        {tc_in} {tc_out} {tc_in} {tc_out}")
        clip = _comment(cue.asset_ref) if cue.asset_ref else cue.cue_id
        lines.append(f"* FROM CLIP NAME: {clip}")
        comment = f"* COMMENT: [{cue.category.upper()}] {cue.cue_id} gain={float(cue.gain_db):+.1f}dB"
        notes = _comment(cue.notes)
        if notes:
            comment += f" | {notes}"
        lines.append(comment)
        lines.append(f"* LOC: {tc_in} {cue.category.upper()} {cue.cue_id}")
    return "\n".join(lines) + "\n"
