"""Rhubarb Lip Sync JSON adapter with audio-amplitude fallback (PuppetRoute v1.1).

Pure standard-library module (plus the existing PuppetRoute helpers). It turns a
Rhubarb Lip Sync JSON file written ahead of time
(`{"metadata": {...}, "mouthCues": [{"start": s, "end": s, "value": "A".."H"|"X"}]}`)
into a deterministic per-frame mouth-shape track (`VisemeTimeline`) for
`PuppetRoute`. No `rhubarb` binary is required or invoked.

Parsing and frame sampling are delegated to `animepipe.puppet_2d.lip_sync` so the
viseme codes (`RHUBARB_VISEMES`), the rest viseme (`REST_VISEME`) and the timing
rule stay single-sourced: frame `i` is sampled at its start time `i / fps`, a cue
covers the half-open interval `[start_s, end_s)`, and the latest-starting cue wins
where cues overlap. In addition this adapter rejects JSON cue lists that are not
in non-decreasing start-time order, rejects overlapping cues, and requires a JSON
object at the top level.

When no Rhubarb JSON is supplied, `load_or_fallback_visemes` falls back to the
deterministic WAV amplitude (RMS) mouth-shape analysis already used by the
PuppetRoute dialogue renderer, `renderer.mouth_shapes_from_wav`. That helper is
imported lazily so this module stays light to import. Note: `lip_sync` itself only
reads pre-computed Rhubarb cues; it has no amplitude analysis of its own.
"""

from __future__ import annotations

import json
import math
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from animepipe.performance import viseme_to_puppet
from animepipe.puppet_2d import lip_sync
from animepipe.puppet_2d.lip_sync import REST_VISEME, RHUBARB_VISEMES, MouthCue

DEFAULT_FPS: float = 24.0

SOURCE_RHUBARB: str = "rhubarb"
SOURCE_AMPLITUDE: str = "amplitude"
SOURCE_REST: str = "rest"
TIMELINE_SOURCES: tuple[str, ...] = (SOURCE_RHUBARB, SOURCE_AMPLITUDE, SOURCE_REST)

PUPPET_MOUTH_SHAPES: tuple[str, ...] = ("closed", "half", "open")

# Representative Rhubarb viseme for each 3-shape puppet mouth (used by the
# amplitude fallback, which only knows closed / half / open).
_SHAPE_TO_VISEME: dict[str, str] = {"closed": REST_VISEME, "half": "B", "open": "D"}

_TIME_EPS: float = 1e-9


# --------------------------------------------------------------------------- #
# Data classes
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class VisemeFrame:
    """Mouth state for one output frame.

    frame: zero-based output frame index.
    time_s: frame start time in seconds (`frame / fps`).
    viseme: uppercase Rhubarb viseme code (A-H, X).
    mouth_shape: PuppetRoute 3-shape mouth: "closed", "half" or "open".
    """

    frame: int
    time_s: float
    viseme: str
    mouth_shape: str

    def __post_init__(self) -> None:
        if isinstance(self.frame, bool) or not isinstance(self.frame, int) or self.frame < 0:
            raise ValueError(f"VisemeFrame.frame must be an int >= 0, got {self.frame!r}")
        if (
            isinstance(self.time_s, bool)
            or not isinstance(self.time_s, (int, float))
            or not math.isfinite(self.time_s)
            or self.time_s < 0
        ):
            raise ValueError(
                f"VisemeFrame.time_s must be a finite number >= 0, got {self.time_s!r}"
            )
        if self.viseme not in RHUBARB_VISEMES:
            raise ValueError(
                f"VisemeFrame.viseme must be one of {', '.join(RHUBARB_VISEMES)}, "
                f"got {self.viseme!r}"
            )
        if self.mouth_shape not in PUPPET_MOUTH_SHAPES:
            raise ValueError(
                f"VisemeFrame.mouth_shape must be one of {', '.join(PUPPET_MOUTH_SHAPES)}, "
                f"got {self.mouth_shape!r}"
            )
        object.__setattr__(self, "time_s", float(self.time_s))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of this frame."""
        return {
            "frame": self.frame,
            "time_s": self.time_s,
            "viseme": self.viseme,
            "mouth_shape": self.mouth_shape,
        }


@dataclass(frozen=True)
class VisemeTimeline:
    """A complete per-frame mouth-shape track for one PuppetRoute shot."""

    fps: float
    frames: tuple[VisemeFrame, ...]
    source: str

    def __post_init__(self) -> None:
        _check_fps(self.fps)
        object.__setattr__(self, "fps", float(self.fps))
        frames = tuple(self.frames)
        for idx, item in enumerate(frames):
            if not isinstance(item, VisemeFrame):
                raise TypeError(
                    f"VisemeTimeline.frames[{idx}] must be a VisemeFrame, "
                    f"got {type(item).__name__}"
                )
            if item.frame != idx:
                raise ValueError(
                    f"VisemeTimeline.frames[{idx}] has frame index {item.frame}; "
                    "frames must be contiguous from 0"
                )
        object.__setattr__(self, "frames", frames)
        if self.source not in TIMELINE_SOURCES:
            raise ValueError(
                f"VisemeTimeline.source must be one of {', '.join(TIMELINE_SOURCES)}, "
                f"got {self.source!r}"
            )

    @property
    def total_frames(self) -> int:
        """Number of frames in the track."""
        return len(self.frames)

    @property
    def visemes(self) -> tuple[str, ...]:
        """Rhubarb viseme code per frame."""
        return tuple(item.viseme for item in self.frames)

    @property
    def mouth_shapes(self) -> tuple[str, ...]:
        """PuppetRoute 3-shape mouth ("closed" / "half" / "open") per frame."""
        return tuple(item.mouth_shape for item in self.frames)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of the whole timeline."""
        return {
            "fps": self.fps,
            "source": self.source,
            "total_frames": self.total_frames,
            "frames": [item.to_dict() for item in self.frames],
        }


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _check_fps(fps: Any) -> float:
    if isinstance(fps, bool) or not isinstance(fps, (int, float)):
        raise TypeError(f"fps must be a number, got {type(fps).__name__}")
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError(f"fps must be a finite number > 0, got {fps!r}")
    return float(fps)


def _check_total_frames(total_frames: Any) -> int | None:
    if total_frames is None:
        return None
    if isinstance(total_frames, bool) or not isinstance(total_frames, int):
        raise TypeError(
            f"total_frames must be an int or None, got {type(total_frames).__name__}"
        )
    if total_frames < 0:
        raise ValueError(f"total_frames must be >= 0, got {total_frames}")
    return total_frames


def _frames_covering(end_s: float, fps: float) -> int:
    """Smallest frame count whose half-open frame intervals cover [0, end_s)."""
    if not math.isfinite(end_s) or end_s <= 0:
        return 0
    return max(0, math.ceil(end_s * fps - _TIME_EPS))


# --------------------------------------------------------------------------- #
# Rhubarb JSON parsing
# --------------------------------------------------------------------------- #
def parse_rhubarb_json(data: Any) -> list[MouthCue]:
    """Validate a decoded Rhubarb Lip Sync JSON document and return its cues.

    `data` must be an object with a `mouthCues` list; an optional `metadata`
    value, when present, must be an object. Every cue needs `start`, `end` and
    `value`; times must be finite and >= 0 with `end >= start`; `value` must be
    one of A-H or X (case-insensitive, returned uppercase). Cues must be listed in
    non-decreasing `start` order and must not overlap (a cue may start exactly
    where the previous one ends). Raise `ValueError` otherwise.
    """
    if not isinstance(data, dict):
        raise ValueError(
            f"Rhubarb JSON must be an object with a 'mouthCues' list, got {type(data).__name__}"
        )
    if "metadata" in data and not isinstance(data["metadata"], dict):
        raise ValueError("Rhubarb JSON 'metadata' must be an object when present")
    cues_raw = data.get("mouthCues")
    if not isinstance(cues_raw, list):
        raise ValueError("Rhubarb JSON must contain a 'mouthCues' list")

    cues: list[MouthCue] = []
    for idx, item in enumerate(cues_raw):
        where = f"mouthCues[{idx}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be an object")
        for field in ("start", "end", "value"):
            if field not in item:
                raise ValueError(f"{where} is missing '{field}'")
        start = lip_sync._as_time(item["start"], f"{where}.start")
        end = lip_sync._as_time(item["end"], f"{where}.end")
        if end < start:
            raise ValueError(f"{where}.end ({end}) is before {where}.start ({start})")
        viseme = lip_sync._as_viseme(item["value"], f"{where}.value")
        if cues:
            prev = cues[-1]
            if start < prev.start_s - _TIME_EPS:
                raise ValueError(
                    f"{where}.start ({start}) is before mouthCues[{idx - 1}].start "
                    f"({prev.start_s}); cues must be in non-decreasing start order"
                )
            if start < prev.end_s - _TIME_EPS:
                raise ValueError(
                    f"{where}.start ({start}) is before mouthCues[{idx - 1}].end "
                    f"({prev.end_s}); cues must not overlap"
                )
        cues.append(MouthCue(start, end, viseme))
    return cues


def load_rhubarb_json(path: str | Path) -> list[MouthCue]:
    """Read and validate a Rhubarb Lip Sync JSON file (see `parse_rhubarb_json`).

    Raise `FileNotFoundError` if `path` does not exist and `ValueError` for
    malformed JSON or invalid cues.
    """
    source = Path(path)
    text = source.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid Rhubarb JSON in {source.name}: {exc}") from exc
    return parse_rhubarb_json(data)


# --------------------------------------------------------------------------- #
# Quantization
# --------------------------------------------------------------------------- #
def _build_frames(
    visemes: Sequence[str], shapes: Sequence[str], fps: float
) -> tuple[VisemeFrame, ...]:
    return tuple(
        VisemeFrame(idx, idx / fps, viseme, shape)
        for idx, (viseme, shape) in enumerate(zip(visemes, shapes, strict=True))
    )


def cues_to_timeline(
    cues: Sequence[MouthCue],
    *,
    fps: float = DEFAULT_FPS,
    total_frames: int | None = None,
    source: str = SOURCE_RHUBARB,
) -> VisemeTimeline:
    """Quantize mouth cues onto a frame grid at `fps` (default 24).

    Uses the `lip_sync.cues_to_frame_shapes` sampling rule. When `total_frames`
    is None the track covers up to the latest finite cue end; with no cues it is
    empty. Frames not covered by any cue use the rest viseme "X" ("closed").
    """
    fps_f = _check_fps(fps)
    count = _check_total_frames(total_frames)
    cue_list = list(cues)
    if count is None:
        ends = [
            float(cue.end_s)
            for cue in cue_list
            if isinstance(cue, MouthCue) and math.isfinite(cue.end_s)
        ]
        count = _frames_covering(max(ends), fps_f) if ends else 0
    visemes = lip_sync.cues_to_frame_shapes(cue_list, fps_f, count, collapse_to_3shape=False)
    shapes = [viseme_to_puppet(code) for code in visemes]
    return VisemeTimeline(fps_f, _build_frames(visemes, shapes, fps_f), source)


def rhubarb_json_to_timeline(
    path: str | Path,
    *,
    fps: float = DEFAULT_FPS,
    total_frames: int | None = None,
) -> VisemeTimeline:
    """Load a Rhubarb JSON file and quantize it to a `VisemeTimeline`."""
    cues = load_rhubarb_json(path)
    return cues_to_timeline(cues, fps=fps, total_frames=total_frames, source=SOURCE_RHUBARB)


# --------------------------------------------------------------------------- #
# Amplitude fallback
# --------------------------------------------------------------------------- #
def _wav_duration_s(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        rate = wf.getframerate()
        frames = wf.getnframes()
    return frames / float(rate) if rate > 0 else 0.0


def amplitude_fallback_timeline(
    wav_path: str | Path | None,
    *,
    fps: float = DEFAULT_FPS,
    total_frames: int | None = None,
) -> VisemeTimeline:
    """Build a timeline from WAV amplitude (RMS) mouth shapes, or from rest.

    With a WAV file, each frame takes the closed / half / open shape computed by
    the PuppetRoute dialogue renderer (`mouth_shapes_from_wav`, hold = 1); the
    viseme is the representative code for that shape (X / B / D). Without a WAV
    file every frame is the rest viseme "X" ("closed") and the source is "rest".
    When `total_frames` is None it is derived from the WAV duration (0 without a
    WAV file).
    """
    fps_f = _check_fps(fps)
    count = _check_total_frames(total_frames)

    if wav_path is None:
        n = 0 if count is None else count
        visemes = [REST_VISEME] * n
        shapes = [viseme_to_puppet(REST_VISEME)] * n
        return VisemeTimeline(fps_f, _build_frames(visemes, shapes, fps_f), SOURCE_REST)

    from animepipe.puppet_2d.renderer import mouth_shapes_from_wav

    wav = Path(wav_path)
    if not wav.is_file():
        raise FileNotFoundError(f"WAV file not found: {wav}")
    if count is None:
        count = _frames_covering(_wav_duration_s(wav), fps_f)
    shapes = list(mouth_shapes_from_wav(wav, count, fps_f, 1)) if count else []
    visemes = [_SHAPE_TO_VISEME[shape] for shape in shapes]
    return VisemeTimeline(fps_f, _build_frames(visemes, shapes, fps_f), SOURCE_AMPLITUDE)


def load_or_fallback_visemes(
    rhubarb_json_path: str | Path | None = None,
    wav_path: str | Path | None = None,
    *,
    fps: float = DEFAULT_FPS,
    total_frames: int | None = None,
) -> VisemeTimeline:
    """Return a `VisemeTimeline` from Rhubarb JSON, or from the amplitude fallback.

    If `rhubarb_json_path` is given, the Rhubarb JSON is used (a missing or
    invalid file raises; it never silently falls back). If it is None, the
    timeline comes from `amplitude_fallback_timeline(wav_path)`: WAV amplitude
    analysis when `wav_path` is given, otherwise a rest ("X") track.
    """
    _check_fps(fps)
    _check_total_frames(total_frames)
    if rhubarb_json_path is not None:
        return rhubarb_json_to_timeline(rhubarb_json_path, fps=fps, total_frames=total_frames)
    return amplitude_fallback_timeline(wav_path, fps=fps, total_frames=total_frames)


__all__ = [
    "DEFAULT_FPS",
    "PUPPET_MOUTH_SHAPES",
    "REST_VISEME",
    "RHUBARB_VISEMES",
    "SOURCE_AMPLITUDE",
    "SOURCE_REST",
    "SOURCE_RHUBARB",
    "TIMELINE_SOURCES",
    "MouthCue",
    "VisemeFrame",
    "VisemeTimeline",
    "amplitude_fallback_timeline",
    "cues_to_timeline",
    "load_or_fallback_visemes",
    "load_rhubarb_json",
    "parse_rhubarb_json",
    "rhubarb_json_to_timeline",
]
