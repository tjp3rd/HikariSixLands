"""Tests for post/audio_ducking.py (vectorized dialogue ducking and stem QA).

All audio is synthetic, generated with numpy in memory or written as WAV files under
``tmp_path``. Offline and deterministic: no network and no external media.
"""

from __future__ import annotations

import json
import wave
from pathlib import Path

import numpy as np
import pytest

from animepipe.post import audio_mix
from animepipe.post.audio_ducking import (
    DEFAULT_DUCK_DB,
    LEVEL_FLOOR_DBFS,
    SAMPLE_RATE_HZ,
    AudioDuckingError,
    StemQaReport,
    analyze_stem,
    apply_gain_curve,
    dialogue_activity_envelope,
    music_ducking_gain_curve,
    read_wav_pcm,
    write_wav_pcm16,
)

SR = SAMPLE_RATE_HZ


def tone(seconds: float, freq: float = 220.0, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(round(seconds * SR))) / SR
    return amp * np.sin(2.0 * np.pi * freq * t)


def bursts(total_s: float, spans: list[tuple[float, float]], amp: float = 0.4) -> np.ndarray:
    out = np.zeros(int(round(total_s * SR)))
    base = tone(total_s, 180.0, amp)
    for start, end in spans:
        a, b = int(round(start * SR)), int(round(end * SR))
        out[a:b] = base[a:b]
    return out


def reference_loop_envelope(dialogue: np.ndarray) -> np.ndarray:
    data = dialogue if dialogue.ndim == 2 else dialogue[:, None]
    return audio_mix._dialogue_envelope(data)


# --- dialogue activity envelope -------------------------------------------------


def test_envelope_empty_input_returns_empty() -> None:
    env = dialogue_activity_envelope(np.zeros(0))
    assert env.shape == (0,)
    assert env.dtype == np.float64


def test_envelope_silence_is_zero() -> None:
    env = dialogue_activity_envelope(np.zeros(SR))
    assert np.all(env == 0.0)


def test_envelope_below_threshold_is_inactive() -> None:
    quiet = tone(1.0, amp=10.0 ** (-50.0 / 20.0))
    assert np.all(dialogue_activity_envelope(quiet) == 0.0)


def test_envelope_attack_reaches_one_and_stays_bounded() -> None:
    env = dialogue_activity_envelope(tone(1.0))
    attack_samples = int(round(0.020 * SR))
    assert env[0] == pytest.approx(1.0 / attack_samples)
    assert env[attack_samples - 1] == pytest.approx(1.0)
    assert np.all(env[attack_samples:] == pytest.approx(1.0))
    assert env.min() >= 0.0 and env.max() <= 1.0


def test_envelope_release_decays_after_dialogue_ends() -> None:
    x = bursts(2.0, [(0.0, 0.5)])
    env = dialogue_activity_envelope(x)
    end = int(0.5 * SR)
    release_samples = int(round(0.400 * SR))
    assert env[end - 1] == pytest.approx(1.0)
    assert env[end + release_samples // 2] == pytest.approx(0.5, abs=0.01)
    assert env[end + release_samples + 480] == pytest.approx(0.0)
    tail = env[end:]
    assert np.all(np.diff(tail) <= 1e-12)


def test_envelope_bridges_short_gap_but_not_long_gap() -> None:
    short_gap = bursts(3.0, [(0.2, 0.8), (0.95, 1.5)])
    env_short = dialogue_activity_envelope(short_gap)
    gap_mid = int(0.875 * SR)
    assert env_short[gap_mid] == pytest.approx(1.0)

    long_gap = bursts(3.0, [(0.2, 0.8), (1.4, 2.0)])
    env_long = dialogue_activity_envelope(long_gap)
    assert env_long[int(1.3 * SR)] < 0.5


def test_envelope_does_not_bridge_leading_or_trailing_silence() -> None:
    x = bursts(2.0, [(1.0, 1.5)])
    env = dialogue_activity_envelope(x)
    assert np.all(env[: int(1.0 * SR)] == 0.0)


def test_envelope_stereo_uses_channel_peak() -> None:
    left = np.zeros(SR)
    right = tone(1.0)
    stereo = np.stack([left, right], axis=1)
    assert np.array_equal(dialogue_activity_envelope(stereo), dialogue_activity_envelope(right))


def test_envelope_handles_partial_final_window() -> None:
    x = tone(1.0)[: SR - 137]
    env = dialogue_activity_envelope(x)
    assert env.shape == (x.size,)
    np.testing.assert_allclose(env, reference_loop_envelope(x), atol=1e-12)


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_envelope_matches_mixer_envelope(seed: int) -> None:
    rng = np.random.default_rng(seed)
    n = int(rng.integers(SR // 4, SR * 4))
    channels = int(rng.choice([1, 2]))
    x = rng.normal(0.0, 0.005, size=(n, channels))
    for _ in range(int(rng.integers(0, 6))):
        a = int(rng.integers(0, n))
        b = min(n, a + int(rng.integers(100, SR // 2)))
        x[a:b] += 0.3 * np.sin(np.arange(b - a) * 0.05)[:, None]
    sample = x[:, 0] if channels == 1 and seed % 2 else x
    np.testing.assert_allclose(
        dialogue_activity_envelope(sample), reference_loop_envelope(sample), atol=1e-12
    )


def test_envelope_custom_parameters_change_timing() -> None:
    x = tone(0.5)
    fast = dialogue_activity_envelope(x, attack_s=0.0)
    assert fast[0] == pytest.approx(1.0)
    slow = dialogue_activity_envelope(x, attack_s=0.2)
    assert slow[int(0.1 * SR)] == pytest.approx(0.5, abs=0.01)


def test_envelope_is_deterministic() -> None:
    x = bursts(2.0, [(0.1, 0.6), (0.8, 1.2)])
    assert np.array_equal(dialogue_activity_envelope(x), dialogue_activity_envelope(x))


def test_envelope_does_not_modify_input() -> None:
    x = tone(0.3)
    before = x.copy()
    dialogue_activity_envelope(x)
    assert np.array_equal(x, before)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"window_s": 0.0},
        {"window_s": -0.01},
        {"hold_s": -0.1},
        {"attack_s": -0.1},
        {"release_s": float("nan")},
        {"active_peak_dbfs": float("inf")},
        {"sample_rate_hz": 0},
        {"sample_rate_hz": True},
        {"sample_rate_hz": 48000.0},
    ],
)
def test_envelope_rejects_bad_parameters(kwargs: dict[str, object]) -> None:
    with pytest.raises(AudioDuckingError):
        dialogue_activity_envelope(tone(0.1), **kwargs)


@pytest.mark.parametrize(
    "bad",
    [
        np.zeros((2, 2, 2)),
        np.zeros((10, 0)),
        np.array([0.0, np.nan]),
        np.array([0.0, np.inf]),
        np.array([True, False]),
        np.array(["a", "b"]),
        np.array([1 + 2j]),
    ],
)
def test_envelope_rejects_bad_arrays(bad: np.ndarray) -> None:
    with pytest.raises(AudioDuckingError):
        dialogue_activity_envelope(bad)


# --- music ducking gain curve ---------------------------------------------------


def test_gain_curve_endpoints_and_default_duck() -> None:
    gain = music_ducking_gain_curve(np.array([0.0, 0.5, 1.0]))
    assert gain[0] == pytest.approx(1.0)
    assert gain[2] == pytest.approx(10.0 ** (DEFAULT_DUCK_DB / 20.0))
    assert gain[1] == pytest.approx(10.0 ** (DEFAULT_DUCK_DB * 0.5 / 20.0))
    assert DEFAULT_DUCK_DB == audio_mix.DEFAULT_DUCK_DB


def test_gain_curve_zero_duck_is_unity() -> None:
    gain = music_ducking_gain_curve(np.linspace(0.0, 1.0, 11), duck_db=0.0)
    np.testing.assert_allclose(gain, 1.0)


def test_gain_curve_matches_mixer_rule_on_envelope() -> None:
    env = dialogue_activity_envelope(bursts(2.0, [(0.2, 0.9)]))
    expected = np.power(10.0, -9.0 * env / 20.0)
    np.testing.assert_allclose(music_ducking_gain_curve(env, duck_db=-9.0), expected)


def test_gain_curve_empty_activity() -> None:
    assert music_ducking_gain_curve(np.zeros(0)).shape == (0,)


@pytest.mark.parametrize("duck_db", [0.5, 6.0, float("nan"), True, "x"])
def test_gain_curve_rejects_bad_duck(duck_db: object) -> None:
    with pytest.raises(AudioDuckingError):
        music_ducking_gain_curve(np.zeros(3), duck_db=duck_db)


@pytest.mark.parametrize(
    "activity",
    [np.array([-0.1, 0.5]), np.array([0.5, 1.1]), np.zeros((2, 2)), np.array([np.nan])],
)
def test_gain_curve_rejects_bad_activity(activity: np.ndarray) -> None:
    with pytest.raises(AudioDuckingError):
        music_ducking_gain_curve(activity)


# --- apply gain curve -----------------------------------------------------------


def test_apply_gain_curve_preserves_layout() -> None:
    mono = tone(0.1)
    gain = np.full(mono.size, 0.5)
    out_mono = apply_gain_curve(mono, gain)
    assert out_mono.ndim == 1
    np.testing.assert_allclose(out_mono, mono * 0.5)

    stereo = np.stack([mono, -mono], axis=1)
    out_stereo = apply_gain_curve(stereo, gain)
    assert out_stereo.shape == stereo.shape
    np.testing.assert_allclose(out_stereo, stereo * 0.5)


def test_apply_gain_curve_ducks_music_under_dialogue() -> None:
    music = tone(2.0, 110.0, 0.5)
    env = dialogue_activity_envelope(bursts(2.0, [(0.5, 1.0)]))
    ducked = apply_gain_curve(music, music_ducking_gain_curve(env))
    mid = slice(int(0.7 * SR), int(0.95 * SR))
    before = slice(0, int(0.4 * SR))
    ratio = np.max(np.abs(ducked[mid])) / np.max(np.abs(music[mid]))
    assert ratio == pytest.approx(10.0 ** (DEFAULT_DUCK_DB / 20.0), abs=1e-6)
    np.testing.assert_allclose(ducked[before], music[before])


def test_apply_gain_curve_rejects_mismatch_and_negative() -> None:
    with pytest.raises(AudioDuckingError):
        apply_gain_curve(np.zeros(10), np.ones(9))
    with pytest.raises(AudioDuckingError):
        apply_gain_curve(np.zeros(10), -np.ones(10))
    with pytest.raises(AudioDuckingError):
        apply_gain_curve(np.zeros(10), np.ones((10, 1)))


# --- stem QA --------------------------------------------------------------------


def test_qa_clean_tone_passes() -> None:
    report = analyze_stem(tone(1.0, amp=0.5))
    assert isinstance(report, StemQaReport)
    assert report.passed
    assert report.issues == ()
    assert report.channels == 1
    assert report.frames == SR
    assert report.duration_sec == pytest.approx(1.0)
    assert report.peak == pytest.approx(0.5, abs=1e-6)
    assert report.peak_dbfs == pytest.approx(-6.0206, abs=1e-3)
    assert report.rms_dbfs == pytest.approx(-9.0309, abs=1e-2)


def test_qa_silence_detected() -> None:
    report = analyze_stem(np.zeros(SR))
    assert report.is_silent
    assert not report.passed
    assert report.issues == ("silence",)
    assert report.peak_dbfs == LEVEL_FLOOR_DBFS
    assert report.rms_dbfs == LEVEL_FLOOR_DBFS


def test_qa_empty_stem_is_silent() -> None:
    report = analyze_stem(np.zeros((0, 2)))
    assert report.is_silent
    assert report.channels == 2
    assert report.frames == 0


def test_qa_very_quiet_signal_counts_as_silent() -> None:
    report = analyze_stem(tone(0.5, amp=1e-4))
    assert report.is_silent
    assert not analyze_stem(tone(0.5, amp=1e-4), silence_peak_dbfs=-90.0).is_silent


def test_qa_clipping_flat_tops_detected() -> None:
    x = tone(1.0, amp=1.5)
    clipped = np.clip(x, -1.0, 1.0)
    report = analyze_stem(clipped)
    assert report.is_clipped
    assert report.clipped_runs > 0
    assert report.clipped_samples > 0
    assert "clipping" in report.issues


def test_qa_single_full_scale_peak_is_not_clipping() -> None:
    x = tone(0.5, amp=0.5)
    x[1000] = 1.0
    x[2000] = -1.0
    report = analyze_stem(x)
    assert not report.is_clipped
    assert report.clipped_samples == 0


def test_qa_clipping_detected_per_channel() -> None:
    left = tone(0.5, amp=0.3)
    right = np.clip(tone(0.5, amp=1.4), -1.0, 1.0)
    report = analyze_stem(np.stack([left, right], axis=1))
    assert report.is_clipped
    assert report.channels == 2


def test_qa_dc_offset_detected_per_channel() -> None:
    left = tone(1.0, amp=0.3)
    right = tone(1.0, amp=0.3) - 0.05
    report = analyze_stem(np.stack([left, right], axis=1))
    assert report.has_dc_offset
    assert report.dc_offset_per_channel[1] == pytest.approx(-0.05, abs=1e-6)
    assert report.max_abs_dc_offset == pytest.approx(0.05, abs=1e-6)
    assert report.issues == ("dc_offset",)


def test_qa_small_dc_offset_within_limit_passes() -> None:
    report = analyze_stem(tone(1.0, amp=0.3) + 0.002)
    assert not report.has_dc_offset


def test_qa_multiple_issues_are_sorted() -> None:
    x = np.clip(tone(1.0, amp=1.5), -1.0, 1.0) + 0.2
    report = analyze_stem(np.clip(x, -1.0, 1.0))
    assert report.is_clipped and report.has_dc_offset
    assert list(report.issues) == sorted(report.issues)


def test_qa_report_to_dict_is_json_serializable() -> None:
    report = analyze_stem(np.stack([tone(0.2), tone(0.2)], axis=1))
    data = report.to_dict()
    text = json.dumps(data, sort_keys=True)
    assert json.loads(text)["passed"] is True
    assert data["dc_offset_per_channel"] == [0.0, 0.0] or len(data["dc_offset_per_channel"]) == 2
    assert "/" not in text


def test_qa_is_deterministic() -> None:
    x = tone(0.3, amp=0.4) + 0.01
    assert analyze_stem(x) == analyze_stem(x)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"clip_peak": 0.0},
        {"clip_peak": 1.5},
        {"clip_run_samples": 0},
        {"clip_run_samples": 2.5},
        {"clip_run_samples": True},
        {"dc_offset_limit": -0.1},
        {"silence_peak_dbfs": float("nan")},
        {"sample_rate_hz": -1},
    ],
)
def test_qa_rejects_bad_parameters(kwargs: dict[str, object]) -> None:
    with pytest.raises(AudioDuckingError):
        analyze_stem(tone(0.1), **kwargs)


# --- WAV I/O --------------------------------------------------------------------


def test_wav_roundtrip_16bit(tmp_path: Path) -> None:
    stereo = np.stack([tone(0.25, amp=0.4), tone(0.25, 330.0, 0.2)], axis=1)
    path = write_wav_pcm16(tmp_path / "stem.wav", stereo)
    data, rate = read_wav_pcm(path)
    assert rate == SR
    assert data.shape == stereo.shape
    np.testing.assert_allclose(data, stereo, atol=1.0 / 32767.0)


def test_wav_mono_roundtrip(tmp_path: Path) -> None:
    mono = tone(0.1, amp=0.3)
    path = write_wav_pcm16(tmp_path / "mono.wav", mono)
    data, _ = read_wav_pcm(str(path))
    assert data.shape == (mono.size, 1)


def _write_raw_pcm(path: Path, data: bytes, width: int, channels: int, rate: int) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(rate)
        wf.writeframes(data)
    return path


def test_wav_reads_8_24_and_32_bit(tmp_path: Path) -> None:
    values = np.array([0, 1000, -1000, 16000, -16000, 32767, -32768], dtype=np.int64)
    p8 = _write_raw_pcm(
        tmp_path / "a8.wav", ((values >> 8) + 128).astype(np.uint8).tobytes(), 1, 1, SR
    )
    d8, _ = read_wav_pcm(p8)
    np.testing.assert_allclose(d8[:, 0], (values >> 8) / 128.0)

    v24 = values << 8
    raw24 = b"".join(int(v & 0xFFFFFF).to_bytes(3, "little") for v in v24)
    p24 = _write_raw_pcm(tmp_path / "a24.wav", raw24, 3, 1, SR)
    d24, _ = read_wav_pcm(p24)
    np.testing.assert_allclose(d24[:, 0], values / 32768.0)

    p32 = _write_raw_pcm(tmp_path / "a32.wav", (values << 16).astype("<i4").tobytes(), 4, 1, SR)
    d32, _ = read_wav_pcm(p32)
    np.testing.assert_allclose(d32[:, 0], values / 32768.0)


def test_wav_rejects_non_48k_unless_allowed(tmp_path: Path) -> None:
    path = write_wav_pcm16(tmp_path / "low.wav", tone(0.1), sample_rate_hz=44100)
    with pytest.raises(AudioDuckingError, match="sample rate"):
        read_wav_pcm(path)
    data, rate = read_wav_pcm(path, require_sample_rate_hz=None)
    assert rate == 44100
    assert data.shape[1] == 1


def test_wav_rejects_missing_and_invalid_files(tmp_path: Path) -> None:
    with pytest.raises(AudioDuckingError, match="not found"):
        read_wav_pcm(tmp_path / "missing.wav")
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not a wav file")
    with pytest.raises(AudioDuckingError, match="could not read"):
        read_wav_pcm(bad)
    with pytest.raises(AudioDuckingError):
        read_wav_pcm("")


def test_wav_pipeline_from_file(tmp_path: Path) -> None:
    dialogue = bursts(2.0, [(0.3, 1.0)])
    music = tone(2.0, 110.0, 0.4)
    d_path = write_wav_pcm16(tmp_path / "dialogue.wav", dialogue)
    m_path = write_wav_pcm16(tmp_path / "music.wav", music)
    d, _ = read_wav_pcm(d_path)
    m, _ = read_wav_pcm(m_path)
    env = dialogue_activity_envelope(d)
    ducked = apply_gain_curve(m, music_ducking_gain_curve(env))
    out = write_wav_pcm16(tmp_path / "music_ducked.wav", ducked)
    back, _ = read_wav_pcm(out)
    assert back.shape == (music.size, 1)
    assert analyze_stem(back).passed
    assert analyze_stem(d).passed
