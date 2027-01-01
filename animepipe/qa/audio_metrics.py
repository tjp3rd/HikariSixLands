"""AudioQA: deterministic audio clip QA (stdlib wave + ffprobe + numpy).

``analyze_audio(audio_path, video_path=None)`` inspects one audio file and returns an
``AudioQAReport`` with format facts (sample rate, channels, duration), level facts
(peak and RMS dBFS, clipped-sample count), leading/trailing silence, and, when a
companion video is supplied, the audio/video duration drift measured with ffprobe.

Decoding strategy:
  1. Uncompressed integer PCM WAV is read directly with stdlib ``wave`` + numpy.
  2. Other WAV encodings that ``wave`` cannot open (for example 32-bit float) and all
     non-WAV containers fall back to ffprobe for format facts, and are decoded to raw
     float32 PCM through an ffmpeg pipe for level and silence facts.
  3. If ffmpeg decoding is unavailable or fails, format facts still come from ffprobe
     and the level facts are reported as not measured (with a warning).

All thresholds are module constants, so identical input bytes yield identical reports.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

TARGET_SAMPLE_RATE_HZ = 48000
ALLOWED_CHANNELS = (1, 2)

# Silence: a sample frame is silent when every channel is at or below this level.
SILENCE_THRESHOLD_DBFS = -60.0
SILENCE_AMPLITUDE = 10.0 ** (SILENCE_THRESHOLD_DBFS / 20.0)

# Reported level for digital silence (log10(0) is undefined); finite so JSON stays valid.
DBFS_FLOOR = -120.0

# Warnings above these lengths are emitted; they do not fail the report by themselves.
LONG_SILENCE_WARN_S = 2.0

# Maximum allowed absolute audio/video duration difference.
MAX_AV_DRIFT_S = 0.1

# Full-scale magnitude treated as clipped (one 16-bit LSB below full scale).
CLIP_LEVEL = 32767.0 / 32768.0

_FLOAT_ROUND = 6
_FFPROBE_TIMEOUT_S = 60
_DECODE_TIMEOUT_S = 300


class AudioQAError(ValueError):
    """Raised when an audio file is missing or cannot be probed at all."""


def _round(value: float) -> float:
    return round(float(value), _FLOAT_ROUND) + 0.0


@dataclass
class AudioQAReport:
    """Deterministic QA result for one audio file."""

    audio_path: str
    sample_rate_hz: int
    is_48khz: bool
    channels: int
    duration_s: float
    peak_dbfs: float
    rms_dbfs: float
    clipping_sample_count: int
    leading_silence_s: float
    trailing_silence_s: float
    av_duration_drift_s: float | None
    passed: bool
    warnings: list[str] = field(default_factory=list)
    video_path: str | None = None
    decoder: str = "wave"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict with a fixed key order and rounded floats."""
        return {
            "audio_path": self.audio_path,
            "video_path": self.video_path,
            "decoder": self.decoder,
            "sample_rate_hz": int(self.sample_rate_hz),
            "is_48khz": bool(self.is_48khz),
            "channels": int(self.channels),
            "duration_s": _round(self.duration_s),
            "peak_dbfs": _round(self.peak_dbfs),
            "rms_dbfs": _round(self.rms_dbfs),
            "clipping_sample_count": int(self.clipping_sample_count),
            "leading_silence_s": _round(self.leading_silence_s),
            "trailing_silence_s": _round(self.trailing_silence_s),
            "av_duration_drift_s": (
                None if self.av_duration_drift_s is None else _round(self.av_duration_drift_s)
            ),
            "passed": bool(self.passed),
            "warnings": [str(w) for w in self.warnings],
        }


def _to_dbfs(amplitude: float) -> float:
    if amplitude <= 0.0 or not math.isfinite(amplitude):
        return DBFS_FLOOR
    return max(DBFS_FLOOR, 20.0 * math.log10(amplitude))


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False
    )


def _ffprobe(path: Path) -> dict[str, Any]:
    if shutil.which("ffprobe") is None:
        raise AudioQAError("ffprobe is not available on PATH")
    proc = _run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        _FFPROBE_TIMEOUT_S,
    )
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()[-500:]
        raise AudioQAError(f"ffprobe could not read {path.name}: {msg}")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise AudioQAError(f"ffprobe returned invalid JSON for {path.name}") from exc
    if not isinstance(data, dict):
        raise AudioQAError(f"ffprobe returned unexpected output for {path.name}")
    return data


def _first_stream(info: dict[str, Any], kind: str) -> dict[str, Any] | None:
    for stream in info.get("streams", []):
        if isinstance(stream, dict) and stream.get("codec_type") == kind:
            return stream
    return None


def _positive_float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out) or out < 0:
        return None
    return out


def _stream_duration_s(info: dict[str, Any], stream: dict[str, Any] | None) -> float | None:
    if stream is not None:
        dur = _positive_float(stream.get("duration"))
        if dur is not None:
            return dur
        ts = _positive_float(stream.get("duration_ts"))
        tb = stream.get("time_base")
        if ts is not None and isinstance(tb, str) and "/" in tb:
            num, den = tb.split("/", 1)
            n, d = _positive_float(num), _positive_float(den)
            if n is not None and d:
                return ts * n / d
    fmt = info.get("format")
    if isinstance(fmt, dict):
        return _positive_float(fmt.get("duration"))
    return None


def _read_pcm_wav(path: Path) -> tuple[np.ndarray, int, int] | None:
    """Read integer PCM WAV via stdlib wave.

    Returns ``(samples, rate, channels)`` where samples has shape ``(frames, channels)``
    and values are floats in [-1, 1]. Returns ``None`` if the file is not integer PCM WAV.
    """
    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            nframes = wf.getnframes()
            raw = wf.readframes(nframes)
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
    return data[: frames * channels].reshape(frames, channels), int(rate), int(channels)


def _looks_like_wav(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
    except OSError:
        return False
    return len(head) == 12 and head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE"


def _decode_with_ffmpeg(path: Path) -> tuple[np.ndarray, int, int] | None:
    """Decode any ffmpeg-readable audio to float64 samples in its native layout."""
    if shutil.which("ffmpeg") is None:
        return None
    try:
        info = _ffprobe(path)
    except AudioQAError:
        return None
    stream = _first_stream(info, "audio")
    if stream is None:
        return None
    try:
        rate = int(stream.get("sample_rate", 0))
        channels = int(stream.get("channels", 0))
    except (TypeError, ValueError):
        return None
    if rate < 1 or channels < 1:
        return None
    proc = _run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0",
         "-f", "f32le", "-acodec", "pcm_f32le", "-"],
        _DECODE_TIMEOUT_S,
    )
    if proc.returncode != 0:
        return None
    raw = proc.stdout
    usable = len(raw) - (len(raw) % 4)
    data = np.frombuffer(raw[:usable], dtype="<f4").astype(np.float64)
    frames = data.size // channels
    data = np.nan_to_num(data[: frames * channels], nan=0.0, posinf=1.0, neginf=-1.0)
    return data.reshape(frames, channels), rate, channels


def _probe_format(path: Path) -> tuple[int, int, float]:
    info = _ffprobe(path)
    stream = _first_stream(info, "audio")
    if stream is None:
        raise AudioQAError(f"no audio stream found in {path.name}")
    try:
        rate = int(stream.get("sample_rate", 0))
        channels = int(stream.get("channels", 0))
    except (TypeError, ValueError) as exc:
        raise AudioQAError(f"invalid audio stream metadata in {path.name}") from exc
    duration = _stream_duration_s(info, stream) or 0.0
    return rate, channels, duration


def _video_duration_s(path: Path) -> float:
    info = _ffprobe(path)
    stream = _first_stream(info, "video")
    if stream is None:
        raise AudioQAError(f"no video stream found in {path.name}")
    duration = _stream_duration_s(info, stream)
    if duration is None:
        raise AudioQAError(f"could not determine video duration of {path.name}")
    return duration


def _level_metrics(samples: np.ndarray, rate: int) -> dict[str, float]:
    if samples.size == 0:
        return {
            "peak_dbfs": DBFS_FLOOR,
            "rms_dbfs": DBFS_FLOOR,
            "clipping_sample_count": 0.0,
            "leading_silence_s": 0.0,
            "trailing_silence_s": 0.0,
        }
    magnitude = np.abs(samples)
    peak = float(magnitude.max())
    rms = float(math.sqrt(float(np.mean(np.square(samples)))))
    clipped = int(np.count_nonzero(magnitude >= CLIP_LEVEL))

    frame_peak = magnitude.max(axis=1)
    loud = np.flatnonzero(frame_peak > SILENCE_AMPLITUDE)
    total = int(frame_peak.size)
    if loud.size == 0:
        leading = trailing = total
    else:
        leading = int(loud[0])
        trailing = int(total - 1 - loud[-1])
    return {
        "peak_dbfs": _to_dbfs(peak),
        "rms_dbfs": _to_dbfs(rms),
        "clipping_sample_count": float(clipped),
        "leading_silence_s": leading / float(rate),
        "trailing_silence_s": trailing / float(rate),
    }


def analyze_audio(audio_path: str | Path, video_path: str | Path | None = None) -> AudioQAReport:
    """Analyse one audio file and return a deterministic :class:`AudioQAReport`.

    ``passed`` is ``False`` when the sample rate is not 48 kHz, the channel count is not
    1 or 2, any sample is clipped, the file is empty or entirely silent, level metrics
    could not be measured, or the absolute A/V duration drift exceeds ``MAX_AV_DRIFT_S``.
    Long leading or trailing silence is reported as a warning only.
    ``av_duration_drift_s`` is ``audio duration - video duration`` (positive means the
    audio is longer than the video), or ``None`` when no ``video_path`` is given.
    """
    audio = Path(audio_path)
    if not audio.is_file():
        raise AudioQAError(f"audio file not found: {audio.name}")

    warnings: list[str] = []
    decoded: tuple[np.ndarray, int, int] | None = None
    decoder = "wave"

    if _looks_like_wav(audio):
        decoded = _read_pcm_wav(audio)
    if decoded is None:
        decoded = _decode_with_ffmpeg(audio)
        decoder = "ffmpeg" if decoded is not None else "ffprobe"

    if decoded is not None:
        samples, rate, channels = decoded
        duration = samples.shape[0] / float(rate)
        levels = _level_metrics(samples, rate)
        measured = True
    else:
        rate, channels, duration = _probe_format(audio)
        levels = {
            "peak_dbfs": DBFS_FLOOR,
            "rms_dbfs": DBFS_FLOOR,
            "clipping_sample_count": 0.0,
            "leading_silence_s": 0.0,
            "trailing_silence_s": 0.0,
        }
        measured = False
        warnings.append("level metrics not measured: audio could not be decoded")

    is_48khz = rate == TARGET_SAMPLE_RATE_HZ
    if not is_48khz:
        warnings.append(f"sample rate is {rate} Hz, expected {TARGET_SAMPLE_RATE_HZ} Hz")
    if channels not in ALLOWED_CHANNELS:
        warnings.append(f"channel count is {channels}, expected 1 or 2")
    if duration <= 0.0:
        warnings.append("audio duration is zero")

    peak_dbfs = float(levels["peak_dbfs"])
    clipping = int(levels["clipping_sample_count"])
    leading = float(levels["leading_silence_s"])
    trailing = float(levels["trailing_silence_s"])
    entirely_silent = False
    if measured:
        if clipping > 0:
            warnings.append(f"{clipping} clipped sample(s) at or above full scale")
        if (
            duration > 0.0
            and leading + trailing >= duration - 1e-9
            and peak_dbfs <= SILENCE_THRESHOLD_DBFS
        ):
            entirely_silent = True
            warnings.append("audio is entirely silent")
        else:
            if leading > LONG_SILENCE_WARN_S:
                warnings.append(f"leading silence is {leading:.3f} s")
            if trailing > LONG_SILENCE_WARN_S:
                warnings.append(f"trailing silence is {trailing:.3f} s")

    drift: float | None = None
    video_str: str | None = None
    if video_path is not None:
        video = Path(video_path)
        if not video.is_file():
            raise AudioQAError(f"video file not found: {video.name}")
        video_str = video.as_posix()
        drift = duration - _video_duration_s(video)
        if abs(drift) > MAX_AV_DRIFT_S:
            warnings.append(
                f"audio/video duration drift is {drift:.3f} s, exceeds {MAX_AV_DRIFT_S} s"
            )

    passed = (
        measured
        and is_48khz
        and channels in ALLOWED_CHANNELS
        and duration > 0.0
        and clipping == 0
        and not entirely_silent
        and (drift is None or abs(drift) <= MAX_AV_DRIFT_S)
    )

    return AudioQAReport(
        audio_path=audio.as_posix(),
        sample_rate_hz=int(rate),
        is_48khz=bool(is_48khz),
        channels=int(channels),
        duration_s=float(duration),
        peak_dbfs=peak_dbfs,
        rms_dbfs=float(levels["rms_dbfs"]),
        clipping_sample_count=clipping,
        leading_silence_s=leading,
        trailing_silence_s=trailing,
        av_duration_drift_s=drift,
        passed=bool(passed),
        warnings=warnings,
        video_path=video_str,
        decoder=decoder,
    )


__all__ = [
    "ALLOWED_CHANNELS",
    "AudioQAError",
    "AudioQAReport",
    "CLIP_LEVEL",
    "DBFS_FLOOR",
    "LONG_SILENCE_WARN_S",
    "MAX_AV_DRIFT_S",
    "SILENCE_AMPLITUDE",
    "SILENCE_THRESHOLD_DBFS",
    "TARGET_SAMPLE_RATE_HZ",
    "analyze_audio",
]
