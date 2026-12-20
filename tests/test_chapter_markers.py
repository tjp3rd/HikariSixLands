"""Tests for contract/chapter_markers.py: chapter track build/validate and exporters."""

from __future__ import annotations

import ast
import dataclasses
import sys
from pathlib import Path

import pytest

from animepipe.contract import chapter_markers as cm
from animepipe.contract.chapter_markers import (
    ChapterMarker,
    ChapterTrack,
    ChapterTrackError,
    build_chapter_track,
    export_ffmetadata_chapters,
    export_youtube_chapters,
    validate_chapter_track,
)
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "animepipe" / "contract" / "chapter_markers.py"
TEST_PATH = Path(__file__).resolve()

CHAPTERS = [
    {"title": "Opening", "start_s": 0},
    {"title": "The Journey", "start_s": 12.5},
    {"title": "Finale", "start_s": 40},
]


def _track() -> ChapterTrack:
    return build_chapter_track(CHAPTERS, duration_s=60)


def test_public_api_exports():
    assert set(cm.__all__) == {
        "ChapterMarker",
        "ChapterTrack",
        "build_chapter_track",
        "validate_chapter_track",
        "export_ffmetadata_chapters",
        "export_youtube_chapters",
    }
    for name in cm.__all__:
        assert getattr(cm, name) is not None


def test_dataclasses_frozen():
    m = ChapterMarker("A", 0.0, 1.0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        m.title = "B"
    t = _track()
    with pytest.raises(dataclasses.FrozenInstanceError):
        t.duration_s = 1.0


def test_build_derives_contiguous_ends():
    t = _track()
    assert [(m.title, m.start_s, m.end_s) for m in t.markers] == [
        ("Opening", 0.0, 12.5),
        ("The Journey", 12.5, 40.0),
        ("Finale", 40.0, 60.0),
    ]
    assert t.duration_s == 60.0
    assert validate_chapter_track(t) == []


def test_build_sorts_by_start_and_is_deterministic():
    shuffled = [CHAPTERS[2], CHAPTERS[0], CHAPTERS[1]]
    a = build_chapter_track(shuffled, 60)
    b = build_chapter_track(CHAPTERS, 60)
    assert a == b
    assert export_ffmetadata_chapters(a) == export_ffmetadata_chapters(b)
    assert export_youtube_chapters(a) == export_youtube_chapters(b)


def test_build_accepts_chapter_marker_instances_and_normalizes_titles():
    t = build_chapter_track(
        [ChapterMarker("  Intro \n  part ", 0, 5), {"title": "End", "start_s": 20}], 30
    )
    assert t.markers[0].title == "Intro part"
    assert t.markers[0].end_s == 20.0


def test_millisecond_quantisation_keeps_contiguity():
    t = build_chapter_track(
        [{"title": "A", "start_s": 0}, {"title": "B", "start_s": 1.2345}], 2.0005
    )
    assert t.markers[1].start_s == t.markers[0].end_s == 1.235
    assert t.duration_s == 2.001
    assert validate_chapter_track(t) == []


def test_to_dict_shape():
    d = _track().to_dict()
    assert d["track_version"] == "1.0"
    assert d["chapters"][0] == {"end_s": 12.5, "start_s": 0.0, "title": "Opening"}


@pytest.mark.parametrize(
    "chapters,duration",
    [
        ([], 10),
        ([{"title": "A", "start_s": 1}], 10),
        ([{"title": "", "start_s": 0}], 10),
        ([{"title": 5, "start_s": 0}], 10),
        ([{"title": "A"}], 10),
        ([{"title": "A", "start_s": "0"}], 10),
        ([{"title": "A", "start_s": True}], 10),
        ([{"title": "A", "start_s": float("nan")}], 10),
        ([{"title": "A", "start_s": 0}], 0),
        ([{"title": "A", "start_s": 0}], float("inf")),
        ([{"title": "A", "start_s": 0}], -5),
        ([{"title": "A", "start_s": 0}, {"title": "B", "start_s": 10}], 10),
        (
            [{"title": "A", "start_s": 0}, {"title": "B", "start_s": 3}, {"title": "C", "start_s": 3}],
            10,
        ),
        (["not a mapping"], 10),
        ({"title": "A", "start_s": 0}, 10),
        (None, 10),
    ],
)
def test_build_rejects_invalid_input(chapters, duration):
    with pytest.raises(ChapterTrackError):
        build_chapter_track(chapters, duration)


def test_build_rejects_bad_track_id():
    with pytest.raises(ChapterTrackError):
        build_chapter_track(CHAPTERS, 60, track_id="  ")


def test_validate_reports_problems_without_raising():
    assert validate_chapter_track("nope") == ["track must be a ChapterTrack"]
    assert validate_chapter_track(ChapterTrack((), 10.0)) == ["markers must be a non-empty tuple"]
    assert "duration_s must be a positive finite number" in validate_chapter_track(
        ChapterTrack((ChapterMarker("A", 0, 1),), 0)
    )
    gap = ChapterTrack((ChapterMarker("A", 0, 5), ChapterMarker("B", 6, 10)), 10.0)
    assert any("previous chapter ends" in i for i in validate_chapter_track(gap))
    late = ChapterTrack((ChapterMarker("A", 1, 10),), 10.0)
    assert "first chapter must start at 0" in validate_chapter_track(late)
    short = ChapterTrack((ChapterMarker("A", 0, 5),), 10.0)
    assert "last chapter must end at duration_s" in validate_chapter_track(short)
    bad = ChapterTrack((ChapterMarker("A", 0, 0),), 10.0)
    assert any("end_s must be after start_s" in i for i in validate_chapter_track(bad))
    untitled = ChapterTrack((ChapterMarker(" ", 0, 10),), 10.0)
    assert any("title" in i for i in validate_chapter_track(untitled))
    nonnum = ChapterTrack((ChapterMarker("A", "x", 10),), 10.0)
    assert any("finite numbers" in i for i in validate_chapter_track(nonnum))
    wrongtype = ChapterTrack(("x",), 10.0)
    assert any("ChapterMarker" in i for i in validate_chapter_track(wrongtype))
    noid = ChapterTrack((ChapterMarker("A", 0, 10),), 10.0, track_id="")
    assert "track_id must be a non-empty string" in validate_chapter_track(noid)


def test_ffmetadata_output():
    assert export_ffmetadata_chapters(_track()) == (
        ";FFMETADATA1\n"
        "title=chapters\n"
        "\n"
        "[CHAPTER]\n"
        "TIMEBASE=1/1000\n"
        "START=0\n"
        "END=12500\n"
        "title=Opening\n"
        "\n"
        "[CHAPTER]\n"
        "TIMEBASE=1/1000\n"
        "START=12500\n"
        "END=40000\n"
        "title=The Journey\n"
        "\n"
        "[CHAPTER]\n"
        "TIMEBASE=1/1000\n"
        "START=40000\n"
        "END=60000\n"
        "title=Finale\n"
    )


def test_ffmetadata_escapes_special_characters():
    t = build_chapter_track([{"title": "A=B; C#D \\E", "start_s": 0}], 5, track_id="ep=1")
    out = export_ffmetadata_chapters(t)
    assert "title=A\\=B\\; C\\#D \\\\E\n" in out
    assert "title=ep\\=1\n" in out


def test_youtube_output_minutes_and_hours():
    assert export_youtube_chapters(_track()) == "0:00 Opening\n0:12 The Journey\n0:40 Finale\n"
    long = build_chapter_track(
        [
            {"title": "A", "start_s": 0},
            {"title": "B", "start_s": 600},
            {"title": "C", "start_s": 3661.9},
        ],
        4000,
    )
    assert export_youtube_chapters(long) == "0:00:00 A\n0:10:00 B\n1:01:01 C\n"


def test_youtube_strict_rules():
    two = build_chapter_track([{"title": "A", "start_s": 0}, {"title": "B", "start_s": 20}], 40)
    with pytest.raises(ChapterTrackError):
        export_youtube_chapters(two)
    assert export_youtube_chapters(two, strict=False) == "0:00 A\n0:20 B\n"
    short = build_chapter_track(
        [
            {"title": "A", "start_s": 0},
            {"title": "B", "start_s": 20},
            {"title": "C", "start_s": 25},
        ],
        40,
    )
    with pytest.raises(ChapterTrackError):
        export_youtube_chapters(short)


@pytest.mark.parametrize("fn", [export_ffmetadata_chapters, export_youtube_chapters])
def test_exporters_reject_invalid_track(fn):
    with pytest.raises(ChapterTrackError):
        fn(ChapterTrack((), 10.0))


def test_module_is_offline_stdlib_only():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert mods <= set(sys.stdlib_module_names) | {"__future__"}
    assert not mods & {"socket", "http", "urllib", "requests", "httpx", "subprocess"}


def test_files_contain_no_private_names_or_host_paths():
    for p in (MODULE_PATH, TEST_PATH):
        text = p.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        for lit in ("/" + "workspace" + "/", "/" + "home" + "/" + "box" + "/"):
            assert lit not in text
        low = text.lower()
        for a, b in (("ani", "mpipe"), ("shot", "manifest"), ("sheet", "manifest")):
            assert a + b not in low
