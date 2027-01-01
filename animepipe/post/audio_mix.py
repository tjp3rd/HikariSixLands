"""Deterministic FFmpeg audio stem mixer: dialogue, SFX and music to 48 kHz stereo WAV.

``mix_audio_stems(stems, output_path)`` builds one stereo 48 kHz, 16-bit PCM WAV from any
number of audio stems. Every stem is converted to 48 kHz stereo, given its own
``gain_db``, and placed at ``start_sec`` on the mix timeline.

Processing order (fixed, so identical inputs give identical output bytes):
  1. Dialogue bus: all ``dialogue`` stems are summed into a float32 WAV that spans the
     whole mix. Its short-window level drives a dialogue-activity envelope (attack,
     hold and release) that is written as a float32 gain-automation WAV per music stem.
  2. Final mix: music stems are multiplied by their gain-automation envelope
     (``amultiply``) when ``duck_music`` is on and dialogue exists, then all stems are
     summed with ``amix`` (``normalize=0``). The result is written as float32.
  3. Loudness: integrated loudness and true peak are measured with the ``loudnorm``
     analysis pass. One static gain moves the mix toward ``target_lufs``; the gain is
     capped so the true peak stays at or below ``max_true_peak_dbfs``.
  4. The gain is applied and the file is written as 48 kHz stereo ``pcm_s16le``. If
     16-bit rounding pushes the true peak over the ceiling, the gain is trimmed and the
     file is rendered again (bounded number of passes).

Every FFmpeg call uses ``-nostdin -bitexact`` and writes with ``-fflags +bitexact``,
``-flags:a +bitexact`` and ``-map_metadata -1`` so no encoder tag or timestamp is stored.
Intermediate files live in a temporary directory beside the output and are removed
before returning; ``ffmpeg_cmd`` is the final render command.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "CHANNELS",
    "DEFAULT_DUCK_DB",
    "DEFAULT_MAX_TRUE_PEAK_DBFS",
    "DEFAULT_TARGET_LUFS",
    "LOUDNESS_TOLERANCE_LU",
    "ROLES",
    "SAMPLE_RATE_HZ",
    "AudioMixError",
    "AudioMixReport",
    "AudioStem",
    "mix_audio_stems",
]

SAMPLE_RATE_HZ = 48000
CHANNELS = 2
ROLES = ("dialogue", "sfx", "music")

DEFAULT_TARGET_LUFS = -16.0
DEFAULT_MAX_TRUE_PEAK_DBFS = -1.0
DEFAULT_DUCK_DB = -6.0

# A mix passes the loudness check when it is within this distance of the target.
LOUDNESS_TOLERANCE_LU = 1.0
# Headroom kept under the true-peak ceiling when the ceiling caps the loudness gain.
TRUE_PEAK_SAFETY_DB = 0.1
MAX_PEAK_CORRECTIONS = 4

# Dialogue activity detection on the dialogue bus.
DIALOGUE_ACTIVE_PEAK_DBFS = -40.0
ENVELOPE_WINDOW_S = 0.010
DUCK_ATTACK_S = 0.020
DUCK_HOLD_S = 0.250
DUCK_RELEASE_S = 0.400

# Reported value for digital silence (loudnorm prints "-inf"); finite for JSON.
LUFS_FLOOR = -120.0

_TIMEOUT_S = 600

_DET_GLOBAL = ["-nostdin", "-hide_banner", "-v", "error", "-y", "-bitexact"]
_DET_OUT = ["-fflags", "+bitexact", "-flags:a", "+bitexact", "-map_metadata", "-1"]
_FMT_STEREO = f"aformat=sample_fmts=fltp:sample_rates={SAMPLE_RATE_HZ}:channel_layouts=stereo"


class AudioMixError(ValueError):
    """Raised for invalid stems, parameters, missing tools, or FFmpeg failures."""


@dataclass
class AudioStem:
    """One input stem placed on the mix timeline."""

    path: str | Path
    role: str
    gain_db: float = 0.0
    start_sec: float = 0.0
    duck_under_dialogue_db: float = DEFAULT_DUCK_DB


@dataclass
class AudioMixReport:
    """Result of one mix, measured on the written output file."""

    output_path: str
    sample_rate_hz: int
    channels: int
    duration_sec: float
    integrated_lufs: float
    true_peak_dbfs: float
    target_lufs: float
    passed_loudness: bool
    passed_true_peak: bool
    ffmpeg_cmd: list[str]


def _finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AudioMixError(f"{label} must be a number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise AudioMixError(f"{label} must be finite, got {value!r}")
    return out


def _db(value: float) -> str:
    return f"{value:.6f}"


def _run(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        proc = subprocess.run(
            pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioMixError(f"command timed out: {' '.join(cmd)}") from exc
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()[-2000:]
        raise AudioMixError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{msg}")
    return proc


def _probe_duration_s(path: Path) -> float:
    """Return the duration in seconds of the first audio stream."""
    proc = _run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_streams", "-show_format",
         "-of", "json", str(path)]
    )
    try:
        info = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise AudioMixError(f"ffprobe returned invalid JSON for {path}") from exc
    streams = info.get("streams") or []
    if not streams:
        raise AudioMixError(f"no audio stream in {path}")
    stream = streams[0]
    fmt = info.get("format") if isinstance(info.get("format"), dict) else {}
    for source in (stream.get("duration"), fmt.get("duration")):
        try:
            value = float(source)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            return value
    try:
        num, den = str(stream["time_base"]).split("/", 1)
        value = int(stream["duration_ts"]) * float(num) / float(den)
    except (KeyError, ValueError, ZeroDivisionError, TypeError) as exc:
        raise AudioMixError(f"could not determine duration of {path}") from exc
    if not math.isfinite(value) or value <= 0:
        raise AudioMixError(f"invalid audio duration in {path}")
    return value


def _measure(path: Path) -> tuple[float, float]:
    """Return ``(integrated_lufs, true_peak_dbfs)`` from a loudnorm analysis pass."""
    try:
        proc = subprocess.run(
            pin_ffmpeg_args(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af",
             "loudnorm=print_format=json", "-f", "null", "-"]),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=_TIMEOUT_S, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioMixError(f"loudness measurement timed out for {path}") from exc
    text = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise AudioMixError(f"loudness measurement failed for {path}: {text.strip()[-2000:]}")
    start = text.rfind("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise AudioMixError(f"loudness measurement produced no JSON for {path}")
    try:
        data = json.loads(text[start:end + 1])
        raw_i = str(data["input_i"])
        raw_tp = str(data["input_tp"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise AudioMixError(f"loudness measurement JSON unreadable for {path}") from exc

    def parse(raw: str) -> float:
        if "inf" in raw.lower() or "nan" in raw.lower():
            return LUFS_FLOOR
        return float(raw)

    return parse(raw_i), parse(raw_tp)


def _read_f32_stereo(path: Path) -> np.ndarray:
    proc = _run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "f32le", "-c:a",
         "pcm_f32le", "-"]
    )
    data = np.frombuffer(proc.stdout, dtype="<f4").astype(np.float64)
    frames = data.size // CHANNELS
    return data[: frames * CHANNELS].reshape(frames, CHANNELS)


def _wav_format(path: Path) -> tuple[int, int, int]:
    with wave.open(str(path), "rb") as wf:
        return wf.getframerate(), wf.getnchannels(), wf.getnframes()


@dataclass
class _Prepared:
    stem: AudioStem
    path: Path
    gain_db: float
    delay_samples: int
    end_samples: int


def _prepare(stems: Sequence[AudioStem]) -> list[_Prepared]:
    if isinstance(stems, (str, bytes)) or not isinstance(stems, Sequence):
        raise AudioMixError("stems must be a sequence of AudioStem")
    if len(stems) == 0:
        raise AudioMixError("at least one stem is required")
    prepared: list[_Prepared] = []
    for idx, stem in enumerate(stems):
        if not isinstance(stem, AudioStem):
            raise AudioMixError(f"stems[{idx}] must be an AudioStem, got {type(stem).__name__}")
        if stem.role not in ROLES:
            raise AudioMixError(f"stems[{idx}].role must be one of {ROLES}, got {stem.role!r}")
        if not isinstance(stem.path, (str, Path)) or str(stem.path) == "":
            raise AudioMixError(f"stems[{idx}].path must be a non-empty path")
        path = Path(stem.path)
        if not path.is_file():
            raise AudioMixError(f"stems[{idx}].path not found: {path}")
        gain = _finite(stem.gain_db, f"stems[{idx}].gain_db")
        start = _finite(stem.start_sec, f"stems[{idx}].start_sec")
        if start < 0:
            raise AudioMixError(f"stems[{idx}].start_sec must be >= 0, got {start}")
        duck = _finite(stem.duck_under_dialogue_db, f"stems[{idx}].duck_under_dialogue_db")
        if duck > 0:
            raise AudioMixError(f"stems[{idx}].duck_under_dialogue_db must be <= 0, got {duck}")
        duration = _probe_duration_s(path)
        delay = int(round(start * SAMPLE_RATE_HZ))
        length = int(round(duration * SAMPLE_RATE_HZ))
        prepared.append(_Prepared(stem, path, gain, delay, delay + max(length, 1)))
    return prepared


def _stem_chain(index: int, item: _Prepared, label: str) -> str:
    return (
        f"[{index}:a:0]{_FMT_STEREO},volume={_db(item.gain_db)}dB,"
        f"adelay={item.delay_samples}S:all=1[{label}]"
    )


def _dialogue_envelope(dialogue: np.ndarray) -> np.ndarray:
    """Return a per-sample dialogue-activity amount in [0, 1] with attack/hold/release."""
    n = int(dialogue.shape[0])
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    window = max(1, int(round(ENVELOPE_WINDOW_S * SAMPLE_RATE_HZ)))
    mono = np.max(np.abs(dialogue), axis=1)
    threshold = 10.0 ** (DIALOGUE_ACTIVE_PEAK_DBFS / 20.0)
    nwin = int(math.ceil(n / window))
    flags: list[bool] = []
    for w in range(nwin):
        block = mono[w * window:(w + 1) * window]
        flags.append(bool(block.size) and float(np.max(block)) >= threshold)
    # Hold: bridge gaps up to DUCK_HOLD_S between active windows.
    hold_windows = int(round(DUCK_HOLD_S / ENVELOPE_WINDOW_S))
    active_idx = [w for w, f in enumerate(flags) if f]
    held = list(flags)
    for a, b in zip(active_idx, active_idx[1:]):
        if b - a - 1 <= hold_windows:
            for w in range(a + 1, b):
                held[w] = True
    active = np.zeros(n, dtype=bool)
    for w, flag in enumerate(held):
        if flag:
            active[w * window:min(n, (w + 1) * window)] = True

    attack_step = 1.0 / max(1.0, DUCK_ATTACK_S * SAMPLE_RATE_HZ)
    release_step = 1.0 / max(1.0, DUCK_RELEASE_S * SAMPLE_RATE_HZ)
    env = np.zeros(n, dtype=np.float64)
    level = 0.0
    for i in range(n):
        if active[i]:
            level = min(1.0, level + attack_step)
        else:
            level = max(0.0, level - release_step)
        env[i] = level
    return env


def _write_f32_mono_wav(samples: np.ndarray, raw_path: Path, wav_path: Path) -> None:
    np.asarray(samples, dtype="<f4").tofile(str(raw_path))
    _run(
        ["ffmpeg", *_DET_GLOBAL, "-f", "f32le", "-ar", str(SAMPLE_RATE_HZ), "-ac", "1",
         "-i", str(raw_path), "-c:a", "pcm_f32le", *_DET_OUT, str(wav_path)]
    )


def mix_audio_stems(
    stems: Sequence[AudioStem],
    output_path: str | Path,
    *,
    target_lufs: float = DEFAULT_TARGET_LUFS,
    max_true_peak_dbfs: float = DEFAULT_MAX_TRUE_PEAK_DBFS,
    duck_music: bool = True,
) -> AudioMixReport:
    """Mix ``stems`` into a 48 kHz stereo 16-bit PCM WAV at ``output_path``.

    Music stems are ducked by their ``duck_under_dialogue_db`` while dialogue is active
    when ``duck_music`` is true. The mix is then normalized toward ``target_lufs`` with a
    static gain that never lets the true peak exceed ``max_true_peak_dbfs``.
    """
    target = _finite(target_lufs, "target_lufs")
    ceiling = _finite(max_true_peak_dbfs, "max_true_peak_dbfs")
    if not isinstance(duck_music, bool):
        raise AudioMixError(f"duck_music must be a bool, got {duck_music!r}")
    if not isinstance(output_path, (str, Path)) or str(output_path) == "":
        raise AudioMixError("output_path must be a non-empty path")
    out = Path(output_path)
    if out.suffix.lower() != ".wav":
        raise AudioMixError(f"output_path must end in .wav, got {out.name!r}")
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise AudioMixError(f"{tool} is not available on PATH")

    items = _prepare(stems)
    for item in items:
        if item.path.resolve() == out.resolve():
            raise AudioMixError(f"output_path must not overwrite an input stem: {out}")
    total = max(item.end_samples for item in items)
    out.parent.mkdir(parents=True, exist_ok=True)

    dialogue = [it for it in items if it.stem.role == "dialogue"]
    music = [it for it in items if it.stem.role == "music"]
    do_duck = bool(duck_music and dialogue and music)

    # Fixed name (not a random mkdtemp suffix) so ``ffmpeg_cmd`` is identical across re-runs.
    work = out.parent / f".{out.name}.audio_mix_tmp"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()
    out_i = LUFS_FLOOR
    out_tp = LUFS_FLOOR
    final_cmd: list[str] = []
    try:
        envelopes: dict[int, Path] = {}
        if do_duck:
            dlg_path = work / "dialogue_bus.wav"
            parts = [_stem_chain(i, it, f"d{i}") for i, it in enumerate(dialogue)]
            labels = "".join(f"[d{i}]" for i in range(len(dialogue)))
            graph = ";".join(parts) + (
                f";{labels}amix=inputs={len(dialogue)}:normalize=0:dropout_transition=0,"
                f"apad=whole_len={total},atrim=end_sample={total}[dlg]"
            )
            cmd = ["ffmpeg", *_DET_GLOBAL]
            for it in dialogue:
                cmd += ["-i", str(it.path)]
            cmd += ["-filter_complex", graph, "-map", "[dlg]", "-c:a", "pcm_f32le",
                    *_DET_OUT, str(dlg_path)]
            _run(cmd)
            bus = _read_f32_stereo(dlg_path)
            if bus.shape[0] < total:
                bus = np.vstack([bus, np.zeros((total - bus.shape[0], CHANNELS))])
            env = _dialogue_envelope(bus[:total])
            for j, it in enumerate(music):
                duck_db = float(it.stem.duck_under_dialogue_db)
                gain_curve = np.power(10.0, duck_db * env / 20.0)
                env_wav = work / f"duck_env_{j:03d}.wav"
                _write_f32_mono_wav(gain_curve, work / f"duck_env_{j:03d}.f32", env_wav)
                envelopes[j] = env_wav

        # Premix render (float32 so the later static gain loses no precision).
        premix = work / "premix.wav"
        cmd = ["ffmpeg", *_DET_GLOBAL]
        for it in items:
            cmd += ["-i", str(it.path)]
        env_index: dict[int, int] = {}
        next_input = len(items)
        for j in sorted(envelopes):
            cmd += ["-i", str(envelopes[j])]
            env_index[j] = next_input
            next_input += 1
        chains: list[str] = []
        mix_labels: list[str] = []
        music_j = 0
        for i, it in enumerate(items):
            label = f"s{i}"
            chains.append(_stem_chain(i, it, label))
            if it.stem.role == "music":
                if music_j in env_index:
                    chains.append(f"[{env_index[music_j]}:a:0]{_FMT_STEREO}[e{music_j}]")
                    chains.append(f"[{label}][e{music_j}]amultiply[m{music_j}]")
                    mix_labels.append(f"[m{music_j}]")
                else:
                    mix_labels.append(f"[{label}]")
                music_j += 1
            else:
                mix_labels.append(f"[{label}]")
        graph = ";".join(chains) + (
            f";{''.join(mix_labels)}amix=inputs={len(mix_labels)}:normalize=0:"
            f"dropout_transition=0,apad=whole_len={total},atrim=end_sample={total}[mix]"
        )
        cmd += ["-filter_complex", graph, "-map", "[mix]", "-c:a", "pcm_f32le",
                *_DET_OUT, str(premix)]
        _run(cmd)

        pre_i, pre_tp = _measure(premix)
        if pre_i <= LUFS_FLOOR:
            gain = 0.0
        else:
            gain = target - pre_i
            if pre_tp > LUFS_FLOOR:
                gain = min(gain, ceiling - TRUE_PEAK_SAFETY_DB - pre_tp)

        for _ in range(MAX_PEAK_CORRECTIONS + 1):
            final_cmd = [
                "ffmpeg", *_DET_GLOBAL, "-i", str(premix),
                "-af", f"volume={_db(gain)}dB",
                "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE_HZ), "-ac", str(CHANNELS),
                *_DET_OUT, str(out),
            ]
            _run(final_cmd)
            out_i, out_tp = _measure(out)
            if out_tp <= ceiling or out_tp <= LUFS_FLOOR:
                break
            gain -= (out_tp - ceiling) + TRUE_PEAK_SAFETY_DB
    finally:
        shutil.rmtree(work, ignore_errors=True)

    rate, channels, frames = _wav_format(out)
    return AudioMixReport(
        output_path=str(out),
        sample_rate_hz=int(rate),
        channels=int(channels),
        duration_sec=round(frames / float(rate), 6),
        integrated_lufs=round(out_i, 6),
        true_peak_dbfs=round(out_tp, 6),
        target_lufs=target,
        passed_loudness=bool(abs(out_i - target) <= LOUDNESS_TOLERANCE_LU),
        passed_true_peak=bool(out_tp <= ceiling),
        ffmpeg_cmd=[os.fspath(c) for c in final_cmd],
    )
