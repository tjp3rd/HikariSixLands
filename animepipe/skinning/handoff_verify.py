"""Pre-ingest verifier for human-returned manual-handoff clips (animepipe v1.3).

After a manual-handoff batch comes back from an external tool, each returned clip
must be checked before it is ingested. This module probes a clip with ``ffprobe``
(always with an explicit, non-``None`` timeout) and verifies it against a
:class:`HandoffExpectation`:

* non-zero file size (and at least ``min_size_bytes``);
* video stream presence (required by default);
* duration within ``duration_tolerance_s`` of ``duration_s``;
* frame width/height within the optional min/max bounds;
* frame rate within the optional ``min_fps``/``max_fps`` range;
* audio stream presence: ``require_audio=True`` demands audio,
  ``require_audio=False`` forbids it, and ``None`` skips the audio check.

:func:`verify_returned_clip` checks one clip. :func:`verify_dropbox_batch` checks a
batch of drop-box matches (for example the ``matches`` or ``ingest_actions`` of a
drop-box ingest plan) against expectations keyed by ``shot_id`` and aggregates the
results in a batch :class:`HandoffVerifyReport`.

Everything is read-only: clips are never moved, renamed, or modified. Reports carry
only the clip file name (for batches, the drop-box-relative clip name), never an
absolute host path. ``$0``, offline, standard library + ``ffprobe``.
"""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass, field, fields, replace
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, Sequence
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "HandoffExpectation",
    "HandoffVerifyReport",
    "verify_returned_clip",
    "verify_dropbox_batch",
]

REPORT_SCHEMA = "animepipe.handoff_verify_report.v1"
BATCH_SCHEMA = "animepipe.handoff_verify_batch.v1"

DEFAULT_DURATION_TOLERANCE_S = 0.1
DEFAULT_PROBE_TIMEOUT_S = 60.0

STATUS_PASS = "pass"
STATUS_FAIL = "fail"

# Stable failure codes.
CODE_MISSING = "clip_missing"
CODE_NOT_FILE = "clip_not_a_file"
CODE_EMPTY = "empty_file"
CODE_TOO_SMALL = "file_too_small"
CODE_PROBE_TOOL = "ffprobe_unavailable"
CODE_PROBE_TIMEOUT = "ffprobe_timeout"
CODE_UNREADABLE = "clip_unreadable"
CODE_NO_VIDEO = "no_video_stream"
CODE_DURATION_UNKNOWN = "duration_unknown"
CODE_DURATION = "duration_out_of_tolerance"
CODE_WIDTH_UNKNOWN = "width_unknown"
CODE_WIDTH_MIN = "width_below_min"
CODE_WIDTH_MAX = "width_above_max"
CODE_HEIGHT_UNKNOWN = "height_unknown"
CODE_HEIGHT_MIN = "height_below_min"
CODE_HEIGHT_MAX = "height_above_max"
CODE_FPS_UNKNOWN = "fps_unknown"
CODE_FPS_MIN = "fps_below_min"
CODE_FPS_MAX = "fps_above_max"
CODE_AUDIO_MISSING = "audio_stream_missing"
CODE_AUDIO_PRESENT = "audio_stream_present"
CODE_NO_EXPECTATION = "no_expectation_for_shot"
CODE_NO_SHOT = "match_has_no_shot_id"
CODE_NO_CLIP = "match_has_no_clip"
CODE_NOTHING_MATCHED = "no_matched_clips"

_MATCHED_STATUS = "matched"
_EPS = 1e-9


class HandoffVerifyError(ValueError):
    """Raised when an expectation or batch input is structurally invalid."""


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _number(value: Any, name: str, *, minimum: float = 0.0, strict: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HandoffVerifyError(f"{name} must be a number")
    f = float(value)
    if not math.isfinite(f):
        raise HandoffVerifyError(f"{name} must be finite")
    if f <= minimum if strict else f < minimum:
        raise HandoffVerifyError(f"{name} must be {'>' if strict else '>='} {minimum}")
    return f


def _pos_int_or_none(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise HandoffVerifyError(f"{name} must be a positive integer or null")
    return value


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class HandoffExpectation:
    """What a returned clip must satisfy before ingest.

    Every bound is optional (``None`` skips that check) except the non-zero file
    size check, which always runs. ``require_audio`` is tri-state: ``True``
    requires an audio stream, ``False`` forbids one, ``None`` ignores audio.
    """

    shot_id: str | None = None
    duration_s: float | None = None
    duration_tolerance_s: float = DEFAULT_DURATION_TOLERANCE_S
    min_width: int | None = None
    max_width: int | None = None
    min_height: int | None = None
    max_height: int | None = None
    min_fps: float | None = None
    max_fps: float | None = None
    require_video: bool = True
    require_audio: bool | None = None
    min_size_bytes: int = 1
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S

    def __post_init__(self) -> None:
        if self.shot_id is not None and (not isinstance(self.shot_id, str) or not self.shot_id.strip()):
            raise HandoffVerifyError("shot_id must be a non-empty string or null")
        if self.duration_s is not None:
            _number(self.duration_s, "duration_s", strict=True)
        _number(self.duration_tolerance_s, "duration_tolerance_s")
        for name in ("min_width", "max_width", "min_height", "max_height"):
            _pos_int_or_none(getattr(self, name), name)
        for name in ("min_fps", "max_fps"):
            if getattr(self, name) is not None:
                _number(getattr(self, name), name, strict=True)
        for lo, hi in (("min_width", "max_width"), ("min_height", "max_height"), ("min_fps", "max_fps")):
            a, b = getattr(self, lo), getattr(self, hi)
            if a is not None and b is not None and a > b:
                raise HandoffVerifyError(f"{lo} must be <= {hi}")
        if not isinstance(self.require_video, bool):
            raise HandoffVerifyError("require_video must be a boolean")
        if self.require_audio is not None and not isinstance(self.require_audio, bool):
            raise HandoffVerifyError("require_audio must be a boolean or null")
        if isinstance(self.min_size_bytes, bool) or not isinstance(self.min_size_bytes, int) \
                or self.min_size_bytes < 1:
            raise HandoffVerifyError("min_size_bytes must be an integer >= 1")
        _number(self.probe_timeout_s, "probe_timeout_s", strict=True)

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "HandoffExpectation":
        """Build an expectation from a mapping, rejecting unknown keys."""
        if not isinstance(data, Mapping):
            raise HandoffVerifyError("expectation must be a mapping")
        known = {f.name for f in fields(cls)}
        unknown = sorted(str(k) for k in data if k not in known)
        if unknown:
            raise HandoffVerifyError(f"unknown expectation keys: {', '.join(unknown)}")
        return cls(**{str(k): v for k, v in data.items()})


@dataclass(frozen=True)
class HandoffVerifyReport:
    """Result of verifying one returned clip, or a whole batch when ``batch`` is true.

    For a single clip, ``passed`` is true when ``failures`` is empty. For a batch,
    ``results`` holds one single-clip report per verified match and ``passed`` is
    true only when there is at least one result and every result passed.
    """

    clip: str
    shot_id: str | None
    passed: bool
    failures: tuple[str, ...] = ()
    details: tuple[str, ...] = ()
    probe: Mapping[str, Any] = field(default_factory=dict)
    batch: bool = False
    results: tuple["HandoffVerifyReport", ...] = ()
    skipped: tuple[Mapping[str, Any], ...] = ()

    @property
    def status(self) -> str:
        return STATUS_PASS if self.passed else STATUS_FAIL

    def to_dict(self) -> dict[str, Any]:
        base = {
            "stage": "skinning_handoff_verify",
            "read_only": True,
            "cost_usd": 0.0,
            "passed": self.passed,
            "status": self.status,
        }
        if self.batch:
            return {
                "schema": BATCH_SCHEMA,
                **base,
                "counts": {
                    "verified": len(self.results),
                    "passed": sum(1 for r in self.results if r.passed),
                    "failed": sum(1 for r in self.results if not r.passed),
                    "skipped": len(self.skipped),
                },
                "results": [r.to_dict() for r in self.results],
                "skipped": [dict(s) for s in self.skipped],
                "failures": list(self.failures),
            }
        return {
            "schema": REPORT_SCHEMA,
            **base,
            "clip": self.clip,
            "shot_id": self.shot_id,
            "failures": list(self.failures),
            "details": list(self.details),
            "probe": dict(self.probe),
        }

    def to_json(self) -> str:
        """Deterministic JSON text (sorted keys, trailing newline)."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# Probing
# --------------------------------------------------------------------------- #
def _parse_rate(value: Any) -> float | None:
    if value in (None, "", "N/A", "0/0"):
        return None
    try:
        f = float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError):
        return None
    return round(f, 6) if math.isfinite(f) and f > 0 else None


def _parse_duration(value: Any) -> float | None:
    if value in (None, "", "N/A"):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return round(f, 6) if math.isfinite(f) and f >= 0 else None


def _probe(path: Path, timeout_s: float) -> tuple[dict[str, Any] | None, str, str]:
    """Run ffprobe with an explicit timeout; return (info, failure_code, detail)."""
    name = path.name
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        proc = subprocess.run(
            pin_ffmpeg_args(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False, timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return None, CODE_PROBE_TIMEOUT, f"ffprobe timed out after {timeout_s} s"
    except FileNotFoundError:
        return None, CODE_PROBE_TOOL, "ffprobe executable not found"
    except OSError as exc:
        return None, CODE_UNREADABLE, f"ffprobe could not run: {type(exc).__name__}"
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().replace(str(path), name)
        return None, CODE_UNREADABLE, f"ffprobe failed: {detail or 'unknown error'}"
    try:
        info = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return None, CODE_UNREADABLE, "ffprobe returned invalid JSON"
    if not isinstance(info, dict):
        return None, CODE_UNREADABLE, "ffprobe returned unexpected data"
    return info, "", ""


def _summarize(info: Mapping[str, Any]) -> dict[str, Any]:
    streams = info.get("streams") or []
    if not isinstance(streams, list):
        streams = []
    video: Mapping[str, Any] | None = None
    audio_count = 0
    for s in streams:
        if not isinstance(s, Mapping):
            continue
        kind = s.get("codec_type")
        if kind == "video" and video is None:
            disp = s.get("disposition") or {}
            if isinstance(disp, Mapping) and disp.get("attached_pic"):
                continue
            video = s
        elif kind == "audio":
            audio_count += 1
    fmt = info.get("format") or {}
    if not isinstance(fmt, Mapping):
        fmt = {}
    out: dict[str, Any] = {
        "has_video": video is not None,
        "has_audio": audio_count > 0,
        "audio_streams": audio_count,
        "codec": None,
        "width": None,
        "height": None,
        "fps": None,
        "duration_s": None,
    }
    if video is not None:
        out["codec"] = video.get("codec_name")
        try:
            out["width"] = int(video.get("width") or 0) or None
            out["height"] = int(video.get("height") or 0) or None
        except (TypeError, ValueError):
            out["width"] = out["height"] = None
        out["fps"] = _parse_rate(video.get("avg_frame_rate")) or _parse_rate(video.get("r_frame_rate"))
        out["duration_s"] = _parse_duration(video.get("duration"))
    if out["duration_s"] is None:
        out["duration_s"] = _parse_duration(fmt.get("duration"))
    return out


# --------------------------------------------------------------------------- #
# Single clip
# --------------------------------------------------------------------------- #
def _coerce_expectation(expectation: Any) -> HandoffExpectation:
    if isinstance(expectation, HandoffExpectation):
        return expectation
    if isinstance(expectation, Mapping):
        return HandoffExpectation.from_dict(expectation)
    raise HandoffVerifyError("expectation must be a HandoffExpectation or mapping")


def _single(name: str, shot_id: str | None, failures: Sequence[tuple[str, str]],
            probe: Mapping[str, Any]) -> HandoffVerifyReport:
    return HandoffVerifyReport(
        clip=name,
        shot_id=shot_id,
        passed=not failures,
        failures=tuple(code for code, _ in failures),
        details=tuple(detail for _, detail in failures),
        probe=dict(probe),
    )


def verify_returned_clip(
    clip_path: str | Path,
    expectation: HandoffExpectation | Mapping[str, Any],
) -> HandoffVerifyReport:
    """Verify one returned clip against ``expectation`` without modifying it.

    Clip problems are reported as failure codes, never raised. An invalid
    expectation raises :class:`HandoffVerifyError`.
    """
    exp = _coerce_expectation(expectation)
    path = Path(clip_path)
    name = path.name
    failures: list[tuple[str, str]] = []

    if not path.exists():
        return _single(name, exp.shot_id, [(CODE_MISSING, "clip does not exist")], {})
    if not path.is_file():
        return _single(name, exp.shot_id, [(CODE_NOT_FILE, "clip is not a regular file")], {})
    try:
        size = path.stat().st_size
    except OSError as exc:
        return _single(name, exp.shot_id,
                       [(CODE_UNREADABLE, f"clip could not be read: {type(exc).__name__}")], {})
    probe: dict[str, Any] = {"size_bytes": size}
    if size == 0:
        return _single(name, exp.shot_id, [(CODE_EMPTY, "clip file is empty")], probe)
    if size < exp.min_size_bytes:
        failures.append((CODE_TOO_SMALL, f"file size {size} < min_size_bytes {exp.min_size_bytes}"))

    info, code, detail = _probe(path, float(exp.probe_timeout_s))
    if info is None:
        failures.append((code, detail))
        return _single(name, exp.shot_id, failures, probe)
    summary = _summarize(info)
    probe.update(summary)

    if exp.require_video and not summary["has_video"]:
        failures.append((CODE_NO_VIDEO, "clip has no video stream"))

    if exp.duration_s is not None:
        dur = summary["duration_s"]
        if dur is None:
            failures.append((CODE_DURATION_UNKNOWN, "clip duration could not be determined"))
        elif abs(float(dur) - float(exp.duration_s)) > float(exp.duration_tolerance_s) + _EPS:
            failures.append((CODE_DURATION,
                             f"duration {dur} s differs from {exp.duration_s} s by more than "
                             f"{exp.duration_tolerance_s} s"))

    for axis, lo_key, hi_key, unknown, below, above in (
        ("width", "min_width", "max_width", CODE_WIDTH_UNKNOWN, CODE_WIDTH_MIN, CODE_WIDTH_MAX),
        ("height", "min_height", "max_height", CODE_HEIGHT_UNKNOWN, CODE_HEIGHT_MIN, CODE_HEIGHT_MAX),
    ):
        lo, hi = getattr(exp, lo_key), getattr(exp, hi_key)
        if lo is None and hi is None:
            continue
        value = summary[axis]
        if value is None:
            failures.append((unknown, f"clip {axis} could not be determined"))
            continue
        if lo is not None and value < lo:
            failures.append((below, f"{axis} {value} < {lo_key} {lo}"))
        if hi is not None and value > hi:
            failures.append((above, f"{axis} {value} > {hi_key} {hi}"))

    if exp.min_fps is not None or exp.max_fps is not None:
        fps = summary["fps"]
        if fps is None:
            failures.append((CODE_FPS_UNKNOWN, "clip frame rate could not be determined"))
        else:
            if exp.min_fps is not None and fps < float(exp.min_fps) - _EPS:
                failures.append((CODE_FPS_MIN, f"fps {fps} < min_fps {exp.min_fps}"))
            if exp.max_fps is not None and fps > float(exp.max_fps) + _EPS:
                failures.append((CODE_FPS_MAX, f"fps {fps} > max_fps {exp.max_fps}"))

    if exp.require_audio is True and not summary["has_audio"]:
        failures.append((CODE_AUDIO_MISSING, "clip has no audio stream"))
    elif exp.require_audio is False and summary["has_audio"]:
        failures.append((CODE_AUDIO_PRESENT, "clip has an audio stream but audio is forbidden"))

    return _single(name, exp.shot_id, failures, probe)


# --------------------------------------------------------------------------- #
# Batch
# --------------------------------------------------------------------------- #
def _index_expectations(expectations: Any) -> dict[str, HandoffExpectation]:
    items: list[tuple[str | None, Any]] = []
    if isinstance(expectations, HandoffExpectation):
        items.append((None, expectations))
    elif isinstance(expectations, Mapping):
        values = list(expectations.values())
        if values and not any(isinstance(v, (HandoffExpectation, Mapping)) for v in values):
            items.append((None, expectations))  # one expectation written as a plain dict
        else:
            items.extend((str(k), v) for k, v in expectations.items())
    elif isinstance(expectations, (str, bytes)) or not isinstance(expectations, Sequence):
        raise HandoffVerifyError("expectations must be a mapping or a sequence")
    else:
        items.extend((None, v) for v in expectations)

    index: dict[str, HandoffExpectation] = {}
    for key, value in items:
        exp = _coerce_expectation(value)
        shot = key if key is not None else exp.shot_id
        if shot is None:
            raise HandoffVerifyError(
                "every expectation needs a shot_id (in the mapping key or the expectation)")
        if exp.shot_id is not None and key is not None and exp.shot_id != key:
            raise HandoffVerifyError(f"expectation shot_id {exp.shot_id!r} does not match key {key!r}")
        if shot in index:
            raise HandoffVerifyError(f"duplicate expectation for shot_id {shot!r}")
        index[shot] = exp if exp.shot_id == shot else replace(exp, shot_id=shot)
    return index


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key)
    return getattr(obj, key, None)


def _unwrap_matches(matches: Any) -> tuple[list[Any], bool]:
    """Return (match entries, skip_non_matched)."""
    if isinstance(matches, Mapping):
        if "matches" in matches:
            return list(matches.get("matches") or []), True
        if "ingest_actions" in matches:
            return list(matches.get("ingest_actions") or []), False
        return [matches], "status" in matches
    if hasattr(matches, "matches") and not isinstance(matches, (str, bytes, list, tuple)):
        return list(getattr(matches, "matches") or []), True
    if isinstance(matches, (str, bytes, Path)) or not isinstance(matches, Sequence):
        raise HandoffVerifyError("matches must be a sequence of match entries or an ingest plan")
    return list(matches), False


def _match_clip_name(entry: Any) -> str | None:
    if isinstance(entry, (tuple, list)):
        if len(entry) != 2 or entry[1] is None:
            return None
        return str(entry[1])
    clip = _get(entry, "clip")
    if isinstance(clip, (str, Path)):
        return str(clip)
    if clip is not None:
        nested = _get(clip, "path") or _get(clip, "name")
        return str(nested) if nested is not None else None
    for key in ("clip_path", "path"):
        value = _get(entry, key)
        if isinstance(value, (str, Path)):
            return str(value)
    return None


def _match_shot_id(entry: Any) -> str | None:
    if isinstance(entry, (tuple, list)):
        if len(entry) != 2 or entry[0] is None:
            return None
        return str(entry[0])
    shot = _get(entry, "shot_id")
    return str(shot) if shot is not None else None


def _display_name(clip_name: str, root: Path | None) -> str:
    """Portable clip label: drop-box-relative when possible, else the file name."""
    p = Path(clip_name)
    if p.is_absolute():
        if root is not None:
            try:
                return p.relative_to(root).as_posix()
            except ValueError:
                pass
        return p.name
    return p.as_posix()


def verify_dropbox_batch(
    matches: Any,
    expectations: Mapping[str, Any] | Sequence[Any],
    *,
    dropbox: str | Path | None = None,
) -> HandoffVerifyReport:
    """Verify every matched returned clip in a drop-box batch before ingest.

    ``matches`` may be a drop-box ``IngestPlan`` (or its ``to_dict()``), a list of
    ``ClipMatch`` objects or their dicts, a list of ingest-action dicts
    (``{"shot_id", "clip"}``), or a list of ``(shot_id, clip)`` pairs. Relative
    clip names are resolved against ``dropbox`` when given; absolute clip paths
    are used as is. Plan entries whose status is not ``matched`` are listed in
    ``skipped`` and not verified.

    ``expectations`` is a mapping ``shot_id -> HandoffExpectation | dict`` or a
    sequence of expectations that each carry a ``shot_id``.

    Returns a batch :class:`HandoffVerifyReport` (``batch=True``).
    """
    index = _index_expectations(expectations)
    entries, from_plan = _unwrap_matches(matches)
    root = Path(dropbox) if dropbox is not None else None

    skipped: list[dict[str, Any]] = []
    todo: list[tuple[str, str, bool, bool]] = []
    for entry in entries:
        is_pair = isinstance(entry, (tuple, list))
        status = None if is_pair else _get(entry, "status")
        clip_name = _match_clip_name(entry)
        shot_id = _match_shot_id(entry)
        display = Path(clip_name).as_posix() if clip_name else ""
        if (from_plan or status is not None) and status is not None and str(status) != _MATCHED_STATUS:
            skipped.append({"clip": _display_name(clip_name, root) if clip_name else None, "shot_id": shot_id, "status": str(status)})
            continue
        todo.append((shot_id or "", clip_name or "", shot_id is not None, bool(clip_name)))

    results: list[HandoffVerifyReport] = []
    for shot_raw, clip_name, has_shot, has_clip in sorted(todo, key=lambda t: (t[0], t[1])):
        shot_id = shot_raw if has_shot else None
        display = _display_name(clip_name, root) if clip_name else ""
        if shot_id is None:
            results.append(_single(display, None, [(CODE_NO_SHOT, "match entry has no shot_id")], {}))
            continue
        exp = index.get(shot_id)
        if exp is None:
            results.append(_single(display, shot_id,
                                   [(CODE_NO_EXPECTATION, f"no expectation for shot_id {shot_id!r}")], {}))
            continue
        if not has_clip:
            results.append(_single("", shot_id, [(CODE_NO_CLIP, "match entry has no clip")], {}))
            continue
        p = Path(clip_name)
        if root is not None and not p.is_absolute():
            p = root / p
        results.append(replace(verify_returned_clip(p, exp), clip=display))

    batch_failures = [f"{r.shot_id or '?'}:{r.clip}:{','.join(r.failures)}" for r in results if not r.passed]
    if not results:
        batch_failures.append(CODE_NOTHING_MATCHED)
    return HandoffVerifyReport(
        clip="",
        shot_id=None,
        passed=bool(results) and all(r.passed for r in results),
        failures=tuple(batch_failures),
        batch=True,
        results=tuple(results),
        skipped=tuple(sorted(skipped, key=lambda s: (str(s["clip"]), str(s["shot_id"]), s["status"]))),
    )
