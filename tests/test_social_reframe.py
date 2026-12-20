"""Offline tests for post/social_reframe.py (Wave 5 Slice 4).

All media is synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from animepipe.post import social_reframe
from animepipe.post.social_reframe import (
    PRESET_SPECS,
    AspectPreset,
    CropRect,
    ReframeConfig,
    ReframeError,
    ReframeResult,
    build_reframe_args,
    build_reframe_filter,
    compute_crop_rect,
    probe_video_size,
    reframe_clip,
)
from tests.private_term_hashes import contains_private_term

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None or FFPROBE is None, reason="ffmpeg/ffprobe not installed")

ALL_PRESETS = ("16:9", "9:16", "1:1", "4:5")


def _make_clip(path: Path, size: str = "1280x720", *, audio: bool = False, seconds: float = 1.0) -> Path:
    assert FFMPEG is not None
    cmd = [FFMPEG, "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
           f"testsrc2=s={size}:r=24:d={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "1", str(path)]
    proc = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    return path


def _streams(path: Path) -> list[dict]:
    assert FFPROBE is not None
    proc = subprocess.run(
        [FFPROBE, "-v", "error", "-show_streams", "-of", "json", str(path)],
        capture_output=True, timeout=60, check=False,
    )
    assert proc.returncode == 0
    return json.loads(proc.stdout.decode("utf-8"))["streams"]


# --------------------------------------------------------------------------- public surface


def test_required_exports() -> None:
    for name in (
        "AspectPreset", "ReframeConfig", "ReframeResult", "PRESET_SPECS",
        "compute_crop_rect", "reframe_clip",
    ):
        assert name in social_reframe.__all__
        assert hasattr(social_reframe, name)
    assert len(set(social_reframe.__all__)) == len(social_reframe.__all__)
    assert issubclass(ReframeError, RuntimeError)


def test_preset_specs_locked() -> None:
    assert {p.value for p in PRESET_SPECS} == set(ALL_PRESETS)
    expected = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)}
    for key, (w, h) in expected.items():
        spec = PRESET_SPECS[AspectPreset(key)]
        assert (spec.out_width, spec.out_height) == (w, h)
        assert spec.out_width % 2 == 0 and spec.out_height % 2 == 0
        assert spec.out_width * spec.ratio_h == spec.out_height * spec.ratio_w
    with pytest.raises(TypeError):
        PRESET_SPECS[AspectPreset.SQUARE_1_1] = None


def test_sources_are_clean() -> None:
    module_src = Path(social_reframe.__file__).read_text(encoding="utf-8")
    test_src = Path(__file__).read_text(encoding="utf-8")
    for text in (module_src, test_src):
        assert not contains_private_term(text)
        low = text.lower()
        for retired in ("ani" "mpipe", "shot" "manifest", "sheet" "manifest"):
            assert retired not in low
        assert "ig" "s" not in {w for w in low.replace("_", " ").split()}
        for banned in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert banned not in low
    assert "/" "workspace/" not in module_src
    assert "/" "home/box" not in module_src
    tree = ast.parse(module_src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for bad in ("requests", "httpx", "aiohttp", "urllib", "urllib.request", "http.client", "socket"):
        assert bad not in imported


def test_every_subprocess_call_has_timeout() -> None:
    tree = ast.parse(Path(social_reframe.__file__).read_text(encoding="utf-8"))
    seen = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("run", "wait", "communicate", "check_output", "call"):
                seen += 1
                kw = [k for k in node.keywords if k.arg == "timeout"]
                assert kw, ast.dump(node)
                assert not (isinstance(kw[0].value, ast.Constant) and kw[0].value.value is None)
    assert seen >= 1


# --------------------------------------------------------------------------- crop math


@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        ("16:9", (0, 0, 1280, 720)),
        ("9:16", (438, 0, 404, 720)),
        ("1:1", (280, 0, 720, 720)),
        ("4:5", (352, 0, 576, 720)),
    ],
)
def test_center_crop_landscape_source(preset: str, expected: tuple[int, int, int, int]) -> None:
    rect = compute_crop_rect(1280, 720, preset)
    assert (rect.x, rect.y, rect.width, rect.height) == expected


@pytest.mark.parametrize("preset", ALL_PRESETS)
@pytest.mark.parametrize("size", [(1920, 1080), (1080, 1920), (721, 405), (640, 641), (333, 999), (100, 100)])
def test_crop_is_even_inside_source_and_near_ratio(preset: str, size: tuple[int, int]) -> None:
    w, h = size
    for fx, fy in ((0.0, 0.0), (0.5, 0.5), (1.0, 1.0), (0.3, 0.8)):
        r = compute_crop_rect(w, h, preset, fx, fy)
        assert all(v % 2 == 0 for v in (r.x, r.y, r.width, r.height))
        assert r.x >= 0 and r.y >= 0
        assert r.x + r.width <= w and r.y + r.height <= h
        spec = PRESET_SPECS[AspectPreset(preset)]
        # Even flooring may shrink one side by at most 2 px.
        assert abs(r.width * spec.ratio_h - r.height * spec.ratio_w) <= 2 * max(spec.ratio_w, spec.ratio_h)


def test_preset_enum_and_string_agree() -> None:
    assert compute_crop_rect(1920, 1080, AspectPreset.SQUARE_1_1) == compute_crop_rect(1920, 1080, "1:1")
    assert compute_crop_rect(1920, 1080, " 1:1 ") == compute_crop_rect(1920, 1080, "1:1")


def test_focus_moves_crop_and_is_clamped() -> None:
    left = compute_crop_rect(1920, 1080, "9:16", focus_x=0.0)
    right = compute_crop_rect(1920, 1080, "9:16", focus_x=1.0)
    mid = compute_crop_rect(1920, 1080, "9:16", focus_x=0.5)
    assert left.x == 0
    assert right.x + right.width == 1920
    assert left.x < mid.x < right.x
    assert compute_crop_rect(1920, 1080, "9:16", focus_x=-5.0) == left
    assert compute_crop_rect(1920, 1080, "9:16", focus_x=7.0) == right
    top = compute_crop_rect(1080, 1920, "16:9", focus_y=0.0)
    bottom = compute_crop_rect(1080, 1920, "16:9", focus_y=1.0)
    assert top.y == 0
    assert bottom.y + bottom.height == 1920
    assert compute_crop_rect(1080, 1920, "16:9", focus_y=-1) == top
    assert compute_crop_rect(1080, 1920, "16:9", focus_y=2) == bottom


def test_focus_tracks_point_when_unclamped_by_edges() -> None:
    r = compute_crop_rect(1920, 1080, "1:1", focus_x=0.25)
    # 0.25 would put the center at x=480, left of the leftmost possible center (540).
    assert r.x == 0
    r = compute_crop_rect(1920, 1080, "1:1", focus_x=0.4)
    center = r.x + r.width / 2
    assert abs(center - 0.4 * 1920) <= 1


def test_crop_rect_helpers() -> None:
    r = CropRect(2, 4, 100, 50)
    assert r.to_ffmpeg() == "crop=100:50:2:4"
    assert r.to_dict() == {"x": 2, "y": 4, "width": 100, "height": 50}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"src_w": 1, "src_h": 100},
        {"src_w": 100, "src_h": 0},
        {"src_w": 100.0, "src_h": 100},
        {"src_w": True, "src_h": 100},
        {"src_w": 100, "src_h": 100, "preset": "3:2"},
        {"src_w": 100, "src_h": 100, "preset": 5},
        {"src_w": 100, "src_h": 100, "focus_x": float("nan")},
        {"src_w": 100, "src_h": 100, "focus_y": float("inf")},
        {"src_w": 100, "src_h": 100, "focus_x": "0.5"},
        {"src_w": 100, "src_h": 100, "focus_y": True},
    ],
)
def test_compute_crop_rect_rejects_invalid(kwargs: dict) -> None:
    args = {"src_w": 100, "src_h": 100, "preset": "1:1", **kwargs}
    with pytest.raises(ReframeError):
        compute_crop_rect(**args)


# --------------------------------------------------------------------------- args


def test_build_args_deterministic_flags() -> None:
    crop = compute_crop_rect(1280, 720, "9:16")
    args = build_reframe_args("in.mp4", "out.mp4", ReframeConfig(preset="9:16"), crop, 1080, 1920)
    assert args == build_reframe_args("in.mp4", "out.mp4", ReframeConfig(preset="9:16"), crop, 1080, 1920)
    assert args[0] == "ffmpeg"
    assert args[args.index("-pix_fmt") + 1] == "yuv420p"
    assert args[args.index("-movflags") + 1] == "+faststart"
    assert args[args.index("-vf") + 1] == build_reframe_filter(crop, 1080, 1920)
    assert "-y" in args and "-threads" in args
    assert args[-1] == "out.mp4"


def test_build_args_overwrite_and_audio_flags() -> None:
    crop = compute_crop_rect(1280, 720, "1:1")
    args = build_reframe_args("in.mp4", "out.mp4", {"preset": "1:1", "overwrite": False, "keep_audio": False},
                              crop, 1080, 1080)
    assert "-n" in args and "-y" not in args
    assert "-an" in args and "0:a:0?" not in args


@pytest.mark.parametrize(
    "config",
    [
        ReframeConfig(crf=52),
        ReframeConfig(crf=-1),
        ReframeConfig(timeout_s=0),
        ReframeConfig(timeout_s=float("nan")),
        ReframeConfig(probe_timeout_s=-3),
        ReframeConfig(out_width=1080),
        ReframeConfig(out_width=1081, out_height=1921),
        ReframeConfig(overwrite="yes"),
        ReframeConfig(encoder_preset="bad preset"),
        ReframeConfig(preset="2:3"),
        {"unknown_field": 1},
        "9:16",
    ],
)
def test_invalid_config_rejected(config: object) -> None:
    crop = CropRect(0, 0, 100, 100)
    with pytest.raises(ReframeError):
        build_reframe_args("in.mp4", "out.mp4", config, crop, 100, 100)


# --------------------------------------------------------------------------- ffmpeg


@needs_ffmpeg
@pytest.mark.parametrize(
    ("preset", "size"),
    [("16:9", (1920, 1080)), ("9:16", (1080, 1920)), ("1:1", (1080, 1080)), ("4:5", (1080, 1350))],
)
def test_reframe_outputs_preset_size(tmp_path: Path, preset: str, size: tuple[int, int]) -> None:
    src = _make_clip(tmp_path / "src.mp4", audio=True)
    dst = tmp_path / f"out_{preset.replace(':', 'x')}.mp4"
    result = reframe_clip(src, dst, ReframeConfig(preset=preset))
    assert isinstance(result, ReframeResult)
    assert (result.out_width, result.out_height) == size
    assert (result.src_width, result.src_height) == (1280, 720)
    streams = _streams(dst)
    video = [s for s in streams if s["codec_type"] == "video"][0]
    assert (video["width"], video["height"]) == size
    assert video["pix_fmt"] == "yuv420p"
    assert video.get("sample_aspect_ratio", "1:1") == "1:1"
    assert any(s["codec_type"] == "audio" for s in streams)
    assert result.size_bytes == dst.stat().st_size
    assert len(result.sha256) == 64
    assert result.preset == preset
    assert result.to_dict()["crop"] == result.crop.to_dict()


@needs_ffmpeg
def test_reframe_is_deterministic(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "src.mp4")
    a = reframe_clip(src, tmp_path / "a.mp4", {"preset": "4:5", "focus_x": 0.3})
    b = reframe_clip(src, tmp_path / "b.mp4", {"preset": "4:5", "focus_x": 0.3})
    assert a.sha256 == b.sha256
    assert (tmp_path / "a.mp4").read_bytes() == (tmp_path / "b.mp4").read_bytes()


@needs_ffmpeg
def test_faststart_puts_moov_before_mdat(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "src.mp4")
    dst = tmp_path / "fast.mp4"
    reframe_clip(src, dst, ReframeConfig(preset="1:1"))
    data = dst.read_bytes()
    assert 0 < data.find(b"moov") < data.find(b"mdat")


@needs_ffmpeg
def test_focus_changes_picture(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "src.mp4")
    left = reframe_clip(src, tmp_path / "l.mp4", ReframeConfig(preset="9:16", focus_x=0.0))
    right = reframe_clip(src, tmp_path / "r.mp4", ReframeConfig(preset="9:16", focus_x=1.0))
    assert left.crop.x == 0 and right.crop.x > 0
    assert left.sha256 != right.sha256


@needs_ffmpeg
def test_custom_output_size_and_no_upscale(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "src.mp4", size="640x360")
    small = reframe_clip(src, tmp_path / "small.mp4", ReframeConfig(preset="1:1", out_width=360, out_height=360))
    assert (small.out_width, small.out_height) == (360, 360)
    capped = reframe_clip(src, tmp_path / "cap.mp4", ReframeConfig(preset="9:16", allow_upscale=False))
    assert (capped.crop.width, capped.crop.height) == (202, 360)
    assert (capped.out_width, capped.out_height) == (198, 352)
    assert capped.out_width * 16 == capped.out_height * 9
    assert capped.out_width <= capped.crop.width and capped.out_height <= capped.crop.height
    assert capped.out_width % 2 == 0 and capped.out_height % 2 == 0
    video = [s for s in _streams(tmp_path / "cap.mp4") if s["codec_type"] == "video"][0]
    assert (video["width"], video["height"]) == (capped.out_width, capped.out_height)
    with pytest.raises(ReframeError):
        reframe_clip(src, tmp_path / "bad.mp4", ReframeConfig(preset="1:1", out_width=360, out_height=640))


@needs_ffmpeg
def test_portrait_source(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "p.mp4", size="720x1280")
    result = reframe_clip(src, tmp_path / "wide.mp4", ReframeConfig(preset="16:9"))
    assert result.crop.width == 720
    assert result.crop.height == 404
    assert probe_video_size(tmp_path / "wide.mp4") == (1920, 1080)


@needs_ffmpeg
def test_drop_audio(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "src.mp4", audio=True)
    reframe_clip(src, tmp_path / "silent.mp4", ReframeConfig(preset="1:1", keep_audio=False))
    assert not any(s["codec_type"] == "audio" for s in _streams(tmp_path / "silent.mp4"))


@needs_ffmpeg
def test_overwrite_rules_and_same_path(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "src.mp4")
    dst = tmp_path / "dst.mp4"
    reframe_clip(src, dst, ReframeConfig(preset="1:1"))
    with pytest.raises(ReframeError):
        reframe_clip(src, dst, ReframeConfig(preset="1:1", overwrite=False))
    reframe_clip(src, dst, ReframeConfig(preset="4:5"))
    with pytest.raises(ReframeError):
        reframe_clip(src, src, ReframeConfig(preset="1:1"))


@needs_ffmpeg
def test_missing_source_and_bad_media(tmp_path: Path) -> None:
    with pytest.raises(ReframeError):
        reframe_clip(tmp_path / "nope.mp4", tmp_path / "o.mp4", ReframeConfig())
    junk = tmp_path / "junk.mp4"
    junk.write_text("not a video", encoding="utf-8")
    with pytest.raises(ReframeError):
        reframe_clip(junk, tmp_path / "o2.mp4", ReframeConfig())
    assert not (tmp_path / "o2.mp4").exists()
    with pytest.raises(ReframeError):
        reframe_clip(junk, tmp_path / "missing_dir" / "o.mp4", ReframeConfig())


@needs_ffmpeg
def test_timeout_is_enforced(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "src.mp4", seconds=2.0)
    with pytest.raises(ReframeError):
        reframe_clip(src, tmp_path / "t.mp4", ReframeConfig(preset="1:1", timeout_s=0.000001))


def test_slice_left_no_bytecode() -> None:
    root = Path(social_reframe.__file__).resolve().parents[2]
    mine = list((root / "animepipe" / "post").glob("__pycache__/social_reframe.*"))
    mine += list((root / "tests").glob("__pycache__/test_social_reframe.*"))
    assert mine == []
