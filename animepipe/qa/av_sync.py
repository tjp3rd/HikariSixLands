"""qa/av_sync: deterministic lip-sync alignment and A/V drift detector.

Compares an audio speech-activity envelope with the mouth-region motion energy of a
frame sequence on a common per-frame time grid, then reports:

- the cross-correlation lag between the two envelopes (in frames and seconds),
- whether that lag exceeds the drift tolerance (av_drift_flagged),
- whether the mouth stays frozen while the audio carries speech
  (frozen_mouth_detected),
- whether the two envelopes correlate too weakly to trust the lag
  (low_correlation).

Sign convention: a positive lag_frames / lag_s means the mouth motion happens
*after* the matching speech activity (the picture is late relative to the audio); a
negative lag means the mouth motion leads the audio.

Inputs are arrays or files. Audio may be a 1-D / 2-D NumPy sample array in [-1, 1]
(with sample_rate_hz), an integer-PCM WAV path, or any audio ffmpeg can decode.
Frames may be a sequence of NumPy arrays / Pillow images / image paths, or a video
path decoded with ffmpeg. When frames is a media path and audio is None, the audio
track of that media file is used.

The module is pure local computation: NumPy, Pillow, stdlib wave, and the local
ffmpeg / ffprobe binaries. It performs no network access and writes no files.
Reports never embed input paths, so identical input data yields identical reports.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
import threading
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

# --------------------------------------------------------------------------- thresholds

# Maximum absolute lag (seconds) accepted before A/V drift is flagged.
# The default is 2 frames at 24 fps, about the limit of perceptible lip-sync error.
DEFAULT_DRIFT_TOLERANCE_S = 2.0 / 24.0

# Largest lag (seconds) searched by the cross-correlation in either direction.
DEFAULT_MAX_LAG_S = 0.5

# Peak normalized correlation below this value makes the lag untrustworthy.
MIN_CORRELATION = 0.30

# A frame is speech-active when its RMS is above the silence floor and at least
# this fraction of the loudest frame's RMS.
SPEECH_RELATIVE_THRESHOLD = 0.10

# Absolute silence floor for a frame RMS (about -50 dBFS).
SPEECH_SILENCE_RMS = 10.0 ** (-50.0 / 20.0)

# Mean mouth-region motion energy (mean absolute luma change, 0-255 scale) at or below
# this value counts as a still mouth. Lossy codecs add small frame-to-frame noise.
FROZEN_MOUTH_MOTION_MAX = 0.5

# Frozen-mouth detection needs at least this many speech-active frames.
MIN_SPEECH_FRAMES_FOR_FROZEN = 3

# Default mouth region as fractions of (x, y, width, height) of the frame:
# horizontally centred lower-middle band.
DEFAULT_MOUTH_REGION: tuple[float, float, float, float] = (0.30, 0.50, 0.40, 0.35)

DEFAULT_SAMPLE_RATE_HZ = 48000

_LUMA_WEIGHTS = np.array([0.299, 0.587, 0.114], dtype=np.float64)
_ROUND = 6
_TIE_EPS = 1e-9
_PROBE_TIMEOUT_S = 60
_DECODE_TIMEOUT_S = 300
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"})

FLAG_AV_DRIFT = "av_drift"
FLAG_FROZEN_MOUTH = "frozen_mouth"
FLAG_LOW_CORRELATION = "low_correlation"
FLAG_NO_SPEECH = "no_speech"


class AvSyncError(ValueError):
    """Raised when inputs are missing, unreadable, or inconsistent."""


def _round(value: float) -> float:
    return round(float(value), _ROUND) + 0.0


# --------------------------------------------------------------------------- reports


@dataclass(frozen=True)
class SpeechWindow:
    """One contiguous speech-active span, half-open [start_frame, end_frame)."""

    start_frame: int
    end_frame: int
    start_s: float
    end_s: float

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "start_frame": int(self.start_frame),
            "end_frame": int(self.end_frame),
            "start_s": _round(self.start_s),
            "end_s": _round(self.end_s),
        }


@dataclass
class AvSyncReport:
    """Deterministic lip-sync / A/V drift result for one shot."""

    fps: float
    frame_count: int
    analyzed_frames: int
    mouth_region_px: tuple[int, int, int, int]
    speech_windows: list[SpeechWindow]
    speech_frame_count: int
    lag_frames: int | None
    lag_s: float | None
    peak_correlation: float | None
    zero_lag_correlation: float | None
    drift_tolerance_s: float
    max_lag_s: float
    av_drift_flagged: bool
    frozen_mouth_detected: bool
    low_correlation: bool
    mouth_motion_mean: float
    mouth_motion_during_speech: float | None
    passed: bool
    flags: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order and rounded floats."""
        return {
            "fps": _round(self.fps),
            "frame_count": int(self.frame_count),
            "analyzed_frames": int(self.analyzed_frames),
            "mouth_region_px": [int(v) for v in self.mouth_region_px],
            "speech_windows": [w.to_dict() for w in self.speech_windows],
            "speech_frame_count": int(self.speech_frame_count),
            "lag_frames": None if self.lag_frames is None else int(self.lag_frames),
            "lag_s": None if self.lag_s is None else _round(self.lag_s),
            "peak_correlation": (
                None if self.peak_correlation is None else _round(self.peak_correlation)
            ),
            "zero_lag_correlation": (
                None if self.zero_lag_correlation is None else _round(self.zero_lag_correlation)
            ),
            "drift_tolerance_s": _round(self.drift_tolerance_s),
            "max_lag_s": _round(self.max_lag_s),
            "av_drift_flagged": bool(self.av_drift_flagged),
            "frozen_mouth_detected": bool(self.frozen_mouth_detected),
            "low_correlation": bool(self.low_correlation),
            "mouth_motion_mean": _round(self.mouth_motion_mean),
            "mouth_motion_during_speech": (
                None
                if self.mouth_motion_during_speech is None
                else _round(self.mouth_motion_during_speech)
            ),
            "passed": bool(self.passed),
            "flags": [str(f) for f in self.flags],
            "warnings": [str(w) for w in self.warnings],
        }


# --------------------------------------------------------------------------- validation


def _check_number(value: Any, label: str, *, positive: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise AvSyncError(f"{label} must be a number, got {type(value).__name__}")
    out = float(value)
    if not math.isfinite(out):
        raise AvSyncError(f"{label} must be finite, got {value!r}")
    if positive and out <= 0.0:
        raise AvSyncError(f"{label} must be > 0, got {value!r}")
    if not positive and out < 0.0:
        raise AvSyncError(f"{label} must be >= 0, got {value!r}")
    return out


def _check_fps(fps: Any) -> float:
    return _check_number(fps, "fps", positive=True)


# --------------------------------------------------------------------------- audio


def _looks_like_wav(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
    except OSError:
        return False
    return len(head) == 12 and head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE"


def _read_pcm_wav(path: Path) -> tuple[np.ndarray, int] | None:
    """Read integer PCM WAV as mono float64 in [-1, 1]; None if not integer PCM WAV."""
    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError, OSError):
        return None
    if channels < 1 or rate < 1 or width not in (1, 2, 3, 4):
        return None
    if width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
    elif width == 2:
        usable = len(raw) - (len(raw) % 2)
        data = np.frombuffer(raw[:usable], dtype="<i2").astype(np.float64) / 32768.0
    elif width == 3:
        usable = len(raw) - (len(raw) % 3)
        b = np.frombuffer(raw[:usable], dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        ints = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        ints = np.where(ints >= 1 << 23, ints - (1 << 24), ints)
        data = ints.astype(np.float64) / float(1 << 23)
    else:
        usable = len(raw) - (len(raw) % 4)
        data = np.frombuffer(raw[:usable], dtype="<i4").astype(np.float64) / float(1 << 31)
    frames = data.size // channels
    mono = data[: frames * channels].reshape(frames, channels).mean(axis=1)
    return mono, int(rate)


def _require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise AvSyncError(f"required tool not found on PATH: {name}")


def _probe(path: Path) -> dict[str, Any]:
    _require_tool("ffprobe")
    proc = subprocess.run(
        pin_ffmpeg_args(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        timeout=_PROBE_TIMEOUT_S,
    )
    if proc.returncode != 0:
        raise AvSyncError(f"ffprobe could not read media: {path.name}")
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AvSyncError(f"ffprobe returned invalid JSON for: {path.name}") from exc
    if not isinstance(info, dict):
        raise AvSyncError(f"ffprobe returned unexpected data for: {path.name}")
    return info


def _streams(info: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for stream in info.get("streams", []):
        if isinstance(stream, dict) and stream.get("codec_type") == kind:
            if stream.get("disposition", {}).get("attached_pic", 0) == 1:
                continue
            out.append(stream)
    return out


def _decode_audio_ffmpeg(path: Path) -> tuple[np.ndarray, int]:
    info = _probe(path)
    streams = _streams(info, "audio")
    if not streams:
        raise AvSyncError(f"no audio stream found in {path.name}")
    try:
        rate = int(streams[0].get("sample_rate", 0))
    except (TypeError, ValueError) as exc:
        raise AvSyncError(f"invalid audio sample rate in {path.name}") from exc
    if rate < 1:
        raise AvSyncError(f"invalid audio sample rate in {path.name}")
    _require_tool("ffmpeg")
    proc = subprocess.run(
        pin_ffmpeg_args(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-ac", "1",
         "-f", "f32le", "-acodec", "pcm_f32le", "-"]),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=_DECODE_TIMEOUT_S,
    )
    if proc.returncode != 0:
        raise AvSyncError(f"ffmpeg could not decode audio: {path.name}")
    raw = proc.stdout
    usable = len(raw) - (len(raw) % 4)
    data = np.frombuffer(raw[:usable], dtype="<f4").astype(np.float64)
    data = np.nan_to_num(data, nan=0.0, posinf=1.0, neginf=-1.0)
    return data, rate


def _require_file(path: Path, label: str) -> Path:
    if not path.exists():
        raise FileNotFoundError(f"{label} file not found: {path.name}")
    if not path.is_file():
        raise AvSyncError(f"{label} path is not a file: {path.name}")
    if path.stat().st_size == 0:
        raise AvSyncError(f"{label} file is empty: {path.name}")
    return path


def load_audio(audio: str | Path, sample_rate_hz: int | None = None) -> tuple[np.ndarray, int]:
    """Load an audio file as (mono_samples, sample_rate_hz).

    Integer PCM WAV is read with stdlib wave; anything else is decoded with ffmpeg.
    When sample_rate_hz is given it must match the file's own sample rate.
    """
    path = _require_file(Path(audio), "audio")
    decoded: tuple[np.ndarray, int] | None = None
    if _looks_like_wav(path):
        decoded = _read_pcm_wav(path)
    if decoded is None:
        decoded = _decode_audio_ffmpeg(path)
    if sample_rate_hz is not None and int(sample_rate_hz) != decoded[1]:
        raise AvSyncError(
            f"sample_rate_hz {int(sample_rate_hz)} does not match file rate {decoded[1]}"
        )
    return decoded


def _audio_array(audio: Any, sample_rate_hz: Any) -> tuple[np.ndarray, int]:
    if isinstance(audio, (bytes, bytearray)):
        raise AvSyncError("audio samples must be a numeric array, not bytes")
    arr = np.asarray(audio)
    if arr.dtype.kind not in "iuf":
        raise AvSyncError("audio samples must be numeric")
    if arr.ndim == 2:
        if arr.shape[1] < 1:
            raise AvSyncError("audio samples have no channels")
        mono = arr.astype(np.float64).mean(axis=1)
    elif arr.ndim == 1:
        mono = arr.astype(np.float64)
    else:
        raise AvSyncError(f"audio samples must be 1-D or 2-D, got {arr.ndim}-D")
    if arr.dtype.kind in "iu":
        mono = mono / float(np.iinfo(arr.dtype).max)
    mono = np.nan_to_num(mono, nan=0.0, posinf=1.0, neginf=-1.0)
    rate = _check_number(
        DEFAULT_SAMPLE_RATE_HZ if sample_rate_hz is None else sample_rate_hz,
        "sample_rate_hz",
        positive=True,
    )
    return mono, int(round(rate))


def speech_activity_envelope(
    samples: np.ndarray, sample_rate_hz: float, fps: float, frame_count: int
) -> np.ndarray:
    """Per-video-frame RMS of the audio, one value per frame [i / fps, (i + 1) / fps).

    Frames past the end of the audio get 0.0 (treated as silence).
    """
    rate = float(sample_rate_hz)
    fps_f = float(fps)
    mono = np.asarray(samples, dtype=np.float64).reshape(-1)
    out = np.zeros(int(frame_count), dtype=np.float64)
    n = int(mono.size)
    for i in range(int(frame_count)):
        start = int(math.floor(i * rate / fps_f + 1e-9))
        end = int(math.floor((i + 1) * rate / fps_f + 1e-9))
        start = min(max(start, 0), n)
        end = min(max(end, start), n)
        if end > start:
            chunk = mono[start:end]
            out[i] = math.sqrt(float(np.mean(np.square(chunk))))
    return out


def speech_activity_mask(envelope: np.ndarray) -> np.ndarray:
    """Boolean speech-active mask from a per-frame RMS envelope."""
    env = np.asarray(envelope, dtype=np.float64)
    if env.size == 0:
        return np.zeros(0, dtype=bool)
    peak = float(env.max())
    if peak <= SPEECH_SILENCE_RMS:
        return np.zeros(env.size, dtype=bool)
    threshold = max(SPEECH_SILENCE_RMS, SPEECH_RELATIVE_THRESHOLD * peak)
    return env > threshold


def speech_windows_from_mask(mask: np.ndarray, fps: float) -> list[SpeechWindow]:
    """Collapse a boolean per-frame mask into contiguous half-open speech windows."""
    windows: list[SpeechWindow] = []
    start: int | None = None
    flags = [bool(v) for v in np.asarray(mask).reshape(-1)]
    for i, active in enumerate(flags + [False]):
        if active and start is None:
            start = i
        elif not active and start is not None:
            windows.append(SpeechWindow(start, i, start / float(fps), i / float(fps)))
            start = None
    return windows


# --------------------------------------------------------------------------- frames


def _to_luma(frame: Any) -> np.ndarray:
    if isinstance(frame, (str, Path)):
        path = _require_file(Path(frame), "frame image")
        try:
            with Image.open(path) as img:
                arr = np.asarray(img.convert("RGB"), dtype=np.uint8)
        except OSError as exc:
            raise AvSyncError(f"could not read frame image: {path.name}") from exc
    elif isinstance(frame, Image.Image):
        arr = np.asarray(frame.convert("RGB"), dtype=np.uint8)
    else:
        arr = np.asarray(frame)
    if arr.dtype.kind not in "iufb":
        raise AvSyncError("frames must contain numeric pixel values")
    data = arr.astype(np.float64)
    if arr.dtype.kind == "f" and data.size and float(np.nanmax(data)) <= 1.0:
        data = data * 255.0
    data = np.nan_to_num(data, nan=0.0, posinf=255.0, neginf=0.0)
    if data.ndim == 2:
        return data
    if data.ndim == 3 and data.shape[2] in (1, 3, 4):
        if data.shape[2] == 1:
            return data[:, :, 0]
        return data[:, :, :3] @ _LUMA_WEIGHTS
    raise AvSyncError(f"unsupported frame shape {tuple(arr.shape)}")


def _parse_rate(value: Any) -> float:
    try:
        num, den = str(value).split("/")
        if float(den) != 0.0 and float(num) > 0.0:
            return float(num) / float(den)
    except ValueError:
        return 0.0
    return 0.0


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


def _decode_video(path: Path) -> tuple[list[np.ndarray], float]:
    info = _probe(path)
    streams = _streams(info, "video")
    if not streams:
        raise AvSyncError(f"no video stream found in {path.name}")
    stream = streams[0]
    try:
        width = int(stream.get("width", 0))
        height = int(stream.get("height", 0))
    except (TypeError, ValueError) as exc:
        raise AvSyncError(f"invalid video size in {path.name}") from exc
    if width < 1 or height < 1:
        raise AvSyncError(f"invalid video size in {path.name}")
    fps = 0.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        fps = _parse_rate(stream.get(key, "0/0"))
        if fps > 0.0:
            break
    if fps <= 0.0:
        raise AvSyncError(f"could not determine frame rate of {path.name}")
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
                raise AvSyncError("ffmpeg stdout pipe unavailable")
            while True:
                buf = proc.stdout.read(frame_bytes)
                if not buf:
                    break
                if len(buf) != frame_bytes:
                    proc.kill()
                    _wait_with_timeout(proc, _DECODE_TIMEOUT_S)
                    raise AvSyncError(f"truncated decoded frame in: {path.name}")
                frames.append(
                    np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 3).copy()
                )
        finally:
            watchdog.cancel()
            if proc.stdout is not None:
                proc.stdout.close()
            try:
                returncode = _wait_with_timeout(proc, _DECODE_TIMEOUT_S)
            except subprocess.TimeoutExpired as exc:
                raise AvSyncError(f"ffmpeg decode timed out after {_DECODE_TIMEOUT_S:g} s") from exc
        if watchdog.expired:
            raise AvSyncError(f"ffmpeg decode timed out after {_DECODE_TIMEOUT_S:g} s")
        err_file.seek(0)
        stderr = err_file.read().decode("utf-8", errors="replace")
    if returncode != 0:
        raise AvSyncError(f"ffmpeg could not decode video: {path.name}: {stderr.strip()[-200:]}")
    if not frames:
        raise AvSyncError(f"no frames decoded from {path.name}")
    return frames, fps


def resolve_mouth_region(
    mouth_region: Sequence[float] | Mapping[str, float] | None, width: int, height: int
) -> tuple[int, int, int, int]:
    """Resolve a mouth region to pixel (x, y, width, height).

    None uses DEFAULT_MOUTH_REGION. A 4-sequence or a mapping with keys x, y, width,
    height is read as fractions of the frame when every value is within [0, 1],
    width/height are > 0, the box fits the unit square, and at least one value is not
    a whole number; otherwise whole-number values are pixels. The result is clipped to
    the frame and must cover at least one pixel.
    """
    values: list[Any]
    if mouth_region is None:
        values = list(DEFAULT_MOUTH_REGION)
    elif isinstance(mouth_region, Mapping):
        missing = [k for k in ("x", "y", "width", "height") if k not in mouth_region]
        if missing:
            raise AvSyncError(f"mouth_region mapping is missing keys: {missing}")
        values = [mouth_region[k] for k in ("x", "y", "width", "height")]
    elif isinstance(mouth_region, (str, bytes)) or not isinstance(mouth_region, Sequence):
        raise AvSyncError("mouth_region must be a 4-sequence, a mapping, or None")
    else:
        if len(mouth_region) != 4:
            raise AvSyncError(f"mouth_region must have 4 values, got {len(mouth_region)}")
        values = list(mouth_region)
    nums: list[float] = []
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float, np.integer, np.floating)):
            raise AvSyncError("mouth_region values must be numbers")
        if not math.isfinite(float(v)):
            raise AvSyncError("mouth_region values must be finite")
        nums.append(float(v))
    x, y, w, h = nums
    if w <= 0 or h <= 0:
        raise AvSyncError("mouth_region width and height must be > 0")
    whole = all(float(v).is_integer() for v in nums)
    fractional = (
        not whole
        and all(0.0 <= v <= 1.0 for v in nums)
        and x + w <= 1.0 + 1e-9
        and y + h <= 1.0 + 1e-9
    )
    if fractional:
        px0 = int(math.floor(x * width + 1e-9))
        py0 = int(math.floor(y * height + 1e-9))
        px1 = int(math.ceil((x + w) * width - 1e-9))
        py1 = int(math.ceil((y + h) * height - 1e-9))
    else:
        if not whole:
            raise AvSyncError(
                "mouth_region must be fractions within [0, 1] or whole-number pixels"
            )
        px0, py0 = int(x), int(y)
        px1, py1 = px0 + int(w), py0 + int(h)
    px0, py0 = max(px0, 0), max(py0, 0)
    px1, py1 = min(px1, width), min(py1, height)
    if px1 <= px0 or py1 <= py0:
        raise AvSyncError("mouth_region lies outside the frame")
    return px0, py0, px1 - px0, py1 - py0


def mouth_motion_energy(
    frames: Sequence[Any],
    mouth_region: Sequence[float] | Mapping[str, float] | None = None,
) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """Per-frame mouth-region motion energy and the resolved pixel region.

    Energy e[i] is the mean absolute luma difference between frame i and frame i - 1
    inside the mouth region (0-255 scale); e[0] is 0.0.
    """
    if isinstance(frames, (str, bytes)) or not isinstance(frames, Sequence):
        raise AvSyncError("frames must be a sequence of frame arrays or images")
    if len(frames) == 0:
        raise AvSyncError("frames sequence is empty")
    lumas = [_to_luma(f) for f in frames]
    shape = lumas[0].shape
    for idx, luma in enumerate(lumas):
        if luma.shape != shape:
            raise AvSyncError(f"frame {idx} size {luma.shape} differs from {shape}")
    height, width = int(shape[0]), int(shape[1])
    x, y, w, h = resolve_mouth_region(mouth_region, width, height)
    crops = [luma[y : y + h, x : x + w] for luma in lumas]
    energy = np.zeros(len(crops), dtype=np.float64)
    for i in range(1, len(crops)):
        energy[i] = float(np.mean(np.abs(crops[i] - crops[i - 1])))
    return energy, (x, y, w, h)


# --------------------------------------------------------------------------- correlation


def cross_correlation_lag(
    speech: np.ndarray, mouth: np.ndarray, max_lag_frames: int
) -> tuple[int | None, float | None, float | None, list[tuple[int, float]]]:
    """Normalized cross-correlation lag of mouth relative to speech.

    For each lag k in [-max_lag_frames, max_lag_frames] the Pearson correlation
    between speech[t] and mouth[t + k] is computed over the overlapping frames.
    Returns (best_lag, best_correlation, zero_lag_correlation, curve); the first
    three are None when no lag has a defined correlation (a constant signal).
    Ties within 1e-9 pick the lag with the smallest absolute value, then the smallest
    lag.
    """
    s = np.asarray(speech, dtype=np.float64).reshape(-1)
    m = np.asarray(mouth, dtype=np.float64).reshape(-1)
    n = int(min(s.size, m.size))
    s, m = s[:n], m[:n]
    max_k = max(0, min(int(max_lag_frames), n - 2))
    curve: list[tuple[int, float]] = []
    for k in range(-max_k, max_k + 1):
        if k >= 0:
            a, b = s[: n - k], m[k:]
        else:
            a, b = s[-k:], m[: n + k]
        if a.size < 2:
            continue
        a = a - a.mean()
        b = b - b.mean()
        denom = math.sqrt(float(np.dot(a, a))) * math.sqrt(float(np.dot(b, b)))
        if denom <= 0.0:
            continue
        curve.append((k, float(np.dot(a, b)) / denom))
    if not curve:
        return None, None, None, curve
    best_corr = max(c for _, c in curve)
    tied = [k for k, c in curve if c >= best_corr - _TIE_EPS]
    best_lag = min(tied, key=lambda k: (abs(k), k))
    zero = next((c for k, c in curve if k == 0), None)
    return best_lag, best_corr, zero, curve


# --------------------------------------------------------------------------- main


def _resolve_frames(frames: Any, fps: Any) -> tuple[list[Any], float, Path | None]:
    if isinstance(frames, (str, Path)):
        media = _require_file(Path(frames), "video")
        if media.suffix.lower() in _IMAGE_SUFFIXES:
            raise AvSyncError("frames must be a video path or a sequence of frames")
        decoded, video_fps = _decode_video(media)
        if fps is not None and abs(_check_fps(fps) - video_fps) > 1e-3:
            raise AvSyncError(
                f"fps {float(fps)} does not match video frame rate {video_fps:.3f}"
            )
        return list(decoded), video_fps, media
    if isinstance(frames, (bytes, bytearray)) or not isinstance(frames, Sequence):
        raise AvSyncError("frames must be a video path or a sequence of frames")
    if fps is None:
        raise AvSyncError("fps is required when frames are given as a sequence")
    return list(frames), _check_fps(fps), None


def measure_av_sync(
    frames: Any,
    audio: Any = None,
    *,
    fps: float | None = None,
    sample_rate_hz: int | None = None,
    mouth_region: Sequence[float] | Mapping[str, float] | None = None,
    drift_tolerance_s: float = DEFAULT_DRIFT_TOLERANCE_S,
    max_lag_s: float = DEFAULT_MAX_LAG_S,
) -> AvSyncReport:
    """Measure lip-sync alignment between audio speech activity and mouth motion.

    frames is a sequence of frames (NumPy arrays, Pillow images, or image paths) or a
    video path. audio is a sample array, an audio path, or None to use the audio track
    of a media-path frames. fps is required for frame sequences.

    passed is False when A/V drift is flagged, the mouth is frozen during speech, the
    lag correlation is below MIN_CORRELATION, or the audio carries no detectable
    speech.
    """
    tolerance = _check_number(drift_tolerance_s, "drift_tolerance_s", positive=False)
    max_lag = _check_number(max_lag_s, "max_lag_s", positive=False)
    frame_list, fps_f, media = _resolve_frames(frames, fps)

    if audio is None:
        if media is None:
            raise AvSyncError("audio is required when frames are given as a sequence")
        samples, rate = load_audio(media)
    elif isinstance(audio, (str, Path)):
        samples, rate = load_audio(audio, sample_rate_hz)
    else:
        samples, rate = _audio_array(audio, sample_rate_hz)

    energy, region = mouth_motion_energy(frame_list, mouth_region)
    frame_count = int(energy.size)
    speech_env = speech_activity_envelope(samples, rate, fps_f, frame_count)
    audio_frames = int(math.floor(samples.size * fps_f / float(rate) + 1e-9))
    analyzed = max(0, min(frame_count, audio_frames))
    warnings: list[str] = []
    if analyzed < frame_count:
        warnings.append(
            f"audio covers {analyzed} of {frame_count} frames; trailing frames ignored"
        )
    if audio_frames > frame_count:
        warnings.append(
            f"audio covers {audio_frames} frames but video has {frame_count}; tail ignored"
        )
    speech_env = speech_env[:analyzed]
    energy = energy[:analyzed]

    mask = speech_activity_mask(speech_env)
    windows = speech_windows_from_mask(mask, fps_f)
    speech_count = int(np.count_nonzero(mask))

    motion_mean = float(energy[1:].mean()) if energy.size > 1 else 0.0
    motion_speech: float | None = None
    if speech_count > 0:
        idx = np.flatnonzero(mask)
        idx = idx[idx >= 1]
        motion_speech = float(energy[idx].mean()) if idx.size else 0.0

    flags: list[str] = []
    lag_frames: int | None = None
    lag_s: float | None = None
    peak: float | None = None
    zero: float | None = None
    drift = False
    frozen = False
    low_corr = False

    if speech_count == 0:
        flags.append(FLAG_NO_SPEECH)
        warnings.append("no speech activity detected in audio; lip-sync not evaluated")
    else:
        frozen = (
            speech_count >= MIN_SPEECH_FRAMES_FOR_FROZEN
            and motion_speech is not None
            and motion_speech <= FROZEN_MOUTH_MOTION_MAX
        )
        lag_frames, peak, zero, _ = cross_correlation_lag(
            speech_env, energy, int(math.floor(max_lag * fps_f + 1e-9))
        )
        if lag_frames is not None:
            lag_s = lag_frames / fps_f
        if frozen:
            flags.append(FLAG_FROZEN_MOUTH)
            warnings.append(
                "mouth region is frozen during speech "
                f"(mean motion {motion_speech:.4f} <= {FROZEN_MOUTH_MOTION_MAX})"
            )
        elif lag_frames is None or peak is None or peak < MIN_CORRELATION:
            low_corr = True
            flags.append(FLAG_LOW_CORRELATION)
            shown = "undefined" if peak is None else f"{peak:.4f}"
            warnings.append(
                f"speech/mouth correlation {shown} is below {MIN_CORRELATION}; lag unreliable"
            )
        elif lag_s is not None and abs(lag_s) > tolerance + 1e-9:
            drift = True
            flags.append(FLAG_AV_DRIFT)
            direction = "late" if lag_s > 0 else "early"
            warnings.append(
                f"mouth motion is {abs(lag_s):.3f} s {direction} versus speech, "
                f"exceeds tolerance {tolerance:.3f} s"
            )

    passed = speech_count > 0 and not (drift or frozen or low_corr)
    return AvSyncReport(
        fps=fps_f,
        frame_count=frame_count,
        analyzed_frames=analyzed,
        mouth_region_px=region,
        speech_windows=windows,
        speech_frame_count=speech_count,
        lag_frames=lag_frames,
        lag_s=lag_s,
        peak_correlation=peak,
        zero_lag_correlation=zero,
        drift_tolerance_s=tolerance,
        max_lag_s=max_lag,
        av_drift_flagged=drift,
        frozen_mouth_detected=frozen,
        low_correlation=low_corr,
        mouth_motion_mean=motion_mean,
        mouth_motion_during_speech=motion_speech,
        passed=passed,
        flags=flags,
        warnings=warnings,
    )


__all__ = [
    "DEFAULT_DRIFT_TOLERANCE_S",
    "DEFAULT_MAX_LAG_S",
    "DEFAULT_MOUTH_REGION",
    "DEFAULT_SAMPLE_RATE_HZ",
    "FLAG_AV_DRIFT",
    "FLAG_FROZEN_MOUTH",
    "FLAG_LOW_CORRELATION",
    "FLAG_NO_SPEECH",
    "FROZEN_MOUTH_MOTION_MAX",
    "MIN_CORRELATION",
    "MIN_SPEECH_FRAMES_FOR_FROZEN",
    "SPEECH_RELATIVE_THRESHOLD",
    "SPEECH_SILENCE_RMS",
    "AvSyncError",
    "AvSyncReport",
    "SpeechWindow",
    "cross_correlation_lag",
    "load_audio",
    "measure_av_sync",
    "mouth_motion_energy",
    "resolve_mouth_region",
    "speech_activity_envelope",
    "speech_activity_mask",
    "speech_windows_from_mask",
]
