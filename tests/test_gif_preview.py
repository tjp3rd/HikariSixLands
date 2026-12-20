"""Tests for post/gif_preview.py (deterministic GIF and animated WebP previews).

Media tests render small synthetic clips with FFmpeg lavfi sources in tmp_path.
Offline and deterministic: no network and no external media.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, cast

import pytest
from PIL import Image

from animepipe.post import gif_preview
from animepipe.post.gif_preview import (
    PreviewError,
    PreviewResult,
    PreviewSpec,
    build_preview_args,
    render_gif_preview,
    render_webp_preview,
)
from tests.private_term_hashes import contains_private_term

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not available")

RENDERERS = {"gif": (render_gif_preview, ".gif"), "webp": (render_webp_preview, ".webp")}


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg not available")
    folder = tmp_path_factory.mktemp("gif_preview_src")
    clip = folder / "src.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24",
            "-t", "2", "-pix_fmt", "yuv420p", str(clip),
        ],
        timeout=120,
        check=True,
    )
    return clip


def run_tool(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", *args],
        cwd=cwd,
        timeout=300,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


# --------------------------------------------------------------------------- exports and hygiene


def test_required_exports() -> None:
    for name in ("PreviewSpec", "PreviewResult", "render_gif_preview", "render_webp_preview"):
        assert name in gif_preview.__all__
        assert hasattr(gif_preview, name)
    for name in gif_preview.__all__:
        assert hasattr(gif_preview, name)
    assert issubclass(PreviewError, ValueError)


def test_module_source_is_clean() -> None:
    source = Path(gif_preview.__file__).read_text(encoding="utf-8")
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


def test_subprocess_calls_have_timeout_and_watchdog_is_cancelled() -> None:
    tree = ast.parse(Path(gif_preview.__file__).read_text(encoding="utf-8"))
    calls = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("run", "wait", "communicate"):
                calls += 1
                kw = {k.arg: k.value for k in node.keywords}
                assert "timeout" in kw
                assert not (isinstance(kw["timeout"], ast.Constant) and kw["timeout"].value is None)
    assert calls >= 1
    popens = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "Popen"
    ]
    assert popens
    timers = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "Timer"
    ]
    assert timers
    guarded = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and node.finalbody:
            for stmt in node.finalbody:
                for inner in ast.walk(stmt):
                    if (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Attribute)
                        and inner.func.attr == "cancel"
                    ):
                        guarded = True
    assert guarded


def test_watchdog_kills_hung_process(monkeypatch: pytest.MonkeyPatch) -> None:
    real_popen = subprocess.Popen
    started: list[subprocess.Popen[bytes]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        proc = real_popen([sys.executable, "-B", "-c", "import time; time.sleep(30)"], **kwargs)
        started.append(proc)
        return proc

    monkeypatch.setattr(gif_preview.subprocess, "Popen", fake_popen)
    before = threading.active_count()
    with pytest.raises(PreviewError, match="timed out"):
        gif_preview._run(["ffmpeg"], 0.5)
    assert started and started[0].poll() is not None
    assert threading.active_count() <= before


def test_run_rejects_bad_timeout() -> None:
    for bad in (0, -1, None, "5", True):
        with pytest.raises(PreviewError):
            gif_preview._run(["ffmpeg"], cast(float, bad))


# --------------------------------------------------------------------------- spec


def test_spec_defaults_and_pathlike(tmp_path: Path) -> None:
    spec = PreviewSpec(source_path=cast(Any, tmp_path / "a.mp4"))
    assert spec.source_path == str(tmp_path / "a.mp4")
    assert spec.fps == 12.0
    assert spec.loop == 0
    assert spec.dither == "bayer"
    assert spec.allow_paid is False
    assert isinstance(PreviewSpec("a.mp4", start_s=1).start_s, float)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"source_path": ""},
        {"source_path": 5},
        {"start_s": -0.1},
        {"start_s": "0"},
        {"start_s": float("nan")},
        {"duration_s": 0},
        {"duration_s": -1},
        {"duration_s": True},
        {"fps": 0.5},
        {"fps": 61},
        {"fps": "12"},
        {"width": 1},
        {"width": 161},
        {"width": 160.0},
        {"height": True},
        {"height": 9000},
        {"max_colors": 1},
        {"max_colors": 257},
        {"max_colors": 64.0},
        {"dither": "floyd_steinberg"},
        {"dither": 1},
        {"bayer_scale": -1},
        {"bayer_scale": 6},
        {"quality": -1},
        {"quality": 101},
        {"loop": -2},
        {"loop": 65536},
        {"loop": 1.5},
        {"allow_paid": True},
        {"allow_paid": "no"},
    ],
)
def test_spec_rejects_bad_values(kwargs: dict[str, Any]) -> None:
    base: dict[str, Any] = {"source_path": "clip.mp4"}
    base.update(kwargs)
    with pytest.raises(PreviewError):
        PreviewSpec(**base)


def test_spec_is_frozen() -> None:
    spec = PreviewSpec("clip.mp4")
    with pytest.raises(AttributeError):
        setattr(spec, "fps", 5.0)


# --------------------------------------------------------------------------- args


def test_gif_args_use_palette_and_deterministic_flags() -> None:
    cmd = build_preview_args(PreviewSpec("clip.mp4", width=160, max_colors=64), "out.gif", "gif")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "palettegen=max_colors=64:stats_mode=diff" in graph
    assert "paletteuse=dither=bayer:bayer_scale=3" in graph
    assert "scale=160:-2:flags=lanczos" in graph
    assert "-bitexact" in cmd and "+bitexact" in cmd
    assert cmd[cmd.index("-threads") + 1] == "1"
    assert cmd[-3:] == ["-f", "gif", "out.gif"]
    assert cmd[cmd.index("-loop") + 1] == "0"


def test_gif_args_no_dither() -> None:
    cmd = build_preview_args(PreviewSpec("clip.mp4", dither="none"), "out.gif", "gif")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "paletteuse=dither=none[gp_o]" in graph


def test_webp_args() -> None:
    cmd = build_preview_args(PreviewSpec("clip.mp4", height=120, quality=60, loop=-1), "out.webp", "webp")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "scale=-2:120" in graph
    assert "libwebp_anim" in cmd
    assert cmd[cmd.index("-quality") + 1] == "60"
    assert cmd[cmd.index("-loop") + 1] == "-1"
    assert cmd[-3:] == ["-f", "webp", "out.webp"]


def test_args_trim_window() -> None:
    cmd = build_preview_args(PreviewSpec("clip.mp4", start_s=0.5, duration_s=1.0), "o.gif", "gif")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "trim=start=0.500000:end=1.500000" in graph


def test_args_reject_bad_inputs() -> None:
    with pytest.raises(PreviewError):
        build_preview_args(cast(Any, {"source_path": "a"}), "o.gif", "gif")
    with pytest.raises(PreviewError):
        build_preview_args(PreviewSpec("a.mp4"), "o.mp4", "mp4")


# --------------------------------------------------------------------------- rendering


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["gif", "webp"])
def test_render_defaults(source: Path, tmp_path: Path, fmt: str) -> None:
    render, suffix = RENDERERS[fmt]
    out = tmp_path / f"preview{suffix}"
    result = render(PreviewSpec(str(source)), out)
    assert isinstance(result, PreviewResult)
    assert out.is_file()
    assert result.format == fmt
    assert result.output_path == str(out)
    assert (result.width, result.height) == (320, 240)
    assert result.frame_count == 24
    assert result.duration_s == pytest.approx(2.0)
    assert result.loop == 0
    assert result.size_bytes == out.stat().st_size
    assert result.sha256 == hashlib.sha256(out.read_bytes()).hexdigest()
    assert result.ffmpeg_cmd[-1] == str(out)
    with Image.open(out) as image:
        assert image.format == fmt.upper()
        assert image.n_frames == 24
    assert not list(tmp_path.glob(".*"))


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["gif", "webp"])
def test_render_is_deterministic(source: Path, tmp_path: Path, fmt: str) -> None:
    render, suffix = RENDERERS[fmt]
    spec = PreviewSpec(str(source), width=160, fps=10, start_s=0.25, duration_s=1.0)
    a = render(spec, tmp_path / f"a{suffix}")
    b = render(spec, tmp_path / f"b{suffix}")
    assert a.sha256 == b.sha256
    assert a.frame_count == 10


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["gif", "webp"])
def test_render_scaling(source: Path, tmp_path: Path, fmt: str) -> None:
    render, suffix = RENDERERS[fmt]
    r1 = render(PreviewSpec(str(source), width=160), tmp_path / f"w{suffix}")
    assert (r1.width, r1.height) == (160, 120)
    r2 = render(PreviewSpec(str(source), height=60), tmp_path / f"h{suffix}")
    assert (r2.width, r2.height) == (80, 60)
    r3 = render(PreviewSpec(str(source), width=100, height=100), tmp_path / f"b{suffix}")
    assert (r3.width, r3.height) == (100, 100)


@needs_ffmpeg
def test_gif_palette_and_loop_options(source: Path, tmp_path: Path) -> None:
    once = render_gif_preview(PreviewSpec(str(source), width=160, loop=-1, dither="none"), tmp_path / "n.gif")
    assert once.loop == -1
    twice = render_gif_preview(PreviewSpec(str(source), width=160, loop=3, max_colors=16), tmp_path / "t.gif")
    assert twice.loop == 3


@needs_ffmpeg
def test_webp_loop_option(source: Path, tmp_path: Path) -> None:
    result = render_webp_preview(PreviewSpec(str(source), width=160, loop=2), tmp_path / "l.webp")
    assert result.loop == 2


@needs_ffmpeg
def test_relative_paths_in_cwd(source: Path, tmp_path: Path) -> None:
    shutil.copy(source, tmp_path / "clip.mp4")
    code = (
        "import json;from animepipe.post.gif_preview import PreviewSpec, render_webp_preview;"
        "r=render_webp_preview(PreviewSpec('clip.mp4', width=160),'out/../prev.webp');"
        "print(json.dumps(r.to_dict()))"
    )
    (tmp_path / "out").mkdir()
    proc = run_tool(["-c", code], tmp_path)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["source_path"] == "clip.mp4"
    assert data["output_path"] == "out/../prev.webp"
    assert not any(str(p).startswith("/") for p in data["ffmpeg_cmd"])
    assert (tmp_path / "prev.webp").is_file()


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["gif", "webp"])
def test_overwrite_false_keeps_existing(source: Path, tmp_path: Path, fmt: str) -> None:
    render, suffix = RENDERERS[fmt]
    out = tmp_path / f"keep{suffix}"
    render(PreviewSpec(str(source), width=80), out)
    before = out.read_bytes()
    with pytest.raises(PreviewError, match="overwrite"):
        render(PreviewSpec(str(source), width=160), out, overwrite=False)
    assert out.read_bytes() == before
    render(PreviewSpec(str(source), width=160), out)
    assert out.read_bytes() != before


@needs_ffmpeg
def test_rejects_wrong_suffix(source: Path, tmp_path: Path) -> None:
    with pytest.raises(PreviewError, match=".gif"):
        render_gif_preview(PreviewSpec(str(source)), tmp_path / "x.webp")
    with pytest.raises(PreviewError, match=".webp"):
        render_webp_preview(PreviewSpec(str(source)), tmp_path / "x.gif")


@needs_ffmpeg
def test_missing_source(tmp_path: Path) -> None:
    with pytest.raises(PreviewError, match="not found"):
        render_gif_preview(PreviewSpec(str(tmp_path / "nope.mp4")), tmp_path / "x.gif")


@needs_ffmpeg
def test_missing_output_dir(source: Path, tmp_path: Path) -> None:
    with pytest.raises(PreviewError, match="directory"):
        render_gif_preview(PreviewSpec(str(source)), tmp_path / "missing" / "x.gif")


@needs_ffmpeg
def test_output_equals_source(source: Path, tmp_path: Path) -> None:
    same = tmp_path / "same.gif"
    shutil.copy(source, same)
    with pytest.raises(PreviewError, match="differ"):
        render_gif_preview(PreviewSpec(str(same)), same)
    assert same.read_bytes() == source.read_bytes()


@needs_ffmpeg
def test_start_past_end(source: Path, tmp_path: Path) -> None:
    with pytest.raises(PreviewError, match="start_s"):
        render_gif_preview(PreviewSpec(str(source), start_s=5.0), tmp_path / "x.gif")
    assert not (tmp_path / "x.gif").exists()


@needs_ffmpeg
def test_audio_only_source(tmp_path: Path) -> None:
    audio = tmp_path / "a.wav"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=1", str(audio)],
        timeout=60,
        check=True,
    )
    with pytest.raises(PreviewError):
        render_webp_preview(PreviewSpec(str(audio)), tmp_path / "x.webp")


@needs_ffmpeg
def test_corrupt_source_leaves_no_temp_files(tmp_path: Path) -> None:
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(PreviewError):
        render_gif_preview(PreviewSpec(str(bad)), tmp_path / "x.gif")
    assert not (tmp_path / "x.gif").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bad.mp4"]


def test_render_rejects_bad_spec_and_options(tmp_path: Path) -> None:
    with pytest.raises(PreviewError):
        render_gif_preview(cast(Any, "clip.mp4"), tmp_path / "x.gif")
    for kw in ({"timeout_s": 0}, {"timeout_s": None}, {"probe_timeout_s": -1}, {"overwrite": "yes"}):
        with pytest.raises(PreviewError):
            render_webp_preview(PreviewSpec("clip.mp4"), tmp_path / "x.webp", **cast(Any, kw))
