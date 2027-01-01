"""True-peak clipping, DC-offset and silence-dropout audio auditor (local, $0).

``analyze_pcm_clipping(samples, sample_rate_hz)`` audits decoded PCM samples and
``audit_audio_clipping(audio_path)`` decodes any readable audio (or video with audio)
to PCM, then runs the same analysis.

Checks:
  * Sample-peak clipping: samples at or above full scale, grouped into clipped runs.
  * True-peak clipping: 4x oversampling with a windowed-sinc interpolator (the
    ITU-R BS.1770 approach), which catches inter-sample peaks above the sample peak.
  * DC offset: per-channel mean level, flagged above a threshold.
  * Silence dropouts: interior runs of silence (never leading or trailing silence)
    whose length is at least ``min_dropout_s`` and at most ``max_dropout_s``.

Every child process runs with an explicit timeout and a daemon ``threading.Timer``
watchdog; the watchdog is always cancelled in a ``finally`` block. Reports store a
portable relative path, never an absolute host location.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
import threading
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = ["ClippingReport", "analyze_pcm_clipping", "audit_audio_clipping"]

# Full-scale magnitude treated as a clipped sample (one 16-bit LSB below full scale).
CLIP_LEVEL = 32767.0 / 32768.0
# True-peak ceiling in dBTP; peaks above this count as true-peak clipping.
TRUE_PEAK_CEILING_DBTP = 0.0
# Largest allowed absolute DC offset per channel (linear full-scale units).
DC_OFFSET_LIMIT = 0.001
# A frame is silent when every channel is at or below this level.
SILENCE_THRESHOLD_DBFS = -60.0
MIN_DROPOUT_S = 0.010
MAX_DROPOUT_S = 2.0

TRUE_PEAK_OVERSAMPLE = 4
_TAPS_PER_PHASE = 12
DBFS_FLOOR = -120.0
_ROUND = 6

_PROBE_TIMEOUT_S = 60.0
_DECODE_TIMEOUT_S = 300.0


class AudioClippingError(ValueError):
    """Raised when an audio input is missing, invalid, or cannot be decoded."""


def _round(value: float) -> float:
    return round(float(value), _ROUND) + 0.0


def _to_db(amplitude: float) -> float:
    if amplitude <= 0.0 or not math.isfinite(amplitude):
        return DBFS_FLOOR
    return max(DBFS_FLOOR, 20.0 * math.log10(amplitude))


def _portable_path(path: Path) -> str:
    """Return a portable POSIX label that never leaks an absolute host location."""
    if any(part == ".." for part in path.parts):
        return path.name
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except (OSError, ValueError):
        return path.name


@dataclass
class ClippingReport:
    """Deterministic clipping / DC-offset / dropout audit result for one audio input."""

    audio_path: str
    sample_rate_hz: int
    channels: int
    frame_count: int
    duration_s: float
    sample_peak_dbfs: float
    true_peak_dbtp: float
    clipped_sample_count: int
    clipped_run_count: int
    longest_clipped_run: int
    dc_offset_per_channel: list[float]
    max_abs_dc_offset: float
    dropout_count: int
    dropout_total_s: float
    dropouts: list[dict[str, float]]
    passed: bool
    findings: list[str] = field(default_factory=list)
    decoder: str = "pcm"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict with fixed key order and rounded floats."""
        return {
            "audio_path": str(self.audio_path),
            "decoder": str(self.decoder),
            "sample_rate_hz": int(self.sample_rate_hz),
            "channels": int(self.channels),
            "frame_count": int(self.frame_count),
            "duration_s": _round(self.duration_s),
            "sample_peak_dbfs": _round(self.sample_peak_dbfs),
            "true_peak_dbtp": _round(self.true_peak_dbtp),
            "clipped_sample_count": int(self.clipped_sample_count),
            "clipped_run_count": int(self.clipped_run_count),
            "longest_clipped_run": int(self.longest_clipped_run),
            "dc_offset_per_channel": [_round(v) for v in self.dc_offset_per_channel],
            "max_abs_dc_offset": _round(self.max_abs_dc_offset),
            "dropout_count": int(self.dropout_count),
            "dropout_total_s": _round(self.dropout_total_s),
            "dropouts": [
                {k: _round(v) for k, v in sorted(d.items())} for d in self.dropouts
            ],
            "passed": bool(self.passed),
            "findings": [str(f) for f in self.findings],
        }


# --------------------------------------------------------------------------- analysis


def _as_frames_channels(samples: Any) -> np.ndarray:
    try:
        arr = np.asarray(samples, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise AudioClippingError("samples must be a numeric array") from exc
    if arr.ndim == 1:
        arr = arr[:, None]
    elif arr.ndim != 2:
        raise AudioClippingError("samples must be 1-D (mono) or 2-D (frames, channels)")
    if arr.shape[1] < 1:
        raise AudioClippingError("samples must have at least one channel")
    if not np.all(np.isfinite(arr)):
        raise AudioClippingError("samples contain non-finite values")
    return arr


def _check_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise AudioClippingError(f"{name} must be a number")
    out = float(value)
    if not math.isfinite(out):
        raise AudioClippingError(f"{name} must be finite")
    return out


def _check_positive(value: Any, name: str, *, allow_zero: bool = False) -> float:
    out = _check_number(value, name)
    if out < 0.0 or (out == 0.0 and not allow_zero):
        raise AudioClippingError(f"{name} must be a positive finite number")
    return out


def _interp_kernel(factor: int, taps_per_phase: int) -> np.ndarray:
    half = factor * taps_per_phase // 2
    n = np.arange(-half, half + 1, dtype=np.float64)
    window = 0.5 + 0.5 * np.cos(np.pi * n / float(half + 1))
    h = np.sinc(n / float(factor)) * window
    return h * (factor / float(np.sum(h)))


_KERNEL = _interp_kernel(TRUE_PEAK_OVERSAMPLE, _TAPS_PER_PHASE)


def _true_peak_channel(x: np.ndarray) -> float:
    """Max absolute value of the 4x oversampled reconstruction of one channel."""
    if x.size == 0:
        return 0.0
    peak = float(np.max(np.abs(x)))
    if x.size == 1:
        return peak
    factor = TRUE_PEAK_OVERSAMPLE
    pad = int(_KERNEL.size)
    ext = np.concatenate([np.full(pad, x[0]), x, np.full(pad, x[-1])])
    stuffed = np.zeros(ext.size * factor, dtype=np.float64)
    stuffed[::factor] = ext
    up = np.convolve(stuffed, _KERNEL, mode="same")
    inner = up[pad * factor : (pad + x.size) * factor]
    return max(peak, float(np.max(np.abs(inner))))


def _clip_runs(clipped: np.ndarray) -> tuple[int, int]:
    if clipped.size == 0 or not bool(clipped.any()):
        return 0, 0
    padded = np.concatenate([[False], clipped, [False]]).astype(np.int8)
    diff = np.diff(padded)
    starts = np.flatnonzero(diff == 1)
    ends = np.flatnonzero(diff == -1)
    return int(starts.size), int((ends - starts).max())


def _dropouts(silent: np.ndarray, rate: int, min_s: float, max_s: float) -> list[dict[str, float]]:
    if silent.size == 0 or not bool(silent.any()):
        return []
    loud = np.flatnonzero(~silent)
    if loud.size == 0:
        return []
    first, last = int(loud[0]), int(loud[-1])
    interior = silent[first : last + 1]
    padded = np.concatenate([[False], interior, [False]]).astype(np.int8)
    diff = np.diff(padded)
    starts = np.flatnonzero(diff == 1) + first
    ends = np.flatnonzero(diff == -1) + first
    out: list[dict[str, float]] = []
    for s, e in zip(starts.tolist(), ends.tolist(), strict=True):
        dur = (e - s) / float(rate)
        if dur + 1e-12 >= min_s and dur <= max_s + 1e-12:
            out.append({"start_s": s / float(rate), "end_s": e / float(rate), "duration_s": dur})
    return out
def analyze_pcm_clipping(
    samples: Any,
    sample_rate_hz: int,
    *,
    audio_path: str | Path = "<pcm>",
    clip_level: float = CLIP_LEVEL,
    true_peak_ceiling_dbtp: float = TRUE_PEAK_CEILING_DBTP,
    dc_offset_limit: float = DC_OFFSET_LIMIT,
    silence_threshold_dbfs: float = SILENCE_THRESHOLD_DBFS,
    min_dropout_s: float = MIN_DROPOUT_S,
    max_dropout_s: float = MAX_DROPOUT_S,
    decoder: str = "pcm",
) -> ClippingReport:
    """Audit decoded PCM ``samples`` (1-D mono or 2-D ``[frames, channels]``, full scale 1.0).

    ``passed`` is False when any sample is clipped, the true peak exceeds the ceiling,
    any channel's absolute DC offset exceeds ``dc_offset_limit``, any silence dropout is
    found, or the input has zero frames or is entirely silent.
    """
    if isinstance(sample_rate_hz, bool) or not isinstance(sample_rate_hz, (int, np.integer)):
        raise AudioClippingError("sample_rate_hz must be an integer")
    rate = int(sample_rate_hz)
    if rate < 1:
        raise AudioClippingError("sample_rate_hz must be >= 1")
    clip = _check_positive(clip_level, "clip_level")
    dc_limit = _check_positive(dc_offset_limit, "dc_offset_limit", allow_zero=True)
    min_drop = _check_positive(min_dropout_s, "min_dropout_s", allow_zero=True)
    max_drop = _check_positive(max_dropout_s, "max_dropout_s")
    if max_drop < min_drop:
        raise AudioClippingError("max_dropout_s must be >= min_dropout_s")
    ceiling = _check_number(true_peak_ceiling_dbtp, "true_peak_ceiling_dbtp")
    silence_db = _check_number(silence_threshold_dbfs, "silence_threshold_dbfs")

    arr = _as_frames_channels(samples)
    frames, channels = int(arr.shape[0]), int(arr.shape[1])
    if isinstance(audio_path, str) and audio_path == "<pcm>":
        label = "<pcm>"
    else:
        label = _portable_path(Path(audio_path))

    if frames == 0:
        return ClippingReport(
            audio_path=label, sample_rate_hz=rate, channels=channels, frame_count=0,
            duration_s=0.0, sample_peak_dbfs=DBFS_FLOOR, true_peak_dbtp=DBFS_FLOOR,
            clipped_sample_count=0, clipped_run_count=0, longest_clipped_run=0,
            dc_offset_per_channel=[0.0] * channels, max_abs_dc_offset=0.0,
            dropout_count=0, dropout_total_s=0.0, dropouts=[], passed=False,
            findings=["audio has zero frames"], decoder=decoder,
        )

    magnitude = np.abs(arr)
    sample_peak = float(magnitude.max())
    true_peak = max(_true_peak_channel(arr[:, c]) for c in range(channels))
    clipped_mask = magnitude >= clip
    clipped_count = int(np.count_nonzero(clipped_mask))
    run_count, longest = _clip_runs(clipped_mask.any(axis=1))

    dc = [float(np.mean(arr[:, c])) for c in range(channels)]
    max_dc = max(abs(v) for v in dc)

    silence_amp = 10.0 ** (silence_db / 20.0)
    silent = magnitude.max(axis=1) <= silence_amp
    drops = _dropouts(silent, rate, min_drop, max_drop)
    drop_total = float(sum(d["duration_s"] for d in drops))
    all_silent = bool(silent.all())
    true_peak_db = _to_db(true_peak)

    findings: list[str] = []
    if clipped_count:
        findings.append(
            f"{clipped_count} clipped sample(s) in {run_count} run(s), longest {longest}"
        )
    if true_peak_db > ceiling + 1e-9:
        findings.append(f"true peak {true_peak_db:.2f} dBTP exceeds ceiling {ceiling:.2f} dBTP")
    if max_dc > dc_limit:
        findings.append(f"DC offset {max_dc:.6f} exceeds limit {dc_limit:.6f}")
    if drops:
        findings.append(f"{len(drops)} silence dropout(s) totalling {drop_total:.3f} s")
    if all_silent:
        findings.append("audio is entirely silent")

    passed = (
        clipped_count == 0
        and true_peak_db <= ceiling + 1e-9
        and max_dc <= dc_limit
        and not drops
        and not all_silent
    )
    return ClippingReport(
        audio_path=label,
        sample_rate_hz=rate,
        channels=channels,
        frame_count=frames,
        duration_s=frames / float(rate),
        sample_peak_dbfs=_to_db(sample_peak),
        true_peak_dbtp=true_peak_db,
        clipped_sample_count=clipped_count,
        clipped_run_count=run_count,
        longest_clipped_run=longest,
        dc_offset_per_channel=dc,
        max_abs_dc_offset=max_dc,
        dropout_count=len(drops),
        dropout_total_s=drop_total,
        dropouts=drops,
        passed=passed,
        findings=findings,
        decoder=decoder,
    )


# --------------------------------------------------------------------------- decoding


class _DeadlineWatchdog:
    """Kill a child process if it outlives timeout_s; cancel() in a finally block."""

    def __init__(self, proc: subprocess.Popen[bytes], timeout_s: float) -> None:
        self.proc = proc
        self._expired = threading.Event()
        self._timer = threading.Timer(float(timeout_s), self._expire)
        self._timer.daemon = True

    def start(self) -> "_DeadlineWatchdog":
        self._timer.start()
        return self

    def _expire(self) -> None:
        self._expired.set()
        try:
            self.proc.kill()
        except OSError:
            pass

    def cancel(self) -> None:
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self._expired.is_set()


def _check_timeout(timeout_s: Any, name: str) -> float:
    if timeout_s is None:
        raise AudioClippingError(f"{name} must be an explicit non-None timeout")
    return _check_positive(timeout_s, name)


def _wait(proc: subprocess.Popen[bytes], timeout_s: float) -> int:
    try:
        return proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise


def _require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise AudioClippingError(f"{name} is not available on PATH")
def _probe_audio_stream(path: Path, timeout_s: float) -> tuple[int, int]:
    _require_tool("ffprobe")
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
        "stream=sample_rate,channels", "-of", "csv=p=0", str(path),
    ]
    try:
        proc = subprocess.run(
            pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout_s, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioClippingError(f"ffprobe timed out after {timeout_s:g} s: {path.name}") from exc
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()[-300:]
        raise AudioClippingError(f"ffprobe could not read {path.name}: {msg}")
    lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    if not lines or not lines[0].strip():
        raise AudioClippingError(f"no audio stream found in {path.name}")
    parts = [q.strip() for q in lines[0].split(",")]
    try:
        rate, channels = int(parts[0]), int(parts[1])
    except (IndexError, ValueError) as exc:
        raise AudioClippingError(f"invalid audio stream metadata in {path.name}") from exc
    if rate < 1 or channels < 1:
        raise AudioClippingError(f"invalid audio stream metadata in {path.name}")
    return rate, channels


def _decode_ffmpeg(path: Path, channels: int, timeout_s: float) -> np.ndarray:
    _require_tool("ffmpeg")
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0",
        "-f", "f32le", "-acodec", "pcm_f32le", "-",
    ]
    chunks: list[bytes] = []
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=err_file)
        watchdog = _DeadlineWatchdog(proc, timeout_s).start()
        returncode = -1
        try:
            if proc.stdout is None:
                proc.kill()
                raise AudioClippingError("ffmpeg stdout pipe unavailable")
            while True:
                buf = proc.stdout.read(1 << 20)
                if not buf:
                    break
                chunks.append(buf)
        finally:
            watchdog.cancel()
            if proc.stdout is not None:
                proc.stdout.close()
            try:
                returncode = _wait(proc, timeout_s)
            except subprocess.TimeoutExpired as exc:
                raise AudioClippingError(
                    f"ffmpeg decode timed out after {timeout_s:g} s: {path.name}"
                ) from exc
        if watchdog.expired:
            raise AudioClippingError(
                f"ffmpeg decode timed out after {timeout_s:g} s: {path.name}"
            )
        err_file.seek(0)
        stderr = err_file.read().decode("utf-8", errors="replace")
    if returncode != 0:
        raise AudioClippingError(f"ffmpeg could not decode {path.name}: {stderr.strip()[-300:]}")
    raw = b"".join(chunks)
    usable = len(raw) - (len(raw) % 4)
    data = np.frombuffer(raw[:usable], dtype="<f4").astype(np.float64)
    frames = data.size // channels
    data = np.nan_to_num(data[: frames * channels], nan=0.0, posinf=1.0, neginf=-1.0)
    return data.reshape(frames, channels)


def _read_pcm_wav(path: Path) -> tuple[np.ndarray, int, int] | None:
    """Read integer PCM WAV with stdlib wave; None when the file is not integer PCM WAV."""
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
    return data[: frames * channels].reshape(frames, channels), int(rate), int(channels)


def _looks_like_wav(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
    except OSError:
        return False
    return len(head) == 12 and head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE"


def audit_audio_clipping(
    audio_path: str | Path,
    *,
    decode_timeout_s: float | None = _DECODE_TIMEOUT_S,
    probe_timeout_s: float | None = _PROBE_TIMEOUT_S,
    **analysis_kwargs: Any,
) -> ClippingReport:
    """Decode ``audio_path`` locally and return its :class:`ClippingReport`.

    Integer PCM WAV is read with stdlib ``wave`` (exact samples); every other format is
    decoded to float32 PCM through a streaming ffmpeg pipe. ``analysis_kwargs`` are
    forwarded to :func:`analyze_pcm_clipping` (thresholds only).
    """
    decode_timeout = _check_timeout(decode_timeout_s, "decode_timeout_s")
    probe_timeout = _check_timeout(probe_timeout_s, "probe_timeout_s")
    for reserved in ("audio_path", "decoder"):
        if reserved in analysis_kwargs:
            raise AudioClippingError(f"{reserved} cannot be overridden")
    path = Path(audio_path)
    if not path.is_file():
        raise AudioClippingError(f"audio file not found: {_portable_path(path)}")

    decoded = _read_pcm_wav(path) if _looks_like_wav(path) else None
    decoder = "wave"
    if decoded is None:
        rate, channels = _probe_audio_stream(path, probe_timeout)
        decoded = (_decode_ffmpeg(path, channels, decode_timeout), rate, channels)
        decoder = "ffmpeg"
    samples, rate, _channels = decoded
    return analyze_pcm_clipping(samples, rate, audio_path=path, decoder=decoder, **analysis_kwargs)
