"""Fast NumPy-vectorized dialogue ducking and stem QA for 48 kHz PCM audio.

This module complements :mod:`animepipe.post.audio_mix` without replacing it. The mixer
builds its dialogue-activity envelope with a per-sample Python loop and renders the
ducked mix through FFmpeg. This module computes the same envelope and music gain curve
with vectorized NumPy operations (window peaks, gap bridging and run-length ramp
filling), so analysis of long stems stays fast. It also provides a read-only stem QA
report (silence, clipping and DC offset) and a stdlib WAV reader/writer for offline use.

Defaults match the mixer: 10 ms activity windows, -40 dBFS activity peak threshold,
250 ms gap hold, 20 ms attack, 400 ms release and -6 dB music ducking. With those
defaults, :func:`dialogue_activity_envelope` returns the same values as the mixer's
internal envelope, and :func:`music_ducking_gain_curve` follows the mixer's rule
``gain = 10 ** (duck_db * activity / 20)``.

Array convention: PCM samples are float arrays with shape ``(frames,)`` for mono or
``(frames, channels)`` for multi-channel audio, nominally in ``[-1, 1]``.

Everything here is deterministic, offline and free: no network, no subprocess and no
randomness.
"""

from __future__ import annotations

import math
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from animepipe.post.audio_mix import (
    DEFAULT_DUCK_DB,
    DIALOGUE_ACTIVE_PEAK_DBFS,
    DUCK_ATTACK_S,
    DUCK_HOLD_S,
    DUCK_RELEASE_S,
    ENVELOPE_WINDOW_S,
    SAMPLE_RATE_HZ,
)

__all__ = [
    "DEFAULT_CLIP_PEAK",
    "DEFAULT_CLIP_RUN_SAMPLES",
    "DEFAULT_DC_OFFSET_LIMIT",
    "DEFAULT_DUCK_DB",
    "DEFAULT_SILENCE_PEAK_DBFS",
    "DIALOGUE_ACTIVE_PEAK_DBFS",
    "DUCK_ATTACK_S",
    "DUCK_HOLD_S",
    "DUCK_RELEASE_S",
    "ENVELOPE_WINDOW_S",
    "LEVEL_FLOOR_DBFS",
    "SAMPLE_RATE_HZ",
    "AudioDuckingError",
    "StemQaReport",
    "analyze_stem",
    "apply_gain_curve",
    "dialogue_activity_envelope",
    "music_ducking_gain_curve",
    "read_wav_pcm",
    "write_wav_pcm16",
]

# Stem QA defaults.
DEFAULT_SILENCE_PEAK_DBFS = -60.0
DEFAULT_CLIP_PEAK = 0.999
DEFAULT_CLIP_RUN_SAMPLES = 3
DEFAULT_DC_OFFSET_LIMIT = 0.01

# Reported level for digital silence; finite so reports stay JSON-safe.
LEVEL_FLOOR_DBFS = -120.0

_PCM_WIDTHS = (1, 2, 3, 4)


class AudioDuckingError(ValueError):
    """Raised for invalid PCM arrays, parameters or WAV files."""


def _check_rate(sample_rate_hz: object) -> int:
    if isinstance(sample_rate_hz, bool) or not isinstance(sample_rate_hz, (int, np.integer)):
        raise AudioDuckingError(
            f"sample_rate_hz must be a positive integer, got {sample_rate_hz!r}"
        )
    rate = int(sample_rate_hz)
    if rate <= 0:
        raise AudioDuckingError(
            f"sample_rate_hz must be a positive integer, got {sample_rate_hz!r}"
        )
    return rate


def _finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise AudioDuckingError(f"{label} must be a number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise AudioDuckingError(f"{label} must be finite, got {value!r}")
    return out


def _non_negative(value: object, label: str) -> float:
    out = _finite(value, label)
    if out < 0:
        raise AudioDuckingError(f"{label} must be >= 0, got {out}")
    return out


def _as_frames_channels(samples: object, label: str) -> np.ndarray:
    """Return ``samples`` as a finite float64 array of shape ``(frames, channels)``."""
    try:
        arr = np.asarray(samples)
    except (TypeError, ValueError) as exc:
        raise AudioDuckingError(f"{label} must be a numeric array") from exc
    if arr.dtype == np.bool_ or not np.issubdtype(arr.dtype, np.number):
        raise AudioDuckingError(f"{label} must be a real numeric array, got dtype {arr.dtype}")
    if np.iscomplexobj(arr):
        raise AudioDuckingError(f"{label} must be real-valued")
    if arr.ndim == 1:
        arr = arr[:, None]
    elif arr.ndim != 2:
        raise AudioDuckingError(f"{label} must be 1-D or 2-D, got {arr.ndim} dimensions")
    if arr.shape[1] < 1:
        raise AudioDuckingError(f"{label} must have at least one channel")
    out = np.ascontiguousarray(arr, dtype=np.float64)
    if not np.all(np.isfinite(out)):
        raise AudioDuckingError(f"{label} contains non-finite samples")
    return out


def _to_dbfs(amplitude: float) -> float:
    if amplitude <= 0.0:
        return LEVEL_FLOOR_DBFS
    return max(LEVEL_FLOOR_DBFS, 20.0 * math.log10(amplitude))


def _bridge_short_gaps(flags: np.ndarray, hold_windows: int) -> np.ndarray:
    """Mark inactive windows that sit in a gap of at most ``hold_windows`` inactive windows.

    Only gaps between two active windows are bridged; leading and trailing inactive
    windows are never changed. Matches the mixer's gap-hold rule.
    """
    held = flags.copy()
    active_idx = np.flatnonzero(flags)
    if active_idx.size < 2 or hold_windows <= 0:
        return held
    left = active_idx[:-1]
    right = active_idx[1:]
    bridge = (right - left - 1) <= hold_windows
    diff = np.zeros(flags.size + 1, dtype=np.int64)
    np.add.at(diff, left[bridge] + 1, 1)
    np.add.at(diff, right[bridge], -1)
    held |= np.cumsum(diff[:-1]) > 0
    return held


def _ramp_envelope(active: np.ndarray, attack_step: float, release_step: float) -> np.ndarray:
    """Linear attack/release follower over a boolean activity mask, starting from 0.

    Equivalent to the per-sample rule: active -> ``min(1, level + attack_step)``,
    inactive -> ``max(0, level - release_step)``. Runs of equal activity are filled
    with vectorized ramps, so cost grows with the number of runs, not samples.
    """
    n = int(active.size)
    env = np.zeros(n, dtype=np.float64)
    if n == 0:
        return env
    change = np.flatnonzero(active[1:] != active[:-1]) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [n]))
    level = 0.0
    for start, end in zip(starts.tolist(), ends.tolist()):
        steps = np.arange(1, end - start + 1, dtype=np.float64)
        if active[start]:
            segment = np.minimum(1.0, level + attack_step * steps)
        else:
            segment = np.maximum(0.0, level - release_step * steps)
        env[start:end] = segment
        level = float(segment[-1])
    return env


def dialogue_activity_envelope(
    dialogue: np.ndarray,
    *,
    sample_rate_hz: int = SAMPLE_RATE_HZ,
    window_s: float = ENVELOPE_WINDOW_S,
    active_peak_dbfs: float = DIALOGUE_ACTIVE_PEAK_DBFS,
    hold_s: float = DUCK_HOLD_S,
    attack_s: float = DUCK_ATTACK_S,
    release_s: float = DUCK_RELEASE_S,
) -> np.ndarray:
    """Return a per-frame dialogue-activity amount in ``[0, 1]`` (float64, length = frames).

    A window is active when its peak absolute sample (across channels) is at least
    ``active_peak_dbfs``. Inactive gaps of at most ``hold_s`` between active windows are
    bridged. The activity then rises linearly to 1 over ``attack_s`` while active and
    falls linearly to 0 over ``release_s`` while inactive.
    """
    rate = _check_rate(sample_rate_hz)
    window_sec = _finite(window_s, "window_s")
    if window_sec <= 0:
        raise AudioDuckingError(f"window_s must be > 0, got {window_sec}")
    threshold_dbfs = _finite(active_peak_dbfs, "active_peak_dbfs")
    hold_sec = _non_negative(hold_s, "hold_s")
    attack_sec = _non_negative(attack_s, "attack_s")
    release_sec = _non_negative(release_s, "release_s")
    data = _as_frames_channels(dialogue, "dialogue")

    n = int(data.shape[0])
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    window = max(1, int(round(window_sec * rate)))
    mono = np.max(np.abs(data), axis=1)
    threshold = 10.0 ** (threshold_dbfs / 20.0)
    nwin = int(math.ceil(n / window))
    if nwin * window != n:
        mono = np.concatenate((mono, np.zeros(nwin * window - n, dtype=np.float64)))
    flags = mono.reshape(nwin, window).max(axis=1) >= threshold

    hold_windows = int(round(hold_sec / window_sec))
    held = _bridge_short_gaps(flags, hold_windows)
    active = np.repeat(held, window)[:n]

    attack_step = 1.0 / max(1.0, attack_sec * rate)
    release_step = 1.0 / max(1.0, release_sec * rate)
    return _ramp_envelope(active, attack_step, release_step)


def music_ducking_gain_curve(
    activity: np.ndarray,
    *,
    duck_db: float = DEFAULT_DUCK_DB,
) -> np.ndarray:
    """Return the linear music gain per frame: ``10 ** (duck_db * activity / 20)``.

    ``activity`` is a 1-D envelope in ``[0, 1]`` (for example from
    :func:`dialogue_activity_envelope`). ``duck_db`` must be <= 0. Activity 0 gives
    gain 1.0; activity 1 gives the full ducking gain.
    """
    duck = _finite(duck_db, "duck_db")
    if duck > 0:
        raise AudioDuckingError(f"duck_db must be <= 0, got {duck}")
    env = np.asarray(activity)
    if env.ndim != 1:
        raise AudioDuckingError(f"activity must be 1-D, got {env.ndim} dimensions")
    env = _as_frames_channels(env, "activity")[:, 0]
    if np.any(env < 0.0) or np.any(env > 1.0):
        raise AudioDuckingError("activity values must be within [0, 1]")
    return np.power(10.0, duck * env / 20.0)


def apply_gain_curve(samples: np.ndarray, gain: np.ndarray) -> np.ndarray:
    """Multiply PCM ``samples`` by a per-frame linear ``gain`` curve; return float64.

    The output keeps the input layout: 1-D in gives 1-D out, 2-D in gives 2-D out.
    """
    data = _as_frames_channels(samples, "samples")
    curve = np.asarray(gain)
    if curve.ndim != 1:
        raise AudioDuckingError(f"gain must be 1-D, got {curve.ndim} dimensions")
    curve = _as_frames_channels(curve, "gain")[:, 0]
    if curve.size != data.shape[0]:
        raise AudioDuckingError(
            f"gain length {curve.size} does not match samples frames {data.shape[0]}"
        )
    if np.any(curve < 0.0):
        raise AudioDuckingError("gain values must be >= 0")
    out = data * curve[:, None]
    return out[:, 0] if np.asarray(samples).ndim == 1 else out


def _runs_at_or_above(mask: np.ndarray, min_run: int) -> tuple[int, int]:
    """Return ``(run_count, sample_count)`` for True runs of length >= ``min_run``."""
    if mask.size == 0 or not bool(mask.any()):
        return 0, 0
    padded = np.concatenate(([False], mask, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    lengths = edges[1::2] - edges[::2]
    keep = lengths >= min_run
    return int(np.count_nonzero(keep)), int(lengths[keep].sum())


@dataclass(frozen=True)
class StemQaReport:
    """Read-only QA measurements for one audio stem."""

    sample_rate_hz: int
    channels: int
    frames: int
    duration_sec: float
    peak: float
    peak_dbfs: float
    rms_dbfs: float
    dc_offset_per_channel: tuple[float, ...]
    max_abs_dc_offset: float
    clipped_samples: int
    clipped_runs: int
    is_silent: bool
    is_clipped: bool
    has_dc_offset: bool

    @property
    def passed(self) -> bool:
        """True when no silence, clipping or DC-offset problem was found."""
        return not (self.is_silent or self.is_clipped or self.has_dc_offset)

    @property
    def issues(self) -> tuple[str, ...]:
        """Sorted problem codes: any of ``clipping``, ``dc_offset``, ``silence``."""
        found = []
        if self.is_clipped:
            found.append("clipping")
        if self.has_dc_offset:
            found.append("dc_offset")
        if self.is_silent:
            found.append("silence")
        return tuple(found)

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dict of the report."""
        return {
            "sample_rate_hz": self.sample_rate_hz,
            "channels": self.channels,
            "frames": self.frames,
            "duration_sec": self.duration_sec,
            "peak": self.peak,
            "peak_dbfs": self.peak_dbfs,
            "rms_dbfs": self.rms_dbfs,
            "dc_offset_per_channel": list(self.dc_offset_per_channel),
            "max_abs_dc_offset": self.max_abs_dc_offset,
            "clipped_samples": self.clipped_samples,
            "clipped_runs": self.clipped_runs,
            "is_silent": self.is_silent,
            "is_clipped": self.is_clipped,
            "has_dc_offset": self.has_dc_offset,
            "passed": self.passed,
            "issues": list(self.issues),
        }


def analyze_stem(
    samples: np.ndarray,
    *,
    sample_rate_hz: int = SAMPLE_RATE_HZ,
    silence_peak_dbfs: float = DEFAULT_SILENCE_PEAK_DBFS,
    clip_peak: float = DEFAULT_CLIP_PEAK,
    clip_run_samples: int = DEFAULT_CLIP_RUN_SAMPLES,
    dc_offset_limit: float = DEFAULT_DC_OFFSET_LIMIT,
) -> StemQaReport:
    """Measure silence, clipping and DC offset of one PCM stem.

    - Silence: peak absolute sample below ``silence_peak_dbfs`` (an empty stem is silent).
    - Clipping: a channel has at least one run of ``clip_run_samples`` or more consecutive
      samples with absolute value >= ``clip_peak`` (flat-topped clipping).
    - DC offset: any channel mean has absolute value above ``dc_offset_limit``.
    """
    rate = _check_rate(sample_rate_hz)
    silence_dbfs = _finite(silence_peak_dbfs, "silence_peak_dbfs")
    clip_level = _finite(clip_peak, "clip_peak")
    if not 0.0 < clip_level <= 1.0:
        raise AudioDuckingError(f"clip_peak must be in (0, 1], got {clip_level}")
    if isinstance(clip_run_samples, bool) or not isinstance(
        clip_run_samples, (int, np.integer)
    ):
        raise AudioDuckingError(
            f"clip_run_samples must be an integer >= 1, got {clip_run_samples!r}"
        )
    min_run = int(clip_run_samples)
    if min_run < 1:
        raise AudioDuckingError(f"clip_run_samples must be an integer >= 1, got {min_run}")
    dc_limit = _non_negative(dc_offset_limit, "dc_offset_limit")
    data = _as_frames_channels(samples, "samples")

    frames, channels = int(data.shape[0]), int(data.shape[1])
    absolute = np.abs(data)
    peak = float(absolute.max()) if frames else 0.0
    rms = float(np.sqrt(np.mean(np.square(data)))) if frames else 0.0
    peak_dbfs = _to_dbfs(peak)
    silence_threshold = 10.0 ** (silence_dbfs / 20.0)

    if frames:
        dc = tuple(float(v) for v in data.mean(axis=0))
    else:
        dc = tuple(0.0 for _ in range(channels))
    max_dc = max(abs(v) for v in dc)

    clipped_samples = 0
    clipped_runs = 0
    for ch in range(channels):
        runs, count = _runs_at_or_above(absolute[:, ch] >= clip_level, min_run)
        clipped_runs += runs
        clipped_samples += count

    return StemQaReport(
        sample_rate_hz=rate,
        channels=channels,
        frames=frames,
        duration_sec=round(frames / float(rate), 6),
        peak=round(peak, 9),
        peak_dbfs=round(peak_dbfs, 6),
        rms_dbfs=round(_to_dbfs(rms), 6),
        dc_offset_per_channel=tuple(round(v, 9) for v in dc),
        max_abs_dc_offset=round(max_dc, 9),
        clipped_samples=clipped_samples,
        clipped_runs=clipped_runs,
        is_silent=bool(peak < silence_threshold),
        is_clipped=bool(clipped_runs > 0),
        has_dc_offset=bool(max_dc > dc_limit),
    )


def _decode_pcm(raw: bytes, width: int) -> np.ndarray:
    if width == 1:
        return (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
    if width == 2:
        return np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    if width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        vals = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        vals = np.where(vals >= (1 << 23), vals - (1 << 24), vals)
        return vals.astype(np.float64) / float(1 << 23)
    return np.frombuffer(raw, dtype="<i4").astype(np.float64) / float(1 << 31)


def read_wav_pcm(
    path: str | Path,
    *,
    require_sample_rate_hz: int | None = SAMPLE_RATE_HZ,
) -> tuple[np.ndarray, int]:
    """Read an uncompressed integer PCM WAV as ``((frames, channels) float64, sample_rate)``.

    Supports 8-, 16-, 24- and 32-bit PCM. When ``require_sample_rate_hz`` is not None
    (default 48000), any other sample rate is rejected.
    """
    if not isinstance(path, (str, Path)) or str(path) == "":
        raise AudioDuckingError(f"path must be a non-empty path, got {path!r}")
    required = None if require_sample_rate_hz is None else _check_rate(require_sample_rate_hz)
    file_path = Path(path)
    if not file_path.is_file():
        raise AudioDuckingError(f"WAV file not found: {file_path.name}")
    try:
        with wave.open(str(file_path), "rb") as wf:
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            comptype = wf.getcomptype()
            frames = wf.getnframes()
            raw = wf.readframes(frames)
    except (wave.Error, EOFError, OSError) as exc:
        raise AudioDuckingError(f"could not read PCM WAV {file_path.name}: {exc}") from exc
    if comptype != "NONE":
        raise AudioDuckingError(f"WAV {file_path.name} is compressed ({comptype}); PCM required")
    if width not in _PCM_WIDTHS:
        raise AudioDuckingError(f"WAV {file_path.name} has unsupported sample width {width}")
    if channels < 1:
        raise AudioDuckingError(f"WAV {file_path.name} has no channels")
    if required is not None and rate != required:
        raise AudioDuckingError(
            f"WAV {file_path.name} sample rate {rate} Hz does not match required {required} Hz"
        )
    flat = _decode_pcm(raw, width)
    usable = (flat.size // channels) * channels
    return flat[:usable].reshape(-1, channels), int(rate)


def write_wav_pcm16(
    path: str | Path, samples: np.ndarray, *, sample_rate_hz: int = SAMPLE_RATE_HZ
) -> Path:
    """Write float PCM ``samples`` as a 16-bit PCM WAV, clipped to the 16-bit range."""
    rate = _check_rate(sample_rate_hz)
    if not isinstance(path, (str, Path)) or str(path) == "":
        raise AudioDuckingError(f"path must be a non-empty path, got {path!r}")
    data = _as_frames_channels(samples, "samples")
    pcm = np.clip(np.round(data * 32767.0), -32768, 32767).astype("<i2")
    out = Path(path)
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(int(data.shape[1]))
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return out
