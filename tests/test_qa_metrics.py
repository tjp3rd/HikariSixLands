"""Offline tests for animepipe.qa frame, audio, and continuity metrics (Slices 1-3)."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.performance.enrich import arc_transition
from animepipe.qa import audio_metrics, continuity, frame_metrics
from animepipe.qa.audio_metrics import AudioQAError, AudioQAReport, analyze_audio
from animepipe.qa.continuity import (
    ContinuityIssue,
    ContinuityReport,
    check_sequence_continuity,
)
from animepipe.qa.frame_metrics import ClipQAError, ClipQAReport, analyze_clip

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not on PATH")

W, H = 48, 32


# --------------------------------------------------------------------------- helpers
def _frame(color: tuple[int, int, int], marker: int | None = None) -> np.ndarray:
    """Solid frame; an optional marker pixel (kept clear of clip bounds) makes frames differ."""
    arr = np.zeros((H, W, 3), dtype=np.uint8)
    arr[:] = color
    if marker is not None:
        v = 40 + marker % 180
        arr[0, 0] = (v, v, v)
    return arr


def _write_clip(tmp_path: Path, frames: list[np.ndarray], name: str = "clip.mp4") -> Path:
    """Encode frames losslessly (libx264rgb -crf 0) so decoded pixels equal the source."""
    src = tmp_path / f"src_{name}"
    src.mkdir()
    for i, frame in enumerate(frames):
        Image.fromarray(frame, "RGB").save(src / f"f{i:04d}.png")
    out = tmp_path / name
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-framerate", "24", "-i", str(src / "f%04d.png"),
            "-c:v", "libx264rgb", "-crf", "0", "-pix_fmt", "rgb24", str(out),
        ],
        check=True,
    )
    return out


def _changing(n: int, color: tuple[int, int, int] = (120, 110, 100)) -> list[np.ndarray]:
    """n frames that are clearly different from each other (marker jumps by 20)."""
    return [_frame(color, marker=i * 20) for i in range(n)]


def _write_wav(
    path: Path, samples: np.ndarray, rate: int = 48000, channels: int = 1, width: int = 2
) -> Path:
    """Write integer PCM WAV via stdlib wave. samples are floats in [-1, 1]."""
    flat = np.asarray(samples, dtype=np.float64).reshape(-1)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(rate)
        if width == 1:
            data = np.clip(np.round(flat * 128.0 + 128.0), 0, 255).astype(np.uint8).tobytes()
        elif width == 2:
            data = np.clip(np.round(flat * 32768.0), -32768, 32767).astype("<i2").tobytes()
        elif width == 3:
            ints = np.clip(np.round(flat * (1 << 23)), -(1 << 23), (1 << 23) - 1).astype(np.int32)
            b = np.stack([ints & 0xFF, (ints >> 8) & 0xFF, (ints >> 16) & 0xFF], axis=1)
            data = b.astype(np.uint8).tobytes()
        else:
            data = np.clip(np.round(flat * (1 << 31)), -(1 << 31), (1 << 31) - 1)
            data = data.astype("<i4").tobytes()
        wf.writeframes(data)
    return path


def _tone(seconds: float, amp: float = 0.5, rate: int = 48000) -> np.ndarray:
    """Square-ish alternating tone that never sits at zero (no spurious silence)."""
    n = int(round(seconds * rate))
    return np.where(np.arange(n) % 2 == 0, amp, -amp)


def _codes(report: ContinuityReport) -> list[str]:
    return [i.code for i in report.issues]


# =========================================================================== frame_metrics
class TestFrameMetrics:
    def test_constants_are_ordered(self) -> None:
        assert frame_metrics.BLACK_FRAME_RATIO_WARN < frame_metrics.BLACK_FRAME_RATIO_FAIL
        assert frame_metrics.FROZEN_DUP_RUN_WARN < frame_metrics.FROZEN_DUP_RUN_FAIL
        assert (
            frame_metrics.LUMINANCE_CLIPPING_RATIO_WARN
            < frame_metrics.LUMINANCE_CLIPPING_RATIO_FAIL
        )
        assert frame_metrics.CLIP_LOW < frame_metrics.BLACK_FRAME_LUMA_MAX

    def test_clip_qa_error_is_value_error(self) -> None:
        assert issubclass(ClipQAError, ValueError)

    def test_missing_file_raises_file_not_found(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            analyze_clip(tmp_path / "missing.mp4")

    @pytest.mark.parametrize("bad", ["", "   "])
    def test_empty_path_raises_value_error(self, bad: str) -> None:
        with pytest.raises(ValueError):
            analyze_clip(bad)

    def test_non_path_argument_raises_value_error(self) -> None:
        with pytest.raises(ValueError):
            analyze_clip(123)

    def test_directory_raises_value_error(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            analyze_clip(tmp_path)

    def test_empty_file_raises_clip_qa_error(self, tmp_path: Path) -> None:
        p = tmp_path / "empty.mp4"
        p.write_bytes(b"")
        with pytest.raises(ClipQAError):
            analyze_clip(p)

    @needs_ffmpeg
    def test_garbage_file_raises_clip_qa_error(self, tmp_path: Path) -> None:
        p = tmp_path / "junk.mp4"
        p.write_bytes(b"this is not a video" * 10)
        with pytest.raises(ClipQAError):
            analyze_clip(p)

    @needs_ffmpeg
    def test_audio_only_file_has_no_video_stream(self, tmp_path: Path) -> None:
        p = _write_wav(tmp_path / "audio.wav", _tone(0.25))
        with pytest.raises(ClipQAError):
            analyze_clip(p)

    @needs_ffmpeg
    def test_normal_clip_report_fields(self, tmp_path: Path) -> None:
        clip = _write_clip(tmp_path, _changing(12))
        rep = analyze_clip(clip)
        assert isinstance(rep, ClipQAReport)
        assert (rep.width, rep.height) == (W, H)
        assert rep.frame_count == 12
        assert rep.fps == pytest.approx(24.0)
        assert rep.duration_s == pytest.approx(0.5, abs=1e-3)
        assert rep.pix_fmt != ""
        assert rep.black_frame_ratio == 0.0
        assert rep.frozen_dup_max_run == 0
        assert rep.luminance_clipping_ratio == 0.0
        assert rep.passed is True
        assert rep.warnings == []

    @needs_ffmpeg
    def test_str_and_path_inputs_agree(self, tmp_path: Path) -> None:
        clip = _write_clip(tmp_path, _changing(6))
        assert analyze_clip(str(clip)).to_dict() == analyze_clip(clip).to_dict()

    @needs_ffmpeg
    def test_deterministic_and_json_serializable(self, tmp_path: Path) -> None:
        clip = _write_clip(tmp_path, _changing(8))
        a = analyze_clip(clip).to_dict()
        b = analyze_clip(clip).to_dict()
        assert a == b
        assert json.loads(json.dumps(a)) == a
        assert list(a) == [
            "black_frame_ratio", "frozen_dup_max_run", "width", "height", "fps", "pix_fmt",
            "duration_s", "frame_count", "luminance_clipping_ratio", "passed", "warnings",
        ]

    @needs_ffmpeg
    def test_all_black_clip_fails(self, tmp_path: Path) -> None:
        clip = _write_clip(tmp_path, [_frame((0, 0, 0)) for _ in range(6)])
        rep = analyze_clip(clip)
        assert rep.black_frame_ratio == 1.0
        assert rep.luminance_clipping_ratio == 1.0
        assert rep.passed is False
        assert any("black_frame_ratio" in w for w in rep.warnings)

    @needs_ffmpeg
    def test_black_ratio_warn_band(self, tmp_path: Path) -> None:
        # 2 of 20 frames black = 0.10, above warn (0.05) but below fail (0.50).
        frames = _changing(20)
        frames[3] = _frame((0, 0, 0))
        frames[11] = _frame((0, 0, 0))
        rep = analyze_clip(_write_clip(tmp_path, frames))
        assert rep.black_frame_ratio == pytest.approx(0.1)
        assert rep.passed is True
        assert any("black_frame_ratio" in w and "warn" in w for w in rep.warnings)

    @needs_ffmpeg
    def test_black_ratio_at_warn_threshold_is_not_warned(self, tmp_path: Path) -> None:
        # 1 of 20 = 0.05 == warn threshold; warning requires strictly greater.
        frames = _changing(20)
        frames[5] = _frame((0, 0, 0))
        rep = analyze_clip(_write_clip(tmp_path, frames))
        assert rep.black_frame_ratio == pytest.approx(0.05)
        assert not any("black_frame_ratio" in w for w in rep.warnings)

    @needs_ffmpeg
    def test_black_ratio_half_fails(self, tmp_path: Path) -> None:
        frames = _changing(10)
        for i in range(5):
            frames[i * 2] = _frame((0, 0, 0))
        rep = analyze_clip(_write_clip(tmp_path, frames))
        assert rep.black_frame_ratio == pytest.approx(0.5)
        assert rep.passed is False

    @needs_ffmpeg
    def test_dark_gray_boundary(self, tmp_path: Path) -> None:
        dark = analyze_clip(
            _write_clip(tmp_path, [_frame((16, 16, 16)) for _ in range(4)], "dark.mp4")
        )
        light = analyze_clip(
            _write_clip(tmp_path, [_frame((17, 17, 17)) for _ in range(4)], "light.mp4")
        )
        assert dark.black_frame_ratio == 1.0
        assert light.black_frame_ratio == 0.0

    @needs_ffmpeg
    def test_frozen_run_counts_repeats_minus_one(self, tmp_path: Path) -> None:
        held = _frame((90, 140, 60))
        frames = _changing(3) + [held.copy() for _ in range(4)] + _changing(3, (200, 40, 40))
        rep = analyze_clip(_write_clip(tmp_path, frames))
        assert rep.frame_count == 10
        assert rep.frozen_dup_max_run == 3
        assert rep.passed is True
        assert rep.warnings == []

    @needs_ffmpeg
    def test_frozen_run_warn(self, tmp_path: Path) -> None:
        held = _frame((90, 140, 60))
        frames = _changing(2) + [held.copy() for _ in range(8)] + _changing(2, (200, 40, 40))
        rep = analyze_clip(_write_clip(tmp_path, frames))
        assert rep.frozen_dup_max_run == 7
        assert rep.passed is True
        assert any("frozen_dup_max_run" in w and "warn" in w for w in rep.warnings)

    @needs_ffmpeg
    def test_frozen_run_fail(self, tmp_path: Path) -> None:
        held = _frame((90, 140, 60))
        frames = [_frame((10, 200, 30), 1)] + [held.copy() for _ in range(25)]
        rep = analyze_clip(_write_clip(tmp_path, frames))
        assert rep.frozen_dup_max_run == 24
        assert rep.passed is False
        assert any("frozen_dup_max_run" in w and "fail" in w for w in rep.warnings)

    @needs_ffmpeg
    def test_small_noise_within_dup_tolerance_counts_as_duplicate(self, tmp_path: Path) -> None:
        base = np.full((H, W, 3), 100, dtype=np.uint8)
        nudged = base.copy()
        nudged[5, 5] = 100 + frame_metrics.DUP_MAX_ABS_TOL  # one pixel, within max tol
        big = base.copy()
        big[:] = 100 + frame_metrics.DUP_MAX_ABS_TOL + 5  # whole frame beyond max tol
        rep = analyze_clip(_write_clip(tmp_path, [base, nudged, big]))
        assert rep.frozen_dup_max_run == 1

    @needs_ffmpeg
    def test_white_clip_clipping_fails(self, tmp_path: Path) -> None:
        clip = _write_clip(tmp_path, _changing(5, (255, 255, 255)))
        rep = analyze_clip(clip)
        assert rep.luminance_clipping_ratio > 0.99
        assert rep.black_frame_ratio == 0.0
        assert rep.passed is False
        assert any("luminance_clipping_ratio" in w for w in rep.warnings)

    @needs_ffmpeg
    def test_partial_clipping_warns(self, tmp_path: Path) -> None:
        frames = []
        for i in range(4):
            f = _frame((120, 120, 120), marker=i * 20)
            f[:, W // 2 :] = 255  # half the pixels clipped high -> ratio ~0.5
            frames.append(f)
        rep = analyze_clip(_write_clip(tmp_path, frames))
        assert 0.25 < rep.luminance_clipping_ratio < 0.9
        assert rep.passed is True
        assert any("luminance_clipping_ratio" in w and "warn" in w for w in rep.warnings)


# =========================================================================== audio_metrics
class TestAudioMetrics:
    def test_constants(self) -> None:
        assert audio_metrics.TARGET_SAMPLE_RATE_HZ == 48000
        assert tuple(audio_metrics.ALLOWED_CHANNELS) == (1, 2)
        assert audio_metrics.SILENCE_AMPLITUDE == pytest.approx(
            10 ** (audio_metrics.SILENCE_THRESHOLD_DBFS / 20.0)
        )
        assert audio_metrics.CLIP_LEVEL == pytest.approx(32767.0 / 32768.0)

    def test_missing_audio_raises(self, tmp_path: Path) -> None:
        with pytest.raises(AudioQAError):
            analyze_audio(tmp_path / "missing.wav")

    def test_directory_as_audio_raises(self, tmp_path: Path) -> None:
        with pytest.raises(AudioQAError):
            analyze_audio(tmp_path)

    @needs_ffmpeg
    def test_unreadable_audio_raises(self, tmp_path: Path) -> None:
        p = tmp_path / "junk.wav"
        p.write_bytes(b"not audio at all")
        with pytest.raises(AudioQAError):
            analyze_audio(p)

    def test_clean_mono_48k_passes(self, tmp_path: Path) -> None:
        p = _write_wav(tmp_path / "tone.wav", _tone(1.0, 0.5))
        rep = analyze_audio(p)
        assert isinstance(rep, AudioQAReport)
        assert rep.decoder == "wave"
        assert rep.sample_rate_hz == 48000
        assert rep.is_48khz is True
        assert rep.channels == 1
        assert rep.duration_s == pytest.approx(1.0)
        assert rep.peak_dbfs == pytest.approx(20 * math.log10(0.5), abs=1e-3)
        assert rep.rms_dbfs == pytest.approx(20 * math.log10(0.5), abs=1e-3)
        assert rep.clipping_sample_count == 0
        assert rep.leading_silence_s == 0.0
        assert rep.trailing_silence_s == 0.0
        assert rep.av_duration_drift_s is None
        assert rep.video_path is None
        assert rep.passed is True
        assert rep.warnings == []

    def test_stereo_passes(self, tmp_path: Path) -> None:
        mono = _tone(0.5)
        stereo = np.stack([mono, mono * 0.5], axis=1)
        rep = analyze_audio(_write_wav(tmp_path / "st.wav", stereo, channels=2))
        assert rep.channels == 2
        assert rep.duration_s == pytest.approx(0.5)
        assert rep.passed is True

    def test_three_channels_fail(self, tmp_path: Path) -> None:
        mono = _tone(0.5)
        tri = np.stack([mono, mono, mono], axis=1)
        rep = analyze_audio(_write_wav(tmp_path / "tri.wav", tri, channels=3))
        assert rep.channels == 3
        assert rep.passed is False
        assert any("channel count" in w for w in rep.warnings)

    def test_wrong_sample_rate_fails(self, tmp_path: Path) -> None:
        p = _write_wav(tmp_path / "r44.wav", _tone(0.5, rate=44100), rate=44100)
        rep = analyze_audio(p)
        assert rep.sample_rate_hz == 44100
        assert rep.is_48khz is False
        assert rep.passed is False
        assert any("sample rate" in w for w in rep.warnings)

    @pytest.mark.parametrize("width", [1, 2, 3, 4])
    def test_pcm_bit_depths_decode_via_wave(self, tmp_path: Path, width: int) -> None:
        p = _write_wav(tmp_path / f"w{width}.wav", _tone(0.5, 0.25), width=width)
        rep = analyze_audio(p)
        assert rep.decoder == "wave"
        assert rep.duration_s == pytest.approx(0.5)
        assert rep.peak_dbfs == pytest.approx(20 * math.log10(0.25), abs=0.1)
        assert rep.passed is True

    def test_clipped_samples_fail(self, tmp_path: Path) -> None:
        data = _tone(0.5, 0.5)
        data[10] = 1.0
        data[11] = -1.0
        data[12] = 32767 / 32768
        rep = analyze_audio(_write_wav(tmp_path / "clip.wav", data))
        assert rep.clipping_sample_count == 3
        assert rep.peak_dbfs == pytest.approx(0.0, abs=1e-3)
        assert rep.passed is False
        assert any("clipped" in w for w in rep.warnings)

    def test_silence_just_below_clip_level_not_clipped(self, tmp_path: Path) -> None:
        data = _tone(0.5, 0.5)
        data[10] = 32766 / 32768
        rep = analyze_audio(_write_wav(tmp_path / "near.wav", data))
        assert rep.clipping_sample_count == 0
        assert rep.passed is True

    def test_entirely_silent_fails(self, tmp_path: Path) -> None:
        rep = analyze_audio(_write_wav(tmp_path / "sil.wav", np.zeros(24000)))
        assert rep.peak_dbfs == audio_metrics.DBFS_FLOOR
        assert rep.rms_dbfs == audio_metrics.DBFS_FLOOR
        assert rep.leading_silence_s == pytest.approx(0.5)
        assert rep.trailing_silence_s == pytest.approx(0.5)
        assert rep.passed is False
        assert any("entirely silent" in w for w in rep.warnings)
        assert not any("leading silence" in w for w in rep.warnings)

    def test_zero_duration_fails(self, tmp_path: Path) -> None:
        rep = analyze_audio(_write_wav(tmp_path / "empty.wav", np.zeros(0)))
        assert rep.duration_s == 0.0
        assert rep.passed is False
        assert any("zero" in w for w in rep.warnings)

    def test_leading_and_trailing_silence_measured(self, tmp_path: Path) -> None:
        data = np.concatenate([np.zeros(24000), _tone(0.5), np.zeros(12000)])
        rep = analyze_audio(_write_wav(tmp_path / "pad.wav", data))
        assert rep.duration_s == pytest.approx(1.25)
        assert rep.leading_silence_s == pytest.approx(0.5)
        assert rep.trailing_silence_s == pytest.approx(0.25)
        assert rep.passed is True
        assert rep.warnings == []

    def test_long_silence_warns_but_passes(self, tmp_path: Path) -> None:
        lead = int((audio_metrics.LONG_SILENCE_WARN_S + 0.5) * 48000)
        trail = int((audio_metrics.LONG_SILENCE_WARN_S + 1.0) * 48000)
        data = np.concatenate([np.zeros(lead), _tone(0.5), np.zeros(trail)])
        rep = analyze_audio(_write_wav(tmp_path / "long.wav", data))
        assert rep.leading_silence_s == pytest.approx(lead / 48000)
        assert rep.trailing_silence_s == pytest.approx(trail / 48000)
        assert rep.passed is True
        assert any("leading silence" in w for w in rep.warnings)
        assert any("trailing silence" in w for w in rep.warnings)

    def test_stereo_silence_requires_all_channels_quiet(self, tmp_path: Path) -> None:
        n = 4800
        left = np.concatenate([np.zeros(n), _tone(0.1)])
        right = _tone(0.2)
        rep = analyze_audio(
            _write_wav(tmp_path / "one.wav", np.stack([left, right], axis=1), channels=2)
        )
        assert rep.leading_silence_s == 0.0

    def test_to_dict_key_order_and_json(self, tmp_path: Path) -> None:
        rep = analyze_audio(_write_wav(tmp_path / "t.wav", _tone(0.25)))
        d = rep.to_dict()
        assert list(d) == [
            "audio_path", "video_path", "decoder", "sample_rate_hz", "is_48khz", "channels",
            "duration_s", "peak_dbfs", "rms_dbfs", "clipping_sample_count",
            "leading_silence_s", "trailing_silence_s", "av_duration_drift_s", "passed",
            "warnings",
        ]
        assert json.loads(json.dumps(d)) == d
        assert analyze_audio(tmp_path / "t.wav").to_dict() == d

    @needs_ffmpeg
    def test_float_wav_falls_back_to_ffmpeg(self, tmp_path: Path) -> None:
        src = _write_wav(tmp_path / "src.wav", _tone(0.5, 0.5))
        dst = tmp_path / "f32.wav"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-c:a", "pcm_f32le", str(dst)],
            check=True,
        )
        rep = analyze_audio(dst)
        assert rep.decoder == "ffmpeg"
        assert rep.sample_rate_hz == 48000
        assert rep.duration_s == pytest.approx(0.5)
        assert rep.peak_dbfs == pytest.approx(20 * math.log10(0.5), abs=1e-3)
        assert rep.passed is True

    @needs_ffmpeg
    def test_av_drift_within_limit_passes(self, tmp_path: Path) -> None:
        audio = _write_wav(tmp_path / "a.wav", _tone(1.0))
        video = _write_clip(tmp_path, _changing(24), "v.mp4")
        rep = analyze_audio(audio, video)
        assert rep.video_path == video.as_posix()
        assert rep.av_duration_drift_s == pytest.approx(0.0, abs=1e-3)
        assert rep.passed is True

    @needs_ffmpeg
    def test_av_drift_beyond_limit_fails(self, tmp_path: Path) -> None:
        audio = _write_wav(tmp_path / "a.wav", _tone(1.5))
        video = _write_clip(tmp_path, _changing(24), "v.mp4")
        rep = analyze_audio(audio, str(video))
        assert rep.av_duration_drift_s == pytest.approx(0.5, abs=1e-3)
        assert abs(rep.av_duration_drift_s) > audio_metrics.MAX_AV_DRIFT_S
        assert rep.passed is False
        assert any("drift" in w for w in rep.warnings)

    @needs_ffmpeg
    def test_av_drift_negative_when_audio_shorter(self, tmp_path: Path) -> None:
        audio = _write_wav(tmp_path / "a.wav", _tone(0.5))
        video = _write_clip(tmp_path, _changing(24), "v.mp4")
        rep = analyze_audio(audio, video)
        assert rep.av_duration_drift_s == pytest.approx(-0.5, abs=1e-3)
        assert rep.passed is False

    def test_missing_video_raises(self, tmp_path: Path) -> None:
        audio = _write_wav(tmp_path / "a.wav", _tone(0.25))
        with pytest.raises(AudioQAError):
            analyze_audio(audio, tmp_path / "missing.mp4")

    @needs_ffmpeg
    def test_video_without_video_stream_raises(self, tmp_path: Path) -> None:
        audio = _write_wav(tmp_path / "a.wav", _tone(0.25))
        other = _write_wav(tmp_path / "b.wav", _tone(0.25))
        with pytest.raises(AudioQAError):
            analyze_audio(audio, other)


# =========================================================================== continuity
def _img(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (32, 24)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


class TestContinuity:
    def test_empty_sequence(self) -> None:
        rep = check_sequence_continuity([])
        assert isinstance(rep, ContinuityReport)
        assert rep.passed is True
        assert rep.issues == ()
        assert (rep.shots_checked, rep.beats_checked, rep.frame_pairs_checked) == (0, 0, 0)
        assert rep.frame_pair_metrics == ()

    @pytest.mark.parametrize("bad", ["abc", b"abc", None, 5])
    def test_contracts_must_be_sequence(self, bad: object) -> None:
        with pytest.raises(TypeError):
            check_sequence_continuity(bad)

    def test_contract_entries_must_be_mappings(self) -> None:
        with pytest.raises(TypeError):
            check_sequence_continuity([{"shot_id": "a"}, 3])

    @pytest.mark.parametrize("bad", ["ab", b"ab", 7])
    def test_frame_pairs_must_be_sequence(self, bad: object) -> None:
        with pytest.raises(TypeError):
            check_sequence_continuity([], bad)

    def test_frame_pair_must_have_two_items(self, tmp_path: Path) -> None:
        a = _img(tmp_path / "a.png", (10, 10, 10))
        with pytest.raises(ValueError):
            check_sequence_continuity([], [(a, a, a)])

    def test_axis_flip_is_error(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "screen_direction": "L_to_R"},
                {"shot_id": "b", "screen_direction": "R_to_L"},
            ]
        )
        assert rep.passed is False
        assert _codes(rep) == ["axis_180_flip"]
        issue = rep.issues[0]
        assert isinstance(issue, ContinuityIssue)
        assert issue.severity == "error"
        assert issue.index == 1
        assert (issue.from_id, issue.to_id) == ("a", "b")
        assert issue.details["from_side"] == "left"
        assert issue.details["to_side"] == "right"
        assert rep.shots_checked == 2

    def test_same_side_is_fine(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "screen_direction": "L-to-R"},
                {"shot_id": "b", "axis_side": "Left"},
                {"shot_id": "c", "camera_side": "camera_left"},
            ]
        )
        assert rep.passed is True
        assert rep.issues == ()

    def test_neutral_bridge_allows_flip(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "screen_direction": "L_to_R"},
                {"shot_id": "n", "screen_direction": "neutral"},
                {"shot_id": "b", "screen_direction": "R_to_L"},
            ]
        )
        assert rep.passed is True
        assert rep.issues == ()

    @pytest.mark.parametrize("transition", ["whip_pan", "camera_cross", "Whip-Pan"])
    def test_bridge_transition_allows_flip(self, transition: str) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "screen_direction": "L_to_R"},
                {"shot_id": "b", "screen_direction": "R_to_L", "transition": transition},
            ]
        )
        assert rep.passed is True

    def test_non_bridge_transition_does_not_allow_flip(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "screen_direction": "L_to_R"},
                {"shot_id": "b", "screen_direction": "R_to_L", "transition": "cut"},
            ]
        )
        assert rep.passed is False
        assert rep.issues[0].details["transition"] == "cut"

    def test_unknown_axis_value_warns_and_is_skipped(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "axis_side": "left"},
                {"shot_id": "b", "axis_side": "weird"},
                {"shot_id": "c", "camera_side": "right"},
            ]
        )
        assert _codes(rep) == ["axis_side_unknown", "axis_180_flip"]
        assert rep.issues[0].severity == "warning"
        assert rep.issues[0].details == {"field": "axis_side", "value": "weird"}
        assert rep.passed is False

    def test_entries_without_axis_are_ignored(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "screen_direction": "left"},
                {"shot_id": "x"},
                {"shot_id": "b", "screen_direction": "left"},
            ]
        )
        assert rep.issues == ()
        assert rep.shots_checked == 3

    def test_nested_shot_contract_is_read(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_contract": {"shot_id": "a", "screen_direction": "left"}},
                {"shot_contract": {"shot_id": "b", "screen_direction": "right"}},
            ]
        )
        assert _codes(rep) == ["axis_180_flip"]

    def test_top_level_overrides_nested_shot_contract(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_contract": {"shot_id": "a", "screen_direction": "left"}},
                {
                    "shot_contract": {"shot_id": "b", "screen_direction": "right"},
                    "screen_direction": "left",
                },
            ]
        )
        assert rep.issues == ()

    def test_emotional_jump_is_error(self) -> None:
        assert float(arc_transition("triumph", "grief")["distance"]) > 0.9
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "performance_recipe": "triumph"},
                {"shot_id": "b", "performance_recipe": "grief"},
            ]
        )
        assert rep.passed is False
        assert _codes(rep) == ["pad_emotional_jump"]
        d = rep.issues[0].details
        assert d["from_recipe"] == "triumph" and d["to_recipe"] == "grief"
        assert d["pad_distance"] > d["threshold"]
        assert rep.beats_checked == 2

    def test_small_emotional_change_is_fine(self) -> None:
        assert float(arc_transition("wonder", "admiration")["distance"]) < 0.9
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "performance_recipe": "wonder"},
                {"shot_id": "b", "performance_recipe": "admiration"},
            ]
        )
        assert rep.passed is True
        assert rep.beats_checked == 2

    @pytest.mark.parametrize(
        "bridge",
        [
            {"pause_beat": True},
            {"transition_beat": True},
            {"ma_hold": True},
            {"allow_snap": True},
            {"include_ma": True},
            {"beat_type": "transition"},
            {"kind": "ma_hold"},
        ],
    )
    def test_bridge_beat_between_allows_jump(self, bridge: dict[str, object]) -> None:
        mid: dict[str, object] = {"shot_id": "m"}
        mid.update(bridge)
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "performance_recipe": "triumph"},
                mid,
                {"shot_id": "b", "performance_recipe": "grief"},
            ]
        )
        assert rep.passed is True
        assert rep.issues == ()

    def test_bridge_flag_false_does_not_bridge(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "performance_recipe": "triumph"},
                {"shot_id": "m", "pause_beat": False},
                {"shot_id": "b", "performance_recipe": "grief"},
            ]
        )
        assert _codes(rep) == ["pad_emotional_jump"]

    def test_bridge_on_destination_beat_allows_jump(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "performance_recipe": "triumph"},
                {"shot_id": "b", "performance_recipe": "grief", "beat_type": "pause"},
            ]
        )
        assert rep.passed is True

    def test_bridge_does_not_carry_past_next_recipe(self) -> None:
        rep = check_sequence_continuity(
            [
                {"shot_id": "a", "performance_recipe": "triumph", "pause_beat": True},
                {"shot_id": "b", "performance_recipe": "triumph"},
                {"shot_id": "c", "performance_recipe": "grief"},
            ]
        )
        assert _codes(rep) == ["pad_emotional_jump"]
        assert rep.issues[0].from_id == "b"

    def test_unknown_recipe_warns_only(self) -> None:
        rep = check_sequence_continuity([{"shot_id": "a", "performance_recipe": "no_such"}])
        assert _codes(rep) == ["unknown_performance_recipe"]
        assert rep.issues[0].severity == "warning"
        assert rep.passed is True
        assert rep.beats_checked == 0

    def test_nested_beats_are_checked(self) -> None:
        rep = check_sequence_continuity(
            [
                {
                    "shot_id": "s",
                    "beats": [
                        {"beat_id": "b1", "performance_recipe": "triumph"},
                        {"beat_id": "b2", "performance_recipe": "grief"},
                    ],
                }
            ]
        )
        assert _codes(rep) == ["pad_emotional_jump"]
        assert (rep.issues[0].from_id, rep.issues[0].to_id) == ("b1", "b2")
        assert rep.beats_checked == 2
        assert rep.shots_checked == 1

    def test_beat_sheet_beats_are_checked(self) -> None:
        rep = check_sequence_continuity(
            [
                {
                    "shot_id": "s",
                    "beat_sheet": {
                        "beats": [
                            {"beat_id": "b1", "performance_recipe": "triumph"},
                            {"beat_id": "b2", "performance_recipe": "grief"},
                        ]
                    },
                }
            ]
        )
        assert _codes(rep) == ["pad_emotional_jump"]

    def test_identical_frames_have_zero_jumps(self, tmp_path: Path) -> None:
        a = _img(tmp_path / "a.png", (80, 90, 100))
        b = _img(tmp_path / "b.png", (80, 90, 100))
        rep = check_sequence_continuity([], [(a, b)])
        assert rep.passed is True
        assert rep.issues == ()
        assert rep.frame_pairs_checked == 1
        m = rep.frame_pair_metrics[0]
        assert m["index"] == 0
        assert (m["from_frame"], m["to_frame"]) == ("a.png", "b.png")
        assert m["luminance_jump"] == 0.0
        assert m["palette_jump"] == 0.0

    def test_large_luminance_jump_warns(self, tmp_path: Path) -> None:
        a = _img(tmp_path / "dark.png", (0, 0, 0))
        b = _img(tmp_path / "bright.png", (255, 255, 255))
        rep = check_sequence_continuity([], [(a, b)])
        assert "cut_luminance_jump" in _codes(rep)
        assert all(i.severity == "warning" for i in rep.issues)
        assert rep.passed is True  # warnings never fail
        assert rep.frame_pair_metrics[0]["luminance_jump"] == pytest.approx(1.0)

    def test_palette_jump_without_luminance_jump(self, tmp_path: Path) -> None:
        # Pure red vs pure blue: big hue change, moderate luma change.
        a = _img(tmp_path / "red.png", (255, 0, 0))
        b = _img(tmp_path / "blue.png", (0, 0, 255))
        rep = check_sequence_continuity([], [(a, b)])
        assert "cut_palette_jump" in _codes(rep)
        m = rep.frame_pair_metrics[0]
        assert m["palette_jump"] > continuity.PALETTE_JUMP_THRESHOLD
        assert m["palette_jump"] == max(m["mean_rgb_distance"], m["histogram_distance"])

    def test_different_sizes_are_accepted(self, tmp_path: Path) -> None:
        a = _img(tmp_path / "a.png", (50, 50, 50), (16, 16))
        b = _img(tmp_path / "b.png", (52, 52, 52), (40, 20))
        rep = check_sequence_continuity([], [(a, b)])
        assert rep.frame_pairs_checked == 1
        assert rep.issues == ()

    def test_unreadable_frame_is_error(self, tmp_path: Path) -> None:
        a = _img(tmp_path / "a.png", (50, 50, 50))
        bad = tmp_path / "bad.png"
        bad.write_bytes(b"not an image")
        missing = tmp_path / "missing.png"
        rep = check_sequence_continuity([], [(a, bad), (missing, a), (a, a)])
        assert _codes(rep) == ["frame_unreadable", "frame_unreadable"]
        assert rep.passed is False
        assert rep.frame_pairs_checked == 3
        assert len(rep.frame_pair_metrics) == 1

    def test_report_to_dict_is_deterministic(self, tmp_path: Path) -> None:
        a = _img(tmp_path / "a.png", (0, 0, 0))
        b = _img(tmp_path / "b.png", (255, 255, 255))
        contracts = [
            {"shot_id": "a", "screen_direction": "left", "performance_recipe": "triumph"},
            {"shot_id": "b", "screen_direction": "right", "performance_recipe": "grief"},
        ]
        d1 = check_sequence_continuity(contracts, [(a, b)]).to_dict()
        d2 = check_sequence_continuity(contracts, [(a, b)]).to_dict()
        assert d1 == d2
        assert json.loads(json.dumps(d1)) == d1
        assert d1["passed"] is False
        assert d1["error_count"] == 2
        assert d1["warning_count"] >= 1
        assert d1["issue_count"] == d1["error_count"] + d1["warning_count"]
        assert d1["frame_pairs_checked"] == 1
        for issue in d1["issues"]:
            assert list(issue["details"]) == sorted(issue["details"])

    def test_issue_is_frozen(self) -> None:
        issue = ContinuityIssue(code="x", severity="warning", message="m")
        with pytest.raises(AttributeError):
            issue.code = "y"
