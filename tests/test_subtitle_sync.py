"""Offline tests for post/subtitle_sync.py (Wave 7 Slice 14)."""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest

import animepipe.post.subtitle_sync as ss
from animepipe.post.subtitle_sync import (
    SubtitleCue,
    SubtitleSyncError,
    SubtitleSyncResult,
    fix_cue_overlaps,
    format_srt,
    format_vtt,
    parse_subtitles,
    shift_subtitles,
)
from tests.private_term_hashes import private_term_hit_count

WORKSPACE_TOKEN = "/work" "space/"
HOME_TOKEN = "/home/" "box/"

SRT = (
    "1\n00:00:01,000 --> 00:00:03,000\nHello there\n\n"
    "2\n00:00:04,500 --> 00:00:06,000\nSecond line\ncontinues\n\n"
)
VTT = (
    "WEBVTT\n\n"
    "00:01.000 --> 00:03.000\nHello there\n\n"
    "intro\n00:00:04.500 --> 00:00:06.000 align:start\nSecond line\ncontinues\n"
)
SRT_TC = re.compile(r"^\d{2,}:\d{2}:\d{2},\d{3} --> \d{2,}:\d{2}:\d{2},\d{3}$")


def cue(index=1, start=0, end=1000, text="line") -> SubtitleCue:
    return SubtitleCue(index=index, start_ms=start, end_ms=end, text=text)


def times(result: SubtitleSyncResult) -> list[tuple[int, int]]:
    return [(c.start_ms, c.end_ms) for c in result.cues]


# --------------------------------------------------------------------------- api


def test_public_api():
    assert set(ss.__all__) == {
        "SubtitleCue", "SubtitleSyncError", "SubtitleSyncResult", "fix_cue_overlaps",
        "format_srt", "format_vtt", "parse_subtitles", "shift_subtitles",
    }
    assert issubclass(SubtitleSyncError, ValueError)


def test_dataclasses_frozen_and_to_dict():
    c = cue()
    with pytest.raises(dataclasses.FrozenInstanceError):
        c.start_ms = 5
    res = shift_subtitles([c])
    with pytest.raises(dataclasses.FrozenInstanceError):
        res.shifted_count = 3
    d = res.to_dict()
    assert d == {
        "cues": [{"index": 1, "start_ms": 0, "end_ms": 1000, "text": "line"}],
        "shifted_count": 0, "clamped_count": 0, "overlaps_fixed": 0, "source_format": "cues",
    }
    assert json.loads(json.dumps(d)) == d


# --------------------------------------------------------------------------- parsing


def test_parse_srt():
    cues = parse_subtitles(SRT)
    assert cues == [
        SubtitleCue(1, 1000, 3000, "Hello there"),
        SubtitleCue(2, 4500, 6000, "Second line\ncontinues"),
    ]


def test_parse_vtt_header_identifier_settings_short_timecode():
    cues = parse_subtitles(VTT)
    assert cues == parse_subtitles(SRT)


def test_parse_vtt_with_header_text_notes_and_styles():
    text = (
        "\ufeffWEBVTT - Demo\r\nKind: captions\r\n\r\n"
        "NOTE a comment\r\nthat spans lines\r\n\r\n"
        "STYLE\r\n::cue { color: white }\r\n\r\n"
        "REGION\r\nid:r1\r\n\r\n"
        "00:00:01.000 --> 00:00:02.000\r\nHi\r\n"
    )
    assert parse_subtitles(text) == [SubtitleCue(1, 1000, 2000, "Hi")]


def test_parse_hours_over_one_day_and_renumbering():
    text = "7\n25:00:00,000 --> 25:00:01,250\nlate\n\n9\n00:00:00,000 --> 00:00:00,500\nearly\n"
    cues = parse_subtitles(text)
    assert [c.index for c in cues] == [1, 2]
    assert cues[0].start_ms == 90_000_000 and cues[0].end_ms == 90_001_250


def test_parse_empty_text():
    assert parse_subtitles("") == []
    assert parse_subtitles("WEBVTT\n\n") == []


@pytest.mark.parametrize("text", [
    "1\n00:00:03,000 --> 00:00:01,000\nbackwards\n",
    "1\n00:00:01,000 --> 00:00:01,000\nzero\n",
    "1\n00:61:01,000 --> 00:62:01,000\nbad minutes\n",
    "1\n01:00,000 --> 02:00,000\nno hours in srt\n",
    "1\n00:00:01,00 --> 00:00:02,000\nshort millis\n",
    "abc\n00:00:01,000 --> 00:00:02,000\nbad index\n",
    "1\n00:00:01,000 --> 00:00:02,000\n",
    "1\nno timing here\ntext\n",
    "1\n00:00:01,000 --> 00:00:02,000 trailing\ntext\n",
])
def test_parse_rejects_malformed(text):
    with pytest.raises(SubtitleSyncError):
        parse_subtitles(text)


def test_parse_rejects_non_string():
    with pytest.raises(SubtitleSyncError):
        parse_subtitles(b"1")


# --------------------------------------------------------------------------- shifting


def test_positive_shift_text_and_cues():
    a = shift_subtitles(SRT, offset_ms=1500)
    b = shift_subtitles(parse_subtitles(SRT), offset_ms=1500)
    assert times(a) == [(2500, 4500), (6000, 7500)]
    assert times(a) == times(b)
    assert a.shifted_count == 2 and a.clamped_count == 0
    assert a.source_format == "srt" and b.source_format == "cues"
    assert shift_subtitles(VTT, offset_ms=1).source_format == "vtt"


def test_zero_shift_is_identity():
    res = shift_subtitles(SRT)
    assert times(res) == [(1000, 3000), (4500, 6000)]
    assert res.shifted_count == 0


def test_negative_shift_clamps_and_preserves_min_duration():
    cues = [cue(1, 500, 1500, "a"), cue(2, 1800, 1850, "b"), cue(3, 5000, 6000, "c")]
    res = shift_subtitles(cues, offset_ms=-2000, min_duration_ms=100)
    assert times(res) == [(0, 100), (0, 100), (3000, 4000)]
    assert res.clamped_count == 2
    assert res.shifted_count == 3
    for c in res.cues:
        assert c.start_ms >= 0 and c.end_ms - c.start_ms >= 100


def test_cue_entirely_before_zero():
    res = shift_subtitles([cue(1, 100, 400)], offset_ms=-5000, min_duration_ms=250)
    assert times(res) == [(0, 250)]
    assert res.clamped_count == 1


def test_partial_clamp_extends_to_min_duration():
    res = shift_subtitles([cue(1, 1000, 1050)], offset_ms=-1020, min_duration_ms=100)
    assert times(res) == [(0, 100)]
    assert res.clamped_count == 1


def test_speed_scaling_23976_to_25_and_back():
    cues = parse_subtitles(SRT)
    faster = shift_subtitles(cues, speed_factor=23.976 / 25)
    assert times(faster) == [(959, 2877), (4316, 5754)]
    back = shift_subtitles(faster.cues, speed_factor=25 / 23.976)
    for orig, rt in zip(cues, back.cues, strict=True):
        assert abs(orig.start_ms - rt.start_ms) <= 1
        assert abs(orig.end_ms - rt.end_ms) <= 1


def test_speed_and_offset_combined_deterministic():
    a = shift_subtitles(SRT, offset_ms=-250, speed_factor=1.5)
    b = shift_subtitles(SRT, offset_ms=-250, speed_factor=1.5)
    assert a == b
    assert times(a) == [(1250, 4250), (6500, 8750)]


def test_shift_output_indexes_sequential():
    res = shift_subtitles([cue(5, 0, 500), cue(9, 1000, 1500)], offset_ms=10)
    assert [c.index for c in res.cues] == [1, 2]


@pytest.mark.parametrize("speed", [0, -1.0, float("nan"), float("inf"), float("-inf"), True, "2", None])
def test_shift_rejects_bad_speed(speed):
    with pytest.raises(SubtitleSyncError):
        shift_subtitles(SRT, speed_factor=speed)


@pytest.mark.parametrize("offset", [float("nan"), float("inf"), True, "5", None])
def test_shift_rejects_bad_offset(offset):
    with pytest.raises(SubtitleSyncError):
        shift_subtitles(SRT, offset_ms=offset)


@pytest.mark.parametrize("min_dur", [0, -5, 1.5, True])
def test_shift_rejects_bad_min_duration(min_dur):
    with pytest.raises(SubtitleSyncError):
        shift_subtitles(SRT, min_duration_ms=min_dur)


@pytest.mark.parametrize("bad", [
    [cue(1, -1, 500)],
    [cue(1, 500, 500)],
    [cue(1, 0, 500, "  ")],
    [cue(1, 0, 500, 3)],
    [SubtitleCue(1, 0.5, 500, "x")],
    ["not a cue"],
    {"a": 1},
    42,
])
def test_shift_rejects_bad_cues(bad):
    with pytest.raises(SubtitleSyncError):
        shift_subtitles(bad)


# --------------------------------------------------------------------------- overlaps


def _assert_no_overlap(cues, gap=0):
    for a, b in zip(cues, cues[1:], strict=False):
        assert a.end_ms + gap <= b.start_ms
    for c in cues:
        assert c.end_ms > c.start_ms and c.start_ms >= 0


def test_overlap_trim_end():
    res = fix_cue_overlaps([cue(1, 0, 2000, "a"), cue(2, 1500, 3000, "b")])
    assert times(res) == [(0, 1500), (1500, 3000)]
    assert res.overlaps_fixed == 1
    _assert_no_overlap(res.cues)


def test_overlap_with_gap():
    res = fix_cue_overlaps([cue(1, 0, 2000, "a"), cue(2, 1500, 3000, "b")], min_gap_ms=50)
    assert times(res) == [(0, 1450), (1500, 3000)]
    _assert_no_overlap(res.cues, gap=50)


def test_overlap_sorts_unsorted_input():
    res = fix_cue_overlaps([cue(2, 1500, 3000, "b"), cue(1, 0, 2000, "a")])
    assert [c.text for c in res.cues] == ["a", "b"]
    assert [c.index for c in res.cues] == [1, 2]
    assert times(res) == [(0, 1500), (1500, 3000)]


def test_overlap_same_start_pushes_later_cue():
    res = fix_cue_overlaps([cue(1, 1000, 3000, "a"), cue(2, 1000, 2000, "b")], min_duration_ms=100)
    assert times(res) == [(1000, 3000), (3000, 4000)]
    assert res.overlaps_fixed == 1
    _assert_no_overlap(res.cues)


def test_overlap_short_first_cue_pushes_chain():
    cues = [cue(1, 0, 50, "a"), cue(2, 20, 400, "b"), cue(3, 300, 900, "c")]
    res = fix_cue_overlaps(cues, min_duration_ms=100)
    assert times(res) == [(0, 100), (100, 300), (300, 900)]
    _assert_no_overlap(res.cues)
    assert fix_cue_overlaps(cues, min_duration_ms=100) == res


def test_overlap_touching_cues_unchanged():
    res = fix_cue_overlaps([cue(1, 0, 1000, "a"), cue(2, 1000, 2000, "b")])
    assert res.overlaps_fixed == 0
    assert times(res) == [(0, 1000), (1000, 2000)]


def test_overlap_accepts_text():
    text = "1\n00:00:00,000 --> 00:00:02,000\na\n\n2\n00:00:01,500 --> 00:00:03,000\nb\n"
    res = fix_cue_overlaps(text)
    assert res.source_format == "srt"
    assert times(res) == [(0, 1500), (1500, 3000)]


@pytest.mark.parametrize("kwargs", [{"min_gap_ms": -1}, {"min_gap_ms": 1.5}, {"min_duration_ms": 0}, {"min_gap_ms": True}])
def test_overlap_rejects_bad_params(kwargs):
    with pytest.raises(SubtitleSyncError):
        fix_cue_overlaps([cue()], **kwargs)


def test_overlap_empty():
    res = fix_cue_overlaps([])
    assert res.cues == () and res.overlaps_fixed == 0


# --------------------------------------------------------------------------- formatting


def test_format_srt_exact_timecodes_and_sequential_index():
    out = format_srt([cue(7, 3_723_004, 3_724_500, "Hello"), cue(2, 90_000_000, 90_001_250, "Far")])
    assert out == (
        "1\n01:02:03,004 --> 01:02:04,500\nHello\n\n"
        "2\n25:00:00,000 --> 25:00:01,250\nFar\n"
    )
    for line in out.splitlines():
        if "-->" in line:
            assert SRT_TC.match(line)


def test_format_vtt():
    out = format_vtt([cue(1, 1000, 3000, "Hello there")])
    assert out == "WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.000\nHello there\n"


def test_round_trip_srt_and_vtt():
    cues = parse_subtitles(SRT)
    assert parse_subtitles(format_srt(cues)) == cues
    assert parse_subtitles(format_vtt(cues)) == cues
    shifted = shift_subtitles(VTT, offset_ms=750, speed_factor=0.96)
    assert parse_subtitles(format_srt(shifted.cues)) == list(shifted.cues)


def test_format_empty():
    assert format_srt([]) == ""
    assert format_vtt([]) == "WEBVTT\n\n"


def test_format_rejects_invalid():
    with pytest.raises(SubtitleSyncError):
        format_srt([cue(1, 500, 100)])
    with pytest.raises(SubtitleSyncError):
        format_vtt("text")


def test_write_round_trip_files(tmp_path: Path):
    cues = parse_subtitles(SRT)
    p = tmp_path / "out.srt"
    p.write_text(format_srt(cues), encoding="utf-8")
    assert parse_subtitles(p.read_text(encoding="utf-8")) == cues


# --------------------------------------------------------------------------- hygiene


def test_module_and_test_hygiene():
    for path in (Path(ss.__file__), Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        assert text.lower().replace("animepipe", "").count("ani" + "mpipe") == 0
        assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text
        for bad in ("# no" "qa", "# type" ": ignore", "# prag" "ma"):
            assert bad not in text
    src = Path(ss.__file__).read_text(encoding="utf-8")
    for net in ("socket", "urllib", "http", "requests"):
        assert f"import {net}" not in src
