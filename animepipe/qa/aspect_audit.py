"""Letterbox / pillarbox black-bar and aspect-ratio auditor (local, $0, offline).

detect_letterbox_bars(frame_array) measures top/bottom letterbox and left/right
pillarbox black bars on one decoded frame (H x W x 3 RGB or H x W luma, uint8).

audit_clip_aspect(clip_path) refuses symlink inputs (checked with is_symlink()
before any resolve()), probes the first video stream with ffprobe, decodes up to
three sample frames with ffmpeg, keeps the smallest bar thickness per side across
the samples (so a fade-to-black frame cannot fake a bar), compares the display
aspect ratio (storage aspect times sample aspect) against expected_aspect_ratio
within tolerance, and returns an AspectAuditReport.

Every child process runs with an explicit non-None timeout= and a daemon
threading.Timer watchdog; the watchdog is always cancelled in a finally block,
and after a kill the pipes are drained with communicate(timeout=5). Reports store
a portable, normalized relative path label: never an absolute host location and
never a '..' segment.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import numpy as np
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "AspectAuditError",
    "AspectAuditReport",
    "audit_clip_aspect",
    "detect_letterbox_bars",
]

DEFAULT_EXPECTED_ASPECT = 16.0 / 9.0
DEFAULT_TOLERANCE = 0.02
DEFAULT_LUMA_THRESHOLD = 16
DEFAULT_MIN_BAR_PX = 4
DEFAULT_TIMEOUT_S = 30.0
KILL_GRACE_S = 5.0
SAMPLE_FRACTIONS: tuple[float, ...] = (0.1, 0.5, 0.9)
MAX_FRAME_PIXELS = 64_000_000
_ROUND = 6

# ITU-R BT.601 luma weights.
_LUMA_WEIGHTS = (0.299, 0.587, 0.114)


class AspectAuditError(ValueError):
    """Raised when a clip input is missing, refused, invalid, or cannot be decoded."""


def _round(value: float) -> float:
    return round(float(value), _ROUND) + 0.0


def _check_number(value: Any, name: str, *, minimum: float, allow_zero: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AspectAuditError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise AspectAuditError(f"{name} must be finite")
    if allow_zero:
        if number < minimum:
            raise AspectAuditError(f"{name} must be >= {minimum:g}")
    elif number <= minimum:
        raise AspectAuditError(f"{name} must be > {minimum:g}")
    return number


def _check_int(value: Any, name: str, *, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise AspectAuditError(f"{name} must be an integer")
    number = int(value)
    if number < minimum:
        raise AspectAuditError(f"{name} must be >= {minimum}")
    if maximum is not None and number > maximum:
        raise AspectAuditError(f"{name} must be <= {maximum}")
    return number


def _check_timeout(timeout_s: Any) -> float:
    if timeout_s is None:
        raise AspectAuditError("timeout_s must be an explicit non-None timeout")
    return _check_number(timeout_s, "timeout_s", minimum=0.0, allow_zero=False)


def _portable_path(path: Path) -> str:
    """Return a portable POSIX label: relative, normalized, no '..', never absolute."""
    raw = str(path)
    parts = path.parts
    absolute = (
        path.is_absolute()
        or bool(path.drive)
        or raw.startswith("~")
        or PureWindowsPath(raw).is_absolute()
        or PurePosixPath(raw.replace("\\", "/")).is_absolute()
    )
    if absolute or any(part == ".." for part in parts):
        name = path.name
        return name if name and name not in (".", "..") else "."
    cleaned = [part for part in PurePosixPath(raw.replace("\\", "/")).parts if part != "."]
    if not cleaned:
        return path.name or "."
    return "/".join(cleaned)


# --------------------------------------------------------------------------- #
# Frame-level bar detection
# --------------------------------------------------------------------------- #
def _to_luma(frame_array: Any) -> np.ndarray:
    arr = np.asarray(frame_array)
    if arr.dtype == np.bool_ or not np.issubdtype(arr.dtype, np.number):
        raise AspectAuditError("frame_array must be a numeric image array")
    if np.issubdtype(arr.dtype, np.complexfloating):
        raise AspectAuditError("frame_array must not be complex")
    if arr.ndim == 2:
        luma = arr.astype(np.float64)
    elif arr.ndim == 3 and arr.shape[2] == 3:
        rgb = arr.astype(np.float64)
        luma = (
            _LUMA_WEIGHTS[0] * rgb[..., 0]
            + _LUMA_WEIGHTS[1] * rgb[..., 1]
            + _LUMA_WEIGHTS[2] * rgb[..., 2]
        )
    else:
        raise AspectAuditError("frame_array must have shape H x W or H x W x 3")
    if luma.shape[0] < 1 or luma.shape[1] < 1:
        raise AspectAuditError("frame_array must be non-empty")
    if not np.all(np.isfinite(luma)):
        raise AspectAuditError("frame_array must contain only finite values")
    return luma


def _leading_true(flags: np.ndarray) -> int:
    count = 0
    for flag in flags:
        if not flag:
            break
        count += 1
    return count


def detect_letterbox_bars(
    frame_array: Any,
    *,
    luma_threshold: int = DEFAULT_LUMA_THRESHOLD,
    min_bar_px: int = DEFAULT_MIN_BAR_PX,
) -> dict[str, Any]:
    """Measure black bars on one frame.

    A row (column) is a bar row (column) when every pixel in it has luma at or
    below luma_threshold. Bars are counted inward from each edge. A side counts
    as a letterbox/pillarbox bar only when it is at least min_bar_px thick and
    the frame is not entirely black (an all-black frame is reported with
    all_black=True and no bar flags).

    Returns a dict with keys top_bar_px, bottom_bar_px, left_bar_px,
    right_bar_px, has_letterbox, has_pillarbox and all_black.
    """
    threshold = _check_int(luma_threshold, "luma_threshold", minimum=0, maximum=255)
    min_bar = _check_int(min_bar_px, "min_bar_px", minimum=1)
    luma = _to_luma(frame_array)
    height, width = luma.shape
    dark = luma <= float(threshold)
    row_dark = np.all(dark, axis=1)
    col_dark = np.all(dark, axis=0)
    top = _leading_true(row_dark)
    bottom = _leading_true(row_dark[::-1])
    left = _leading_true(col_dark)
    right = _leading_true(col_dark[::-1])
    all_black = bool(np.all(dark))
    has_letterbox = (not all_black) and (top >= min_bar or bottom >= min_bar)
    has_pillarbox = (not all_black) and (left >= min_bar or right >= min_bar)
    return {
        "top_bar_px": int(top),
        "bottom_bar_px": int(bottom),
        "left_bar_px": int(left),
        "right_bar_px": int(right),
        "has_letterbox": bool(has_letterbox),
        "has_pillarbox": bool(has_pillarbox),
        "all_black": all_black,
    }


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class AspectAuditReport:
    """Deterministic aspect-ratio and black-bar audit result for one clip."""

    path: str
    width: int
    height: int
    display_aspect_ratio: float
    expected_aspect_ratio: float
    top_bar_px: int
    bottom_bar_px: int
    left_bar_px: int
    right_bar_px: int
    has_letterbox: bool
    has_pillarbox: bool
    passed: bool
    issues: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict with fixed key order and rounded floats."""
        return {
            "path": str(self.path),
            "width": int(self.width),
            "height": int(self.height),
            "display_aspect_ratio": _round(self.display_aspect_ratio),
            "expected_aspect_ratio": _round(self.expected_aspect_ratio),
            "top_bar_px": int(self.top_bar_px),
            "bottom_bar_px": int(self.bottom_bar_px),
            "left_bar_px": int(self.left_bar_px),
            "right_bar_px": int(self.right_bar_px),
            "has_letterbox": bool(self.has_letterbox),
            "has_pillarbox": bool(self.has_pillarbox),
            "passed": bool(self.passed),
            "issues": [str(issue) for issue in self.issues],
        }


# --------------------------------------------------------------------------- #
# Bounded child processes
# --------------------------------------------------------------------------- #
class _DeadlineWatchdog:
    """Kill a child process if it has not finished within timeout_s (deadline watchdog).

    Call cancel() in a finally block; expired is True when the deadline fired.
    """

    def __init__(self, proc: subprocess.Popen[bytes], timeout_s: float) -> None:
        self.proc = proc
        self.timeout_s = float(timeout_s)
        self._expired = threading.Event()
        self._timer = threading.Timer(self.timeout_s, self._expire)
        self._timer.daemon = True

    def _expire(self) -> None:
        self._expired.set()
        try:
            self.proc.kill()
        except OSError:
            pass

    def start(self) -> _DeadlineWatchdog:
        self._timer.start()
        return self

    def cancel(self) -> None:
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self._expired.is_set()


def _kill_and_drain(proc: subprocess.Popen[bytes]) -> tuple[bytes, bytes]:
    try:
        proc.kill()
    except OSError:
        pass
    try:
        out, err = proc.communicate(timeout=KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
        try:
            proc.wait(timeout=KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            pass
        out, err = b"", b""
    return out or b"", err or b""


def _run_bounded(cmd: list[str], timeout_s: float, label: str) -> tuple[int, bytes, bytes]:
    """Run cmd with an explicit timeout and a daemon watchdog; return code, stdout, stderr."""
    timeout = _check_timeout(timeout_s)
    try:
        proc = subprocess.Popen(
            pin_ffmpeg_args(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
    except OSError as exc:
        raise AspectAuditError(f"{label} could not be started") from exc
    watchdog = _DeadlineWatchdog(proc, timeout).start()
    timed_out = False
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            out, err = _kill_and_drain(proc)
    finally:
        watchdog.cancel()
    if timed_out or watchdog.expired:
        raise AspectAuditError(f"{label} timed out after {timeout:g} s")
    return int(proc.returncode), out or b"", err or b""


def _require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise AspectAuditError(f"{name} is not available on PATH")


# --------------------------------------------------------------------------- #
# Probing and sampling
# --------------------------------------------------------------------------- #
def _parse_ratio(text: Any) -> float | None:
    if not isinstance(text, str):
        return None
    cleaned = text.strip().replace("/", ":")
    if ":" not in cleaned:
        return None
    num_text, den_text = cleaned.split(":", 1)
    try:
        num, den = float(num_text), float(den_text)
    except ValueError:
        return None
    if not (math.isfinite(num) and math.isfinite(den)) or num <= 0.0 or den <= 0.0:
        return None
    return num / den


def _parse_duration(value: Any) -> float | None:
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(duration) or duration <= 0.0:
        return None
    return duration


@dataclass(frozen=True)
class _ProbeInfo:
    width: int
    height: int
    sample_aspect: float
    duration_s: float | None


def _probe_clip(path: Path, label: str, timeout_s: float) -> _ProbeInfo:
    _require_tool("ffprobe")
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,sample_aspect_ratio,duration:format=duration",
        "-of", "json", str(path),
    ]
    code, out, err = _run_bounded(cmd, timeout_s, "ffprobe")
    if code != 0:
        msg = err.decode("utf-8", "replace").strip()[-300:]
        raise AspectAuditError(f"ffprobe could not read {label}: {msg}")
    try:
        data = json.loads(out.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise AspectAuditError(f"ffprobe returned invalid metadata for {label}") from exc
    streams = data.get("streams") if isinstance(data, dict) else None
    if not streams:
        raise AspectAuditError(f"no video stream found in {label}")
    stream = streams[0]
    try:
        width = int(stream.get("width", 0))
        height = int(stream.get("height", 0))
    except (TypeError, ValueError) as exc:
        raise AspectAuditError(f"invalid video dimensions in {label}") from exc
    if width < 1 or height < 1:
        raise AspectAuditError(f"invalid video dimensions in {label}")
    if width * height > MAX_FRAME_PIXELS:
        raise AspectAuditError(f"frame too large to audit in {label}")
    sample_aspect = _parse_ratio(stream.get("sample_aspect_ratio")) or 1.0
    fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
    duration = _parse_duration(stream.get("duration"))
    if duration is None:
        duration = _parse_duration(fmt.get("duration"))
    return _ProbeInfo(width, height, sample_aspect, duration)


def _extract_frame(
    path: Path, label: str, info: _ProbeInfo, seek_s: float | None, timeout_s: float
) -> np.ndarray:
    _require_tool("ffmpeg")
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-noautorotate"]
    if seek_s is not None and seek_s > 0.0:
        cmd += ["-ss", f"{seek_s:.3f}"]
    cmd += [
        "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn", "-frames:v", "1",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    code, out, err = _run_bounded(cmd, timeout_s, "ffmpeg")
    frame_bytes = info.width * info.height * 3
    if code != 0 and len(out) < frame_bytes:
        msg = err.decode("utf-8", "replace").strip()[-300:]
        raise AspectAuditError(f"ffmpeg could not decode {label}: {msg}")
    if len(out) < frame_bytes:
        raise AspectAuditError(f"no frame decoded from {label}")
    return np.frombuffer(out[:frame_bytes], dtype=np.uint8).reshape(info.height, info.width, 3)


def _sample_frames(path: Path, label: str, info: _ProbeInfo, timeout_s: float) -> list[np.ndarray]:
    frames: list[np.ndarray] = []
    if info.duration_s is None:
        frames.append(_extract_frame(path, label, info, None, timeout_s))
        return frames
    for fraction in SAMPLE_FRACTIONS:
        try:
            frames.append(
                _extract_frame(path, label, info, info.duration_s * fraction, timeout_s)
            )
        except AspectAuditError:
            if not frames:
                raise
    if not frames:
        raise AspectAuditError(f"no frame decoded from {label}")
    return frames


def _check_input(clip_path: Any) -> Path:
    if not isinstance(clip_path, (str, Path)):
        raise AspectAuditError("clip_path must be a string or Path")
    path = Path(clip_path)
    label = _portable_path(path)
    # Refuse symlinks BEFORE any resolve() so a link can never redirect the read.
    if path.is_symlink():
        raise AspectAuditError(f"symlink inputs are refused: {label}")
    if not path.exists():
        raise AspectAuditError(f"clip not found: {label}")
    if not path.is_file():
        raise AspectAuditError(f"clip is not a regular file: {label}")
    return path


def audit_clip_aspect(
    clip_path: str | Path,
    *,
    expected_aspect_ratio: float = DEFAULT_EXPECTED_ASPECT,
    tolerance: float = DEFAULT_TOLERANCE,
    luma_threshold: int = DEFAULT_LUMA_THRESHOLD,
    min_bar_px: int = DEFAULT_MIN_BAR_PX,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> AspectAuditReport:
    """Audit one local clip for aspect-ratio mismatch and letterbox/pillarbox bars.

    The display aspect ratio is width * sample_aspect_ratio / height. Bars are
    the per-side minimum across up to three sampled frames. The report passes only
    when the aspect ratio is within tolerance and no bars are detected.
    """
    expected = _check_number(
        expected_aspect_ratio, "expected_aspect_ratio", minimum=0.0, allow_zero=False
    )
    tol = _check_number(tolerance, "tolerance", minimum=0.0, allow_zero=True)
    threshold = _check_int(luma_threshold, "luma_threshold", minimum=0, maximum=255)
    min_bar = _check_int(min_bar_px, "min_bar_px", minimum=1)
    timeout = _check_timeout(timeout_s)
    path = _check_input(clip_path)
    label = _portable_path(path)

    info = _probe_clip(path, label, timeout)
    frames = _sample_frames(path, label, info, timeout)
    detections = [
        detect_letterbox_bars(frame, luma_threshold=threshold, min_bar_px=min_bar)
        for frame in frames
    ]
    non_black = [d for d in detections if not d["all_black"]]
    pool = non_black or detections
    top = min(int(d["top_bar_px"]) for d in pool)
    bottom = min(int(d["bottom_bar_px"]) for d in pool)
    left = min(int(d["left_bar_px"]) for d in pool)
    right = min(int(d["right_bar_px"]) for d in pool)
    all_black = not non_black
    has_letterbox = (not all_black) and (top >= min_bar or bottom >= min_bar)
    has_pillarbox = (not all_black) and (left >= min_bar or right >= min_bar)

    display_aspect = (info.width * info.sample_aspect) / info.height
    issues: list[str] = []
    if abs(display_aspect - expected) > tol + 1e-12:
        issues.append(
            f"aspect_ratio_mismatch: display {_round(display_aspect)} vs expected "
            f"{_round(expected)} (tolerance {_round(tol)})"
        )
    if has_letterbox:
        issues.append(f"letterbox: top {top} px, bottom {bottom} px")
    if has_pillarbox:
        issues.append(f"pillarbox: left {left} px, right {right} px")
    if all_black:
        issues.append("all_sampled_frames_black")
    return AspectAuditReport(
        path=label,
        width=info.width,
        height=info.height,
        display_aspect_ratio=_round(display_aspect),
        expected_aspect_ratio=_round(expected),
        top_bar_px=top,
        bottom_bar_px=bottom,
        left_bar_px=left,
        right_bar_px=right,
        has_letterbox=has_letterbox,
        has_pillarbox=has_pillarbox,
        passed=not issues,
        issues=tuple(issues),
    )
