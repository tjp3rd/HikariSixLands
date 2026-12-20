"""Offline tests for the pre-ingest manual-handoff clip verifier (animepipe v1.3).

All clips are synthetic solid-colour videos (optionally with a sine tone) generated
by ffmpeg inside pytest's tmp_path.
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from animepipe.skinning import dropbox_matcher as dm
from animepipe.skinning import handoff_verify as hv
from tests.private_term_hashes import private_term_hit_count

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(
    FFMPEG is None or shutil.which("ffprobe") is None, reason="ffmpeg/ffprobe missing"
)
MODULE = Path(hv.__file__)


def _clip(path: Path, w: int = 640, h: int = 360, dur: float = 2.0, fps: int = 24,
          audio: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [FFMPEG or "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
           "-i", f"color=c=gray:s={w}x{h}:r={fps}:d={dur}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    return path


def _wav(path: Path, dur: float = 1.0) -> Path:
    subprocess.run(
        [FFMPEG or "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
         "-i", f"sine=frequency=440:duration={dur}", str(path)],
        check=True, capture_output=True, timeout=60,
    )
    return path


def test_exports_are_exact() -> None:
    assert hv.__all__ == [
        "HandoffExpectation", "HandoffVerifyReport", "verify_returned_clip", "verify_dropbox_batch",
    ]
    for name in hv.__all__:
        assert hasattr(hv, name)


def test_module_has_no_network_imports_or_host_paths() -> None:
    text = MODULE.read_text(encoding="utf-8")
    tree = ast.parse(text)
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names} & banned
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned
    assert "/" + "workspace" + "/" not in text
    assert "/" + "home" + "/" + "box" + "/" not in text
    assert private_term_hit_count(text) == 0
    assert private_term_hit_count(Path(__file__).read_text(encoding="utf-8")) == 0


def test_every_subprocess_call_has_timeout() -> None:
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr in ("run", "wait", "communicate")]
    assert calls
    for c in calls:
        kw = {k.arg: k.value for k in c.keywords}
        assert "timeout" in kw
        assert not (isinstance(kw["timeout"], ast.Constant) and kw["timeout"].value is None)


# --------------------------------------------------------------------------- #
# Expectation validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kwargs", [
    {"duration_s": 0},
    {"duration_s": -1.0},
    {"duration_tolerance_s": -0.1},
    {"min_width": 0},
    {"min_height": 1.5},
    {"min_width": 1920, "max_width": 1280},
    {"min_fps": 30, "max_fps": 24},
    {"min_fps": 0},
    {"require_video": "yes"},
    {"require_audio": 1},
    {"min_size_bytes": 0},
    {"probe_timeout_s": 0},
    {"probe_timeout_s": None},
    {"shot_id": "  "},
    {"duration_s": float("nan")},
])
def test_invalid_expectations_rejected(kwargs: dict) -> None:
    with pytest.raises(hv.HandoffVerifyError):
        hv.HandoffExpectation(**kwargs)


def test_expectation_from_dict_rejects_unknown_keys() -> None:
    with pytest.raises(hv.HandoffVerifyError):
        hv.HandoffExpectation.from_dict({"duration_s": 2.0, "colour": "gray"})
    exp = hv.HandoffExpectation.from_dict({"shot_id": "syn_01", "min_width": 640})
    assert exp.shot_id == "syn_01" and exp.to_dict()["min_width"] == 640


# --------------------------------------------------------------------------- #
# Single clip
# --------------------------------------------------------------------------- #
@needs_ffmpeg
def test_good_clip_passes_all_checks(tmp_path: Path) -> None:
    clip = _clip(tmp_path / "syn_01.mp4", 1280, 720, 2.0, 24)
    exp = hv.HandoffExpectation(
        shot_id="syn_01", duration_s=2.0, min_width=1280, max_width=1920, min_height=720,
        max_height=1080, min_fps=23.0, max_fps=30.0, require_audio=False,
    )
    rep = hv.verify_returned_clip(clip, exp)
    assert rep.passed and rep.status == "pass" and rep.failures == ()
    assert rep.clip == "syn_01.mp4" and rep.shot_id == "syn_01"
    assert rep.probe["has_video"] is True and rep.probe["has_audio"] is False
    assert rep.probe["width"] == 1280 and rep.probe["height"] == 720
    assert rep.probe["fps"] == pytest.approx(24.0)
    assert rep.probe["duration_s"] == pytest.approx(2.0, abs=0.05)
    assert rep.probe["size_bytes"] == clip.stat().st_size
    assert not rep.batch


@needs_ffmpeg
def test_mapping_expectation_accepted(tmp_path: Path) -> None:
    clip = _clip(tmp_path / "a.mp4")
    assert hv.verify_returned_clip(str(clip), {"duration_s": 2.0}).passed
    with pytest.raises(hv.HandoffVerifyError):
        hv.verify_returned_clip(clip, "not an expectation")


@needs_ffmpeg
def test_duration_tolerance(tmp_path: Path) -> None:
    clip = _clip(tmp_path / "a.mp4", dur=2.0)
    assert hv.verify_returned_clip(clip, hv.HandoffExpectation(duration_s=2.05)).passed
    rep = hv.verify_returned_clip(clip, hv.HandoffExpectation(duration_s=3.0))
    assert not rep.passed and hv.CODE_DURATION in rep.failures
    assert hv.verify_returned_clip(clip, hv.HandoffExpectation(duration_s=2.5, duration_tolerance_s=0.6)).passed


@needs_ffmpeg
def test_resolution_bounds(tmp_path: Path) -> None:
    clip = _clip(tmp_path / "small.mp4", 320, 240)
    rep = hv.verify_returned_clip(clip, hv.HandoffExpectation(min_width=640, min_height=360))
    assert set(rep.failures) == {hv.CODE_WIDTH_MIN, hv.CODE_HEIGHT_MIN}
    rep = hv.verify_returned_clip(clip, hv.HandoffExpectation(max_width=160, max_height=120))
    assert set(rep.failures) == {hv.CODE_WIDTH_MAX, hv.CODE_HEIGHT_MAX}
    assert hv.verify_returned_clip(clip, hv.HandoffExpectation(min_width=320, max_width=320)).passed


@needs_ffmpeg
def test_fps_range(tmp_path: Path) -> None:
    clip = _clip(tmp_path / "f.mp4", fps=12)
    assert hv.CODE_FPS_MIN in hv.verify_returned_clip(clip, hv.HandoffExpectation(min_fps=23)).failures
    assert hv.CODE_FPS_MAX in hv.verify_returned_clip(clip, hv.HandoffExpectation(max_fps=10)).failures
    assert hv.verify_returned_clip(clip, hv.HandoffExpectation(min_fps=12, max_fps=12)).passed


@needs_ffmpeg
def test_audio_presence_tri_state(tmp_path: Path) -> None:
    silent = _clip(tmp_path / "silent.mp4")
    voiced = _clip(tmp_path / "voiced.mp4", audio=True)
    assert hv.CODE_AUDIO_MISSING in hv.verify_returned_clip(
        silent, hv.HandoffExpectation(require_audio=True)).failures
    assert hv.verify_returned_clip(voiced, hv.HandoffExpectation(require_audio=True)).passed
    assert hv.CODE_AUDIO_PRESENT in hv.verify_returned_clip(
        voiced, hv.HandoffExpectation(require_audio=False)).failures
    assert hv.verify_returned_clip(voiced, hv.HandoffExpectation(require_audio=None)).passed
    assert hv.verify_returned_clip(silent, hv.HandoffExpectation()).probe["has_audio"] is False


@needs_ffmpeg
def test_audio_only_file_has_no_video(tmp_path: Path) -> None:
    wav = _wav(tmp_path / "tone.wav")
    rep = hv.verify_returned_clip(wav, hv.HandoffExpectation())
    assert not rep.passed and hv.CODE_NO_VIDEO in rep.failures
    rep = hv.verify_returned_clip(wav, hv.HandoffExpectation(require_video=False, require_audio=True))
    assert rep.passed


def test_missing_directory_and_empty_files(tmp_path: Path) -> None:
    rep = hv.verify_returned_clip(tmp_path / "nope.mp4", hv.HandoffExpectation(shot_id="s"))
    assert rep.failures == (hv.CODE_MISSING,) and rep.shot_id == "s"
    rep = hv.verify_returned_clip(tmp_path, hv.HandoffExpectation())
    assert rep.failures == (hv.CODE_NOT_FILE,)
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    rep = hv.verify_returned_clip(empty, hv.HandoffExpectation())
    assert rep.failures == (hv.CODE_EMPTY,) and rep.probe["size_bytes"] == 0


def test_garbage_file_is_unreadable(tmp_path: Path) -> None:
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video at all" * 10)
    rep = hv.verify_returned_clip(junk, hv.HandoffExpectation())
    assert not rep.passed and hv.CODE_UNREADABLE in rep.failures
    assert str(tmp_path) not in rep.to_json()


@needs_ffmpeg
def test_min_size_bytes(tmp_path: Path) -> None:
    clip = _clip(tmp_path / "a.mp4")
    big = clip.stat().st_size + 1
    rep = hv.verify_returned_clip(clip, hv.HandoffExpectation(min_size_bytes=big))
    assert hv.CODE_TOO_SMALL in rep.failures


def test_probe_timeout_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x" * 32)
    seen: dict = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(hv.subprocess, "run", fake_run)
    rep = hv.verify_returned_clip(clip, hv.HandoffExpectation(probe_timeout_s=2.5))
    assert rep.failures == (hv.CODE_PROBE_TIMEOUT,)
    assert seen["timeout"] == 2.5


def test_missing_ffprobe_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x" * 32)

    def fake_run(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(hv.subprocess, "run", fake_run)
    assert hv.verify_returned_clip(clip, hv.HandoffExpectation()).failures == (hv.CODE_PROBE_TOOL,)


@needs_ffmpeg
def test_single_report_json_is_deterministic_and_portable(tmp_path: Path) -> None:
    clip = _clip(tmp_path / "a.mp4")
    a = hv.verify_returned_clip(clip, hv.HandoffExpectation(shot_id="syn_01")).to_json()
    b = hv.verify_returned_clip(clip, hv.HandoffExpectation(shot_id="syn_01")).to_json()
    assert a == b and a.endswith("\n")
    doc = json.loads(a)
    assert doc["schema"] == hv.REPORT_SCHEMA and doc["read_only"] is True and doc["cost_usd"] == 0.0
    assert str(tmp_path) not in a


@needs_ffmpeg
def test_verification_is_read_only(tmp_path: Path) -> None:
    clip = _clip(tmp_path / "a.mp4")
    before = (clip.read_bytes(), clip.stat().st_mtime_ns, sorted(p.name for p in tmp_path.iterdir()))
    hv.verify_returned_clip(clip, hv.HandoffExpectation(duration_s=9.0))
    after = (clip.read_bytes(), clip.stat().st_mtime_ns, sorted(p.name for p in tmp_path.iterdir()))
    assert before == after


# --------------------------------------------------------------------------- #
# Batch
# --------------------------------------------------------------------------- #
def _contract(shot_id: str, dur: float, w: int = 640, h: int = 360) -> dict:
    return {"shot_id": shot_id, "route": "BlueprintRoute", "duration_s": dur,
            "resolution": {"width": w, "height": h},
            "blueprint": {"control_mode": "image_to_video", "execution_mode": "manual_handoff"}}


@needs_ffmpeg
def test_batch_from_dropbox_ingest_plan(tmp_path: Path) -> None:
    box = tmp_path / "dropbox"
    _clip(box / "gen_syn_01_v1.mp4", 640, 360, 2.0)
    _clip(box / "gen_syn_02_v1.mp4", 320, 240, 3.0)
    plan = dm.match_dropbox_clips(box, [_contract("syn_01", 2.0), _contract("syn_02", 3.0)])
    exps = {
        "syn_01": hv.HandoffExpectation(duration_s=2.0, min_width=640, min_height=360),
        "syn_02": hv.HandoffExpectation(duration_s=3.0, min_width=640, min_height=360),
    }
    rep = hv.verify_dropbox_batch(plan, exps, dropbox=box)
    assert rep.batch and not rep.passed
    by_shot = {r.shot_id: r for r in rep.results}
    assert by_shot["syn_01"].passed
    assert set(by_shot["syn_02"].failures) == {hv.CODE_WIDTH_MIN, hv.CODE_HEIGHT_MIN}
    assert by_shot["syn_02"].clip == "gen_syn_02_v1.mp4"
    doc = json.loads(rep.to_json())
    assert doc["schema"] == hv.BATCH_SCHEMA
    assert doc["counts"] == {"verified": 2, "passed": 1, "failed": 1, "skipped": 0}
    assert str(tmp_path) not in rep.to_json()

    plan_dict = plan.to_dict()
    again = hv.verify_dropbox_batch(plan_dict, list(exps_seq(exps)), dropbox=box)
    assert again.to_json() == rep.to_json()
    actions = hv.verify_dropbox_batch({"ingest_actions": plan_dict["ingest_actions"]}, exps, dropbox=box)
    assert len(actions.results) == 2


def exps_seq(exps: dict) -> list:
    from dataclasses import replace
    return [replace(v, shot_id=k) for k, v in exps.items()]


@needs_ffmpeg
def test_batch_pairs_and_absolute_paths(tmp_path: Path) -> None:
    a = _clip(tmp_path / "a.mp4")
    rep = hv.verify_dropbox_batch([("syn_01", str(a))], [hv.HandoffExpectation(shot_id="syn_01", duration_s=2.0)])
    assert rep.passed and rep.results[0].clip == "a.mp4"
    assert str(tmp_path) not in rep.to_json()


@needs_ffmpeg
def test_batch_skips_non_matched_plan_entries(tmp_path: Path) -> None:
    box = tmp_path / "dropbox"
    _clip(box / "syn_01.mp4")
    _clip(box / "stray_clip.mp4", dur=7.0)
    plan = dm.match_dropbox_clips(box, [_contract("syn_01", 2.0)])
    rep = hv.verify_dropbox_batch(plan.to_dict(), {"syn_01": {"duration_s": 2.0}}, dropbox=box)
    assert rep.passed
    assert [s["clip"] for s in rep.skipped] == ["stray_clip.mp4"]


def test_batch_missing_expectation_and_shot(tmp_path: Path) -> None:
    rep = hv.verify_dropbox_batch(
        [{"shot_id": "syn_09", "clip": "x.mp4"}, {"clip": "y.mp4"}, {"shot_id": "syn_01"}],
        {"syn_01": {}}, dropbox=tmp_path,
    )
    codes = sorted(f for r in rep.results for f in r.failures)
    assert codes == sorted([hv.CODE_NO_EXPECTATION, hv.CODE_NO_SHOT, hv.CODE_NO_CLIP])
    assert not rep.passed


def test_batch_with_no_matches_fails() -> None:
    rep = hv.verify_dropbox_batch([], {})
    assert not rep.passed and rep.failures == (hv.CODE_NOTHING_MATCHED,)


def test_batch_rejects_bad_inputs() -> None:
    with pytest.raises(hv.HandoffVerifyError):
        hv.verify_dropbox_batch("syn_01.mp4", {})
    with pytest.raises(hv.HandoffVerifyError):
        hv.verify_dropbox_batch([], [{"duration_s": 1.0}])
    with pytest.raises(hv.HandoffVerifyError):
        hv.verify_dropbox_batch([], [hv.HandoffExpectation(shot_id="a"), {"shot_id": "a"}])
    with pytest.raises(hv.HandoffVerifyError):
        hv.verify_dropbox_batch([], {"a": {"shot_id": "b"}})
    with pytest.raises(hv.HandoffVerifyError):
        hv.verify_dropbox_batch([], 42)
