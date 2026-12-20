"""Offline tests for post/slate_overlay.py (Wave 4 Slice 9).

All media is synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import dataclasses
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from animepipe.post import slate_overlay
from animepipe.post.slate_overlay import (
    ACTION_SAFE_RATIO,
    SLATE_FPS,
    TITLE_SAFE_RATIO,
    SlateConfig,
    SlateOverlayError,
    build_safe_area_filters,
    build_slate_overlay_filter,
    escape_drawtext_value,
    format_smpte_24fps,
    smpte_24fps_to_frames,
)
from animepipe.post.subtitles import _escape_filter_option

WORKSPACE_TOKEN = "/work" "space/"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FFMPEG = shutil.which("ffmpeg")

needs_ffmpeg = pytest.mark.skipif(
    FFMPEG is None or not Path(FONT).is_file(), reason="ffmpeg or DejaVu Sans Mono not installed"
)


def _render(filter_graph: str, out: Path, *, frames: int = 1, size: str = "1280x720") -> None:
    assert FFMPEG is not None
    cmd = [
        FFMPEG, "-v", "error", "-nostdin", "-f", "lavfi",
        "-i", f"color=black:s={size}:r=24:d=2",
        "-vf", filter_graph, "-frames:v", str(frames), "-y", str(out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr


def _pixels(path: Path) -> Any:
    from PIL import Image

    with Image.open(path) as img:
        return img.convert("RGB").load(), img.size


# --------------------------------------------------------------------------- public surface


def test_public_symbols_exported() -> None:
    for name in (
        "SlateConfig",
        "SlateOverlayError",
        "build_slate_overlay_filter",
        "build_safe_area_filters",
        "escape_drawtext_value",
        "format_smpte_24fps",
        "smpte_24fps_to_frames",
    ):
        assert name in slate_overlay.__all__
        assert hasattr(slate_overlay, name)
    assert SLATE_FPS == 24
    assert ACTION_SAFE_RATIO == 0.90
    assert TITLE_SAFE_RATIO == 0.80
    assert issubclass(SlateOverlayError, ValueError)


def test_module_source_is_clean() -> None:
    source = Path(slate_overlay.__file__).read_text(encoding="utf-8")
    test_source = Path(__file__).read_text(encoding="utf-8")
    for text in (source, test_source):
        assert WORKSPACE_TOKEN not in text
        for banned in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert banned not in text
    for net in ("import requests", "import urllib", "import http", "import socket", "aiohttp"):
        assert net not in source


# --------------------------------------------------------------------------- timecode


@pytest.mark.parametrize(
    ("frames", "expected"),
    [
        (0, "00:00:00:00"),
        (1, "00:00:00:01"),
        (23, "00:00:00:23"),
        (24, "00:00:01:00"),
        (24 * 60, "00:01:00:00"),
        (24 * 3600, "01:00:00:00"),
        (24 * 3600 + 24 * 61 + 5, "01:01:01:05"),
        (100 * 3600 * 24 - 1, "99:59:59:23"),
    ],
)
def test_format_smpte_24fps(frames: int, expected: str) -> None:
    assert format_smpte_24fps(frames) == expected
    assert smpte_24fps_to_frames(expected) == frames


@pytest.mark.parametrize("bad", [-1, True, False, 1.0, "1", None, 100 * 3600 * 24])
def test_format_smpte_24fps_rejects_bad_input(bad: object) -> None:
    with pytest.raises(SlateOverlayError):
        format_smpte_24fps(cast(int, bad))


@pytest.mark.parametrize(
    "bad",
    ["1:00:00:00", "00:00:00;00", "00:60:00:00", "00:00:60:00", "00:00:00:24", "00:00:00", "", "aa:bb:cc:dd"],
)
def test_parse_smpte_rejects_bad_timecodes(bad: str) -> None:
    with pytest.raises(SlateOverlayError):
        smpte_24fps_to_frames(bad)


def test_parse_smpte_rejects_non_string() -> None:
    with pytest.raises(SlateOverlayError):
        smpte_24fps_to_frames(cast(str, 12))


def test_timecode_roundtrip_sample() -> None:
    for frames in range(0, 24 * 125, 7):
        assert smpte_24fps_to_frames(format_smpte_24fps(frames)) == frames


# --------------------------------------------------------------------------- escaping


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("plain", "plain"),
        ("a:b", "a\\\\:b"),
        ("a,b", "a\\,b"),
        ("a;b", "a\\;b"),
        ("a[1]", "a\\[1\\]"),
        ("it's", "it\\\\\\'s"),
        ("back\\slash", "back\\\\\\\\slash"),
        ("50% %{pts}", "50% %{pts}"),
    ],
)
def test_escape_drawtext_value(raw: str, expected: str) -> None:
    assert escape_drawtext_value(raw) == expected


def test_escape_matches_subtitles_convention() -> None:
    for raw in ["a:b,c", "C:/x y.ttf", "it's", "[x];", "\\\\", "q'w:e,r;t[y]"]:
        assert escape_drawtext_value(raw) == _escape_filter_option(raw)


def test_escape_rejects_non_string() -> None:
    with pytest.raises(SlateOverlayError):
        escape_drawtext_value(cast(str, 5))


def test_special_characters_in_shot_id_are_escaped() -> None:
    graph = build_slate_overlay_filter(SlateConfig("a:b,c'd", show_take=False, show_timecode=False,
                                                  show_action_safe=False, show_title_safe=False))
    assert "text=SHOT a\\\\:b\\,c\\\\\\'d" in graph


# --------------------------------------------------------------------------- config validation


def test_config_is_frozen() -> None:
    cfg = SlateConfig("sh010")
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(cfg, "take", 2)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"shot_id": ""},
        {"shot_id": "   "},
        {"shot_id": "a\nb"},
        {"shot_id": "a\tb"},
        {"shot_id": 5},
        {"shot_id": "s", "take": 0},
        {"shot_id": "s", "take": True},
        {"shot_id": "s", "take": 1.5},
        {"shot_id": "s", "start_timecode": "00:00:00:24"},
        {"shot_id": "s", "start_timecode": "bad"},
        {"shot_id": "s", "show_take": 1},
        {"shot_id": "s", "font_size": 0},
        {"shot_id": "s", "margin": -1},
        {"shot_id": "s", "guide_thickness": 0},
        {"shot_id": "s", "text_box_border": -1},
        {"shot_id": "s", "shot_position": "middle"},
        {"shot_id": "s", "timecode_position": None},
        {"shot_id": "s", "action_safe_ratio": 0.0},
        {"shot_id": "s", "action_safe_ratio": 1.5},
        {"shot_id": "s", "title_safe_ratio": float("nan")},
        {"shot_id": "s", "action_safe_ratio": 0.7, "title_safe_ratio": 0.8},
        {"shot_id": "s", "font_color": ""},
        {"shot_id": "s", "fontfile": ""},
        {"shot_id": "s", "fontfile": 3},
        {"shot_id": "s", "timecode_prefix": "a\nb"},
    ],
)
def test_config_rejects_invalid_values(kwargs: dict[str, Any]) -> None:
    with pytest.raises(SlateOverlayError):
        SlateConfig(**kwargs)


def test_builder_rejects_wrong_config_type() -> None:
    with pytest.raises(SlateOverlayError):
        build_slate_overlay_filter(cast(SlateConfig, "sh010"))
    with pytest.raises(SlateOverlayError):
        build_slate_overlay_filter(cast(SlateConfig, {"unknown_field": 1}))


def test_builder_accepts_mapping() -> None:
    assert build_slate_overlay_filter(cast(SlateConfig, {"shot_id": "sh010", "take": 2})) == (
        build_slate_overlay_filter(SlateConfig("sh010", take=2))
    )


# --------------------------------------------------------------------------- filter graph


def test_default_filter_graph_exact() -> None:
    graph = build_slate_overlay_filter(SlateConfig("sq010_sh020", take=3, start_timecode="01:00:00:00"))
    assert graph == (
        "drawbox=x=iw*0.05:y=ih*0.05:w=iw*0.9:h=ih*0.9:color=white@0.7:t=2,"
        "drawbox=x=iw*0.1:y=ih*0.1:w=iw*0.8:h=ih*0.8:color=yellow@0.7:t=2,"
        "drawtext=expansion=none:text=SHOT sq010_sh020:x=36:y=36:fontsize=32:fontcolor=white"
        ":box=1:boxcolor=black@0.6:boxborderw=8,"
        "drawtext=expansion=none:text=TAKE 03:x=w-tw-36:y=36:fontsize=32:fontcolor=white"
        ":box=1:boxcolor=black@0.6:boxborderw=8,"
        "drawtext=expansion=none:timecode=01\\\\:00\\\\:00\\\\:00:rate=24:text=TC\\\\ "
        ":x=(w-tw)/2:y=h-th-36:fontsize=32:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=8"
    )


def test_builder_is_deterministic() -> None:
    cfg = SlateConfig("sh010", take=12, fontfile=FONT)
    assert build_slate_overlay_filter(cfg) == build_slate_overlay_filter(dataclasses.replace(cfg))


def test_take_padding_and_fontfile(tmp_path: Path) -> None:
    font = tmp_path / "my font.ttf"
    graph = build_slate_overlay_filter(SlateConfig("sh010", take=123, fontfile=font))
    assert "text=TAKE 123" in graph
    assert graph.count(f"fontfile={escape_drawtext_value(str(font))}:") == 3


def test_static_timecode_and_empty_prefix() -> None:
    graph = build_slate_overlay_filter(
        SlateConfig("sh010", start_timecode="00:00:02:05", running_timecode=False, timecode_prefix="")
    )
    assert "timecode=" not in graph
    assert "text=00\\\\:00\\\\:02\\\\:05" in graph


@pytest.mark.parametrize(
    ("corner", "expected"),
    [
        ("top_left", "x=10:y=10"),
        ("top_right", "x=w-tw-10:y=10"),
        ("bottom_left", "x=10:y=h-th-10"),
        ("bottom_right", "x=w-tw-10:y=h-th-10"),
        ("bottom_center", "x=(w-tw)/2:y=h-th-10"),
    ],
)
def test_positions(corner: str, expected: str) -> None:
    graph = build_slate_overlay_filter(
        SlateConfig("sh010", margin=10, shot_position=corner, show_take=False, show_timecode=False,
                    show_action_safe=False, show_title_safe=False, text_box=False)
    )
    assert graph.endswith(":" + expected + ":fontsize=32:fontcolor=white")
    assert "box=1" not in graph


def test_all_disabled_returns_null() -> None:
    cfg = SlateConfig("sh010", show_shot_id=False, show_take=False, show_timecode=False,
                      show_action_safe=False, show_title_safe=False)
    assert build_slate_overlay_filter(cfg) == "null"


def test_safe_area_filters() -> None:
    assert build_safe_area_filters() == (
        "drawbox=x=iw*0.05:y=ih*0.05:w=iw*0.9:h=ih*0.9:color=white@0.7:t=2",
        "drawbox=x=iw*0.1:y=ih*0.1:w=iw*0.8:h=ih*0.8:color=yellow@0.7:t=2",
    )
    assert build_safe_area_filters(action_safe=False) == (
        "drawbox=x=iw*0.1:y=ih*0.1:w=iw*0.8:h=ih*0.8:color=yellow@0.7:t=2",
    )
    assert build_safe_area_filters(action_safe=False, title_safe=False) == ()
    custom = build_safe_area_filters(title_safe=False, action_safe_ratio=1.0, thickness=4,
                                     action_safe_color="red,blue")
    assert custom == ("drawbox=x=iw*0:y=ih*0:w=iw*1:h=ih*1:color=red\\,blue:t=4",)
    with pytest.raises(SlateOverlayError):
        build_safe_area_filters(action_safe_ratio=0.5, title_safe_ratio=0.6)
    with pytest.raises(SlateOverlayError):
        build_safe_area_filters(thickness=0)
    with pytest.raises(SlateOverlayError):
        build_safe_area_filters(action_safe=cast(bool, "yes"))


# --------------------------------------------------------------------------- real FFmpeg renders


@needs_ffmpeg
def test_ffmpeg_accepts_full_slate_and_draws_guides(tmp_path: Path) -> None:
    out = tmp_path / "slate.png"
    _render(build_slate_overlay_filter(SlateConfig("sq010_sh020", take=3, fontfile=FONT)), out)
    px, (w, h) = _pixels(out)
    assert (w, h) == (1280, 720)

    def bright(x: int, y: int) -> bool:
        return sum(px[x, y]) > 200

    # Guide edges: action safe at 5%/95%, title safe at 10%/90%.
    assert bright(round(w * 0.05), h // 2)
    assert bright(round(w * 0.95) - 1, h // 2)
    assert bright(w // 2, round(h * 0.05))
    assert bright(round(w * 0.10), h // 2 + 40)
    assert bright(w // 2, round(h * 0.90) - 1)
    # Outside the guides and in the middle stay black.
    assert not bright(5, h // 2)
    assert not bright(w // 2, h // 2)
    # Text boxes: top-left shot ID, top-right take, bottom-center timecode.
    def lit_count(x0: int, x1: int, y0: int, y1: int) -> int:
        return sum(1 for x in range(x0, x1) for y in range(y0, y1) if sum(px[x, y]) > 200)

    assert lit_count(30, 400, 25, 80) > 50  # top-left shot ID
    assert lit_count(w - 300, w - 30, 25, 80) > 50  # top-right take
    assert lit_count(w // 2 - 150, w // 2 + 150, h - 80, h - 25) > 50  # bottom-center timecode


@needs_ffmpeg
def test_ffmpeg_draws_special_characters_literally(tmp_path: Path) -> None:
    text_id = "a:b,c [x];y 'q' 50% %{pts}"
    cfg = SlateConfig(text_id, fontfile=FONT, show_take=False, show_timecode=False,
                      show_action_safe=False, show_title_safe=False)
    literal = tmp_path / "literal.png"
    _render(build_slate_overlay_filter(cfg), literal)
    # Same picture as drawing the raw text through a textfile, which bypasses escaping.
    ref_text = tmp_path / "ref.txt"
    ref_text.write_text(f"SHOT {text_id}", encoding="utf-8")
    reference = tmp_path / "reference.png"
    _render(
        f"drawtext=fontfile={FONT}:expansion=none:textfile={ref_text}"
        ":x=36:y=36:fontsize=32:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=8",
        reference,
    )
    assert literal.read_bytes() == reference.read_bytes()


@needs_ffmpeg
def test_ffmpeg_running_timecode_advances_at_24fps(tmp_path: Path) -> None:
    cfg = SlateConfig("sh010", start_timecode="01:00:00:00", fontfile=FONT, show_shot_id=False,
                      show_take=False, show_action_safe=False, show_title_safe=False)
    pattern = tmp_path / "tc%02d.png"
    _render(build_slate_overlay_filter(cfg), pattern, frames=25)

    def static(tc: str) -> bytes:
        out = tmp_path / f"static_{tc.replace(':', '')}.png"
        _render(
            build_slate_overlay_filter(dataclasses.replace(cfg, start_timecode=tc, running_timecode=False)),
            out,
        )
        return out.read_bytes()

    first = (tmp_path / "tc01.png").read_bytes()
    last = (tmp_path / "tc24.png").read_bytes()
    nxt = (tmp_path / "tc25.png").read_bytes()
    assert first == static("01:00:00:00")
    assert last == static("01:00:00:23")
    assert nxt == static("01:00:01:00")


@needs_ffmpeg
def test_ffmpeg_null_passthrough(tmp_path: Path) -> None:
    cfg = SlateConfig("sh010", show_shot_id=False, show_take=False, show_timecode=False,
                      show_action_safe=False, show_title_safe=False)
    out = tmp_path / "null.png"
    _render(build_slate_overlay_filter(cfg), out)
    px, (w, h) = _pixels(out)
    assert all(px[x, y] == (0, 0, 0) for x in range(0, w, 50) for y in range(0, h, 50))
