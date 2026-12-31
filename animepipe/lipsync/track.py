"""LipSyncTrack writer/reader, 48 kHz sample-clock helpers and phoneme mapping.

A LipSyncTrack (animepipe/contract/schemas/lipsync_track.schema.json, frozen,
schema_version 1) is the only source of mouth timing for one singer or speaker.
Times are absolute integer samples of the 48 kHz master audio; intervals are
half-open ``[start_sample, end_sample)``. Frames are derived for audit only.

The reader validates the JSON Schema and then the semantic rules that JSON
Schema cannot express: ``end_sample > start_sample``, events ordered by start
and non-overlapping, and every event ending at or before ``audio_sample_count``
when that length is known.

The ARPAbet-to-Rhubarb mapping reuses the vocabulary of
``animepipe/puppet_2d/lip_sync.py`` (``RHUBARB_VISEMES``) and the example
phonemes listed per shape in ``animepipe/performance/data/visemes_and_sync.json``.
Neither file is modified.
"""

from __future__ import annotations

import math
import os
import tempfile
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any


from animepipe.cache.dag_cache import hash_bytes, hash_file
from animepipe.contract.validation_gate import Draft202012Validator, load_schema
from animepipe.lipsync import _json_io as j
from animepipe.puppet_2d.lip_sync import REST_VISEME, RHUBARB_VISEMES

SAMPLE_RATE_HZ = 48000
SCHEMA_VERSION = 1
SCHEMA_NAME = "lipsync_track"
MODES = ("sing", "dialogue")
LANGUAGE = "en"
SHAPES: tuple[str, ...] = tuple(RHUBARB_VISEMES)
REST_SHAPE: str = REST_VISEME

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_LANGUAGE = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]+)*")

TRACK_REQUIRED = (
    "track_id",
    "speaker_id",
    "mode",
    "sample_rate_hz",
    "audio_sha256",
    "aligner_id",
    "events",
)
TRACK_OPTIONAL = (
    "audio_path",
    "audio_sample_count",
    "aligner_version",
    "language",
)
EVENT_REQUIRED = ("start_sample", "end_sample", "rhubarb_shape")
EVENT_OPTIONAL = (
    "phoneme",
    "viseme_hint",
    "held_vowel",
    "breath",
    "rest",
    "confidence",
    "derived_start_frame",
    "derived_end_frame",
    "derived_fps",
)
_EVENT_BOOLS = ("held_vowel", "breath", "rest")
_EVENT_FRAMES = ("derived_start_frame", "derived_end_frame")


class LipSyncTrackError(j.LipsyncDataError):
    """A LipSyncTrack or a timing input is invalid."""


def _wrap(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except LipSyncTrackError:
        raise
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc


# --------------------------------------------------------------------------
# Sample clock
# --------------------------------------------------------------------------


def _finite_number(value: Any, where: str) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LipSyncTrackError(f"{where}: expected a number, got {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise LipSyncTrackError(f"{where}: expected a finite number, got {value!r}")
    return Fraction(str(value)) if isinstance(value, float) else Fraction(value)


def _positive_fps(fps: Any) -> Fraction:
    value = _finite_number(fps, "fps")
    if value <= 0:
        raise LipSyncTrackError(f"fps: expected a number > 0, got {fps!r}")
    return value


def seconds_to_sample(seconds: Any) -> int:
    """Convert non-negative seconds to the nearest 48 kHz sample (ties to even).

    The conversion is exact for the decimal value of a float, so 0.1 s is
    exactly 4800 samples.
    """
    value = _finite_number(seconds, "seconds")
    if value < 0:
        raise LipSyncTrackError(f"seconds: expected a value >= 0, got {seconds!r}")
    return round(value * SAMPLE_RATE_HZ)


def sample_to_seconds(sample: int) -> float:
    """Return the time in seconds of an absolute sample index."""
    index = _wrap(j.integer, sample, "sample")
    try:
        seconds = index / SAMPLE_RATE_HZ
    except OverflowError as exc:
        raise LipSyncTrackError(
            f"sample: value {index} is too large to convert to float seconds"
        ) from exc
    if not math.isfinite(seconds):
        raise LipSyncTrackError(
            f"sample: value {index} is too large to convert to float seconds"
        )
    return seconds


def sample_to_frame(sample: int, fps: Any) -> int:
    """Audit-only frame index: round(sample / 48000 * fps), ties to even."""
    index = _wrap(j.integer, sample, "sample")
    return round(Fraction(index) * _positive_fps(fps) / SAMPLE_RATE_HZ)


def frame_to_sample(frame: int, fps: Any) -> int:
    """Absolute sample at the start of ``frame``: round(frame * 48000 / fps)."""
    index = _wrap(j.integer, frame, "frame")
    return round(Fraction(index) * SAMPLE_RATE_HZ / _positive_fps(fps))


def resample_count(count: int, source_rate_hz: int) -> int:
    """Length in 48 kHz samples of ``count`` samples recorded at another rate."""
    length = _wrap(j.integer, count, "count")
    rate = _wrap(j.integer, source_rate_hz, "source_rate_hz", minimum=1)
    return round(Fraction(length) * SAMPLE_RATE_HZ / rate)


# --------------------------------------------------------------------------
# Phoneme -> Rhubarb shape
# --------------------------------------------------------------------------

# ARPAbet (lowercase, no stress digits) to Rhubarb A-H/X. Shapes named by the
# example phonemes in visemes_and_sync.json are fixed there: A = P B M,
# B = K S T EE, C = EH AE, D = AA, E = AO ER, F = UW OW W, G = F V, H = L,
# X = SIL PAUSE. The remaining assignments follow the same shape descriptions.
# Phoneme-to-Rhubarb mapping. OW->F and the 20 example phonemes in
# animepipe/performance/data/visemes_and_sync.json are verified locally;
# DH->C, TH->C, and AY->C are UNVERIFIED against an external Rhubarb table
# and will be revisited at the first mouth-set look test.
ARPABET_TO_RHUBARB: dict[str, str] = {
    "p": "A", "b": "A", "m": "A",
    "k": "B", "g": "B", "s": "B", "z": "B", "t": "B", "d": "B", "n": "B",
    "ng": "B", "hh": "B", "y": "B", "iy": "B", "ih": "B", "dx": "B",
    "sh": "B", "zh": "B", "ch": "B", "jh": "B",
    "eh": "C", "ae": "C", "ah": "C", "ax": "C", "ey": "C", "ay": "C",
    "dh": "C", "th": "C",
    "aa": "D", "aw": "D",
    "ao": "E", "er": "E", "r": "E", "_r": "E", "oy": "E",
    "uw": "F", "ow": "F", "w": "F", "uh": "F",
    "f": "G", "v": "G",
    "l": "H",
    "sil": "X", "sp": "X", "pau": "X",
}
_STRESS = re.compile(r"[0-9]+$")
# Labels used by the example phonemes in visemes_and_sync.json that are not ARPAbet.
_LABEL_ALIASES = {"ee": "iy", "pause": "sil"}


def phoneme_to_rhubarb(phoneme: Any) -> str:
    """Map one ARPAbet phoneme (any case, optional stress digit) to A-H or X."""
    if not isinstance(phoneme, str) or not phoneme.strip():
        raise LipSyncTrackError(f"phoneme: expected a non-empty string, got {phoneme!r}")
    key = _STRESS.sub("", phoneme.strip().lower())
    key = _LABEL_ALIASES.get(key, key)
    shape = ARPABET_TO_RHUBARB.get(key)
    if shape is None:
        raise LipSyncTrackError(
            f"phoneme: unknown ARPAbet phoneme {phoneme!r}; expected one of "
            + ", ".join(sorted(ARPABET_TO_RHUBARB))
        )
    return shape


def normalize_shape(value: Any, where: str = "rhubarb_shape") -> str:
    """Return an uppercase Rhubarb shape A-H or X, or raise."""
    if not isinstance(value, str) or value.strip().upper() not in SHAPES:
        raise LipSyncTrackError(
            f"{where}: unknown Rhubarb shape {value!r}; expected one of {', '.join(SHAPES)}"
        )
    return value.strip().upper()


# --------------------------------------------------------------------------
# Events and tracks
# --------------------------------------------------------------------------


def _number(value: Any, where: str) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LipSyncTrackError(f"{where}: expected a number, got {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise LipSyncTrackError(f"{where}: expected a finite number, got {value!r}")
    return value


def validate_event(value: Any, where: str = "event") -> dict[str, Any]:
    """Validate one event object and return a detached copy."""
    item = _wrap(j.obj, value, where, EVENT_REQUIRED, EVENT_OPTIONAL)
    start = _wrap(j.integer, item["start_sample"], f"{where}.start_sample")
    end = _wrap(j.integer, item["end_sample"], f"{where}.end_sample", minimum=1)
    if end <= start:
        raise LipSyncTrackError(
            f"{where}: end_sample {end} must be greater than start_sample {start}"
        )
    shape = item["rhubarb_shape"]
    if not isinstance(shape, str) or shape not in SHAPES:
        raise LipSyncTrackError(
            f"{where}.rhubarb_shape: expected one of {', '.join(SHAPES)}, got {shape!r}"
        )
    result: dict[str, Any] = {
        "start_sample": start,
        "end_sample": end,
        "rhubarb_shape": shape,
    }
    for key in ("phoneme", "viseme_hint"):
        if key in item:
            result[key] = _wrap(j.string, item[key], f"{where}.{key}")
    for key in _EVENT_BOOLS:
        if key in item:
            if not isinstance(item[key], bool):
                raise LipSyncTrackError(f"{where}.{key}: expected a boolean")
            result[key] = item[key]
    if "confidence" in item:
        conf = _number(item["confidence"], f"{where}.confidence")
        if not 0 <= conf <= 1:
            raise LipSyncTrackError(f"{where}.confidence: expected a number in 0..1")
        result["confidence"] = conf
    derived_keys = (*_EVENT_FRAMES, "derived_fps")
    present_derived = [k for k in derived_keys if k in item]
    if present_derived:
        if len(present_derived) != len(derived_keys):
            missing = [k for k in derived_keys if k not in item]
            raise LipSyncTrackError(
                f"{where}: incomplete derived frame metadata; missing {', '.join(missing)}"
            )
        start_frame = _wrap(j.integer, item["derived_start_frame"], f"{where}.derived_start_frame")
        end_frame = _wrap(j.integer, item["derived_end_frame"], f"{where}.derived_end_frame")
        fps = _number(item["derived_fps"], f"{where}.derived_fps")
        if fps <= 0:
            raise LipSyncTrackError(f"{where}.derived_fps: expected a number > 0")
        expected_start = sample_to_frame(start, fps)
        expected_end = sample_to_frame(end, fps)
        if start_frame != expected_start or end_frame != expected_end:
            raise LipSyncTrackError(
                f"{where}: derived frames ({start_frame}, {end_frame}) do not match "
                f"expected ({expected_start}, {expected_end}) at {fps} fps"
            )
        result["derived_start_frame"] = start_frame
        result["derived_end_frame"] = end_frame
        result["derived_fps"] = fps
    return result


def check_event_sequence(
    events: Sequence[Mapping[str, Any]], audio_sample_count: int | None = None
) -> None:
    """Require ordered, non-overlapping events that end inside the audio."""
    previous_end = 0
    for idx, event in enumerate(events):
        start = event["start_sample"]
        end = event["end_sample"]
        if idx and start < events[idx - 1]["start_sample"]:
            raise LipSyncTrackError(f"events[{idx}]: events must be ordered by start_sample")
        if idx and start < previous_end:
            raise LipSyncTrackError(
                f"events[{idx}]: starts at {start}, before the previous event ends at "
                f"{previous_end}; events must not overlap"
            )
        if audio_sample_count is not None and end > audio_sample_count:
            raise LipSyncTrackError(
                f"events[{idx}]: end_sample {end} is past the end of the audio "
                f"({audio_sample_count} samples)"
            )
        previous_end = end


@dataclass(frozen=True)
class LipSyncTrack:
    """One validated LipSyncTrack document."""

    track_id: str
    speaker_id: str
    mode: str
    audio_sha256: str
    aligner_id: str
    events: tuple[dict[str, Any], ...]
    audio_path: str | None = None
    audio_sample_count: int | None = None
    aligner_version: str | None = None
    language: str | None = None
    sample_rate_hz: int = field(default=SAMPLE_RATE_HZ)
    schema_version: int = field(default=SCHEMA_VERSION)

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schema_version": self.schema_version,
            "track_id": self.track_id,
            "speaker_id": self.speaker_id,
            "mode": self.mode,
            "sample_rate_hz": self.sample_rate_hz,
            "audio_sha256": self.audio_sha256,
        }
        if self.audio_path is not None:
            result["audio_path"] = self.audio_path
        if self.audio_sample_count is not None:
            result["audio_sample_count"] = self.audio_sample_count
        result["aligner_id"] = self.aligner_id
        if self.aligner_version is not None:
            result["aligner_version"] = self.aligner_version
        if self.language is not None:
            result["language"] = self.language
        result["events"] = [dict(event) for event in self.events]
        return result

    def to_json(self) -> str:
        return j.dump_json(self.to_dict())


_VALIDATOR: Draft202012Validator | None = None


def _schema_errors(doc: Any) -> list[str]:
    global _VALIDATOR
    if _VALIDATOR is None:
        _VALIDATOR = Draft202012Validator(load_schema(SCHEMA_NAME))
    errors = sorted(
        _VALIDATOR.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path]
    )
    out = []
    for err in errors:
        loc = "/".join(str(p) for p in err.absolute_path) or "<root>"
        out.append(f"{loc}: {err.message}")
    return out


def parse_lipsync_track(
    data: Any, *, audio_sample_count: int | None = None
) -> LipSyncTrack:
    """Validate a LipSyncTrack document (schema plus semantic rules).

    ``audio_sample_count`` is the measured length of the audio the track
    indexes; when given, events must end inside it and a stored
    ``audio_sample_count`` must equal it.
    """
    errors = _schema_errors(data)
    if errors:
        raise LipSyncTrackError("LipSyncTrack schema: " + "; ".join(errors))
    doc = _wrap(j.document, data, "LipSyncTrack", TRACK_REQUIRED, TRACK_OPTIONAL)
    track_id = _wrap(j.identifier, doc["track_id"], "LipSyncTrack.track_id", _ID)
    speaker = _wrap(j.identifier, doc["speaker_id"], "LipSyncTrack.speaker_id", _ID)
    mode = _wrap(j.choice, doc["mode"], "LipSyncTrack.mode", MODES)
    rate = doc["sample_rate_hz"]
    if type(rate) is not int or rate != SAMPLE_RATE_HZ:
        raise LipSyncTrackError(
            f"LipSyncTrack.sample_rate_hz: expected {SAMPLE_RATE_HZ}, got {rate!r}"
        )
    audio_sha = _wrap(j.identifier, doc["audio_sha256"], "LipSyncTrack.audio_sha256", _SHA256)
    aligner = _wrap(j.string, doc["aligner_id"], "LipSyncTrack.aligner_id")
    stored = None
    if "audio_sample_count" in doc:
        stored = _wrap(
            j.integer, doc["audio_sample_count"], "LipSyncTrack.audio_sample_count", minimum=1
        )
    limit = stored
    if audio_sample_count is not None:
        given = _wrap(j.integer, audio_sample_count, "audio_sample_count", minimum=1)
        if stored is not None and stored != given:
            raise LipSyncTrackError(
                f"LipSyncTrack.audio_sample_count {stored} does not match the audio "
                f"length {given}"
            )
        limit = given
    events = tuple(
        validate_event(raw, f"events[{idx}]")
        for idx, raw in enumerate(_wrap(j.array, doc["events"], "LipSyncTrack.events"))
    )
    check_event_sequence(events, limit)
    optional: dict[str, Any] = {}
    if "audio_path" in doc:
        optional["audio_path"] = _wrap(j.string, doc["audio_path"], "LipSyncTrack.audio_path")
    if "aligner_version" in doc:
        optional["aligner_version"] = _wrap(
            j.string, doc["aligner_version"], "LipSyncTrack.aligner_version"
        )
    if "language" in doc:
        optional["language"] = _wrap(
            j.identifier, doc["language"], "LipSyncTrack.language", _LANGUAGE
        )
    return LipSyncTrack(
        track_id=track_id,
        speaker_id=speaker,
        mode=mode,
        audio_sha256=audio_sha,
        aligner_id=aligner,
        events=events,
        audio_sample_count=stored,
        **optional,
    )


def parse_lipsync_track_json(text: str, **kwargs: Any) -> LipSyncTrack:
    return parse_lipsync_track(_wrap(j.parse_json, text, "LipSyncTrack"), **kwargs)


def load_lipsync_track(
    path: str | Path, *, max_bytes: int = j.DEFAULT_MAX_BYTES, **kwargs: Any
) -> LipSyncTrack:
    """Read and validate a LipSyncTrack from a regular file."""
    return parse_lipsync_track(_wrap(j.read_json, path, max_bytes=max_bytes), **kwargs)


def build_lipsync_track(**fields: Any) -> LipSyncTrack:
    """Build a track from fields, validating exactly as the reader does."""
    doc: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "sample_rate_hz": SAMPLE_RATE_HZ}
    doc.update(fields)
    events = doc.get("events")
    if isinstance(events, tuple):
        doc["events"] = [dict(e) if isinstance(e, Mapping) else e for e in events]
    return parse_lipsync_track(doc)


def sha256_bytes(data: bytes) -> str:
    return hash_bytes(data)


def sha256_file(path: str | Path) -> str:
    """sha256 of a regular file's bytes (symbolic links refused)."""
    source = Path(path)
    try:
        if "\x00" in str(source):
            raise LipSyncTrackError(f"invalid file path {str(source)!r}")
        if source.is_symlink() or not source.is_file():
            raise LipSyncTrackError(f"{source.name}: expected a regular file")
        digest = hash_file(source)
    except OSError as exc:
        raise LipSyncTrackError(
            f"{source.name}: cannot read file: {exc.strerror or exc}"
        ) from exc
    return digest


def write_bytes_atomic(path: str | Path, data: bytes) -> str:
    """Write bytes atomically with a unique temp file and return their sha256."""
    target = Path(path)
    tmp_path: Path | None = None
    fd: int | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
        tmp_path = Path(raw_tmp)
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if fd is not None:
            os.close(fd)
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return sha256_bytes(data)


def write_lipsync_track(track: LipSyncTrack, path: str | Path) -> str:
    """Write a validated track atomically and return the sha256 of the bytes written."""
    if not isinstance(track, LipSyncTrack):
        raise LipSyncTrackError("track: expected a LipSyncTrack")
    parse_lipsync_track(track.to_dict())
    return write_bytes_atomic(path, track.to_json().encode("utf-8"))


def events_from_shapes(
    spans: Iterable[tuple[int, int, str]],
) -> tuple[dict[str, Any], ...]:
    """Build event dicts from (start_sample, end_sample, shape) triples."""
    return tuple(
        {"start_sample": start, "end_sample": end, "rhubarb_shape": shape}
        for start, end, shape in spans
    )


__all__ = [
    "ARPABET_TO_RHUBARB",
    "LANGUAGE",
    "MODES",
    "REST_SHAPE",
    "SAMPLE_RATE_HZ",
    "SCHEMA_VERSION",
    "SHAPES",
    "LipSyncTrack",
    "LipSyncTrackError",
    "build_lipsync_track",
    "check_event_sequence",
    "events_from_shapes",
    "frame_to_sample",
    "load_lipsync_track",
    "normalize_shape",
    "parse_lipsync_track",
    "parse_lipsync_track_json",
    "phoneme_to_rhubarb",
    "resample_count",
    "sample_to_frame",
    "sample_to_seconds",
    "seconds_to_sample",
    "sha256_bytes",
    "sha256_file",
    "validate_event",
    "write_bytes_atomic",
    "write_lipsync_track",
]
