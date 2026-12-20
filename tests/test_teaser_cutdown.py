"""Tests for post/teaser_cutdown.py (deterministic 15/30/60 s teaser cutdown builder).

Media tests render small synthetic clips with FFmpeg lavfi sources in tmp_path.
Offline and deterministic: no network and no external media.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from animepipe.post import teaser_cutdown
from animepipe.post.teaser_cutdown import (
    CUTDOWN_FPS,
    TARGET_DURATIONS_S,
    CutdownError,
    CutdownResult,
    CutdownSegment,
    CutdownSpec,
    build_cutdown_args,
    build_teaser_cutdown,
    plan_cutdown_segments,
)
from tests.private_term_hashes import contains_private_term

FPS = CUTDOWN_FPS
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not available")


def shots(n: int, dur: float = 4.0, prefix: str = "clip") -> list[dict[str, Any]]:
    return [{"shot_id": f"s{i:02d}", "path": f"{prefix}{i:02d}.mp4", "duration_s": dur} for i in range(n)]


def frames(segments: tuple[CutdownSegment, ...]) -> int:
    return sum(s.frame_count for s in segments)


# --------------------------------------------------------------------------- exports and hygiene


def test_required_exports() -> None:
    for name in (
        "CutdownSpec",
        "CutdownSegment",
        "CutdownResult",
        "plan_cutdown_segments",
        "build_teaser_cutdown",
    ):
        assert name in teaser_cutdown.__all__
        assert hasattr(teaser_cutdown, name)
    assert TARGET_DURATIONS_S == (15.0, 30.0, 60.0)
    assert issubclass(CutdownError, ValueError)


def test_module_source_is_clean() -> None:
    source = Path(teaser_cutdown.__file__).read_text(encoding="utf-8")
    test_source = Path(__file__).read_text(encoding="utf-8")
    for text in (source, test_source):
        assert ("/work" "space/") not in text
        assert ("/home/" "box/") not in text
        for banned in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert banned.lower() not in text.lower()
        for retired in ("anim" "pipe", "Shot" "Manifest", "Sheet" "Manifest", "I" "GS"):
            if retired == "anim" "pipe":
                assert retired not in text.replace("animepipe", "")
            else:
                assert retired not in text
        assert not contains_private_term(text)
    for net in ("urllib", "http.client", "requests", "httpx", "socket", "aiohttp"):
        assert net not in source


def test_every_subprocess_call_has_timeout() -> None:
    tree = ast.parse(Path(teaser_cutdown.__file__).read_text(encoding="utf-8"))
    calls = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("run", "wait", "communicate") and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "subprocess":
                    calls += 1
                    kw = {k.arg: k.value for k in node.keywords}
                    assert "timeout" in kw
                    assert not (isinstance(kw["timeout"], ast.Constant) and kw["timeout"].value is None)
    assert calls >= 1


# --------------------------------------------------------------------------- planning


@pytest.mark.parametrize("target", [15, 30, 60, 15.0, 30.0, 60.0])
def test_plan_hits_target_exactly(target: float) -> None:
    segs = plan_cutdown_segments(shots(20, 5.0), target)
    assert frames(segs) == int(round(float(target) * FPS))
    assert sum(s.duration_s for s in segs) == pytest.approx(float(target))


@pytest.mark.parametrize("target", [15.0, 30.0, 60.0])
def test_plan_segments_are_ordered_contiguous_and_within_shots(target: float) -> None:
    src = shots(20, 5.0)
    segs = plan_cutdown_segments(src, target)
    idx = [s.source_index for s in segs]
    assert idx == sorted(idx) and len(set(idx)) == len(idx)
    cursor = 0.0
    for s in segs:
        assert s.timeline_start_s == pytest.approx(cursor)
        assert s.duration_s == pytest.approx(s.frame_count / FPS)
        assert s.source_out_s - s.source_in_s == pytest.approx(s.duration_s)
        assert s.source_out_s <= 5.0 + 1e-9
        assert s.frame_count >= 1
        cursor += s.duration_s
    assert segs[0].source_index == 0
    assert segs[-1].source_index == len(src) - 1


def test_plan_is_deterministic() -> None:
    src = shots(17, 4.5)
    for target in TARGET_DURATIONS_S:
        assert plan_cutdown_segments(src, target) == plan_cutdown_segments(list(src), target)


def test_plan_exact_fit_keeps_every_shot_whole() -> None:
    src = shots(3, 5.0)
    segs = plan_cutdown_segments(src, 15)
    assert [s.shot_id for s in segs] == ["s00", "s01", "s02"]
    assert all(s.frame_count == 5 * FPS for s in segs)


def test_plan_single_long_shot_is_trimmed() -> None:
    segs = plan_cutdown_segments(shots(1, 90.0), 30)
    assert len(segs) == 1
    assert segs[0].frame_count == 30 * FPS


def test_plan_respects_source_in_offset() -> None:
    src = [{"shot_id": "a", "path": "a.mp4", "duration_s": 40.0, "source_in_s": 2.5}]
    (seg,) = plan_cutdown_segments(src, 15)
    assert seg.source_in_s == 2.5
    assert seg.source_out_s == pytest.approx(17.5)


def test_plan_accepts_source_path_key() -> None:
    src = [{"shot_id": "a", "source_path": "a.mp4", "duration_s": 40.0}]
    (seg,) = plan_cutdown_segments(src, 15)
    assert seg.source_path == "a.mp4"


def test_plan_short_chosen_shots_pull_in_more_footage() -> None:
    src = shots(12, 0.25)
    src[5]["duration_s"] = 20.0
    segs = plan_cutdown_segments(src, 15)
    assert frames(segs) == 15 * FPS
    assert any(s.shot_id == "s05" for s in segs)


def test_plan_allocation_caps_at_shot_length() -> None:
    src = shots(6, 1.0)
    src[0]["duration_s"] = 30.0
    segs = plan_cutdown_segments(src, 15)
    assert frames(segs) == 15 * FPS
    for s in segs:
        assert s.duration_s <= src[s.source_index]["duration_s"] + 1e-9


def test_plan_prefers_priority_for_single_pick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(teaser_cutdown.PREFERRED_SEGMENT_S, 15.0, 100.0)
    src = shots(4, 20.0)
    src[2]["priority"] = 5
    (seg,) = plan_cutdown_segments(src, 15)
    assert seg.shot_id == "s02"


def test_plan_custom_fps() -> None:
    segs = plan_cutdown_segments(shots(10, 5.0), 30, fps=30)
    assert frames(segs) == 900


def test_plan_insufficient_footage() -> None:
    with pytest.raises(CutdownError, match="insufficient"):
        plan_cutdown_segments(shots(2, 5.0), 15)


@pytest.mark.parametrize("bad", [0, 10, 14.9, 45, -15, True, "15", None, float("nan"), float("inf")])
def test_plan_rejects_bad_targets(bad: object) -> None:
    with pytest.raises(CutdownError):
        plan_cutdown_segments(shots(20, 5.0), cast(float, bad))


@pytest.mark.parametrize(
    "bad_shots",
    [
        [],
        "abc",
        ["not a dict"],
        [{"path": "a.mp4", "duration_s": 20}],
        [{"shot_id": "", "path": "a.mp4", "duration_s": 20}],
        [{"shot_id": "a", "duration_s": 20}],
        [{"shot_id": "a", "path": "", "duration_s": 20}],
        [{"shot_id": "a", "path": "a.mp4"}],
        [{"shot_id": "a", "path": "a.mp4", "duration_s": 0}],
        [{"shot_id": "a", "path": "a.mp4", "duration_s": -3}],
        [{"shot_id": "a", "path": "a.mp4", "duration_s": True}],
        [{"shot_id": "a", "path": "a.mp4", "duration_s": 0.01}],
        [{"shot_id": "a", "path": "a.mp4", "duration_s": 20, "priority": "x"}],
        [{"shot_id": "a", "path": "a.mp4", "duration_s": 20, "source_in_s": -1}],
        [
            {"shot_id": "a", "path": "a.mp4", "duration_s": 20},
            {"shot_id": "a", "path": "b.mp4", "duration_s": 20},
        ],
    ],
)
def test_plan_rejects_bad_shots(bad_shots: object) -> None:
    with pytest.raises(CutdownError):
        plan_cutdown_segments(cast(Any, bad_shots), 15)


@pytest.mark.parametrize("bad_fps", [0, -24, 300, 24.0, True, "24"])
def test_plan_rejects_bad_fps(bad_fps: object) -> None:
    with pytest.raises(CutdownError):
        plan_cutdown_segments(shots(20, 5.0), 15, fps=cast(int, bad_fps))


# --------------------------------------------------------------------------- spec


def test_spec_defaults_and_copy() -> None:
    src = shots(5, 5.0)
    spec = CutdownSpec(shots=cast(Any, src), target_s=30)
    assert spec.target_s == 30.0
    assert spec.fade_to_black is False
    assert spec.fps == FPS
    assert isinstance(spec.shots, tuple)
    src[0]["duration_s"] = 1.0
    assert spec.shots[0]["duration_s"] == 5.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"target_s": 20},
        {"fade_to_black": "yes"},
        {"fade_s": 0},
        {"fade_s": -1},
        {"fade_to_black": True, "fade_s": 31},
        {"fps": 0},
        {"width": 320},
        {"width": 321, "height": 240},
        {"width": 320, "height": 0},
        {"include_audio": 1},
        {"shots": "abc"},
    ],
)
def test_spec_rejects_bad_options(kwargs: dict[str, Any]) -> None:
    base: dict[str, Any] = {"shots": shots(10, 5.0), "target_s": 30}
    base.update(kwargs)
    with pytest.raises(CutdownError):
        CutdownSpec(**base)


def test_segment_to_dict_is_json_serializable() -> None:
    (seg,) = plan_cutdown_segments(shots(1, 20.0), 15)
    data = json.loads(json.dumps(seg.to_dict()))
    assert data["frame_count"] == 360


# --------------------------------------------------------------------------- ffmpeg args


def test_build_args_concat_and_fade() -> None:
    spec = CutdownSpec(shots=shots(10, 5.0), target_s=15, fade_to_black=True, fade_s=2.0)
    segs = plan_cutdown_segments(spec.shots, spec.target_s)
    cmd = build_cutdown_args(segs, spec, "out.mp4", width=320, height=240, with_audio=True)
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert f"concat=n={len(segs)}:v=1:a=1" in graph
    assert "fade=t=out:st=13.000000:d=2.000000" in graph
    assert "afade=t=out:st=13.000000:d=2.000000" in graph
    assert cmd.count("-i") == len(segs)
    assert "-bitexact" in cmd

    plain = CutdownSpec(shots=shots(10, 5.0), target_s=15)
    cmd2 = build_cutdown_args(segs, plain, "out.mp4", width=320, height=240, with_audio=False, overwrite=False)
    graph2 = cmd2[cmd2.index("-filter_complex") + 1]
    assert "fade=" not in graph2
    assert f"concat=n={len(segs)}:v=1:a=0" in graph2
    assert "-an" in cmd2
    assert "-n" in cmd2


# --------------------------------------------------------------------------- rendering


def make_clip(path: Path, seconds: float, color: str, *, audio: bool = True, size: str = "320x240") -> Path:
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
           "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={FPS}:d={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}", "-c:a", "aac"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-t", str(seconds), str(path)]
    subprocess.run(cmd, check=True, timeout=120, stdin=subprocess.DEVNULL)
    return path


def probe(path: Path) -> dict[str, Any]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-count_frames", "-of", "json", str(path)],
        check=True, timeout=60, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
    )
    return cast(dict[str, Any], json.loads(out.stdout.decode("utf-8")))


def video_frames(path: Path) -> int:
    for s in probe(path)["streams"]:
        if s["codec_type"] == "video":
            return int(s["nb_read_frames"])
    raise AssertionError("no video")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def last_frame_luma(path: Path) -> float:
    out = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-i", str(path),
         "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        check=True, timeout=120, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
    )
    return float(out.stdout[-1])


@pytest.fixture(scope="module")
def clips(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg not available")
    root = tmp_path_factory.mktemp("cutdown_clips")
    colors = ["red", "green", "blue", "yellow", "white", "magenta"]
    out = []
    for i, color in enumerate(colors):
        p = make_clip(root / f"clip{i}.mp4", 6.0, color)
        out.append({"shot_id": f"s{i}", "path": str(p), "duration_s": 6.0})
    return out


@needs_ffmpeg
@pytest.mark.parametrize("target", [15, 30])
def test_render_hits_target_with_audio(clips: list[dict[str, Any]], tmp_path: Path, target: int) -> None:
    dst = tmp_path / f"teaser{target}.mp4"
    result = build_teaser_cutdown(CutdownSpec(shots=cast(Any, clips), target_s=target), dst)
    assert isinstance(result, CutdownResult)
    assert dst.is_file()
    assert video_frames(dst) == target * FPS
    assert result.duration_s == pytest.approx(float(target), abs=1.0 / FPS)
    assert result.has_audio is True
    assert (result.width, result.height) == (320, 240)
    assert frames(result.segments) == target * FPS
    assert result.ffmpeg_cmd[0] == "ffmpeg"
    json.dumps(result.to_dict())


@needs_ffmpeg
def test_render_is_deterministic(clips: list[dict[str, Any]], tmp_path: Path) -> None:
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mp4"
    spec = CutdownSpec(shots=cast(Any, clips), target_s=15)
    ra = build_teaser_cutdown(spec, a)
    rb = build_teaser_cutdown(spec, b)
    assert ra.segments == rb.segments
    assert sha(a) == sha(b)


@needs_ffmpeg
def test_render_fade_to_black(clips: list[dict[str, Any]], tmp_path: Path) -> None:
    plain = tmp_path / "plain.mp4"
    faded = tmp_path / "faded.mp4"
    build_teaser_cutdown(CutdownSpec(shots=cast(Any, clips), target_s=15), plain)
    res = build_teaser_cutdown(
        CutdownSpec(shots=cast(Any, clips), target_s=15, fade_to_black=True, fade_s=1.5), faded
    )
    assert res.fade_to_black is True
    assert video_frames(faded) == 15 * FPS
    assert last_frame_luma(plain) > 40
    assert last_frame_luma(faded) < 20


@needs_ffmpeg
def test_render_resize_and_no_audio(clips: list[dict[str, Any]], tmp_path: Path) -> None:
    dst = tmp_path / "vertical.mp4"
    res = build_teaser_cutdown(
        CutdownSpec(shots=cast(Any, clips), target_s=15, width=180, height=320, include_audio=False), dst
    )
    assert (res.width, res.height) == (180, 320)
    assert res.has_audio is False
    assert video_frames(dst) == 15 * FPS


@needs_ffmpeg
def test_render_mixed_audio_drops_audio(clips: list[dict[str, Any]], tmp_path: Path) -> None:
    silent = make_clip(tmp_path / "silent.mp4", 6.0, "cyan", audio=False)
    # Three shots totalling 18 s: every shot is used, including the silent one.
    src = [dict(clips[0]), {"shot_id": "silent", "path": str(silent), "duration_s": 6.0}, dict(clips[1])]
    dst = tmp_path / "mixed.mp4"
    res = build_teaser_cutdown(CutdownSpec(shots=cast(Any, src), target_s=15), dst)
    assert res.has_audio is False
    assert video_frames(dst) == 15 * FPS


@needs_ffmpeg
def test_render_overwrite_rules(clips: list[dict[str, Any]], tmp_path: Path) -> None:
    dst = tmp_path / "twice.mp4"
    spec = CutdownSpec(shots=cast(Any, clips), target_s=15)
    build_teaser_cutdown(spec, dst)
    build_teaser_cutdown(spec, dst)
    with pytest.raises(CutdownError, match="overwrite"):
        build_teaser_cutdown(spec, dst, overwrite=False)


@needs_ffmpeg
def test_render_rejects_bad_inputs(clips: list[dict[str, Any]], tmp_path: Path) -> None:
    spec = CutdownSpec(shots=cast(Any, clips), target_s=15)
    with pytest.raises(CutdownError):
        build_teaser_cutdown(cast(Any, {"shots": clips}), tmp_path / "x.mp4")
    with pytest.raises(CutdownError, match="mp4"):
        build_teaser_cutdown(spec, tmp_path / "x.mov")
    with pytest.raises(CutdownError, match="not found"):
        build_teaser_cutdown(spec, tmp_path / "missing_dir" / "x.mp4")
    with pytest.raises(CutdownError):
        build_teaser_cutdown(spec, tmp_path / "x.mp4", timeout_s=0)
    missing = [dict(c, path=str(tmp_path / "nope.mp4")) for c in clips]
    with pytest.raises(CutdownError, match="source file not found"):
        build_teaser_cutdown(CutdownSpec(shots=cast(Any, missing), target_s=15), tmp_path / "y.mp4")
    with pytest.raises(CutdownError, match="differ"):
        build_teaser_cutdown(spec, clips[0]["path"])


@needs_ffmpeg
def test_render_passes_timeout_to_subprocess(
    clips: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[object] = []
    real = subprocess.run

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("timeout"))
        return real(*args, **kwargs)

    monkeypatch.setattr(teaser_cutdown.subprocess, "run", spy)
    build_teaser_cutdown(CutdownSpec(shots=cast(Any, clips), target_s=15), tmp_path / "t.mp4", timeout_s=90)
    assert seen and all(isinstance(t, (int, float)) and t > 0 for t in seen)
    assert 90 in seen
