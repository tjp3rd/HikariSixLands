"""Tests for post/caption_burnin.py: safe-area validation, ASS styling, and burn-in.

Offline and deterministic. Media tests generate tiny synthetic clips under
tmp_path with FFmpeg and are skipped when ffmpeg/ffprobe are not installed.
"""

from __future__ import annotations

import ast
import shutil
import subprocess
from pathlib import Path

import pytest

from animepipe.post import caption_burnin as cb
from animepipe.post.caption_burnin import (
    BurnInResult,
    CaptionBurnInError,
    CaptionStyle,
    build_caption_ass,
    burn_in_captions,
    parse_srt,
    validate_caption_safe_area,
)
from animepipe.post.subtitles import DialogueCue

MODULE_PATH = Path(cb.__file__)
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not installed")

SRT = (
    "1\n00:00:00,500 --> 00:00:01,500\nHello <i>world</i>\n\n"
    "2\n00:00:02,000 --> 00:00:02,900\nSecond line\nwith a break {x}\n"
)


def _run(cmd: list[str]) -> None:
    subprocess.run(
        cmd, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=120,
    )


def make_clip(path: Path, size: str = "640x360", duration: float = 3.0, audio: bool = True) -> Path:
    cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "lavfi",
           "-i", f"color=c=0x3060A0:size={size}:rate=24:duration={duration}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}", "-c:a", "aac",
                "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    _run(cmd)
    return path


def probe_streams(path: Path) -> list[str]:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
    )
    return sorted(proc.stdout.decode("utf-8").split())


def frame_rgb(path: Path, t: float) -> bytes:
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-ss", f"{t}", "-i", str(path),
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
    )
    return proc.stdout


def diff_count(a: bytes, b: bytes) -> int:
    assert len(a) == len(b) and len(a) % 3 == 0
    return sum(
        1 for i in range(0, len(a), 3) if max(abs(a[i + k] - b[i + k]) for k in range(3)) > 40
    )


def changed_rows(a: bytes, b: bytes, width: int) -> list[int]:
    rows = []
    stride = width * 3
    for row in range(len(a) // stride):
        if diff_count(a[row * stride : (row + 1) * stride], b[row * stride : (row + 1) * stride]):
            rows.append(row)
    return rows


# --------------------------------------------------------------------------- API / style


def test_public_api_exports_exact_names() -> None:
    assert cb.__all__ == [
        "BurnInResult",
        "CaptionStyle",
        "build_caption_ass",
        "burn_in_captions",
        "validate_caption_safe_area",
    ]
    assert issubclass(CaptionBurnInError, ValueError)
    assert BurnInResult.__dataclass_fields__["engine"].name == "engine"


def test_style_defaults_and_frozen() -> None:
    style = CaptionStyle()
    assert style.position == "bottom" and style.platform == "generic"
    with pytest.raises(AttributeError):
        setattr(style, "font_size", 10)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"font_size": 0},
        {"font_size": True},
        {"font_size": 12.5},
        {"outline": -1},
        {"shadow": float("nan")},
        {"position": "left"},
        {"platform": "unknown"},
        {"primary_color": "red"},
        {"outline_color": "#12345"},
        {"bold": 1},
        {"box": "yes"},
        {"margin_l": -1},
        {"margin_v": 1.5},
        {"max_lines": 0},
        {"font_name": "Bad,Name"},
        {"font_name": ""},
        {"font_path": ""},
    ],
)
def test_style_rejects_invalid_fields(kwargs: dict) -> None:
    with pytest.raises(CaptionBurnInError):
        CaptionStyle(**kwargs)


def test_style_normalizes_numbers_and_font_path(tmp_path: Path) -> None:
    style = CaptionStyle(outline=3, font_path=tmp_path / "f.ttf")
    assert style.outline == 3.0 and isinstance(style.outline, float)
    assert style.font_path == str(tmp_path / "f.ttf")


def test_color_parsing_hex_and_ass() -> None:
    assert cb._parse_color("#FF8000", "c") == (255, 128, 0, 255)
    assert cb._parse_color("#FF800080", "c") == (255, 128, 0, 128)
    assert cb._parse_color("&H000080FF", "c") == (255, 128, 0, 255)
    assert cb._parse_color("&H800000FF&", "c") == (255, 0, 0, 127)
    assert cb._ass_color((255, 128, 0, 255)) == "&H000080FF"


# --------------------------------------------------------------------------- safe area


def test_default_style_is_safe_on_landscape() -> None:
    report = validate_caption_safe_area(CaptionStyle(), 1920, 1080)
    assert report["ok"] is True
    assert report["violations"] == []
    assert report["safe_box"] == [96, 54, 1824, 1026]
    assert report["platform"] == "generic"


def test_small_bottom_margin_violates_safe_area() -> None:
    report = validate_caption_safe_area(CaptionStyle(margin_v=5), 640, 360)
    assert report["ok"] is False
    assert any("bottom" in v for v in report["violations"])


def test_small_side_margins_violate_safe_area() -> None:
    report = validate_caption_safe_area(CaptionStyle(margin_l=10, margin_r=10), 1920, 1080)
    assert report["ok"] is False
    assert any("left" in v for v in report["violations"])
    assert any("right" in v for v in report["violations"])


def test_vertical_platform_needs_larger_bottom_margin() -> None:
    landscape_ok = CaptionStyle(margin_v=120)
    assert validate_caption_safe_area(landscape_ok, 1080, 1920)["ok"] is True
    vertical = CaptionStyle(margin_v=80, platform="vertical")
    report = validate_caption_safe_area(vertical, 1080, 1920)
    assert report["ok"] is False
    raised = CaptionStyle(margin_v=420, platform="vertical", margin_l=80, margin_r=180)
    assert validate_caption_safe_area(raised, 1080, 1920)["ok"] is True


def test_top_position_checks_top_edge() -> None:
    assert validate_caption_safe_area(CaptionStyle(position="top", margin_v=5), 640, 360)["ok"] is False
    assert validate_caption_safe_area(CaptionStyle(position="top", margin_v=60), 640, 360)["ok"] is True


def test_middle_position_is_centered_and_safe() -> None:
    report = validate_caption_safe_area(CaptionStyle(position="middle"), 640, 360)
    assert report["ok"] is True
    y0, y1 = report["caption_box"][1], report["caption_box"][3]
    assert abs((y0 + y1) / 2 - 180) < 0.01


def test_more_lines_need_more_room() -> None:
    assert validate_caption_safe_area(CaptionStyle(position="top", margin_v=60), 640, 360)["ok"]
    many = CaptionStyle(position="top", margin_v=60, max_lines=5)
    assert validate_caption_safe_area(many, 640, 360)["ok"] is False


def test_safe_area_rejects_bad_inputs() -> None:
    with pytest.raises(CaptionBurnInError):
        validate_caption_safe_area(CaptionStyle(), 0, 360)
    with pytest.raises(CaptionBurnInError):
        validate_caption_safe_area(CaptionStyle(), 640, True)
    with pytest.raises(CaptionBurnInError):
        validate_caption_safe_area("style", 640, 360)


# --------------------------------------------------------------------------- SRT parsing


def test_parse_srt_strips_tags_and_reads_times() -> None:
    cues = parse_srt("\ufeff" + SRT.replace("\n", "\r\n"))
    assert [(c.start, c.end, c.text) for c in cues] == [
        (0.5, 1.5, "Hello world"),
        (2.0, 2.9, "Second line\nwith a break {x}"),
    ]


def test_parse_srt_accepts_dot_millis_and_missing_index() -> None:
    cues = parse_srt("00:00:01.250 --> 00:00:02.5\nHi\n")
    assert cues[0].start == 1.25 and cues[0].end == 2.5


def test_parse_srt_skips_empty_text_blocks() -> None:
    assert parse_srt("1\n00:00:00,000 --> 00:00:01,000\n<b></b>\n") == []
    assert parse_srt("") == []


@pytest.mark.parametrize(
    "text",
    [
        "1\nnot a timing line\nhello\n",
        "1\n00:00:02,000 --> 00:00:01,000\nbackwards\n",
        "1\n00:61:00,000 --> 00:00:01,000\nbad minutes\n",
    ],
)
def test_parse_srt_rejects_malformed(text: str) -> None:
    with pytest.raises(CaptionBurnInError):
        parse_srt(text)


# --------------------------------------------------------------------------- ASS


def events(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("Dialogue: ")]


def test_build_ass_header_style_and_events() -> None:
    text = build_caption_ass(parse_srt(SRT), CaptionStyle(), 640, 360)
    assert "PlayResX: 640" in text and "PlayResY: 360" in text
    assert "ScriptType: v4.00+" in text
    style_line = next(line for line in text.splitlines() if line.startswith("Style: "))
    fields = style_line[len("Style: ") :].split(",")
    assert fields[1] == "DejaVu Sans" and fields[2] == "48"
    assert fields[3] == "&H00FFFFFF"
    assert fields[15] == "1"  # BorderStyle outline
    assert fields[18] == "2"  # bottom-center alignment
    assert fields[19:22] == ["120", "120", "80"]
    assert events(text) == [
        "Dialogue: 0,0:00:00.50,0:00:01.50,Default,,0,0,0,,Hello world",
        "Dialogue: 0,0:00:02.00,0:00:02.90,Default,,0,0,0,,Second line\\Nwith a break \\{x\\}",
    ]
    assert text.endswith("\n")


def test_build_ass_is_deterministic() -> None:
    a = build_caption_ass([(0, 1, "x")], CaptionStyle(bold=True, italic=True), 1280, 720)
    b = build_caption_ass([(0, 1, "x")], CaptionStyle(bold=True, italic=True), 1280, 720)
    assert a == b
    style_line = next(line for line in a.splitlines() if line.startswith("Style: "))
    fields = style_line.split(",")
    assert fields[7] == "-1" and fields[8] == "-1"


def test_build_ass_positions_box_and_colors() -> None:
    top = build_caption_ass([], CaptionStyle(position="top", margin_v=60, box=True), 640, 360)
    fields = next(line for line in top.splitlines() if line.startswith("Style: ")).split(",")
    assert fields[15] == "3" and fields[18] == "8"
    mid = build_caption_ass([], CaptionStyle(position="middle", primary_color="#FF0000"), 640, 360)
    fields = next(line for line in mid.splitlines() if line.startswith("Style: ")).split(",")
    assert fields[18] == "5" and fields[21] == "0" and fields[3] == "&H000000FF"
    assert events(mid) == []


def test_build_ass_accepts_mappings_tuples_and_dialogue_cues() -> None:
    style = CaptionStyle()
    expected = events(build_caption_ass([(0.0, 1.0, "hi")], style, 640, 360))
    assert events(build_caption_ass([{"start_sec": 0, "end_sec": 1, "text": "hi"}], style, 640, 360)) == expected
    assert events(build_caption_ass([{"start_s": 0, "end_s": 1, "text": "hi"}], style, 640, 360)) == expected
    assert events(build_caption_ass([{"start": 0, "end": 1, "text": "hi"}], style, 640, 360)) == expected
    assert events(build_caption_ass([DialogueCue(1, 0.0, 1.0, "hi")], style, 640, 360)) == expected


@pytest.mark.parametrize(
    "cues",
    [
        [(1.0, 1.0, "zero length")],
        [(-1.0, 1.0, "negative")],
        [(0.0, 1.0, "   ")],
        [(0.0, 1.0)],
        [(0.0, float("inf"), "inf")],
        [{"text": "no times"}],
        ["just a string"],
        [object()],
        [(0.0, 0.004, "sub-centisecond")],
    ],
)
def test_build_ass_rejects_bad_cues(cues: list) -> None:
    with pytest.raises(CaptionBurnInError):
        build_caption_ass(cues, CaptionStyle(), 640, 360)


def test_build_ass_rejects_unsafe_style_and_bad_size() -> None:
    with pytest.raises(CaptionBurnInError, match="safe area"):
        build_caption_ass([(0, 1, "x")], CaptionStyle(margin_v=0), 640, 360)
    with pytest.raises(CaptionBurnInError):
        build_caption_ass([(0, 1, "x")], CaptionStyle(), -1, 360)
    with pytest.raises(CaptionBurnInError):
        build_caption_ass("abc", CaptionStyle(), 640, 360)


def test_escape_backslash_and_braces() -> None:
    text = build_caption_ass([(0, 1, "a\\b {c}")], CaptionStyle(), 640, 360)
    assert "a\\\u200bb \\{c\\}" in text


def test_filter_option_escaping() -> None:
    assert cb._escape_filter_option("a:b") == "a" + chr(92) * 2 + ":b"
    assert cb._escape_filter_option("x,y") == "x\\,y"


# --------------------------------------------------------------------------- static guardrails


def test_module_has_no_network_imports_or_host_paths() -> None:
    source = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    banned = {"requests", "httpx", "aiohttp", "socket", "urllib.request", "http.client"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not ({alias.name for alias in node.names} & banned)
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "") not in banned
    assert "/" + "workspace" not in source and "/" + "home/box" not in source


def test_every_subprocess_wait_has_timeout_and_watchdog_is_used() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    checked = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            is_run = node.func.attr == "run" and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess"
            if is_run or node.func.attr in ("wait", "communicate"):
                timeouts = [kw for kw in node.keywords if kw.arg == "timeout"]
                assert timeouts, ast.dump(node)
                value = timeouts[0].value
                assert not (isinstance(value, ast.Constant) and value.value is None)
                checked += 1
    assert checked >= 3
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert "threading.Timer(" in source and "finally:\n            watchdog.cancel()" in source


def test_stdout_none_check_is_inside_try() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    found = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            for stmt in node.body:
                for inner in ast.walk(stmt):
                    if isinstance(inner, ast.Compare) and isinstance(inner.left, ast.Attribute):
                        if inner.left.attr == "stdout" and isinstance(inner.ops[0], ast.Is):
                            found = True
    assert found


# --------------------------------------------------------------------------- burn-in


@pytest.fixture
def media(tmp_path: Path) -> dict[str, Path]:
    src = make_clip(tmp_path / "src.mp4")
    srt = tmp_path / "caps.srt"
    srt.write_text(SRT, encoding="utf-8")
    return {"src": src, "srt": srt, "dir": tmp_path}


@needs_ffmpeg
def test_has_ass_filter_returns_bool() -> None:
    assert isinstance(cb.ffmpeg_has_ass_filter(), bool)


ENGINES = ["ass", "pil"]


def engine_available(engine: str) -> bool:
    return engine == "pil" or cb.ffmpeg_has_ass_filter()


@needs_ffmpeg
@pytest.mark.parametrize("engine", ENGINES)
def test_burn_in_changes_caption_frames_only(media: dict[str, Path], engine: str) -> None:
    if not engine_available(engine):
        pytest.skip("libass not available")
    dst = media["dir"] / f"out_{engine}.mp4"
    result = burn_in_captions(media["src"], media["srt"], dst, CaptionStyle(font_size=32), engine=engine)
    assert isinstance(result, BurnInResult)
    assert result.engine == engine
    assert (result.width, result.height, result.cue_count) == (640, 360, 2)
    assert result.has_audio is True and result.fps == pytest.approx(24.0)
    assert result.output_path == str(dst) and dst.is_file()
    assert probe_streams(dst) == ["audio", "video"]
    assert oct(dst.stat().st_mode & 0o777) == "0o644"
    src = media["src"]
    assert diff_count(frame_rgb(src, 0.1), frame_rgb(dst, 0.1)) == 0  # before first cue
    assert diff_count(frame_rgb(src, 1.0), frame_rgb(dst, 1.0)) > 50  # first cue
    assert diff_count(frame_rgb(src, 1.8), frame_rgb(dst, 1.8)) == 0  # gap between cues
    assert diff_count(frame_rgb(src, 2.4), frame_rgb(dst, 2.4)) > 50  # second cue
    rows = changed_rows(frame_rgb(src, 1.0), frame_rgb(dst, 1.0), 640)
    assert rows and min(rows) > 180 and max(rows) <= 360 - 18  # bottom half, inside safe area
    assert not list(media["dir"].glob(".out_*"))


@needs_ffmpeg
def test_auto_engine_matches_libass_availability(media: dict[str, Path]) -> None:
    dst = media["dir"] / "auto.mp4"
    result = burn_in_captions(media["src"], media["srt"], dst, CaptionStyle(font_size=32))
    assert result.engine == ("ass" if cb.ffmpeg_has_ass_filter() else "pil")


@needs_ffmpeg
def test_pil_and_ass_place_captions_similarly(media: dict[str, Path]) -> None:
    if not cb.ffmpeg_has_ass_filter():
        pytest.skip("libass not available")
    style = CaptionStyle(font_size=32)
    a = media["dir"] / "a.mp4"
    b = media["dir"] / "b.mp4"
    burn_in_captions(media["src"], media["srt"], a, style, engine="ass")
    burn_in_captions(media["src"], media["srt"], b, style, engine="pil")
    rows_a = changed_rows(frame_rgb(media["src"], 1.0), frame_rgb(a, 1.0), 640)
    rows_b = changed_rows(frame_rgb(media["src"], 1.0), frame_rgb(b, 1.0), 640)
    assert abs(max(rows_a) - max(rows_b)) <= 12
    assert abs(min(rows_a) - min(rows_b)) <= 12


@needs_ffmpeg
@pytest.mark.parametrize("engine", ENGINES)
def test_top_position_and_silent_vertical_clip(tmp_path: Path, engine: str) -> None:
    if not engine_available(engine):
        pytest.skip("libass not available")
    src = make_clip(tmp_path / "vert.mp4", size="360x640", duration=2.0, audio=False)
    srt = tmp_path / "c.srt"
    srt.write_text("1\n00:00:00,200 --> 00:00:01,800\nTop caption\n", encoding="utf-8")
    style = CaptionStyle(
        platform="vertical", position="top", margin_v=110, margin_l=40, margin_r=70, font_size=28
    )
    dst = tmp_path / "out.mkv"
    result = burn_in_captions(src, srt, dst, style, engine=engine)
    assert (result.width, result.height, result.has_audio) == (360, 640, False)
    assert probe_streams(dst) == ["video"]
    rows = changed_rows(frame_rgb(src, 1.0), frame_rgb(dst, 1.0), 360)
    assert rows and min(rows) >= int(0.12 * 640) - 4 and max(rows) < 200


@needs_ffmpeg
def test_keep_ass_writes_sidecar_for_ass_engine(media: dict[str, Path]) -> None:
    if not cb.ffmpeg_has_ass_filter():
        pytest.skip("libass not available")
    dst = media["dir"] / "kept.mp4"
    result = burn_in_captions(
        media["src"], media["srt"], dst, CaptionStyle(font_size=32), engine="ass", keep_ass=True
    )
    assert result.ass_path == str(dst) + ".ass"
    assert "PlayResX: 640" in Path(result.ass_path).read_text(encoding="utf-8")


@needs_ffmpeg
def test_unsafe_style_fails_before_writing(media: dict[str, Path]) -> None:
    dst = media["dir"] / "never.mp4"
    with pytest.raises(CaptionBurnInError, match="safe area"):
        burn_in_captions(media["src"], media["srt"], dst, CaptionStyle(margin_v=0), engine="pil")
    assert not dst.exists()


@needs_ffmpeg
def test_burn_in_rejects_bad_paths_and_options(media: dict[str, Path]) -> None:
    d = media["dir"]
    style = CaptionStyle()
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(d / "missing.mp4", media["srt"], d / "o.mp4", style)
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], d / "missing.srt", d / "o.mp4", style)
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], media["srt"], media["src"], style)
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], media["srt"], d, style)
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], media["srt"], d / "o.webm", style)
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], media["srt"], d / "nodir" / "o.mp4", style)
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], media["srt"], d / "o.mp4", style, engine="gpu")
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], media["srt"], d / "o.mp4", style, timeout_s=0)
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], media["srt"], d / "o.mp4", style, timeout_s=None)
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(media["src"], media["srt"], d / "o.mp4", "style")
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(b"bytes", media["srt"], d / "o.mp4", style)
    assert not (d / "o.mp4").exists()


@needs_ffmpeg
def test_non_video_source_is_rejected(media: dict[str, Path]) -> None:
    bogus = media["dir"] / "bogus.mp4"
    bogus.write_text("not a video", encoding="utf-8")
    with pytest.raises(CaptionBurnInError):
        burn_in_captions(bogus, media["srt"], media["dir"] / "o.mp4", CaptionStyle(), engine="pil")
    assert not (media["dir"] / "o.mp4").exists()


@needs_ffmpeg
def test_empty_srt_still_produces_video(media: dict[str, Path]) -> None:
    empty = media["dir"] / "empty.srt"
    empty.write_text("", encoding="utf-8")
    dst = media["dir"] / "empty_out.mp4"
    result = burn_in_captions(media["src"], empty, dst, CaptionStyle(), engine="pil")
    assert result.cue_count == 0 and dst.is_file()
    assert diff_count(frame_rgb(media["src"], 1.0), frame_rgb(dst, 1.0)) == 0


@needs_ffmpeg
def test_pil_engine_timeout_is_enforced_and_cleans_up(
    media: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_draw = cb._draw_caption

    def slow_draw(*args: object, **kwargs: object) -> None:
        import time

        time.sleep(0.5)
        real_draw(*args, **kwargs)

    monkeypatch.setattr(cb, "_draw_caption", slow_draw)
    dst = media["dir"] / "slow.mp4"
    with pytest.raises(CaptionBurnInError, match="timed out"):
        burn_in_captions(
            media["src"], media["srt"], dst, CaptionStyle(font_size=32), engine="pil", timeout_s=1.0
        )
    assert not dst.exists()
    assert not [p for p in media["dir"].iterdir() if p.name.startswith(".slow")]


@needs_ffmpeg
def test_missing_font_path_falls_back_or_errors_cleanly(media: dict[str, Path]) -> None:
    style = CaptionStyle(font_size=32, font_path=str(media["dir"] / "nope.ttf"))
    with pytest.raises(CaptionBurnInError, match="font_path"):
        burn_in_captions(media["src"], media["srt"], media["dir"] / "f.mp4", style, engine="pil")


def test_deadline_watchdog_kills_stalled_children() -> None:
    import sys
    import time

    procs = [
        subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"])
        for _ in range(2)
    ]
    watchdog = cb._DeadlineWatchdog(procs, 0.3).start()
    try:
        start = time.monotonic()
        for proc in procs:
            proc.wait(timeout=10)
        assert time.monotonic() - start < 10
    finally:
        watchdog.cancel()
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
    assert watchdog.expired
    assert watchdog._timer.daemon is True


