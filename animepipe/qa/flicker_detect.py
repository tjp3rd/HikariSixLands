"""qa/flicker_detect: deterministic temporal luminance/chroma flicker detector.

Detects unintended frame-to-frame brightness (luma) or colour (chroma) flicker in
skinned or generated video, while ignoring steady fades, steady colour shifts, and
hard cuts that do not bounce back.

Model:
  - Each frame is reduced to three channel means on the 0-255 scale: luma Y
    (BT.601) and the two chroma planes Cb and Cr.
  - d[i] is the change of a channel mean from frame i to frame i + 1.
  - A reversal at transition i (1 <= i) happens when d[i - 1] and d[i] have
    opposite signs and both have magnitude >= the channel threshold. The reversal
    is located at frame i (the middle frame of the three-frame window).
  - A reversal only counts as flicker when it belongs to a run of at least
    min_consecutive_reversals consecutive reversals (default 2). A single isolated
    reversal (for example a one-frame flash, or the dip between two hard cuts) is
    recorded as an isolated reversal but is not counted as flicker.

measure_frame_flicker(frames, ...) works on in-memory frames (NumPy arrays, Pillow
images, or image paths) and returns FlickerMetrics. audit_video_flicker(path, ...)
decodes a video with the local ffmpeg / ffprobe binaries (explicit timeouts plus a
daemon deadline watchdog) and returns a FlickerReport with metrics, a pass flag,
a severity label, flags, and warnings.

The module is pure local computation: NumPy, Pillow, and local ffmpeg / ffprobe.
It performs no network access and writes no files. Reports never embed absolute
input paths (only the file name, or a relative path), so identical input data
yields identical reports.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from numbers import Real
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "FlickerMetrics",
    "FlickerReport",
    "measure_frame_flicker",
    "audit_video_flicker",
]

# Minimum absolute change (0-255 scale) of the per-frame mean luma for a delta to
# take part in a reversal. Lossy codecs add small frame-to-frame noise.
DEFAULT_LUMA_THRESHOLD = 2.0

# Minimum absolute change (0-255 scale) of a per-frame mean chroma plane (Cb or Cr).
DEFAULT_CHROMA_THRESHOLD = 1.5

# Minimum number of consecutive reversals that form a flicker run.
DEFAULT_MIN_CONSECUTIVE_REVERSALS = 2

# Flicker ratio (flicker transitions / possible reversal slots) above which a
# channel is flagged.
DEFAULT_MAX_FLICKER_RATIO = 0.10

DEFAULT_FPS = 24.0

SEVERITY_NONE = "none"
SEVERITY_LOW = "low"
SEVERITY_HIGH = "high"
_HIGH_SEVERITY_RATIO = 0.50

FLAG_LUMA_FLICKER = "luma_flicker"
FLAG_CHROMA_FLICKER = "chroma_flicker"
FLAG_INSUFFICIENT_FRAMES = "insufficient_frames"

_MIN_FRAMES_FOR_REVERSAL = 3
_ROUND = 6
_PROBE_TIMEOUT_S = 60
_DECODE_TIMEOUT_S = 300
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"})

# BT.601 luma weights and chroma offsets.
_LUMA_WEIGHTS = np.array([0.299, 0.587, 0.114], dtype=np.float64)
_CB_WEIGHTS = np.array([-0.168736, -0.331264, 0.5], dtype=np.float64)
_CR_WEIGHTS = np.array([0.5, -0.418688, -0.081312], dtype=np.float64)


class FlickerDetectError(ValueError):
    """Raised when inputs are missing, unreadable, or invalid."""


def _round(value: float) -> float:
    return round(float(value), _ROUND) + 0.0


def _check_number(value: Any, name: str, *, minimum: float, inclusive: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise FlickerDetectError(f"{name} must be a number")
    out = float(value)
    if not math.isfinite(out):
        raise FlickerDetectError(f"{name} must be finite")
    if inclusive and out < minimum:
        raise FlickerDetectError(f"{name} must be >= {minimum:g}")
    if not inclusive and out <= minimum:
        raise FlickerDetectError(f"{name} must be > {minimum:g}")
    return out


def _check_int(value: Any, name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise FlickerDetectError(f"{name} must be an integer")
    out = int(value)
    if out < minimum:
        raise FlickerDetectError(f"{name} must be >= {minimum}")
    return out


# --------------------------------------------------------------------------- reports


@dataclass(frozen=True)
class FlickerMetrics:
    """Temporal flicker measurements for one frame sequence."""

    frame_count: int
    fps: float
    reversal_slots: int
    mean_luma: float
    temporal_luma_std: float
    mean_abs_luma_delta: float
    max_abs_luma_delta: float
    mean_abs_chroma_delta: float
    max_abs_chroma_delta: float
    luma_flicker_count: int
    chroma_flicker_count: int
    luma_flicker_ratio: float
    chroma_flicker_ratio: float
    luma_flicker_amplitude: float
    chroma_flicker_amplitude: float
    luma_isolated_reversals: int
    chroma_isolated_reversals: int
    flicker_score: float
    luma_flicker_frames: tuple[int, ...]
    chroma_flicker_frames: tuple[int, ...]
    luma_threshold: float
    chroma_threshold: float
    min_consecutive_reversals: int

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "frame_count": int(self.frame_count),
            "fps": _round(self.fps),
            "reversal_slots": int(self.reversal_slots),
            "mean_luma": _round(self.mean_luma),
            "temporal_luma_std": _round(self.temporal_luma_std),
            "mean_abs_luma_delta": _round(self.mean_abs_luma_delta),
            "max_abs_luma_delta": _round(self.max_abs_luma_delta),
            "mean_abs_chroma_delta": _round(self.mean_abs_chroma_delta),
            "max_abs_chroma_delta": _round(self.max_abs_chroma_delta),
            "luma_flicker_count": int(self.luma_flicker_count),
            "chroma_flicker_count": int(self.chroma_flicker_count),
            "luma_flicker_ratio": _round(self.luma_flicker_ratio),
            "chroma_flicker_ratio": _round(self.chroma_flicker_ratio),
            "luma_flicker_amplitude": _round(self.luma_flicker_amplitude),
            "chroma_flicker_amplitude": _round(self.chroma_flicker_amplitude),
            "luma_isolated_reversals": int(self.luma_isolated_reversals),
            "chroma_isolated_reversals": int(self.chroma_isolated_reversals),
            "flicker_score": _round(self.flicker_score),
            "luma_flicker_frames": [int(i) for i in self.luma_flicker_frames],
            "chroma_flicker_frames": [int(i) for i in self.chroma_flicker_frames],
            "luma_threshold": _round(self.luma_threshold),
            "chroma_threshold": _round(self.chroma_threshold),
            "min_consecutive_reversals": int(self.min_consecutive_reversals),
        }


@dataclass(frozen=True)
class FlickerReport:
    """Flicker audit verdict for one video."""

    source: str
    width: int
    height: int
    metrics: FlickerMetrics
    passed: bool
    severity: str
    flags: tuple[str, ...]
    warnings: tuple[str, ...]
    max_flicker_ratio: float

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "source": str(self.source),
            "width": int(self.width),
            "height": int(self.height),
            "metrics": self.metrics.to_dict(),
            "passed": bool(self.passed),
            "severity": str(self.severity),
            "flags": [str(f) for f in self.flags],
            "warnings": [str(w) for w in self.warnings],
            "max_flicker_ratio": _round(self.max_flicker_ratio),
        }

    def to_json(self) -> str:
        """Return the report as deterministic JSON text."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=False) + "\n"


# --------------------------------------------------------------------------- frames


def _require_file(path: Path, label: str) -> Path:
    if not path.is_file():
        raise FlickerDetectError(f"{label} not found: {path.name}")
    return path


def _to_rgb(frame: Any) -> np.ndarray:
    if isinstance(frame, (str, Path)):
        path = _require_file(Path(frame), "frame image")
        try:
            with Image.open(path) as img:
                arr = np.asarray(img.convert("RGB"), dtype=np.uint8)
        except (OSError, ValueError) as exc:
            raise FlickerDetectError(f"could not read frame image: {path.name}") from exc
    elif isinstance(frame, Image.Image):
        arr = np.asarray(frame.convert("RGB"), dtype=np.uint8)
    else:
        arr = np.asarray(frame)
    if arr.dtype.kind not in "iufb":
        raise FlickerDetectError("frames must contain numeric pixel values")
    data = arr.astype(np.float64)
    if arr.dtype.kind == "f" and data.size and float(np.nanmax(data)) <= 1.0:
        data = data * 255.0
    data = np.nan_to_num(data, nan=0.0, posinf=255.0, neginf=0.0)
    data = np.clip(data, 0.0, 255.0)
    if data.ndim == 2:
        return np.repeat(data[:, :, None], 3, axis=2)
    if data.ndim == 3 and data.shape[2] in (1, 3, 4):
        if data.shape[0] < 1 or data.shape[1] < 1:
            raise FlickerDetectError("frames must have non-zero width and height")
        if data.shape[2] == 1:
            return np.repeat(data, 3, axis=2)
        return data[:, :, :3]
    raise FlickerDetectError(f"unsupported frame shape {tuple(arr.shape)}")


def _channel_means(rgb: np.ndarray) -> tuple[float, float, float]:
    pixels = rgb.reshape(-1, 3)
    mean_rgb = pixels.mean(axis=0)
    y = float(mean_rgb @ _LUMA_WEIGHTS)
    cb = float(mean_rgb @ _CB_WEIGHTS) + 128.0
    cr = float(mean_rgb @ _CR_WEIGHTS) + 128.0
    return y, cb, cr


# --------------------------------------------------------------------------- reversals


def _reversal_mask(deltas: np.ndarray, threshold: float) -> list[bool]:
    """reversal[k] is True when transition k + 1 reverses direction against transition k."""
    out: list[bool] = []
    for k in range(max(len(deltas) - 1, 0)):
        a = float(deltas[k])
        b = float(deltas[k + 1])
        out.append(a * b < 0.0 and abs(a) >= threshold and abs(b) >= threshold)
    return out


@dataclass(frozen=True)
class _ChannelResult:
    flicker_frames: tuple[int, ...]
    isolated: int
    amplitude: float


def _runs(mask: Sequence[bool]) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for idx, flag in enumerate(list(mask) + [False]):
        if flag and start is None:
            start = idx
        elif not flag and start is not None:
            runs.append((start, idx))
            start = None
    return runs


def _classify(mask: Sequence[bool], deltas: np.ndarray, min_run: int) -> _ChannelResult:
    frames: list[int] = []
    isolated = 0
    amplitudes: list[float] = []
    for start, end in _runs(mask):
        length = end - start
        if length >= min_run:
            for k in range(start, end):
                frames.append(k + 1)
                amplitudes.append((abs(float(deltas[k])) + abs(float(deltas[k + 1]))) / 2.0)
        else:
            isolated += length
    amplitude = float(np.mean(amplitudes)) if amplitudes else 0.0
    return _ChannelResult(tuple(frames), isolated, amplitude)


def _channel_flicker(
    series_a: np.ndarray, series_b: np.ndarray | None, threshold: float, min_run: int
) -> _ChannelResult:
    """Flicker for one channel, or the union of two chroma planes when series_b is given."""
    deltas_a = np.diff(series_a)
    mask_a = _reversal_mask(deltas_a, threshold)
    if series_b is None:
        return _classify(mask_a, deltas_a, min_run)
    deltas_b = np.diff(series_b)
    mask_b = _reversal_mask(deltas_b, threshold)
    frames: list[int] = []
    isolated = 0
    amplitudes: list[float] = []
    union = [a or b for a, b in zip(mask_a, mask_b, strict=True)]
    for start, end in _runs(union):
        length = end - start
        if length >= min_run:
            for k in range(start, end):
                frames.append(k + 1)
                amp_a = (abs(float(deltas_a[k])) + abs(float(deltas_a[k + 1]))) / 2.0
                amp_b = (abs(float(deltas_b[k])) + abs(float(deltas_b[k + 1]))) / 2.0
                amplitudes.append(max(amp_a, amp_b))
        else:
            isolated += length
    amplitude = float(np.mean(amplitudes)) if amplitudes else 0.0
    return _ChannelResult(tuple(frames), isolated, amplitude)


def measure_frame_flicker(
    frames: Sequence[Any],
    *,
    fps: float = DEFAULT_FPS,
    luma_threshold: float = DEFAULT_LUMA_THRESHOLD,
    chroma_threshold: float = DEFAULT_CHROMA_THRESHOLD,
    min_consecutive_reversals: int = DEFAULT_MIN_CONSECUTIVE_REVERSALS,
) -> FlickerMetrics:
    """Measure temporal luma/chroma flicker over a sequence of frames.

    frames is a non-empty sequence of NumPy arrays (HxW, HxWx1, HxWx3 or HxWx4;
    float arrays whose maximum is <= 1.0 are treated as [0, 1]), Pillow images, or
    image paths. Returns FlickerMetrics; raises FlickerDetectError on invalid input.
    """
    fps_v = _check_number(fps, "fps", minimum=0.0, inclusive=False)
    luma_thr = _check_number(luma_threshold, "luma_threshold", minimum=0.0, inclusive=False)
    chroma_thr = _check_number(
        chroma_threshold, "chroma_threshold", minimum=0.0, inclusive=False
    )
    min_run = _check_int(min_consecutive_reversals, "min_consecutive_reversals", minimum=1)
    if isinstance(frames, (str, bytes, Path)) or not isinstance(frames, Sequence):
        if not isinstance(frames, np.ndarray) or frames.ndim < 3:
            raise FlickerDetectError("frames must be a sequence of frames")
    items = list(frames)
    if not items:
        raise FlickerDetectError("frames must contain at least one frame")

    ys: list[float] = []
    cbs: list[float] = []
    crs: list[float] = []
    shape: tuple[int, int] | None = None
    for item in items:
        rgb = _to_rgb(item)
        if shape is None:
            shape = (rgb.shape[0], rgb.shape[1])
        elif (rgb.shape[0], rgb.shape[1]) != shape:
            raise FlickerDetectError("all frames must have the same width and height")
        y, cb, cr = _channel_means(rgb)
        ys.append(y)
        cbs.append(cb)
        crs.append(cr)

    y_arr = np.asarray(ys, dtype=np.float64)
    cb_arr = np.asarray(cbs, dtype=np.float64)
    cr_arr = np.asarray(crs, dtype=np.float64)
    n = len(items)
    slots = max(n - 2, 0)

    luma_d = np.abs(np.diff(y_arr))
    chroma_d = np.maximum(np.abs(np.diff(cb_arr)), np.abs(np.diff(cr_arr)))

    luma = _channel_flicker(y_arr, None, luma_thr, min_run)
    chroma = _channel_flicker(cb_arr, cr_arr, chroma_thr, min_run)

    luma_ratio = len(luma.flicker_frames) / slots if slots else 0.0
    chroma_ratio = len(chroma.flicker_frames) / slots if slots else 0.0
    score = 100.0 * max(luma_ratio, chroma_ratio)

    return FlickerMetrics(
        frame_count=n,
        fps=fps_v,
        reversal_slots=slots,
        mean_luma=float(y_arr.mean()),
        temporal_luma_std=float(y_arr.std()),
        mean_abs_luma_delta=float(luma_d.mean()) if luma_d.size else 0.0,
        max_abs_luma_delta=float(luma_d.max()) if luma_d.size else 0.0,
        mean_abs_chroma_delta=float(chroma_d.mean()) if chroma_d.size else 0.0,
        max_abs_chroma_delta=float(chroma_d.max()) if chroma_d.size else 0.0,
        luma_flicker_count=len(luma.flicker_frames),
        chroma_flicker_count=len(chroma.flicker_frames),
        luma_flicker_ratio=luma_ratio,
        chroma_flicker_ratio=chroma_ratio,
        luma_flicker_amplitude=luma.amplitude,
        chroma_flicker_amplitude=chroma.amplitude,
        luma_isolated_reversals=luma.isolated,
        chroma_isolated_reversals=chroma.isolated,
        flicker_score=score,
        luma_flicker_frames=luma.flicker_frames,
        chroma_flicker_frames=chroma.flicker_frames,
        luma_threshold=luma_thr,
        chroma_threshold=chroma_thr,
        min_consecutive_reversals=min_run,
    )


# --------------------------------------------------------------------------- video decode


def _require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise FlickerDetectError(f"required tool not found on PATH: {name}")


def _parse_rate(value: Any) -> float:
    try:
        num, den = str(value).split("/")
        if float(den) != 0.0 and float(num) > 0.0:
            return float(num) / float(den)
    except ValueError:
        return 0.0
    return 0.0


def _probe_video(path: Path) -> tuple[int, int, float]:
    _require_tool("ffprobe")
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=_PROBE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as exc:
        raise FlickerDetectError(
            f"ffprobe timed out after {_PROBE_TIMEOUT_S:g} s: {path.name}"
        ) from exc
    if proc.returncode != 0:
        raise FlickerDetectError(f"ffprobe could not read media: {path.name}")
    try:
        info = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise FlickerDetectError(f"ffprobe returned invalid JSON for: {path.name}") from exc
    if not isinstance(info, dict):
        raise FlickerDetectError(f"ffprobe returned unexpected data for: {path.name}")
    streams = [
        s
        for s in info.get("streams", [])
        if isinstance(s, dict)
        and s.get("codec_type") == "video"
        and s.get("disposition", {}).get("attached_pic", 0) != 1
    ]
    if not streams:
        raise FlickerDetectError(f"no video stream found in {path.name}")
    stream = streams[0]
    try:
        width = int(stream.get("width", 0))
        height = int(stream.get("height", 0))
    except (TypeError, ValueError) as exc:
        raise FlickerDetectError(f"invalid video size in {path.name}") from exc
    if width < 1 or height < 1:
        raise FlickerDetectError(f"invalid video size in {path.name}")
    fps = 0.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        fps = _parse_rate(stream.get(key, "0/0"))
        if fps > 0.0:
            break
    return width, height, fps


class _DeadlineWatchdog:
    """Kill a child process if it has not finished within timeout_s (deadline watchdog).

    Guards blocking pipe reads that happen before proc.wait(timeout=...).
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


def _wait_with_timeout(proc: subprocess.Popen[bytes], timeout_s: float) -> int:
    """Wait for a child process with an explicit timeout; kill and reap it on expiry."""
    try:
        return proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise


def _decode_video(
    path: Path, timeout_s: float, max_frames: int | None
) -> tuple[list[np.ndarray], int, int, float]:
    width, height, fps = _probe_video(path)
    _require_tool("ffmpeg")
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-noautorotate", "-i", str(path),
        "-map", "0:v:0", "-an", "-sn", "-dn",
    ]
    if max_frames is not None:
        cmd += ["-frames:v", str(max_frames)]
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    frame_bytes = width * height * 3
    frames: list[np.ndarray] = []
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=err_file)
        watchdog = _DeadlineWatchdog(proc, timeout_s).start()
        try:
            if proc.stdout is None:
                proc.kill()
                raise FlickerDetectError("ffmpeg stdout pipe unavailable")
            while True:
                buf = proc.stdout.read(frame_bytes)
                if not buf:
                    break
                if len(buf) != frame_bytes:
                    proc.kill()
                    raise FlickerDetectError(f"truncated decoded frame in: {path.name}")
                frames.append(
                    np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 3).copy()
                )
                if max_frames is not None and len(frames) >= max_frames:
                    proc.kill()
                    break
        finally:
            watchdog.cancel()
            if proc.stdout is not None:
                proc.stdout.close()
            try:
                returncode = _wait_with_timeout(proc, timeout_s)
            except subprocess.TimeoutExpired as exc:
                raise FlickerDetectError(
                    f"ffmpeg decode timed out after {timeout_s:g} s"
                ) from exc
        if watchdog.expired:
            raise FlickerDetectError(f"ffmpeg decode timed out after {timeout_s:g} s")
        err_file.seek(0)
        stderr = err_file.read().decode("utf-8", errors="replace")
    stopped_early = max_frames is not None and len(frames) >= max_frames
    if returncode != 0 and not (stopped_early and frames):
        raise FlickerDetectError(
            f"ffmpeg could not decode video: {path.name}: {stderr.strip()[-200:]}"
        )
    if not frames:
        raise FlickerDetectError(f"no frames decoded from {path.name}")
    return frames, width, height, fps


def _portable_source(path: Path) -> str:
    """Return a portable report label: the relative path as given, else the file name."""
    if path.is_absolute() or path.drive or any(part == ".." for part in path.parts):
        return path.name
    return path.as_posix()


def audit_video_flicker(
    video_path: str | Path,
    *,
    fps: float | None = None,
    luma_threshold: float = DEFAULT_LUMA_THRESHOLD,
    chroma_threshold: float = DEFAULT_CHROMA_THRESHOLD,
    min_consecutive_reversals: int = DEFAULT_MIN_CONSECUTIVE_REVERSALS,
    max_flicker_ratio: float = DEFAULT_MAX_FLICKER_RATIO,
    max_frames: int | None = None,
    timeout_s: float = _DECODE_TIMEOUT_S,
) -> FlickerReport:
    """Decode a video with ffmpeg and audit it for temporal luma/chroma flicker.

    fps=None uses the probed stream frame rate (falling back to DEFAULT_FPS).
    max_frames limits how many frames are decoded from the start of the video.
    The report's source field is the file name for absolute paths, otherwise the
    relative path as given.
    """
    if not isinstance(video_path, (str, Path)):
        raise FlickerDetectError("video_path must be a path")
    path = Path(video_path)
    _require_file(path, "video")
    if path.suffix.lower() in _IMAGE_SUFFIXES:
        raise FlickerDetectError(f"video_path is a still image, not a video: {path.name}")
    max_ratio = _check_number(max_flicker_ratio, "max_flicker_ratio", minimum=0.0, inclusive=True)
    if max_ratio > 1.0:
        raise FlickerDetectError("max_flicker_ratio must be <= 1")
    timeout_v = _check_number(timeout_s, "timeout_s", minimum=0.0, inclusive=False)
    limit = None if max_frames is None else _check_int(max_frames, "max_frames", minimum=1)

    frames, width, height, probed_fps = _decode_video(path, timeout_v, limit)
    if fps is not None:
        fps_v = _check_number(fps, "fps", minimum=0.0, inclusive=False)
    else:
        fps_v = probed_fps if probed_fps > 0.0 else DEFAULT_FPS
    metrics = measure_frame_flicker(
        frames,
        fps=fps_v,
        luma_threshold=luma_threshold,
        chroma_threshold=chroma_threshold,
        min_consecutive_reversals=min_consecutive_reversals,
    )

    flags: list[str] = []
    warnings: list[str] = []
    if metrics.frame_count < _MIN_FRAMES_FOR_REVERSAL:
        flags.append(FLAG_INSUFFICIENT_FRAMES)
        warnings.append(
            f"only {metrics.frame_count} frame(s) decoded; at least "
            f"{_MIN_FRAMES_FOR_REVERSAL} are needed to detect flicker"
        )
    if metrics.luma_flicker_ratio > max_ratio:
        flags.append(FLAG_LUMA_FLICKER)
        warnings.append(
            f"luma flicker on {metrics.luma_flicker_count} of {metrics.reversal_slots} "
            f"transitions (ratio {metrics.luma_flicker_ratio:.3f} > {max_ratio:g})"
        )
    if metrics.chroma_flicker_ratio > max_ratio:
        flags.append(FLAG_CHROMA_FLICKER)
        warnings.append(
            f"chroma flicker on {metrics.chroma_flicker_count} of {metrics.reversal_slots} "
            f"transitions (ratio {metrics.chroma_flicker_ratio:.3f} > {max_ratio:g})"
        )
    worst = max(metrics.luma_flicker_ratio, metrics.chroma_flicker_ratio)
    if worst <= max_ratio:
        severity = SEVERITY_NONE
    elif worst < _HIGH_SEVERITY_RATIO:
        severity = SEVERITY_LOW
    else:
        severity = SEVERITY_HIGH
    passed = FLAG_LUMA_FLICKER not in flags and FLAG_CHROMA_FLICKER not in flags

    return FlickerReport(
        source=_portable_source(path),
        width=width,
        height=height,
        metrics=metrics,
        passed=passed,
        severity=severity,
        flags=tuple(flags),
        warnings=tuple(warnings),
        max_flicker_ratio=max_ratio,
    )
