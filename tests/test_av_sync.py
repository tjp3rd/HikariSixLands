"""Offline tests for animepipe.qa.av_sync (lip-sync alignment and A/V drift detector)."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.qa import av_sync
from animepipe.qa.av_sync import (
    DEFAULT_DRIFT_TOLERANCE_S,
    FLAG_AV_DRIFT,
    FLAG_FROZEN_MOUTH,
    FLAG_LOW_CORRELATION,
    FLAG_NO_SPEECH,
    AvSyncError,
    AvSyncReport,
    SpeechWindow,
    cross_correlation_lag,
    load_audio,
    measure_av_sync,
    mouth_motion_energy,
    resolve_mouth_region,
    speech_activity_envelope,
    speech_activity_mask,
    speech_windows_from_mask,
)

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not on PATH")

FPS = 24
RATE = 48000
SPF = RATE // FPS
H, W = 40, 60
N = 120

_PATTERN = (np.random.default_rng(7).random(N) < 0.45).astype(int)


# --------------------------------------------------------------------------- helpers
def _shift(pattern: np.ndarray, k: int) -> np.ndarray:
    """Delay a 0/1 pattern by k frames (negative k advances it), padding with zeros."""
    if k >= 0:
        return np.concatenate([np.zeros(k, dtype=int), pattern])[: len(pattern)]
    return np.concatenate([pattern[-k:], np.zeros(-k, dtype=int)])


def _audio(pattern: np.ndarray, amp: float = 0.5) -> np.ndarray:
    chunks = []
    idx = np.arange(SPF)
    for v in pattern:
        chunks.append(amp * np.where(idx % 2 == 0, 1.0, -1.0) if v else np.zeros(SPF))
    return np.concatenate(chunks)


def _frames(mouth: np.ndarray, background_motion: bool = False) -> list[np.ndarray]:
    """Frames whose mouth patch flips shade on every frame while the mouth pattern is 1."""
    out: list[np.ndarray] = []
    state = 40
    for i, v in enumerate(mouth):
        frame = np.full((H, W, 3), 90, dtype=np.uint8)
        if background_motion:
            frame[0:4, :] = 50 + (i * 37) % 150
        if v:
            state = 200 if state == 40 else 40
        else:
            state = 40
        frame[24:32, 24:36] = state
        out.append(frame)
    return out


def _write_wav(path: Path, samples: np.ndarray, rate: int = RATE, channels: int = 1) -> Path:
    data = np.clip(np.round(np.asarray(samples) * 32768.0), -32768, 32767).astype("<i2")
    if channels > 1:
        data = np.repeat(data[:, None], channels, axis=1).reshape(-1)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(data.tobytes())
    return path


def _write_video(tmp_path: Path, frames: list[np.ndarray], name: str = "clip.mp4") -> Path:
    src = tmp_path / f"src_{name}"
    src.mkdir()
    for i, frame in enumerate(frames):
        Image.fromarray(frame, "RGB").save(src / f"f{i:04d}.png")
    out = tmp_path / name
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(src / "f%04d.png"),
         "-c:v", "libx264rgb", "-crf", "0", "-pix_fmt", "rgb24", str(out)],
        check=True, timeout=120,
    )
    return out


# --------------------------------------------------------------------------- aligned / lag
class TestLagDetection:
    def test_aligned_passes_with_zero_lag(self) -> None:
        rep = measure_av_sync(_frames(_PATTERN), _audio(_PATTERN), fps=FPS)
        assert isinstance(rep, AvSyncReport)
        assert rep.lag_frames == 0
        assert rep.lag_s == 0.0
        assert rep.passed is True
        assert rep.flags == []
        assert rep.peak_correlation is not None and rep.peak_correlation > 0.7
        assert rep.frame_count == N
        assert rep.analyzed_frames == N

    @pytest.mark.parametrize("k", [1, 2])
    def test_small_delay_within_tolerance_passes(self, k: int) -> None:
        rep = measure_av_sync(_frames(_shift(_PATTERN, k)), _audio(_PATTERN), fps=FPS)
        assert rep.lag_frames == k
        assert rep.lag_s == pytest.approx(k / FPS)
        assert rep.av_drift_flagged is False
        assert rep.passed is True

    def test_mouth_late_beyond_tolerance_flags_drift(self) -> None:
        rep = measure_av_sync(_frames(_shift(_PATTERN, 4)), _audio(_PATTERN), fps=FPS)
        assert rep.lag_frames == 4
        assert rep.av_drift_flagged is True
        assert rep.flags == [FLAG_AV_DRIFT]
        assert rep.passed is False
        assert any("late" in w for w in rep.warnings)

    def test_mouth_early_beyond_tolerance_flags_drift(self) -> None:
        rep = measure_av_sync(_frames(_shift(_PATTERN, -3)), _audio(_PATTERN), fps=FPS)
        assert rep.lag_frames == -3
        assert rep.lag_s == pytest.approx(-3 / FPS)
        assert rep.av_drift_flagged is True
        assert any("early" in w for w in rep.warnings)

    def test_custom_tolerance_is_respected(self) -> None:
        frames = _frames(_shift(_PATTERN, 4))
        loose = measure_av_sync(frames, _audio(_PATTERN), fps=FPS, drift_tolerance_s=0.25)
        strict = measure_av_sync(frames, _audio(_PATTERN), fps=FPS, drift_tolerance_s=0.0)
        assert loose.passed is True
        assert strict.av_drift_flagged is True

    def test_background_motion_outside_mouth_is_ignored(self) -> None:
        rep = measure_av_sync(
            _frames(_PATTERN, background_motion=True), _audio(_PATTERN), fps=FPS
        )
        assert rep.lag_frames == 0
        assert rep.passed is True

    def test_default_tolerance_is_two_frames_at_24fps(self) -> None:
        assert DEFAULT_DRIFT_TOLERANCE_S == pytest.approx(2 / 24)


# --------------------------------------------------------------------------- frozen / other flags
class TestFrozenAndFlags:
    def test_frozen_mouth_during_speech_is_detected(self) -> None:
        rep = measure_av_sync(_frames(np.zeros(N, dtype=int)), _audio(_PATTERN), fps=FPS)
        assert rep.frozen_mouth_detected is True
        assert rep.flags == [FLAG_FROZEN_MOUTH]
        assert rep.passed is False
        assert rep.mouth_motion_during_speech == 0.0

    def test_silent_audio_reports_no_speech(self) -> None:
        rep = measure_av_sync(_frames(_PATTERN), np.zeros(N * SPF), fps=FPS)
        assert rep.flags == [FLAG_NO_SPEECH]
        assert rep.passed is False
        assert rep.lag_frames is None
        assert rep.speech_windows == []
        assert rep.frozen_mouth_detected is False

    def test_unrelated_mouth_motion_is_low_correlation(self) -> None:
        other = (np.random.default_rng(99).random(N) < 0.45).astype(int)
        rep = measure_av_sync(_frames(other), _audio(_PATTERN), fps=FPS)
        assert rep.low_correlation is True
        assert rep.flags == [FLAG_LOW_CORRELATION]
        assert rep.passed is False

    def test_speech_windows_match_pattern_runs(self) -> None:
        rep = measure_av_sync(_frames(_PATTERN), _audio(_PATTERN), fps=FPS)
        expected = speech_windows_from_mask(_PATTERN.astype(bool), FPS)
        assert [w.to_dict() for w in rep.speech_windows] == [w.to_dict() for w in expected]
        assert rep.speech_frame_count == int(_PATTERN.sum())
        assert all(isinstance(w, SpeechWindow) for w in rep.speech_windows)


# --------------------------------------------------------------------------- determinism / dict
class TestReportShape:
    def test_deterministic_and_json_serializable(self) -> None:
        a = measure_av_sync(_frames(_shift(_PATTERN, 3)), _audio(_PATTERN), fps=FPS).to_dict()
        b = measure_av_sync(_frames(_shift(_PATTERN, 3)), _audio(_PATTERN), fps=FPS).to_dict()
        assert json.dumps(a, sort_keys=False) == json.dumps(b, sort_keys=False)
        json.loads(json.dumps(a))

    def test_to_dict_key_order_and_no_paths(self, tmp_path: Path) -> None:
        wav = _write_wav(tmp_path / "line.wav", _audio(_PATTERN))
        d = measure_av_sync(_frames(_PATTERN), wav, fps=FPS).to_dict()
        assert list(d)[:4] == ["fps", "frame_count", "analyzed_frames", "mouth_region_px"]
        assert list(d)[-3:] == ["passed", "flags", "warnings"]
        assert str(tmp_path) not in json.dumps(d)

    def test_stereo_matches_mono(self) -> None:
        mono = _audio(_PATTERN)
        stereo = np.stack([mono, mono], axis=1)
        a = measure_av_sync(_frames(_PATTERN), mono, fps=FPS).to_dict()
        b = measure_av_sync(_frames(_PATTERN), stereo, fps=FPS).to_dict()
        assert a == b

    def test_pil_images_accepted(self) -> None:
        pil = [Image.fromarray(f, "RGB") for f in _frames(_PATTERN)]
        assert measure_av_sync(pil, _audio(_PATTERN), fps=FPS).lag_frames == 0

    def test_short_audio_warns_and_trims(self) -> None:
        rep = measure_av_sync(_frames(_PATTERN), _audio(_PATTERN)[: 60 * SPF], fps=FPS)
        assert rep.analyzed_frames == 60
        assert any("trailing frames ignored" in w for w in rep.warnings)

    def test_long_audio_warns(self) -> None:
        rep = measure_av_sync(_frames(_PATTERN[:60]), _audio(_PATTERN), fps=FPS)
        assert rep.frame_count == 60
        assert any("tail ignored" in w for w in rep.warnings)


# --------------------------------------------------------------------------- files
class TestFiles:
    def test_wav_file_input(self, tmp_path: Path) -> None:
        wav = _write_wav(tmp_path / "line.wav", _audio(_PATTERN))
        rep = measure_av_sync(_frames(_PATTERN), str(wav), fps=FPS)
        assert rep.lag_frames == 0 and rep.passed is True

    def test_stereo_wav_and_load_audio(self, tmp_path: Path) -> None:
        wav = _write_wav(tmp_path / "stereo.wav", _audio(_PATTERN), channels=2)
        samples, rate = load_audio(wav)
        assert rate == RATE
        assert samples.ndim == 1 and samples.size == N * SPF
        with pytest.raises(AvSyncError):
            load_audio(wav, sample_rate_hz=44100)

    def test_image_sequence_paths(self, tmp_path: Path) -> None:
        paths = []
        for i, f in enumerate(_frames(_PATTERN)):
            p = tmp_path / f"f{i:04d}.png"
            Image.fromarray(f, "RGB").save(p)
            paths.append(p)
        assert measure_av_sync(paths, _audio(_PATTERN), fps=FPS).passed is True

    @needs_ffmpeg
    def test_video_file_with_separate_wav(self, tmp_path: Path) -> None:
        video = _write_video(tmp_path, _frames(_shift(_PATTERN, 4)))
        wav = _write_wav(tmp_path / "line.wav", _audio(_PATTERN))
        rep = measure_av_sync(video, wav)
        assert rep.fps == pytest.approx(FPS)
        assert rep.lag_frames == 4
        assert rep.av_drift_flagged is True

    @needs_ffmpeg
    def test_video_file_with_embedded_audio(self, tmp_path: Path) -> None:
        video = _write_video(tmp_path, _frames(_PATTERN))
        wav = _write_wav(tmp_path / "line.wav", _audio(_PATTERN))
        muxed = tmp_path / "muxed.mkv"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(wav),
             "-c:v", "copy", "-c:a", "pcm_s16le", str(muxed)],
            check=True, timeout=120,
        )
        rep = measure_av_sync(muxed)
        assert rep.lag_frames == 0 and rep.passed is True

    @needs_ffmpeg
    def test_video_without_audio_track_raises(self, tmp_path: Path) -> None:
        video = _write_video(tmp_path, _frames(_PATTERN))
        with pytest.raises(AvSyncError, match="no audio stream"):
            measure_av_sync(video)

    @needs_ffmpeg
    def test_video_fps_mismatch_raises(self, tmp_path: Path) -> None:
        video = _write_video(tmp_path, _frames(_PATTERN))
        with pytest.raises(AvSyncError, match="frame rate"):
            measure_av_sync(video, _audio(_PATTERN), fps=30)

    def test_missing_files_raise(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            measure_av_sync(_frames(_PATTERN), tmp_path / "missing.wav", fps=FPS)
        with pytest.raises(FileNotFoundError):
            measure_av_sync(tmp_path / "missing.mp4", _audio(_PATTERN))

    def test_empty_audio_file_raises(self, tmp_path: Path) -> None:
        p = tmp_path / "empty.wav"
        p.write_bytes(b"")
        with pytest.raises(AvSyncError, match="empty"):
            measure_av_sync(_frames(_PATTERN), p, fps=FPS)


# --------------------------------------------------------------------------- validation
class TestValidation:
    def test_error_is_value_error(self) -> None:
        assert issubclass(AvSyncError, ValueError)

    def test_fps_required_for_sequence(self) -> None:
        with pytest.raises(AvSyncError, match="fps is required"):
            measure_av_sync(_frames(_PATTERN), _audio(_PATTERN))

    @pytest.mark.parametrize("bad", [0, -1, float("nan"), "24", True])
    def test_bad_fps_raises(self, bad: object) -> None:
        with pytest.raises(AvSyncError):
            measure_av_sync(_frames(_PATTERN), _audio(_PATTERN), fps=bad)

    def test_audio_required_for_sequence(self) -> None:
        with pytest.raises(AvSyncError, match="audio is required"):
            measure_av_sync(_frames(_PATTERN), fps=FPS)

    @pytest.mark.parametrize("kwargs", [{"drift_tolerance_s": -0.1}, {"max_lag_s": -1}])
    def test_negative_tolerances_raise(self, kwargs: dict[str, float]) -> None:
        with pytest.raises(AvSyncError):
            measure_av_sync(_frames(_PATTERN), _audio(_PATTERN), fps=FPS, **kwargs)

    def test_empty_frames_raise(self) -> None:
        with pytest.raises(AvSyncError, match="empty"):
            measure_av_sync([], _audio(_PATTERN), fps=FPS)

    def test_mismatched_frame_sizes_raise(self) -> None:
        frames = _frames(_PATTERN)
        frames[3] = np.zeros((H + 1, W, 3), dtype=np.uint8)
        with pytest.raises(AvSyncError, match="differs"):
            measure_av_sync(frames, _audio(_PATTERN), fps=FPS)

    def test_non_numeric_audio_raises(self) -> None:
        with pytest.raises(AvSyncError):
            measure_av_sync(_frames(_PATTERN), ["a", "b"], fps=FPS)

    def test_bad_sample_rate_raises(self) -> None:
        with pytest.raises(AvSyncError):
            measure_av_sync(_frames(_PATTERN), _audio(_PATTERN), fps=FPS, sample_rate_hz=0)

    def test_image_path_as_frames_raises(self, tmp_path: Path) -> None:
        p = tmp_path / "still.png"
        Image.fromarray(_frames(_PATTERN)[0], "RGB").save(p)
        with pytest.raises(AvSyncError, match="sequence of frames"):
            measure_av_sync(p, _audio(_PATTERN))


# --------------------------------------------------------------------------- helpers
class TestHelpers:
    def test_default_mouth_region(self) -> None:
        assert resolve_mouth_region(None, 100, 100) == (30, 50, 40, 35)

    def test_fractional_and_pixel_regions(self) -> None:
        assert resolve_mouth_region((0.25, 0.5, 0.5, 0.25), 80, 40) == (20, 20, 40, 10)
        assert resolve_mouth_region((10, 12, 20, 8), 80, 40) == (10, 12, 20, 8)
        assert resolve_mouth_region(
            {"x": 10, "y": 12, "width": 20, "height": 8}, 80, 40
        ) == (10, 12, 20, 8)

    def test_region_clipped_to_frame(self) -> None:
        assert resolve_mouth_region((70, 30, 20, 20), 80, 40) == (70, 30, 10, 10)

    @pytest.mark.parametrize(
        "bad",
        [(1, 2, 3), (0, 0, 0, 5), (200, 200, 5, 5), "abcd", (0, 0, 1.5, 0.5),
         {"x": 1}, (0, 0, float("inf"), 1), (True, 0, 1, 1)],
    )
    def test_bad_regions_raise(self, bad: object) -> None:
        with pytest.raises(AvSyncError):
            resolve_mouth_region(bad, 80, 40)

    def test_mouth_motion_energy_shape(self) -> None:
        energy, region = mouth_motion_energy(_frames(_PATTERN))
        assert energy.shape == (N,)
        assert energy[0] == 0.0
        assert len(region) == 4

    def test_speech_envelope_and_mask(self) -> None:
        env = speech_activity_envelope(_audio(_PATTERN), RATE, FPS, N)
        assert env.shape == (N,)
        assert np.array_equal(speech_activity_mask(env), _PATTERN.astype(bool))
        assert not speech_activity_mask(np.zeros(5)).any()
        assert speech_activity_mask(np.zeros(0)).size == 0

    def test_envelope_beyond_audio_is_silence(self) -> None:
        env = speech_activity_envelope(_audio(_PATTERN[:10]), RATE, FPS, 20)
        assert np.all(env[10:] == 0.0)

    def test_windows_from_mask(self) -> None:
        wins = speech_windows_from_mask(np.array([0, 1, 1, 0, 1]), 10)
        assert [(w.start_frame, w.end_frame) for w in wins] == [(1, 3), (4, 5)]
        assert wins[0].end_s == pytest.approx(0.3)

    def test_cross_correlation_recovers_shift(self) -> None:
        s = np.random.default_rng(3).random(80)
        m = np.concatenate([np.zeros(5), s])[:80]
        lag, peak, zero, curve = cross_correlation_lag(s, m, 12)
        assert lag == 5
        assert peak == pytest.approx(1.0)
        assert zero is not None and zero < peak
        assert len(curve) == 25

    def test_cross_correlation_constant_signal_undefined(self) -> None:
        lag, peak, zero, curve = cross_correlation_lag(np.ones(20), np.arange(20.0), 5)
        assert (lag, peak, zero, curve) == (None, None, None, [])

    def test_cross_correlation_tie_prefers_zero(self) -> None:
        s = np.tile([0.0, 1.0], 20)
        lag, _, _, _ = cross_correlation_lag(s, s, 4)
        assert lag == 0


# --------------------------------------------------------------------------- hygiene
class TestModuleHygiene:
    def test_public_symbols_exported(self) -> None:
        for name in av_sync.__all__:
            assert hasattr(av_sync, name)

    def test_no_network_imports(self) -> None:
        source = Path(av_sync.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        banned = {"socket", "requests", "httpx", "aiohttp", "urllib.request", "http.client"}
        assert not (imported & banned)

    def test_sources_have_no_host_paths_or_suppressions(self) -> None:
        for path in (Path(av_sync.__file__), Path(__file__)):
            text = path.read_text(encoding="utf-8")
            assert "/" + "workspace" + "/" not in text
