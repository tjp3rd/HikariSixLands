"""qa/frame_metrics: deterministic clip QA from decoded frames (NumPy + Pillow + ffmpeg/ffprobe).

Metrics reported by analyze_clip:
  - black_frame_ratio: share of frames whose mean luma is at or below BLACK_FRAME_LUMA_MAX.
  - frozen_dup_max_run: longest run of consecutive near-duplicate frame steps. A stretch of
    k identical frames gives k - 1; a clip with no repeated frames gives 0.
  - width, height, fps, pix_fmt: from the first video stream (ffprobe).
  - duration_s: container duration (falls back to stream duration, then frame_count / fps).
  - frame_count: number of frames actually decoded.
  - luminance_clipping_ratio: share of pixels (over all frames) with luma <= CLIP_LOW or
    luma >= CLIP_HIGH.
  - passed / warnings: threshold checks listed under the THRESHOLDS block below.

Frames are decoded to rgb24 with autorotation disabled so decoded size equals the
stream size reported by ffprobe.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

# Lossy codecs (H.264) make "identical" source frames differ by a few levels, so
# duplicate detection uses the same fixed tolerance as the PostRecipe dedup step.
DUP_MEAN_ABS_TOL = 0.5
DUP_MAX_ABS_TOL = 8

# Rec. 601 luma weights, matching the rest of the pipeline.
_LUMA_WEIGHTS = np.array([0.299, 0.587, 0.114], dtype=np.float32)

BLACK_FRAME_LUMA_MAX = 16.0
CLIP_LOW = 1.0
CLIP_HIGH = 254.0

# THRESHOLDS. Warnings never fail a clip; failures set passed=False and add a warning.
BLACK_FRAME_RATIO_WARN = 0.05
BLACK_FRAME_RATIO_FAIL = 0.50
# Animation held on 2s/3s repeats each drawing 1-2 times, so short runs are normal.
FROZEN_DUP_RUN_WARN = 6
FROZEN_DUP_RUN_FAIL = 24
LUMINANCE_CLIPPING_RATIO_WARN = 0.25
LUMINANCE_CLIPPING_RATIO_FAIL = 0.90

_RATIO_DECIMALS = 6


class ClipQAError(ValueError):
    """Raised when the input exists but is not a readable video with decodable frames."""


@dataclass
class ClipQAReport:
    black_frame_ratio: float
    frozen_dup_max_run: int
    width: int
    height: int
    fps: float
    pix_fmt: str
    duration_s: float
    frame_count: int
    luminance_clipping_ratio: float
    passed: bool
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "black_frame_ratio": float(self.black_frame_ratio),
            "frozen_dup_max_run": int(self.frozen_dup_max_run),
            "width": int(self.width),
            "height": int(self.height),
            "fps": float(self.fps),
            "pix_fmt": str(self.pix_fmt),
            "duration_s": float(self.duration_s),
            "frame_count": int(self.frame_count),
            "luminance_clipping_ratio": float(self.luminance_clipping_ratio),
            "passed": bool(self.passed),
            "warnings": [str(w) for w in self.warnings],
        }



_DECODE_TIMEOUT_S = 300

def _require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise ClipQAError(f"required tool not found on PATH: {name}")


def _validate_input(video_path: str | Path) -> Path:
    if not isinstance(video_path, (str, Path)):
        raise ValueError(f"video_path must be a str or Path, got {type(video_path).__name__}")
    if isinstance(video_path, str) and not video_path.strip():
        raise ValueError("video_path must not be empty")
    path = Path(video_path)
    if not path.exists():
        raise FileNotFoundError(f"video file not found: {path}")
    if not path.is_file():
        raise ValueError(f"video path is not a file: {path}")
    if path.stat().st_size == 0:
        raise ClipQAError(f"video file is empty: {path}")
    return path


def _probe(path: Path) -> dict[str, Any]:
    _require_tool("ffprobe")
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False, timeout=60,
    )
    if proc.returncode != 0:
        raise ClipQAError(f"ffprobe could not read video: {path}: {proc.stderr.strip()[-500:]}")
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ClipQAError(f"ffprobe returned invalid JSON for: {path}") from exc
    if not isinstance(info, dict):
        raise ClipQAError(f"ffprobe returned unexpected data for: {path}")
    return info


def _video_stream(info: dict[str, Any]) -> dict[str, Any] | None:
    for stream in info.get("streams", []):
        if isinstance(stream, dict) and stream.get("codec_type") == "video":
            # Skip attached pictures (cover art) which are single-frame video streams.
            if stream.get("disposition", {}).get("attached_pic", 0) == 1:
                continue
            return stream
    return None


def _parse_rate(value: Any) -> float:
    try:
        num, den = str(value).split("/")
        if float(den) != 0.0 and float(num) > 0.0:
            return float(num) / float(den)
    except ValueError:
        return 0.0
    return 0.0


def _fps_of(stream: dict[str, Any]) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        fps = _parse_rate(stream.get(key, "0/0"))
        if fps > 0.0:
            return fps
    return 0.0


def _positive_float(value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return 0.0
    return out if out > 0.0 else 0.0


def _luma(frame: np.ndarray) -> np.ndarray:
    return frame.astype(np.float32) @ _LUMA_WEIGHTS


def _near_equal(a: np.ndarray, b: np.ndarray) -> bool:
    diff = np.abs(a.astype(np.int16) - b.astype(np.int16))
    return bool(diff.mean() <= DUP_MEAN_ABS_TOL and diff.max() <= DUP_MAX_ABS_TOL)


class _DeadlineWatchdog:
    """Kill a child process if it has not finished within timeout_s (deadline watchdog).

    Guards blocking pipe reads/writes that happen before proc.wait(timeout=...).
    Call cancel() in a finally block; expired is True when the deadline fired.
    """

    def __init__(self, proc: subprocess.Popen, timeout_s: float) -> None:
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

    def start(self) -> "_DeadlineWatchdog":
        self._timer.start()
        return self

    def cancel(self) -> None:
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self._expired.is_set()


def _wait_with_timeout(proc: subprocess.Popen, timeout_s: float) -> int:
    """Wait for a child process with an explicit timeout; kill and reap it on expiry."""
    try:
        return proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise


def _decode_frames(path: Path, width: int, height: int) -> list[np.ndarray]:
    _require_tool("ffmpeg")
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-noautorotate", "-i", str(path),
        "-map", "0:v:0", "-an", "-sn", "-dn", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    frame_bytes = width * height * 3
    frames: list[np.ndarray] = []
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=err_file)
        watchdog = _DeadlineWatchdog(proc, _DECODE_TIMEOUT_S).start()
        try:
            if proc.stdout is None:
                proc.kill()
                raise ClipQAError("ffmpeg stdout pipe unavailable")
            while True:
                buf = proc.stdout.read(frame_bytes)
                if not buf:
                    break
                if len(buf) != frame_bytes:
                    proc.kill()
                    _wait_with_timeout(proc, _DECODE_TIMEOUT_S)
                    raise ClipQAError(f"truncated decoded frame in: {path}")
                image = Image.frombytes("RGB", (width, height), buf)
                frames.append(np.asarray(image, dtype=np.uint8))
        finally:
            watchdog.cancel()
            if proc.stdout is not None:
                proc.stdout.close()
            try:
                returncode = _wait_with_timeout(proc, _DECODE_TIMEOUT_S)
            except subprocess.TimeoutExpired as exc:
                raise ClipQAError(f"ffmpeg decode timed out after {_DECODE_TIMEOUT_S:g} s") from exc
        if watchdog.expired:
            raise ClipQAError(f"ffmpeg decode timed out after {_DECODE_TIMEOUT_S:g} s")
        err_file.seek(0)
        stderr = err_file.read().decode("utf-8", errors="replace")
    if returncode != 0:
        raise ClipQAError(f"ffmpeg could not decode video: {path}: {stderr.strip()[-500:]}")
    return frames


def _judge(
    black_frame_ratio: float, frozen_dup_max_run: int, clipping_ratio: float, fps: float,
) -> tuple[bool, list[str]]:
    warnings: list[str] = []
    passed = True

    if black_frame_ratio >= BLACK_FRAME_RATIO_FAIL:
        passed = False
        warnings.append(
            f"black_frame_ratio {black_frame_ratio:.4f} >= fail threshold {BLACK_FRAME_RATIO_FAIL}"
        )
    elif black_frame_ratio > BLACK_FRAME_RATIO_WARN:
        warnings.append(
            f"black_frame_ratio {black_frame_ratio:.4f} > warn threshold {BLACK_FRAME_RATIO_WARN}"
        )

    if frozen_dup_max_run >= FROZEN_DUP_RUN_FAIL:
        passed = False
        warnings.append(
            f"frozen_dup_max_run {frozen_dup_max_run} >= fail threshold {FROZEN_DUP_RUN_FAIL}"
        )
    elif frozen_dup_max_run >= FROZEN_DUP_RUN_WARN:
        warnings.append(
            f"frozen_dup_max_run {frozen_dup_max_run} >= warn threshold {FROZEN_DUP_RUN_WARN}"
        )

    if clipping_ratio >= LUMINANCE_CLIPPING_RATIO_FAIL:
        passed = False
        warnings.append(
            f"luminance_clipping_ratio {clipping_ratio:.4f} >= fail threshold "
            f"{LUMINANCE_CLIPPING_RATIO_FAIL}"
        )
    elif clipping_ratio > LUMINANCE_CLIPPING_RATIO_WARN:
        warnings.append(
            f"luminance_clipping_ratio {clipping_ratio:.4f} > warn threshold "
            f"{LUMINANCE_CLIPPING_RATIO_WARN}"
        )

    if fps <= 0.0:
        warnings.append("fps could not be determined from the video stream")

    return passed, warnings


def analyze_clip(video_path: str | Path) -> ClipQAReport:
    """Analyze one video clip and return a deterministic ClipQAReport.

    Raises FileNotFoundError if the path does not exist, ValueError if the path is
    not a usable file argument, and ClipQAError (a ValueError subclass) if the file
    is empty, unreadable, has no video stream, or decodes to zero frames.
    """
    path = _validate_input(video_path)
    info = _probe(path)
    stream = _video_stream(info)
    if stream is None:
        raise ClipQAError(f"no video stream found in: {path}")

    try:
        width = int(stream.get("width", 0))
        height = int(stream.get("height", 0))
    except (TypeError, ValueError) as exc:
        raise ClipQAError(f"invalid video dimensions in: {path}") from exc
    if width <= 0 or height <= 0:
        raise ClipQAError(f"invalid video dimensions {width}x{height} in: {path}")

    fps = _fps_of(stream)
    pix_fmt = str(stream.get("pix_fmt", "") or "")

    frames = _decode_frames(path, width, height)
    frame_count = len(frames)
    if frame_count == 0:
        raise ClipQAError(f"video decoded to zero frames: {path}")

    duration_s = _positive_float(info.get("format", {}).get("duration"))
    if duration_s == 0.0:
        duration_s = _positive_float(stream.get("duration"))
    if duration_s == 0.0 and fps > 0.0:
        duration_s = frame_count / fps

    black_frames = 0
    clipped_pixels = 0
    total_pixels = 0
    frozen_run = 0
    frozen_max = 0
    prev: np.ndarray | None = None
    for frame in frames:
        luma = _luma(frame)
        if float(luma.mean()) <= BLACK_FRAME_LUMA_MAX:
            black_frames += 1
        clipped_pixels += int(np.count_nonzero((luma <= CLIP_LOW) | (luma >= CLIP_HIGH)))
        total_pixels += int(luma.size)
        if prev is not None and _near_equal(prev, frame):
            frozen_run += 1
            frozen_max = max(frozen_max, frozen_run)
        else:
            frozen_run = 0
        prev = frame

    black_frame_ratio = round(black_frames / frame_count, _RATIO_DECIMALS)
    clipping_ratio = round(clipped_pixels / total_pixels, _RATIO_DECIMALS)
    fps = round(fps, _RATIO_DECIMALS)
    duration_s = round(duration_s, _RATIO_DECIMALS)

    passed, warnings = _judge(black_frame_ratio, frozen_max, clipping_ratio, fps)

    return ClipQAReport(
        black_frame_ratio=black_frame_ratio,
        frozen_dup_max_run=frozen_max,
        width=width,
        height=height,
        fps=fps,
        pix_fmt=pix_fmt,
        duration_s=duration_s,
        frame_count=frame_count,
        luminance_clipping_ratio=clipping_ratio,
        passed=passed,
        warnings=warnings,
    )


__all__ = [
    "ClipQAError",
    "ClipQAReport",
    "analyze_clip",
    "BLACK_FRAME_LUMA_MAX",
    "BLACK_FRAME_RATIO_FAIL",
    "BLACK_FRAME_RATIO_WARN",
    "CLIP_HIGH",
    "CLIP_LOW",
    "DUP_MAX_ABS_TOL",
    "DUP_MEAN_ABS_TOL",
    "FROZEN_DUP_RUN_FAIL",
    "FROZEN_DUP_RUN_WARN",
    "LUMINANCE_CLIPPING_RATIO_FAIL",
    "LUMINANCE_CLIPPING_RATIO_WARN",
]
