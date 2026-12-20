"""Offline tests for animepipe.qa.gate (Wave 3 Slice 14)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.qa.audio_metrics import analyze_audio
from animepipe.qa.continuity import check_sequence_continuity
from animepipe.qa.frame_metrics import ClipQAError, analyze_clip
from animepipe.qa.gate import (
    DEFAULT_PROFILE,
    PROFILES,
    QAGateCheck,
    QAReport,
    QAThresholdProfile,
    evaluate_clip_gate,
    evaluate_qa_gate,
    get_profile,
)

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not on PATH")

PROFILE_NAMES = ("strict", "dailies", "draft")
W, H = 48, 32


# --------------------------------------------------------------------------- helpers
def _frame_dict(**over):
    base = {
        "black_frame_ratio": 0.0,
        "frozen_dup_max_run": 0,
        "width": W,
        "height": H,
        "fps": 24.0,
        "pix_fmt": "rgb24",
        "duration_s": 0.5,
        "frame_count": 12,
        "luminance_clipping_ratio": 0.0,
        "passed": True,
        "warnings": [],
    }
    base.update(over)
    return base


def _audio_dict(**over):
    base = {
        "audio_path": "audio/take.wav",
        "video_path": None,
        "decoder": "wave",
        "sample_rate_hz": 48000,
        "is_48khz": True,
        "channels": 1,
        "duration_s": 1.0,
        "peak_dbfs": -6.0,
        "rms_dbfs": -12.0,
        "clipping_sample_count": 0,
        "leading_silence_s": 0.0,
        "trailing_silence_s": 0.0,
        "av_duration_drift_s": None,
        "passed": True,
        "warnings": [],
    }
    base.update(over)
    return base


def _cont_dict(issues=(), passed=True):
    return {
        "passed": passed,
        "issue_count": len(issues),
        "shots_checked": 2,
        "beats_checked": 0,
        "frame_pairs_checked": 0,
        "issues": list(issues),
        "frame_pair_metrics": [],
    }


def _issue(code, severity):
    return {"code": code, "severity": severity, "message": f"{code} found", "index": 1}


def _status_of(report: QAReport, name: str) -> str:
    matches = [c.status for c in report.checks if c.name == name]
    assert matches, f"no check named {name}"
    return matches[0]


def _assert_no_workspace(obj) -> None:
    text = json.dumps(obj)
    assert "/workspace/" not in text
    assert "/workspace\"" not in text


def _frame(color, marker=None):
    arr = np.zeros((H, W, 3), dtype=np.uint8)
    arr[:] = color
    if marker is not None:
        v = 40 + marker % 180
        arr[0, 0] = (v, v, v)
    return arr


def _changing(n, color=(120, 110, 100)):
    return [_frame(color, marker=i * 20) for i in range(n)]


def _write_clip(tmp_path: Path, frames, name="clip.mp4", audio: Path | None = None) -> Path:
    src = tmp_path / f"src_{name}"
    src.mkdir(exist_ok=True)
    for i, frame in enumerate(frames):
        Image.fromarray(frame, "RGB").save(src / f"f{i:04d}.png")
    out = tmp_path / name
    cmd = ["ffmpeg", "-v", "error", "-y", "-framerate", "24", "-i", str(src / "f%04d.png")]
    if audio is not None:
        cmd += ["-i", str(audio), "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264rgb", "-crf", "0", "-pix_fmt", "rgb24", str(out)]
    subprocess.run(cmd, check=True)
    return out


def _write_wav(path: Path, samples, rate=48000) -> Path:
    flat = np.asarray(samples, dtype=np.float64).reshape(-1)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(np.clip(np.round(flat * 32768.0), -32768, 32767).astype("<i2").tobytes())
    return path


def _tone(seconds, amp=0.5, rate=48000):
    n = int(round(seconds * rate))
    return np.where(np.arange(n) % 2 == 0, amp, -amp)


# --------------------------------------------------------------------------- profiles
class TestProfiles:
    def test_three_builtin_profiles(self):
        assert set(PROFILES) == set(PROFILE_NAMES)
        for name in PROFILE_NAMES:
            assert isinstance(PROFILES[name], QAThresholdProfile)
            assert PROFILES[name].name == name

    def test_default_profile_is_dailies(self):
        assert DEFAULT_PROFILE == "dailies"
        assert evaluate_qa_gate(_frame_dict()).profile == "dailies"

    def test_strictness_ordering(self):
        s, d, r = PROFILES["strict"], PROFILES["dailies"], PROFILES["draft"]
        for attr in (
            "black_frame_ratio_warn", "black_frame_ratio_fail",
            "frozen_dup_run_warn", "frozen_dup_run_fail",
            "luminance_clipping_ratio_warn", "luminance_clipping_ratio_fail",
            "long_silence_warn_s", "av_drift_warn_s", "av_drift_fail_s",
        ):
            assert getattr(s, attr) < getattr(d, attr) <= getattr(r, attr), attr
        for p in (s, d, r):
            assert p.black_frame_ratio_warn < p.black_frame_ratio_fail
            assert p.frozen_dup_run_warn < p.frozen_dup_run_fail
            assert p.luminance_clipping_ratio_warn < p.luminance_clipping_ratio_fail
            assert p.av_drift_warn_s <= p.av_drift_fail_s

    def test_dailies_matches_metric_module_thresholds(self):
        from animepipe.qa import audio_metrics, frame_metrics

        d = PROFILES["dailies"]
        assert d.black_frame_ratio_warn == frame_metrics.BLACK_FRAME_RATIO_WARN
        assert d.black_frame_ratio_fail == frame_metrics.BLACK_FRAME_RATIO_FAIL
        assert d.frozen_dup_run_warn == frame_metrics.FROZEN_DUP_RUN_WARN
        assert d.frozen_dup_run_fail == frame_metrics.FROZEN_DUP_RUN_FAIL
        assert d.luminance_clipping_ratio_warn == frame_metrics.LUMINANCE_CLIPPING_RATIO_WARN
        assert d.luminance_clipping_ratio_fail == frame_metrics.LUMINANCE_CLIPPING_RATIO_FAIL
        assert d.long_silence_warn_s == audio_metrics.LONG_SILENCE_WARN_S
        assert d.av_drift_fail_s == audio_metrics.MAX_AV_DRIFT_S

    def test_only_strict_fails_continuity_warnings(self):
        assert PROFILES["strict"].continuity_warnings_fail is True
        assert PROFILES["dailies"].continuity_warnings_fail is False
        assert PROFILES["draft"].continuity_warnings_fail is False

    def test_profile_to_dict_json(self):
        d = PROFILES["strict"].to_dict()
        assert d["name"] == "strict"
        json.dumps(d)

    def test_get_profile_accepts_instance(self):
        custom = PROFILES["draft"]
        assert get_profile(custom) is custom
        assert evaluate_qa_gate(_frame_dict(), profile=custom).profile == "draft"

    @pytest.mark.parametrize("bad", ["STRICT", "final", "", " dailies", "unknown"])
    def test_unknown_profile_rejected(self, bad):
        with pytest.raises(ValueError, match="unknown QA profile"):
            evaluate_qa_gate(_frame_dict(), profile=bad)
        with pytest.raises(ValueError, match="unknown QA profile"):
            get_profile(bad)

    @pytest.mark.parametrize("bad", [None, 3, ["dailies"]])
    def test_non_string_profile_rejected(self, bad):
        with pytest.raises(TypeError):
            evaluate_qa_gate(_frame_dict(), profile=bad)

    @needs_ffmpeg
    def test_unknown_profile_rejected_by_clip_gate(self, tmp_path):
        with pytest.raises(ValueError, match="unknown QA profile"):
            evaluate_clip_gate(tmp_path / "missing.mp4", profile="nope")


# --------------------------------------------------------------------------- basics
class TestReportShape:
    def test_clean_frame_passes(self):
        rep = evaluate_qa_gate(_frame_dict())
        assert isinstance(rep, QAReport)
        assert rep.status == "PASS" and rep.passed is True
        assert all(isinstance(c, QAGateCheck) for c in rep.checks)
        assert rep.audio_summary is None and rep.continuity_summary is None
        assert rep.frame_summary["frame_count"] == 12

    def test_to_dict_keys_and_json(self):
        d = evaluate_qa_gate(_frame_dict(), _audio_dict(), _cont_dict()).to_dict()
        for key in (
            "profile", "passed", "status", "checks",
            "frame_summary", "audio_summary", "continuity_summary",
        ):
            assert key in d
        assert d["check_count"] == len(d["checks"])
        assert json.loads(json.dumps(d)) == d

    def test_no_reports_rejected(self):
        with pytest.raises(ValueError, match="at least one"):
            evaluate_qa_gate()

    def test_wrong_report_type_rejected(self):
        with pytest.raises(TypeError):
            evaluate_qa_gate(["not", "a", "report"])

    @pytest.mark.parametrize("bad", [{}, {"black_frame_ratio": "x", "frozen_dup_max_run": 0,
                                          "luminance_clipping_ratio": 0}])
    def test_malformed_frame_report_rejected(self, bad):
        with pytest.raises(ValueError):
            evaluate_qa_gate(bad)

    def test_non_finite_metric_rejected(self):
        with pytest.raises(ValueError, match="finite"):
            evaluate_qa_gate(_frame_dict(black_frame_ratio=float("nan")))

    def test_deterministic(self):
        a = evaluate_qa_gate(_frame_dict(), _audio_dict(), _cont_dict(), profile="strict")
        b = evaluate_qa_gate(_frame_dict(), _audio_dict(), _cont_dict(), profile="strict")
        assert a.to_dict() == b.to_dict()


# --------------------------------------------------------------------------- frame edges
class TestFrameThresholds:
    @pytest.mark.parametrize(
        ("profile", "value", "expected"),
        [
            ("strict", 0.01, "PASS"), ("strict", 0.02, "WARN"), ("strict", 0.19, "WARN"),
            ("strict", 0.20, "FAIL"),
            ("dailies", 0.05, "PASS"), ("dailies", 0.08, "WARN"), ("dailies", 0.49, "WARN"),
            ("dailies", 0.50, "FAIL"),
            ("draft", 0.08, "PASS"), ("draft", 0.11, "WARN"), ("draft", 0.60, "WARN"),
            ("draft", 0.75, "FAIL"),
        ],
    )
    def test_black_frame_ratio_edges(self, profile, value, expected):
        rep = evaluate_qa_gate(_frame_dict(black_frame_ratio=value), profile=profile)
        assert _status_of(rep, "black_frame_ratio") == expected
        assert rep.status == expected
        assert rep.passed is (expected != "FAIL")

    @pytest.mark.parametrize(
        ("profile", "value", "expected"),
        [
            ("strict", 2, "PASS"), ("strict", 3, "WARN"), ("strict", 11, "WARN"),
            ("strict", 12, "FAIL"),
            ("dailies", 5, "PASS"), ("dailies", 6, "WARN"), ("dailies", 23, "WARN"),
            ("dailies", 24, "FAIL"),
            ("draft", 11, "PASS"), ("draft", 12, "WARN"), ("draft", 47, "WARN"),
            ("draft", 48, "FAIL"),
        ],
    )
    def test_frozen_run_edges(self, profile, value, expected):
        rep = evaluate_qa_gate(_frame_dict(frozen_dup_max_run=value), profile=profile)
        assert _status_of(rep, "frozen_dup_max_run") == expected

    @pytest.mark.parametrize(
        ("profile", "value", "expected"),
        [
            ("strict", 0.10, "PASS"), ("strict", 0.2, "WARN"), ("strict", 0.5, "FAIL"),
            ("dailies", 0.25, "PASS"), ("dailies", 0.3, "WARN"), ("dailies", 0.9, "FAIL"),
            ("draft", 0.3, "PASS"), ("draft", 0.5, "WARN"), ("draft", 0.95, "FAIL"),
        ],
    )
    def test_clipping_edges(self, profile, value, expected):
        rep = evaluate_qa_gate(_frame_dict(luminance_clipping_ratio=value), profile=profile)
        assert _status_of(rep, "luminance_clipping_ratio") == expected

    @pytest.mark.parametrize("profile", PROFILE_NAMES)
    def test_same_input_differs_by_profile(self, profile):
        rep = evaluate_qa_gate(_frame_dict(black_frame_ratio=0.08), profile=profile)
        expected = {"strict": "WARN", "dailies": "WARN", "draft": "PASS"}[profile]
        assert rep.status == expected

    def test_profile_0_30_black_ratio(self):
        f = _frame_dict(black_frame_ratio=0.30)
        assert evaluate_qa_gate(f, profile="strict").status == "FAIL"
        assert evaluate_qa_gate(f, profile="dailies").status == "WARN"
        assert evaluate_qa_gate(f, profile="draft").status == "WARN"

    def test_worst_status_wins(self):
        rep = evaluate_qa_gate(_frame_dict(black_frame_ratio=0.08, frozen_dup_max_run=30))
        assert rep.status == "FAIL" and rep.passed is False
        d = rep.to_dict()
        assert d["fail_count"] == 1 and d["warn_count"] == 1

    def test_unknown_fps_warns(self):
        assert _status_of(evaluate_qa_gate(_frame_dict(fps=0.0)), "fps") == "WARN"

    def test_zero_frames_fails(self):
        rep = evaluate_qa_gate(_frame_dict(frame_count=0))
        assert _status_of(rep, "frame_count") == "FAIL" and rep.passed is False


# --------------------------------------------------------------------------- audio edges
class TestAudioThresholds:
    @pytest.mark.parametrize("profile", PROFILE_NAMES)
    def test_clean_audio_passes(self, profile):
        rep = evaluate_qa_gate(audio_report=_audio_dict(), profile=profile)
        assert rep.status == "PASS"
        assert rep.frame_summary is None

    @pytest.mark.parametrize(
        "over",
        [
            {"sample_rate_hz": 44100, "is_48khz": False},
            {"channels": 6},
            {"duration_s": 0.0},
            {"clipping_sample_count": 3},
            {"warnings": ["audio is entirely silent"], "peak_dbfs": -120.0},
            {"warnings": ["level metrics not measured: audio could not be decoded"]},
        ],
    )
    @pytest.mark.parametrize("profile", PROFILE_NAMES)
    def test_hard_audio_failures_fail_every_profile(self, over, profile):
        rep = evaluate_qa_gate(audio_report=_audio_dict(**over), profile=profile)
        assert rep.status == "FAIL" and rep.passed is False

    def test_silent_detected_from_peak(self):
        rep = evaluate_qa_gate(audio_report=_audio_dict(peak_dbfs=-90.0))
        assert _status_of(rep, "entirely_silent") == "FAIL"

    @pytest.mark.parametrize(
        ("profile", "seconds", "expected"),
        [
            ("strict", 1.0, "PASS"), ("strict", 1.5, "WARN"), ("strict", 3.0, "WARN"),
            ("dailies", 1.5, "PASS"), ("dailies", 2.5, "WARN"),
            ("draft", 2.5, "PASS"), ("draft", 4.5, "WARN"),
        ],
    )
    def test_long_silence_warn_by_profile(self, profile, seconds, expected):
        for key in ("leading_silence_s", "trailing_silence_s"):
            rep = evaluate_qa_gate(audio_report=_audio_dict(**{key: seconds}), profile=profile)
            assert _status_of(rep, key) == expected
            assert rep.passed is True

    @pytest.mark.parametrize(
        ("profile", "drift", "expected"),
        [
            ("strict", 0.04, "PASS"), ("strict", 0.06, "WARN"), ("strict", -0.09, "FAIL"),
            ("dailies", 0.10, "PASS"), ("dailies", 0.11, "FAIL"), ("dailies", -0.2, "FAIL"),
            ("draft", 0.2, "PASS"), ("draft", 0.3, "WARN"), ("draft", -0.6, "FAIL"),
        ],
    )
    def test_av_drift_edges(self, profile, drift, expected):
        rep = evaluate_qa_gate(audio_report=_audio_dict(av_duration_drift_s=drift), profile=profile)
        assert _status_of(rep, "av_duration_drift_s") == expected

    def test_missing_audio_field_rejected(self):
        bad = _audio_dict()
        del bad["channels"]
        with pytest.raises(ValueError, match="channels"):
            evaluate_qa_gate(audio_report=bad)


# --------------------------------------------------------------------------- continuity
class TestContinuity:
    @pytest.mark.parametrize("profile", PROFILE_NAMES)
    def test_clean_continuity_passes(self, profile):
        rep = evaluate_qa_gate(continuity_report=_cont_dict(), profile=profile)
        assert rep.status == "PASS"
        assert [c.category for c in rep.checks] == ["continuity"]

    @pytest.mark.parametrize("profile", PROFILE_NAMES)
    def test_error_issue_fails_every_profile(self, profile):
        rep = evaluate_qa_gate(
            continuity_report=_cont_dict([_issue("axis_180_flip", "error")], passed=False),
            profile=profile,
        )
        assert rep.status == "FAIL" and rep.passed is False

    @pytest.mark.parametrize(
        ("profile", "expected"), [("strict", "FAIL"), ("dailies", "WARN"), ("draft", "WARN")]
    )
    def test_warning_issue_by_profile(self, profile, expected):
        rep = evaluate_qa_gate(
            continuity_report=_cont_dict([_issue("cut_luminance_jump", "warning")]),
            profile=profile,
        )
        assert rep.status == expected
        assert rep.passed is (expected != "FAIL")

    def test_failed_without_issues_fails(self):
        rep = evaluate_qa_gate(continuity_report={"passed": False, "issues": []})
        assert rep.status == "FAIL"

    def test_issues_not_list_rejected(self):
        with pytest.raises(ValueError, match="issues"):
            evaluate_qa_gate(continuity_report={"passed": True, "issues": "bad"})

    def test_real_continuity_report_dataclass(self):
        cont = check_sequence_continuity(
            [{"shot_id": "s1", "screen_direction": "L_to_R"},
             {"shot_id": "s2", "screen_direction": "R_to_L"}]
        )
        rep = evaluate_qa_gate(continuity_report=cont)
        assert rep.status == "FAIL"
        assert rep.continuity_summary == cont.to_dict()


# --------------------------------------------------------------------------- dataclasses in
class TestDataclassInputs:
    @needs_ffmpeg
    def test_real_frame_report(self, tmp_path):
        fr = analyze_clip(_write_clip(tmp_path, _changing(12)))
        rep = evaluate_qa_gate(fr)
        assert rep.status == "PASS"
        assert rep.frame_summary == fr.to_dict()

    @needs_ffmpeg
    def test_real_black_clip_fails(self, tmp_path):
        fr = analyze_clip(_write_clip(tmp_path, [_frame((0, 0, 0))] * 6))
        for profile in PROFILE_NAMES:
            assert evaluate_qa_gate(fr, profile=profile).status == "FAIL"

    def test_real_audio_report(self, tmp_path):
        ar = analyze_audio(_write_wav(tmp_path / "a.wav", _tone(0.5)))
        rep = evaluate_qa_gate(audio_report=ar)
        assert rep.status == "PASS"
        assert rep.audio_summary["audio_path"] == ar.audio_path


# --------------------------------------------------------------------------- clip gate
@needs_ffmpeg
class TestClipGate:
    def test_video_only_clip_passes(self, tmp_path):
        clip = _write_clip(tmp_path, _changing(12))
        rep = evaluate_clip_gate(clip)
        assert rep.status == "PASS" and rep.passed
        assert rep.audio_summary is None and rep.continuity_summary is None
        assert rep.to_dict()["clip_path"] == "clip.mp4" or not Path(
            rep.to_dict()["clip_path"]
        ).is_absolute()

    def test_clip_with_audio_track(self, tmp_path):
        wav = _write_wav(tmp_path / "tone.wav", _tone(0.5))
        clip = _write_clip(tmp_path, _changing(12), "av.mp4", audio=wav)
        rep = evaluate_clip_gate(str(clip))
        assert rep.audio_summary is not None
        assert rep.audio_summary["sample_rate_hz"] == 48000
        assert any(c.category == "audio" for c in rep.checks)
        assert rep.status == "PASS"

    def test_all_black_clip_fails(self, tmp_path):
        clip = _write_clip(tmp_path, [_frame((0, 0, 0))] * 6)
        for profile in PROFILE_NAMES:
            assert evaluate_clip_gate(clip, profile=profile).status == "FAIL"

    def test_reference_clip_same_look_passes(self, tmp_path):
        ref = _write_clip(tmp_path, _changing(8), "ref.mp4")
        clip = _write_clip(tmp_path, _changing(8), "clip.mp4")
        rep = evaluate_clip_gate(clip, reference_clip=ref)
        assert rep.continuity_summary is not None
        assert rep.continuity_summary["frame_pairs_checked"] == 1
        assert rep.status == "PASS"
        d = rep.to_dict()
        assert not Path(d["reference_clip_path"]).is_absolute()
        assert d["reference_clip_path"].endswith("ref.mp4")
        assert "reference_last.png" not in json.dumps(d)

    def test_reference_clip_look_jump(self, tmp_path):
        ref = _write_clip(tmp_path, [_frame((20, 20, 20))] * 4, "ref.mp4")
        clip = _write_clip(tmp_path, [_frame((230, 230, 230))] * 4, "clip.mp4")
        assert evaluate_clip_gate(clip, reference_clip=ref, profile="dailies").status == "WARN"
        assert evaluate_clip_gate(clip, reference_clip=ref, profile="draft").status == "WARN"
        strict = evaluate_clip_gate(clip, reference_clip=ref, profile="strict")
        assert strict.status == "FAIL" and strict.passed is False

    def test_missing_clip_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            evaluate_clip_gate(tmp_path / "nope.mp4")

    def test_missing_reference_raises(self, tmp_path):
        clip = _write_clip(tmp_path, _changing(4))
        with pytest.raises(FileNotFoundError):
            evaluate_clip_gate(clip, reference_clip=tmp_path / "nope.mp4")

    def test_directory_rejected(self, tmp_path):
        with pytest.raises(ValueError):
            evaluate_clip_gate(tmp_path)

    def test_empty_path_rejected(self):
        with pytest.raises(ValueError):
            evaluate_clip_gate("  ")

    def test_garbage_clip_raises(self, tmp_path):
        p = tmp_path / "junk.mp4"
        p.write_bytes(b"not a video")
        with pytest.raises(ClipQAError):
            evaluate_clip_gate(p)

    def test_no_temp_dirs_left(self, tmp_path, monkeypatch):
        import tempfile

        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        ref = _write_clip(tmp_path, _changing(4), "ref.mp4")
        wav = _write_wav(tmp_path / "tone.wav", _tone(0.2))
        clip = _write_clip(tmp_path, _changing(4), "av.mp4", audio=wav)
        evaluate_clip_gate(clip, reference_clip=ref)
        assert not [p for p in tmp_path.iterdir() if p.name.startswith("qa_gate_")]


# --------------------------------------------------------------------------- portable paths
class TestPortablePaths:
    def test_absolute_audio_paths_made_relative(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        audio = _audio_dict(
            audio_path=str(tmp_path / "audio" / "take.wav"),
            video_path=str(tmp_path / "clips" / "shot.mp4"),
        )
        d = evaluate_qa_gate(audio_report=audio).to_dict()
        assert d["audio_summary"]["audio_path"] == "audio/take.wav"
        assert d["audio_summary"]["video_path"] == "clips/shot.mp4"
        _assert_no_workspace(d)

    def test_base_dir_controls_relative_root(self, tmp_path):
        base = tmp_path / "project"
        audio = _audio_dict(audio_path=str(base / "a" / "take.wav"))
        d = evaluate_qa_gate(audio_report=audio, base_dir=base).to_dict()
        assert d["audio_summary"]["audio_path"] == "a/take.wav"

    def test_outside_base_never_leaks_workspace(self, tmp_path):
        audio = _audio_dict(audio_path="/workspace/elsewhere/take.wav")
        d = evaluate_qa_gate(audio_report=audio, base_dir=tmp_path).to_dict()
        _assert_no_workspace(d)
        assert not d["audio_summary"]["audio_path"].startswith("/")

    def test_embedded_workspace_path_in_message_scrubbed(self):
        cont = _cont_dict([{"code": "x", "severity": "warning",
                            "message": "bad file /workspace/proj/frame.png"}])
        d = evaluate_qa_gate(continuity_report=cont).to_dict()
        _assert_no_workspace(d)

    def test_relative_paths_preserved(self):
        d = evaluate_qa_gate(audio_report=_audio_dict(audio_path="audio/take.wav")).to_dict()
        assert d["audio_summary"]["audio_path"] == "audio/take.wav"

    @needs_ffmpeg
    def test_clip_gate_absolute_inputs_portable(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        ref = _write_clip(tmp_path, _changing(4), "ref.mp4")
        wav = _write_wav(tmp_path / "tone.wav", _tone(0.2))
        clip = _write_clip(tmp_path, _changing(4), "av.mp4", audio=wav)
        d = evaluate_clip_gate(clip.resolve(), reference_clip=ref.resolve()).to_dict()
        assert d["clip_path"] == "av.mp4"
        assert d["reference_clip_path"] == "ref.mp4"
        assert d["audio_summary"]["audio_path"] == "av.mp4"
        assert not os.path.isabs(d["audio_summary"]["video_path"] or "")
        _assert_no_workspace(d)

    @needs_ffmpeg
    def test_clip_gate_base_dir(self, tmp_path):
        sub = tmp_path / "shots"
        sub.mkdir()
        clip = _write_clip(sub, _changing(4))
        d = evaluate_clip_gate(clip, base_dir=tmp_path).to_dict()
        assert d["clip_path"] == "shots/clip.mp4"
