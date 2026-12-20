"""Tests for post/audio_mix.py (deterministic 48 kHz stereo stem mixer).

All stems are synthetic WAV files generated with numpy + stdlib wave in ``tmp_path``.
Offline and deterministic: no network and no external media.
"""

from __future__ import annotations

import hashlib
import wave
from pathlib import Path

import numpy as np
from typing import Any, cast
import pytest

from animepipe.post.audio_mix import (
    LOUDNESS_TOLERANCE_LU,
    LUFS_FLOOR,
    AudioMixError,
    AudioMixReport,
    AudioStem,
    mix_audio_stems,
)

SR = 48000


def write_wav(path: Path, samples: np.ndarray, rate: int = SR) -> Path:
    """Write float samples in [-1, 1] as 16-bit PCM WAV (mono if 1-D, else channels last)."""
    arr = np.asarray(samples, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    data = np.clip(np.round(arr * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(arr.shape[1])
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(data.tobytes())
    return path


def tone(freq: float, seconds: float, amp: float = 0.2, rate: int = SR) -> np.ndarray:
    t = np.arange(int(round(seconds * rate))) / rate
    return amp * np.sin(2.0 * np.pi * freq * t)


def burst(freq: float, seconds: float, start: float, end: float, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(round(seconds * SR))) / SR
    x = np.zeros_like(t)
    mask = (t >= start) & (t < end)
    x[mask] = amp * np.sin(2.0 * np.pi * freq * t[mask])
    return x


def read_wav(path: Path) -> tuple[np.ndarray, int, int, int]:
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        rate = wf.getframerate()
        width = wf.getsampwidth()
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2")
    return data.reshape(-1, ch).astype(np.float64) / 32768.0, rate, ch, width


def band_db(samples: np.ndarray, start_s: float, end_s: float, freq: float) -> float:
    """Level of one frequency in a time window (single-bin DFT), in dB."""
    seg = samples[int(start_s * SR):int(end_s * SR), 0]
    t = np.arange(len(seg)) / SR
    mag = abs(np.sum(seg * np.exp(-2j * np.pi * freq * t))) / max(1, len(seg))
    return 20.0 * np.log10(mag + 1e-12)


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def no_temp_dirs(directory: Path) -> bool:
    return not any(p.name.endswith(".audio_mix_tmp") for p in directory.iterdir())


@pytest.fixture
def stems(tmp_path: Path) -> dict[str, Path]:
    return {
        "dialogue": write_wav(tmp_path / "dialogue.wav", burst(3000.0, 6.0, 2.0, 3.5)),
        "music": write_wav(tmp_path / "music.wav", tone(220.0, 6.0, 0.2)),
        "sfx": write_wav(tmp_path / "sfx.wav", tone(1000.0, 6.0, 0.1)),
    }


# --------------------------------------------------------------------------- format


def test_output_is_48k_stereo_16bit_wav(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    report = mix_audio_stems(
        [AudioStem(stems["dialogue"], "dialogue"), AudioStem(stems["music"], "music")], out
    )
    assert isinstance(report, AudioMixReport)
    _, rate, ch, width = read_wav(out)
    assert (rate, ch, width) == (48000, 2, 2)
    assert report.sample_rate_hz == 48000
    assert report.channels == 2
    assert report.duration_sec == pytest.approx(6.0, abs=1e-3)
    assert report.output_path == str(out)
    assert no_temp_dirs(tmp_path)


def test_mono_44100_stem_is_converted_to_48k_stereo(tmp_path: Path) -> None:
    src = write_wav(tmp_path / "mono44.wav", tone(440.0, 3.0, 0.3, rate=44100), rate=44100)
    out = tmp_path / "mix.wav"
    report = mix_audio_stems([AudioStem(src, "dialogue")], out)
    data, rate, ch, _ = read_wav(out)
    assert (rate, ch) == (48000, 2)
    assert report.duration_sec == pytest.approx(3.0, abs=2e-3)
    assert np.allclose(data[:, 0], data[:, 1])


def test_output_parent_directory_is_created(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "nested" / "dir" / "mix.wav"
    mix_audio_stems([AudioStem(stems["music"], "music")], out)
    assert out.is_file()
    assert no_temp_dirs(out.parent)


def test_duration_covers_latest_stem_end_with_start_offset(
    tmp_path: Path, stems: dict[str, Path]
) -> None:
    out = tmp_path / "mix.wav"
    report = mix_audio_stems(
        [AudioStem(stems["music"], "music"),
         AudioStem(stems["sfx"], "sfx", start_sec=1.25)],
        out,
    )
    assert report.duration_sec == pytest.approx(7.25, abs=1e-3)


def test_start_offset_places_stem_later(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems([AudioStem(stems["sfx"], "sfx", start_sec=1.0)], out)
    data, _, _, _ = read_wav(out)
    assert np.max(np.abs(data[: int(0.99 * SR)])) == 0.0
    assert np.max(np.abs(data[int(1.1 * SR):int(1.5 * SR)])) > 0.01
    assert data.shape[0] == pytest.approx(7.0 * SR, abs=2)


# --------------------------------------------------------------------------- loudness / peak


def test_loudness_normalized_toward_minus_16_lufs(tmp_path: Path, stems: dict[str, Path]) -> None:
    report = mix_audio_stems(
        [AudioStem(stems["dialogue"], "dialogue"), AudioStem(stems["music"], "music"),
         AudioStem(stems["sfx"], "sfx")],
        tmp_path / "mix.wav",
    )
    assert report.target_lufs == -16.0
    assert abs(report.integrated_lufs - (-16.0)) <= LOUDNESS_TOLERANCE_LU
    assert report.passed_loudness is True
    assert report.true_peak_dbfs <= -1.0
    assert report.passed_true_peak is True


def test_custom_target_lufs_is_honoured(tmp_path: Path, stems: dict[str, Path]) -> None:
    report = mix_audio_stems([AudioStem(stems["music"], "music")], tmp_path / "mix.wav",
                             target_lufs=-23.0)
    assert report.target_lufs == -23.0
    assert abs(report.integrated_lufs - (-23.0)) <= LOUDNESS_TOLERANCE_LU
    assert report.passed_loudness is True


def test_quiet_input_is_raised_toward_target(tmp_path: Path) -> None:
    src = write_wav(tmp_path / "quiet.wav", tone(330.0, 4.0, 0.01))
    report = mix_audio_stems([AudioStem(src, "music")], tmp_path / "mix.wav")
    assert report.passed_loudness is True
    assert "volume=" in " ".join(report.ffmpeg_cmd)


def test_true_peak_guard_caps_peaky_material(tmp_path: Path) -> None:
    x = np.zeros(SR * 4)
    for k in range(8):
        i = int((0.3 + 0.45 * k) * SR)
        x[i:i + 40] = 0.9 * np.hanning(40)
    src = write_wav(tmp_path / "clicks.wav", x)
    report = mix_audio_stems([AudioStem(src, "sfx")], tmp_path / "mix.wav")
    assert report.true_peak_dbfs <= -1.0
    assert report.passed_true_peak is True
    # The ceiling prevents reaching -16 LUFS, so the loudness check reports the miss.
    assert report.integrated_lufs < -16.0 - LOUDNESS_TOLERANCE_LU
    assert report.passed_loudness is False


def test_custom_true_peak_ceiling(tmp_path: Path) -> None:
    x = np.zeros(SR * 4)
    for k in range(8):
        i = int((0.3 + 0.45 * k) * SR)
        x[i:i + 40] = 0.9 * np.hanning(40)
    src = write_wav(tmp_path / "clicks.wav", x)
    report = mix_audio_stems([AudioStem(src, "sfx")], tmp_path / "mix.wav",
                             max_true_peak_dbfs=-6.0)
    assert report.true_peak_dbfs <= -6.0
    assert report.passed_true_peak is True


def test_silent_mix_reports_floor_and_fails_loudness(tmp_path: Path) -> None:
    src = write_wav(tmp_path / "silence.wav", np.zeros(SR * 3))
    report = mix_audio_stems([AudioStem(src, "sfx")], tmp_path / "mix.wav")
    assert report.integrated_lufs == LUFS_FLOOR
    assert report.passed_loudness is False
    assert report.passed_true_peak is True


# --------------------------------------------------------------------------- gain balance


def test_gain_db_changes_relative_stem_balance(tmp_path: Path, stems: dict[str, Path]) -> None:
    flat = tmp_path / "flat.wav"
    lowered = tmp_path / "lowered.wav"
    mix_audio_stems(
        [AudioStem(stems["music"], "music"), AudioStem(stems["sfx"], "sfx")], flat,
        duck_music=False,
    )
    mix_audio_stems(
        [AudioStem(stems["music"], "music"), AudioStem(stems["sfx"], "sfx", gain_db=-12.0)],
        lowered, duck_music=False,
    )
    a, _, _, _ = read_wav(flat)
    b, _, _, _ = read_wav(lowered)
    ratio_a = band_db(a, 1.0, 5.0, 1000.0) - band_db(a, 1.0, 5.0, 220.0)
    ratio_b = band_db(b, 1.0, 5.0, 1000.0) - band_db(b, 1.0, 5.0, 220.0)
    assert ratio_a - ratio_b == pytest.approx(12.0, abs=0.3)


# --------------------------------------------------------------------------- ducking


def _music_levels(path: Path) -> tuple[float, float, float]:
    data, _, _, _ = read_wav(path)
    return (
        band_db(data, 0.5, 1.8, 220.0),
        band_db(data, 2.3, 3.3, 220.0),
        band_db(data, 4.6, 5.8, 220.0),
    )


def test_music_ducks_under_dialogue_by_default_depth(
    tmp_path: Path, stems: dict[str, Path]
) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems(
        [AudioStem(stems["dialogue"], "dialogue"), AudioStem(stems["music"], "music")], out
    )
    before, during, after = _music_levels(out)
    assert before - during == pytest.approx(6.0, abs=0.5)
    assert after - during == pytest.approx(6.0, abs=0.5)


def test_custom_duck_depth_is_applied(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems(
        [AudioStem(stems["dialogue"], "dialogue"),
         AudioStem(stems["music"], "music", duck_under_dialogue_db=-12.0)],
        out,
    )
    before, during, _ = _music_levels(out)
    assert before - during == pytest.approx(12.0, abs=0.6)


def test_zero_duck_depth_leaves_music_level(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems(
        [AudioStem(stems["dialogue"], "dialogue"),
         AudioStem(stems["music"], "music", duck_under_dialogue_db=0.0)],
        out,
    )
    before, during, after = _music_levels(out)
    assert before == pytest.approx(during, abs=0.2)
    assert after == pytest.approx(during, abs=0.2)


def test_duck_music_false_disables_ducking(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems(
        [AudioStem(stems["dialogue"], "dialogue"), AudioStem(stems["music"], "music")], out,
        duck_music=False,
    )
    before, during, after = _music_levels(out)
    assert before == pytest.approx(during, abs=0.2)
    assert after == pytest.approx(during, abs=0.2)


def test_no_dialogue_means_no_ducking(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems([AudioStem(stems["music"], "music"), AudioStem(stems["sfx"], "sfx")], out)
    before, during, after = _music_levels(out)
    assert before == pytest.approx(during, abs=0.2)
    assert after == pytest.approx(during, abs=0.2)


def test_sfx_is_not_ducked_by_dialogue(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems(
        [AudioStem(stems["dialogue"], "dialogue"), AudioStem(stems["sfx"], "sfx")], out
    )
    data, _, _, _ = read_wav(out)
    before = band_db(data, 0.5, 1.8, 1000.0)
    during = band_db(data, 2.3, 3.3, 1000.0)
    assert before == pytest.approx(during, abs=0.2)


def test_dialogue_offset_moves_duck_window(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems(
        [AudioStem(stems["dialogue"], "dialogue", start_sec=1.0),
         AudioStem(stems["music"], "music")],
        out,
    )
    data, _, _, _ = read_wav(out)
    early = band_db(data, 0.3, 1.8, 220.0)
    during = band_db(data, 3.3, 4.3, 220.0)  # dialogue burst 2.0-3.5 shifted to 3.0-4.5
    assert early - during == pytest.approx(6.0, abs=0.5)


# --------------------------------------------------------------------------- determinism


def test_reruns_are_byte_identical_and_report_same_command(
    tmp_path: Path, stems: dict[str, Path]
) -> None:
    inputs = [AudioStem(stems["dialogue"], "dialogue"), AudioStem(stems["music"], "music"),
              AudioStem(stems["sfx"], "sfx", start_sec=0.5)]
    a = tmp_path / "a.wav"
    r1 = mix_audio_stems(inputs, a)
    first = md5(a)
    r2 = mix_audio_stems(inputs, a)
    assert md5(a) == first
    b = tmp_path / "b.wav"
    r3 = mix_audio_stems(inputs, b)
    assert md5(b) == first
    assert r1.integrated_lufs == r2.integrated_lufs == r3.integrated_lufs
    assert r1.true_peak_dbfs == r2.true_peak_dbfs
    assert r1.ffmpeg_cmd == r2.ffmpeg_cmd
    assert r1.ffmpeg_cmd[0] == "ffmpeg"
    assert "-bitexact" in r1.ffmpeg_cmd
    assert "-map_metadata" in r1.ffmpeg_cmd
    assert no_temp_dirs(tmp_path)


def test_output_has_no_encoder_metadata_chunk(tmp_path: Path, stems: dict[str, Path]) -> None:
    out = tmp_path / "mix.wav"
    mix_audio_stems([AudioStem(stems["music"], "music")], out)
    raw = out.read_bytes()
    assert b"LIST" not in raw
    assert b"Lavf" not in raw


def test_relative_output_path_from_other_cwd(
    tmp_path: Path, stems: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    report = mix_audio_stems(
        [AudioStem("dialogue.wav", "dialogue"), AudioStem("music.wav", "music")], "rel.wav"
    )
    assert (tmp_path / "rel.wav").is_file()
    assert report.ffmpeg_cmd[-1] == "rel.wav"


# --------------------------------------------------------------------------- validation


def test_rejects_empty_stems(tmp_path: Path) -> None:
    with pytest.raises(AudioMixError, match="at least one stem"):
        mix_audio_stems([], tmp_path / "mix.wav")


def test_rejects_unknown_role(tmp_path: Path, stems: dict[str, Path]) -> None:
    with pytest.raises(AudioMixError, match="role"):
        mix_audio_stems([AudioStem(stems["music"], "voice")], tmp_path / "mix.wav")


def test_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(AudioMixError, match="not found"):
        mix_audio_stems([AudioStem(tmp_path / "nope.wav", "sfx")], tmp_path / "mix.wav")


def test_rejects_non_stem_items(tmp_path: Path, stems: dict[str, Path]) -> None:
    with pytest.raises(AudioMixError, match="AudioStem"):
        mix_audio_stems(cast(Any, [str(stems["music"])]), tmp_path / "mix.wav")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start_sec": -0.1},
        {"gain_db": float("nan")},
        {"start_sec": float("inf")},
        {"duck_under_dialogue_db": 3.0},
        {"gain_db": True},
    ],
)
def test_rejects_invalid_stem_numbers(
    tmp_path: Path, stems: dict[str, Path], kwargs: dict[str, float]
) -> None:
    with pytest.raises(AudioMixError):
        mix_audio_stems([AudioStem(stems["music"], "music", **kwargs)], tmp_path / "mix.wav")


@pytest.mark.parametrize(
    "kwargs",
    [{"target_lufs": float("nan")}, {"max_true_peak_dbfs": float("-inf")},
     {"duck_music": 1}],
)
def test_rejects_invalid_mix_parameters(
    tmp_path: Path, stems: dict[str, Path], kwargs: dict[str, object]
) -> None:
    with pytest.raises(AudioMixError):
        mix_audio_stems([AudioStem(stems["music"], "music")], tmp_path / "mix.wav",
                        **cast(Any, kwargs))


def test_rejects_non_wav_output(tmp_path: Path, stems: dict[str, Path]) -> None:
    with pytest.raises(AudioMixError, match="\\.wav"):
        mix_audio_stems([AudioStem(stems["music"], "music")], tmp_path / "mix.mp3")


def test_rejects_output_overwriting_input(tmp_path: Path, stems: dict[str, Path]) -> None:
    before = md5(stems["music"])
    with pytest.raises(AudioMixError, match="overwrite"):
        mix_audio_stems([AudioStem(stems["music"], "music")], stems["music"])
    assert md5(stems["music"]) == before


def test_dataclass_defaults() -> None:
    stem = AudioStem("a.wav", "music")
    assert (stem.gain_db, stem.start_sec, stem.duck_under_dialogue_db) == (0.0, 0.0, -6.0)
