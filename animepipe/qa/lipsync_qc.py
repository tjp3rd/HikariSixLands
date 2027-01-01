"""qa/lipsync_qc: exact PuppetRoute lip-sync QC against a LipSyncTrack (W2-B).

PuppetRoute knows which mouth shape it drew on every frame, so lip sync can be
checked exactly: each rendered frame's mouth-shape id is compared with the shape
the LipSyncTrack calls for at that frame (PLAN-v3 section 4.5: "PuppetRoute:
compare each rendered mouth shape exactly with the track"; BUILD-WAVES section
3.4, row W2-B). The module also measures a signed offset, runs a planted-offset
calibration (+/-1, +/-2, +/-3 frames) and checks the clocks (24 vs 23.976 fps,
48 kHz sample rate, 2,000 samples per frame at 24 fps).

Time authority is the absolute integer start_sample of the 48 kHz master audio
(CONTRACTS.md, "Time authority"). Frame i of a shot is sampled at the absolute
sample shot_start_sample + frame_to_sample(i, fps) - offset_samples
(track.frame_to_sample, lipsync/track.py:147-150). The event covering that
sample (start_sample <= s < end_sample) gives the shape; a sample outside every
event, or before the track start, is the rest shape.

Sign convention (PLAN-v3 section 4.5): "Signed offset; audio-early flagged from
about 1 frame (~42 ms at 24 fps), since ITU-R BT.1359-1 puts audio-early
detectability near +45 ms and audio-late near -125 ms." So a POSITIVE signed
offset means the audio is early relative to the picture (the mouth shows the
track's shape later than the track says), and a NEGATIVE signed offset means the
audio is late (the mouth leads the track). This is the same direction as
qa/av_sync.py:13-15 (positive lag = mouth motion after the matching speech).

Thresholds are reported, never enforced as final: LEO approves the final sync
thresholds (PLAN-v3 section 12, decision 15). Reports carry
thresholds_enforced: false and final_verdict: null.

Input adapter: adapt_frame_metadata reads the frame metadata that the W2-A
track driver records in the dict returned by _render_frames
(puppet_2d/renderer.py:535, :561-571): mouth_driver, mouth_detail_level and
speakers[] with one "shapes" list per speaker. The W2-B draft keys
mouth_shape_ids / mouth_shapes are still accepted. Pure local computation;
writes no files.
"""

from __future__ import annotations

import json
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from animepipe.lipsync.track import (
    SAMPLE_RATE_HZ,
    LipSyncTrack,
    LipSyncTrackError,
    frame_to_sample,
    parse_lipsync_track,
)
from animepipe.performance import viseme_to_puppet

QC_STAGE = "lipsync_qc"
REPORT_VERSION = 1

LIPSYNC_TRACK_DRIVER = "lipsync_track"
DETAIL_BASIC_3 = "basic_3"
DETAIL_EXTENDED = "extended"
DETAIL_LEVELS = (DETAIL_BASIC_3, DETAIL_EXTENDED)

BASIC_3_SHAPES = ("closed", "half", "open")
EXTENDED_SHAPES = ("A", "B", "C", "D", "E", "F", "G", "H", "X")
REST_SHAPE = {DETAIL_BASIC_3: "closed", DETAIL_EXTENDED: "X"}

# Cadence holds (puppet_2d/renderer.py:42); the driver samples the source frame
# k - (k % hold) (puppet_2d/track_driver.py:141-142).
CADENCE_HOLD = {"on_1s": 1, "on_2s": 2, "on_3s": 3}

NOMINAL_FPS = Fraction(24)
NTSC_FILM_FPS = Fraction(24000, 1001)  # 23.976...
SAMPLES_PER_FRAME_24 = SAMPLE_RATE_HZ // 24  # 2000

PLANTED_OFFSETS = (-3, -2, -1, 1, 2, 3)
DEFAULT_MAX_LAG_FRAMES = 6

# Provisional advisory thresholds, reported only (PLAN-v3 section 12 decision 15).
AUDIO_EARLY_FLAG_FRAMES = 1
AUDIO_LATE_REFERENCE_MS = 125
THRESHOLD_STATUS = "provisional_reported_not_final_pending_leo_approval"

SIGN_CONVENTION = (
    "positive signed offset = audio early (picture mouth late relative to the track); "
    "negative signed offset = audio late (picture mouth early relative to the track); "
    "PLAN-v3 section 4.5, ITU-R BT.1359-1 (+45 ms audio-early, -125 ms audio-late)"
)

FLAG_SHAPE_MISMATCH = "shape_mismatch"
FLAG_AUDIO_EARLY = "audio_early"
FLAG_AUDIO_LATE = "audio_late_beyond_reference"
FLAG_OFFSET_AMBIGUOUS = "offset_ambiguous"
FLAG_OFFSET_UNDEFINED = "offset_undefined"
FLAG_CLOCK_MISMATCH = "clock_mismatch"


class LipSyncQCError(ValueError):
    """Invalid QC input."""


# --------------------------------------------------------------------------- #
# Numbers
# --------------------------------------------------------------------------- #
def _fps_fraction(value: Any, where: str = "fps") -> Fraction:
    if isinstance(value, bool):
        raise LipSyncQCError(f"{where}: expected a frame rate, got {value!r}")
    if isinstance(value, Fraction):
        fps = value
    elif isinstance(value, int):
        fps = Fraction(value)
    elif isinstance(value, float):
        fps = Fraction(repr(value))
    elif isinstance(value, str):
        try:
            fps = Fraction(value.strip())
        except (ValueError, ZeroDivisionError) as exc:
            raise LipSyncQCError(f"{where}: expected a frame rate, got {value!r}") from exc
    else:
        raise LipSyncQCError(f"{where}: expected a frame rate, got {value!r}")
    if fps <= 0:
        raise LipSyncQCError(f"{where}: expected a frame rate > 0, got {value!r}")
    return fps


def _fps_label(fps: Fraction) -> str:
    if fps.denominator == 1:
        return str(fps.numerator)
    return f"{float(fps):.6f}".rstrip("0")


def _number_label(value: Fraction) -> float | int:
    return value.numerator if value.denominator == 1 else float(value)


def _fps_arg(fps: Fraction) -> int | float:
    """frame_to_sample accepts int/float/str only (lipsync/track.py:100)."""
    return fps.numerator if fps.denominator == 1 else float(fps)


def _int(value: Any, where: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LipSyncQCError(f"{where}: expected an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise LipSyncQCError(f"{where}: expected an integer >= {minimum}, got {value}")
    return value


def _ms(frames: int, fps: Fraction) -> float:
    return round(float(Fraction(frames * 1000) / fps), 3)


# --------------------------------------------------------------------------- #
# Input adapter (rendered frames)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RenderedMouthFrames:
    """Per-frame mouth-shape ids of one rendered PuppetRoute speaker."""

    mouth_driver: str
    detail_level: str
    fps: Fraction
    shapes: tuple[str, ...]
    speaker_id: str | None = None
    shot_start_sample: int | None = None
    sample_rate_hz: int | None = None
    hold: int = 1
    visible: bool | str | None = None
    mouth_occluded: bool | None = None

    @property
    def frame_count(self) -> int:
        return len(self.shapes)


def _vocabulary(detail_level: str) -> tuple[str, ...]:
    return BASIC_3_SHAPES if detail_level == DETAIL_BASIC_3 else EXTENDED_SHAPES


def _check_shapes(shapes: Sequence[Any], detail_level: str, where: str) -> tuple[str, ...]:
    vocab = _vocabulary(detail_level)
    out = []
    for idx, shape in enumerate(shapes):
        if not isinstance(shape, str) or shape not in vocab:
            raise LipSyncQCError(
                f"{where}[{idx}]: unknown {detail_level} shape id {shape!r}; "
                f"expected one of {', '.join(vocab)}"
            )
        out.append(shape)
    return tuple(out)


def _infer_detail_level(shapes: Sequence[Any]) -> str:
    values = set(shapes)
    if values and values <= set(BASIC_3_SHAPES):
        return DETAIL_BASIC_3
    if values and values <= set(EXTENDED_SHAPES):
        return DETAIL_EXTENDED
    raise LipSyncQCError(
        "mouth_detail_level is missing and cannot be read from the shape ids "
        f"{sorted(map(repr, values))}"
    )


def adapt_frame_metadata(
    meta: Mapping[str, Any], *, speaker_id: str | None = None
) -> RenderedMouthFrames:
    """Read rendered PuppetRoute frame metadata into RenderedMouthFrames.

    Format emitted by the W2-A track driver in the metadata dict that
    _render_frames returns (puppet_2d/renderer.py:535, :561-571):

        {
          "mode": "dialogue", "cadence": "on_1s" | "on_2s" | "on_3s",
          "fps": 24, "frame_count": N,
          "mouth_driver": "lipsync_track",
          "mouth_detail_level": "basic_3" | "extended",
          "speakers": [{"speaker_id": ..., "visible": true | false | "partial",
                        "mouth_occluded": bool, "mouth_target": ...,
                        "shapes": ["closed", "half", ...]}, ...]
        }

    A single speaker still gets a one-entry "speakers" list. With several
    entries, pass speaker_id to pick one. The W2-B draft keys
    "mouth_shape_ids" and its alias "mouth_shapes" (top level or per speaker)
    are still accepted, and mouth_detail_level is inferred from the ids when
    missing. Optional top-level "shot_start_sample" and "sample_rate_hz" are
    read when present; W2-A does not emit them. Only mouth_driver ==
    "lipsync_track" is accepted.
    """
    if not isinstance(meta, Mapping):
        raise LipSyncQCError(f"frame metadata must be an object, got {type(meta).__name__}")
    driver = meta.get("mouth_driver")
    if driver != LIPSYNC_TRACK_DRIVER:
        raise LipSyncQCError(
            f"mouth_driver must be {LIPSYNC_TRACK_DRIVER!r} for exact track QC, got {driver!r}"
        )
    entry: Mapping[str, Any] = meta
    if "speakers" in meta:
        speakers = meta["speakers"]
        if isinstance(speakers, (str, bytes)) or not isinstance(speakers, Sequence):
            raise LipSyncQCError("speakers: expected a list")
        if speaker_id is None:
            if len(speakers) != 1:
                raise LipSyncQCError("speakers: pass speaker_id to pick one speaker")
            entry = speakers[0]
        else:
            matches = [
                s for s in speakers if isinstance(s, Mapping) and s.get("speaker_id") == speaker_id
            ]
            if len(matches) != 1:
                raise LipSyncQCError(f"speakers: expected exactly one entry for {speaker_id!r}")
            entry = matches[0]
        if not isinstance(entry, Mapping):
            raise LipSyncQCError("speakers: each entry must be an object")
    shapes = entry.get("mouth_shape_ids", entry.get("mouth_shapes", entry.get("shapes")))
    if shapes is None:
        raise LipSyncQCError("frame metadata has no mouth_shape_ids list")
    if isinstance(shapes, (str, bytes)) or not isinstance(shapes, Sequence):
        raise LipSyncQCError("mouth_shape_ids: expected a list of shape ids")
    detail = entry.get("mouth_detail_level", meta.get("mouth_detail_level"))
    if detail is None:
        detail = _infer_detail_level(shapes)
    if detail not in DETAIL_LEVELS:
        raise LipSyncQCError(
            f"mouth_detail_level must be one of {DETAIL_LEVELS}, got {detail!r}"
        )
    checked = _check_shapes(shapes, detail, "mouth_shape_ids")
    if "frame_count" in meta and _int(meta["frame_count"], "frame_count", 0) != len(checked):
        raise LipSyncQCError(
            f"frame_count {meta['frame_count']} differs from {len(checked)} mouth_shape_ids"
        )
    if "fps" not in meta:
        raise LipSyncQCError("frame metadata has no fps")
    start = meta.get("shot_start_sample")
    rate = meta.get("sample_rate_hz")
    speaker = entry.get("speaker_id", meta.get("speaker_id"))
    cadence = meta.get("cadence", "on_1s")
    if cadence not in CADENCE_HOLD:
        raise LipSyncQCError(
            f"cadence must be one of {tuple(CADENCE_HOLD)}, got {cadence!r}"
        )
    visible = entry.get("visible")
    if visible is not None and not (
        type(visible) is bool or (type(visible) is str and visible == "partial")
    ):
        raise LipSyncQCError(f"visible must be true, false or 'partial', got {visible!r}")
    occluded = entry.get("mouth_occluded")
    if occluded is not None and type(occluded) is not bool:
        raise LipSyncQCError(f"mouth_occluded must be a boolean, got {occluded!r}")
    return RenderedMouthFrames(
        mouth_driver=driver,
        detail_level=detail,
        fps=_fps_fraction(meta["fps"]),
        shapes=checked,
        speaker_id=speaker if isinstance(speaker, str) else None,
        shot_start_sample=None if start is None else _int(start, "shot_start_sample", 0),
        sample_rate_hz=None if rate is None else _int(rate, "sample_rate_hz", 1),
        hold=CADENCE_HOLD[cadence],
        visible=visible,
        mouth_occluded=occluded,
    )


# --------------------------------------------------------------------------- #
# Expected shapes from the LipSyncTrack
# --------------------------------------------------------------------------- #
def _as_track(track: Any) -> LipSyncTrack:
    if isinstance(track, LipSyncTrack):
        return track
    try:
        return parse_lipsync_track(track)
    except LipSyncTrackError as exc:
        raise LipSyncQCError(f"LipSyncTrack: {exc}") from exc


def expected_shapes(
    track: Any,
    frame_count: int,
    fps: Any,
    *,
    detail_level: str = DETAIL_BASIC_3,
    shot_start_sample: int = 0,
    offset_samples: int = 0,
    frame_shift: int = 0,
    hold: int = 1,
) -> tuple[str, ...]:
    """Shape the track calls for on each shot frame.

    frame_shift moves the sampling point by whole frames: the sample of frame
    i + frame_shift. Frames whose sample is outside the track use the rest shape.
    hold is the cadence hold (1, 2 or 3): frame j is drawn from source frame
    j - (j % hold), as the W2-A driver does (puppet_2d/track_driver.py:141-142).
    An event with rest == true is the rest shape, as in the driver
    (puppet_2d/track_driver.py:152).
    """
    parsed = _as_track(track)
    count = _int(frame_count, "frame_count", 0)
    rate = _fps_fraction(fps)
    if detail_level not in DETAIL_LEVELS:
        raise LipSyncQCError(f"detail_level must be one of {DETAIL_LEVELS}, got {detail_level!r}")
    start = _int(shot_start_sample, "shot_start_sample", 0)
    offset = _int(offset_samples, "offset_samples")
    shift = _int(frame_shift, "frame_shift")
    hold_n = _int(hold, "hold", 1)
    starts = [e["start_sample"] for e in parsed.events]
    rest = REST_SHAPE[detail_level]
    out = []
    for i in range(count):
        j = i + shift
        if j < 0:
            out.append(rest)
            continue
        src = j - (j % hold_n)
        sample = start + frame_to_sample(src, _fps_arg(rate)) - offset
        shape = rest
        if sample >= 0:
            idx = bisect_right(starts, sample) - 1
            if idx >= 0 and sample < parsed.events[idx]["end_sample"]:
                ev = parsed.events[idx]
                if ev.get("rest") is True:
                    rhubarb = "X"
                else:
                    rhubarb = ev["rhubarb_shape"]
                shape = viseme_to_puppet(rhubarb) if detail_level == DETAIL_BASIC_3 else rhubarb
        out.append(shape)
    return tuple(out)


# --------------------------------------------------------------------------- #
# Signed offset
# --------------------------------------------------------------------------- #
def measure_signed_offset(
    rendered: Sequence[str],
    expected_at: Callable[[int], Sequence[str]],
    max_lag_frames: int = DEFAULT_MAX_LAG_FRAMES,
) -> dict[str, Any]:
    """Best signed lag k where rendered[i] == expected_at(-k)[i].

    expected_at(j) returns the expected shape sequence sampled with frame shift j.
    Positive k: the rendered mouth is k frames late, i.e. the audio is early.
    The score of lag k is matches / compared over frames
    i in [max(k, 0), n + min(k, 0)). Ties pick the smallest |k|, then the
    smallest k (same rule as qa/av_sync.py cross_correlation_lag).
    """
    n = len(rendered)
    lag_max = _int(max_lag_frames, "max_lag_frames", 0)
    curve = []
    for k in range(-lag_max, lag_max + 1):
        expected = expected_at(-k)
        lo, hi = max(k, 0), min(n, n + k)
        compared = max(0, hi - lo)
        matches = sum(1 for i in range(lo, hi) if rendered[i] == expected[i])
        curve.append({"lag_frames": k, "matches": matches, "compared": compared})
    usable = [c for c in curve if c["compared"] > 0]
    if not usable or len(set(rendered)) < 2:
        return {"lag_frames": None, "ambiguous": False, "curve": curve, "best_ties": []}
    best = max(Fraction(c["matches"], c["compared"]) for c in usable)
    ties = [c["lag_frames"] for c in usable if Fraction(c["matches"], c["compared"]) == best]
    chosen = min(ties, key=lambda k: (abs(k), k))
    return {
        "lag_frames": chosen,
        "ambiguous": len(ties) > 1,
        "curve": curve,
        "best_ties": ties,
    }


def plant_offset(
    shapes: Sequence[str], offset_frames: int, rest_shape: str
) -> tuple[str, ...]:
    """Return shapes delayed by offset_frames (negative = advanced).

    planted[i] = shapes[i - offset_frames]; frames shifted in from outside the
    clip take rest_shape. A positive planted offset is audio early.
    """
    k = _int(offset_frames, "offset_frames")
    seq = list(shapes)
    n = len(seq)
    out = []
    for i in range(n):
        j = i - k
        out.append(seq[j] if 0 <= j < n else rest_shape)
    return tuple(out)


# --------------------------------------------------------------------------- #
# Clock checks
# --------------------------------------------------------------------------- #
def _is_ntsc_film(fps: Fraction) -> bool:
    return fps == NTSC_FILM_FPS or Fraction(23976, 1000) <= fps <= Fraction(23977, 1000)


def check_clocks(
    *,
    render_fps: Any,
    expected_fps: Any = 24,
    audio_sample_rate_hz: int | None = None,
    track_sample_rate_hz: int = SAMPLE_RATE_HZ,
    frame_count: int | None = None,
    audio_sample_count: int | None = None,
) -> dict[str, Any]:
    """Compare render fps and audio sample rate with the expected clocks."""
    fps = _fps_fraction(render_fps, "render_fps")
    want = _fps_fraction(expected_fps, "expected_fps")
    mismatches: list[dict[str, Any]] = []
    if fps != want:
        kind = "fps_mismatch"
        if (_is_ntsc_film(fps) and want == NOMINAL_FPS) or (
            _is_ntsc_film(want) and fps == NOMINAL_FPS
        ):
            kind = "fps_23_976_vs_24"
        mismatches.append(
            {"kind": kind, "render_fps": _fps_label(fps), "expected_fps": _fps_label(want)}
        )
    rates = {"track_sample_rate_hz": _int(track_sample_rate_hz, "track_sample_rate_hz", 1)}
    if rates["track_sample_rate_hz"] != SAMPLE_RATE_HZ:
        mismatches.append(
            {
                "kind": "sample_rate_mismatch",
                "source": "track",
                "sample_rate_hz": rates["track_sample_rate_hz"],
                "expected_sample_rate_hz": SAMPLE_RATE_HZ,
            }
        )
    if audio_sample_rate_hz is not None:
        rates["audio_sample_rate_hz"] = _int(audio_sample_rate_hz, "audio_sample_rate_hz", 1)
        if rates["audio_sample_rate_hz"] != SAMPLE_RATE_HZ:
            mismatches.append(
                {
                    "kind": "sample_rate_mismatch",
                    "source": "audio",
                    "sample_rate_hz": rates["audio_sample_rate_hz"],
                    "expected_sample_rate_hz": SAMPLE_RATE_HZ,
                }
            )
    spf = Fraction(SAMPLE_RATE_HZ) / fps
    expected_spf = Fraction(SAMPLE_RATE_HZ) / want
    if spf != expected_spf:
        mismatches.append(
            {
                "kind": "samples_per_frame_mismatch",
                "samples_per_frame": _number_label(spf),
                "expected_samples_per_frame": _number_label(expected_spf),
            }
        )
    duration = None
    if frame_count is not None and audio_sample_count is not None:
        frames = _int(frame_count, "frame_count", 0)
        samples = _int(audio_sample_count, "audio_sample_count", 0)
        video_samples = Fraction(frames * SAMPLE_RATE_HZ) / fps
        diff_frames = abs(Fraction(samples) - video_samples) * fps / SAMPLE_RATE_HZ
        duration = {
            "video_samples": _number_label(video_samples),
            "audio_sample_count": samples,
            "difference_frames": round(float(diff_frames), 6),
            "within_one_frame": diff_frames <= 1,
        }
        if diff_frames > 1:
            mismatches.append({"kind": "duration_mismatch", **duration})
    return {
        "render_fps": _fps_label(fps),
        "expected_fps": _fps_label(want),
        "expected_sample_rate_hz": SAMPLE_RATE_HZ,
        **rates,
        "samples_per_frame": _number_label(spf),
        "duration": duration,
        "mismatches": mismatches,
        "clock_ok": not mismatches,
    }


# --------------------------------------------------------------------------- #
# QC report
# --------------------------------------------------------------------------- #
def run_lipsync_qc(
    rendered: RenderedMouthFrames | Mapping[str, Any],
    track: Any,
    *,
    speaker_id: str | None = None,
    expected_fps: Any = 24,
    audio_sample_rate_hz: int | None = None,
    audio_sample_count: int | None = None,
    shot_start_sample: int | None = None,
    offset_samples: int = 0,
    max_lag_frames: int = DEFAULT_MAX_LAG_FRAMES,
    planted_offsets: Sequence[int] = PLANTED_OFFSETS,
) -> dict[str, Any]:
    """Build the deterministic lip-sync QC report (a plain dict)."""
    frames = (
        rendered
        if isinstance(rendered, RenderedMouthFrames)
        else adapt_frame_metadata(rendered, speaker_id=speaker_id)
    )
    parsed = _as_track(track)
    if frames.visible is False or frames.mouth_occluded is True:
        raise LipSyncQCError(
            "speaker is not visible or mouth is occluded: the W2-A driver draws rest "
            "mouths for every frame (puppet_2d/track_driver.py:302-304), so there is no "
            "lip sync to compare with the track"
        )
    if shot_start_sample is None:
        shot_start_sample = frames.shot_start_sample or 0
    start = _int(shot_start_sample, "shot_start_sample", 0)
    detail = frames.detail_level
    fps = frames.fps
    n = frames.frame_count

    def expected_at(shift: int) -> tuple[str, ...]:
        return expected_shapes(
            parsed,
            n,
            fps,
            detail_level=detail,
            shot_start_sample=start,
            offset_samples=offset_samples,
            frame_shift=shift,
            hold=frames.hold,
        )

    expected = expected_at(0)
    mismatches = [
        {"frame": i, "rendered": frames.shapes[i], "expected": expected[i]}
        for i in range(n)
        if frames.shapes[i] != expected[i]
    ]
    offset = measure_signed_offset(frames.shapes, expected_at, max_lag_frames)
    lag = offset["lag_frames"]
    flags: list[str] = []
    if mismatches:
        flags.append(FLAG_SHAPE_MISMATCH)
    if lag is None:
        flags.append(FLAG_OFFSET_UNDEFINED)
    else:
        if offset["ambiguous"]:
            flags.append(FLAG_OFFSET_AMBIGUOUS)
        if lag >= AUDIO_EARLY_FLAG_FRAMES:
            flags.append(FLAG_AUDIO_EARLY)
        if lag < 0 and Fraction(-lag * 1000) / fps > AUDIO_LATE_REFERENCE_MS:
            flags.append(FLAG_AUDIO_LATE)

    rate = audio_sample_rate_hz if audio_sample_rate_hz is not None else frames.sample_rate_hz
    clocks = check_clocks(
        render_fps=fps,
        expected_fps=expected_fps,
        audio_sample_rate_hz=rate,
        track_sample_rate_hz=parsed.sample_rate_hz,
        frame_count=n,
        audio_sample_count=audio_sample_count,
    )
    if not clocks["clock_ok"]:
        flags.append(FLAG_CLOCK_MISMATCH)

    rest = REST_SHAPE[detail]
    calibration = []
    for planted in planted_offsets:
        p = _int(planted, "planted_offsets")
        shifted = plant_offset(expected, p, rest)
        measured = measure_signed_offset(shifted, expected_at, max_lag_frames)["lag_frames"]
        calibration.append(
            {
                "planted_offset_frames": p,
                "measured_offset_frames": measured,
                "correct": measured == p,
            }
        )

    if lag is None:
        direction = None
    elif lag > 0:
        direction = "audio_early"
    elif lag < 0:
        direction = "audio_late"
    else:
        direction = "in_sync"

    return {
        "stage": QC_STAGE,
        "report_version": REPORT_VERSION,
        "track_id": parsed.track_id,
        "speaker_id": frames.speaker_id or parsed.speaker_id,
        "mouth_driver": frames.mouth_driver,
        "detail_level": detail,
        "fps": _fps_label(fps),
        "frame_count": n,
        "shot_start_sample": start,
        "offset_samples": _int(offset_samples, "offset_samples"),
        "exact_match": not mismatches,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
        "signed_offset_frames": lag,
        "signed_offset_ms": None if lag is None else _ms(lag, fps),
        "offset_direction": direction,
        "offset_ambiguous": offset["ambiguous"],
        "offset_curve": offset["curve"],
        "sign_convention": SIGN_CONVENTION,
        "clocks": clocks,
        "calibration": calibration,
        "calibration_passed": all(c["correct"] for c in calibration),
        "flags": flags,
        "thresholds": {
            "audio_early_flag_frames": AUDIO_EARLY_FLAG_FRAMES,
            "audio_early_flag_ms": _ms(AUDIO_EARLY_FLAG_FRAMES, fps),
            "audio_late_reference_ms": AUDIO_LATE_REFERENCE_MS,
            "status": THRESHOLD_STATUS,
        },
        "thresholds_enforced": False,
        "final_verdict": None,
        "deterministic": True,
    }


def report_json(report: Mapping[str, Any]) -> str:
    """Canonical JSON text of a report (sorted keys, stable across runs)."""
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"


__all__ = [
    "LipSyncQCError",
    "RenderedMouthFrames",
    "adapt_frame_metadata",
    "check_clocks",
    "expected_shapes",
    "measure_signed_offset",
    "plant_offset",
    "report_json",
    "run_lipsync_qc",
]
