"""Tests for animepipe.qa.subtitle_qa (Wave 7 slice 16)."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from animepipe.ops import hygiene
from animepipe.qa import subtitle_qa as sq
from animepipe.qa.subtitle_qa import (
    SubtitleQaError,
    SubtitleQaIssue,
    SubtitleQaReport,
    audit_subtitles,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(sq.__file__)
TEST_PATH = Path(__file__)
HOST = "/" + "workspace" + "/"
HOME = "/" + "home" + "/" + "box" + "/"

CLEAN_SRT = (
    "1\n"
    "00:00:01,000 --> 00:00:03,000\n"
    "Hello there, friend.\n"
    "\n"
    "2\n"
    "00:00:03,500 --> 00:00:06,000\n"
    "Welcome to the valley.\n"
    "It is quiet tonight.\n"
)

CLEAN_VTT = (
    "WEBVTT\n"
    "\n"
    "NOTE generated for testing\n"
    "\n"
    "intro\n"
    "00:01.000 --> 00:03.000 align:start\n"
    "<v Narrator>Hello there, friend.</v>\n"
    "\n"
    "00:00:03.500 --> 00:00:06.000\n"
    "Welcome to the valley.\n"
    "It is quiet tonight.\n"
)


def _codes(report: SubtitleQaReport) -> list[tuple[int, str]]:
    return [(i.cue_index, i.code) for i in report.issues]


def _srt(*cues: tuple[str, str, str]) -> str:
    blocks = []
    for n, (start, end, text) in enumerate(cues, start=1):
        blocks.append(f"{n}\n{start} --> {end}\n{text}\n")
    return "\n".join(blocks)


# --------------------------------------------------------------------------- public surface
def test_exports_and_dataclasses_are_frozen() -> None:
    assert set(sq.__all__) == {
        "SubtitleQaError",
        "SubtitleQaIssue",
        "SubtitleQaReport",
        "audit_subtitles",
    }
    assert issubclass(SubtitleQaError, ValueError)
    issue = SubtitleQaIssue(1, "empty_cue", "error", "m")
    with pytest.raises(Exception):
        issue.code = "x"  # type assignment on frozen dataclass
    report = audit_subtitles(CLEAN_SRT)
    with pytest.raises(Exception):
        report.passed = False


def test_clean_srt_passes() -> None:
    report = audit_subtitles(CLEAN_SRT)
    assert isinstance(report, SubtitleQaReport)
    assert report.passed is True
    assert report.cue_count == 2
    assert report.error_count == 0
    assert report.warning_count == 0
    assert report.issues == ()
    assert report.max_line_count == 2
    assert report.max_line_length == len("Welcome to the valley.")
    assert report.max_cps == pytest.approx((len("Welcome to the valley.") + 1 + len("It is quiet tonight.")) / 2.5, abs=1e-3)


def test_empty_input_passes_with_zero_cues() -> None:
    for text in ("", "\n\n", "WEBVTT\n"):
        report = audit_subtitles(text)
        assert report.passed is True
        assert report.cue_count == 0
        assert report.max_cps == 0.0


# --------------------------------------------------------------------------- readability
def test_cps_violation_is_warning() -> None:
    text = _srt(("00:00:01,000", "00:00:02,000", "This sentence is far too fast to read."))
    report = audit_subtitles(text)
    assert _codes(report) == [(1, "cps_too_high")]
    issue = report.issues[0]
    assert issue.severity == "warn"
    assert issue.actual_value == pytest.approx(38.0)
    assert issue.limit_value == 20.0
    assert report.passed is True
    assert report.warning_count == 1
    assert report.max_cps == pytest.approx(38.0)


def test_custom_max_cps_threshold() -> None:
    text = _srt(("00:00:01,000", "00:00:03,000", "Hello there, friend."))
    assert audit_subtitles(text).issues == ()
    assert _codes(audit_subtitles(text, max_cps=5.0)) == [(1, "cps_too_high")]


def test_cps_ignores_markup_tags() -> None:
    plain = _srt(("00:00:01,000", "00:00:02,000", "Short line."))
    tagged = _srt(("00:00:01,000", "00:00:02,000", "<i><b>{\\an8}Short line.</b></i>"))
    assert audit_subtitles(plain).max_cps == audit_subtitles(tagged).max_cps


def test_line_length_violation() -> None:
    long_line = "a" * 43
    text = _srt(("00:00:01,000", "00:00:06,000", long_line))
    report = audit_subtitles(text)
    assert (1, "line_too_long") in _codes(report)
    issue = next(i for i in report.issues if i.code == "line_too_long")
    assert issue.actual_value == 43
    assert issue.limit_value == 42
    assert issue.severity == "warn"
    assert report.max_line_length == 43
    ok = _srt(("00:00:01,000", "00:00:06,000", "a" * 42))
    assert "line_too_long" not in [c for _, c in _codes(audit_subtitles(ok))]


def test_more_than_two_lines_violation() -> None:
    text = _srt(("00:00:01,000", "00:00:06,000", "one\ntwo\nthree"))
    report = audit_subtitles(text)
    assert _codes(report) == [(1, "too_many_lines")]
    assert report.issues[0].actual_value == 3
    assert report.issues[0].limit_value == 2
    assert report.max_line_count == 3
    assert audit_subtitles(text, max_lines=3).issues == ()


# --------------------------------------------------------------------------- timing
def test_overlap_violation_is_error() -> None:
    text = _srt(
        ("00:00:01,000", "00:00:04,000", "First line."),
        ("00:00:03,000", "00:00:06,000", "Second line."),
    )
    report = audit_subtitles(text)
    assert _codes(report) == [(2, "cue_overlap")]
    issue = report.issues[0]
    assert issue.severity == "error"
    assert issue.actual_value == 1000
    assert report.passed is False
    assert report.error_count == 1


def test_touching_cues_do_not_overlap() -> None:
    text = _srt(
        ("00:00:01,000", "00:00:03,000", "First line."),
        ("00:00:03,000", "00:00:05,000", "Second line."),
    )
    assert audit_subtitles(text).issues == ()


def test_min_gap_violation() -> None:
    text = _srt(
        ("00:00:01,000", "00:00:03,000", "First line."),
        ("00:00:03,050", "00:00:05,000", "Second line."),
    )
    assert audit_subtitles(text).issues == ()
    report = audit_subtitles(text, min_gap_ms=100)
    assert _codes(report) == [(2, "gap_too_short")]
    assert report.issues[0].actual_value == 50
    assert report.issues[0].limit_value == 100


def test_out_of_order_cues() -> None:
    text = _srt(
        ("00:00:05,000", "00:00:07,000", "Later line."),
        ("00:00:01,000", "00:00:03,000", "Earlier line."),
    )
    report = audit_subtitles(text)
    assert (2, "out_of_order") in _codes(report)


def test_duration_too_short() -> None:
    text = _srt(("00:00:01,000", "00:00:01,300", "Hi."))
    report = audit_subtitles(text)
    assert _codes(report) == [(1, "duration_too_short")]
    assert report.issues[0].actual_value == 300
    assert report.issues[0].limit_value == 500
    boundary = _srt(("00:00:01,000", "00:00:01,500", "Hi."))
    assert audit_subtitles(boundary).issues == ()


def test_duration_too_long() -> None:
    text = _srt(("00:00:01,000", "00:00:09,000", "A slow line."))
    report = audit_subtitles(text)
    assert _codes(report) == [(1, "duration_too_long")]
    assert report.issues[0].actual_value == 8000
    assert report.issues[0].limit_value == 7000
    boundary = _srt(("00:00:01,000", "00:00:08,000", "A slow line."))
    assert audit_subtitles(boundary).issues == ()


def test_empty_cue_is_error() -> None:
    text = _srt(
        ("00:00:01,000", "00:00:03,000", "   "),
        ("00:00:04,000", "00:00:06,000", "<i></i>"),
    )
    report = audit_subtitles(text)
    assert _codes(report) == [(1, "empty_cue"), (2, "empty_cue")]
    assert report.passed is False
    assert report.error_count == 2


@pytest.mark.parametrize(
    "timing",
    [
        "00:00:01,000 --> 00:00:01,000",
        "00:00:03,000 --> 00:00:01,000",
        "00:61:01,000 --> 00:62:00,000",
        "00:00:01,000 --> not-a-time",
        "00:00:01,000 -->",
    ],
)
def test_invalid_timestamps_in_srt(timing: str) -> None:
    text = f"1\n{timing}\nSome text here.\n"
    report = audit_subtitles(text)
    assert (1, "invalid_timestamp") in _codes(report)
    assert report.passed is False


def test_block_without_timing_line_is_invalid() -> None:
    report = audit_subtitles("1\njust some text\n")
    assert _codes(report) == [(1, "invalid_timestamp")]


def test_invalid_cue_does_not_break_neighbour_checks() -> None:
    text = _srt(
        ("00:00:01,000", "00:00:03,000", "First line."),
        ("bad", "00:00:04,000", "Broken."),
        ("00:00:02,500", "00:00:05,000", "Third line."),
    )
    report = audit_subtitles(text)
    codes = _codes(report)
    assert (2, "invalid_timestamp") in codes
    assert (3, "cue_overlap") in codes


# --------------------------------------------------------------------------- formats
def test_webvtt_input_matches_srt() -> None:
    srt = audit_subtitles(CLEAN_SRT)
    vtt = audit_subtitles(CLEAN_VTT)
    assert vtt.to_dict() == srt.to_dict()
    assert vtt.passed is True
    assert vtt.cue_count == 2


def test_webvtt_bom_and_crlf() -> None:
    text = "\ufeff" + CLEAN_VTT.replace("\n", "\r\n")
    assert audit_subtitles(text).to_dict() == audit_subtitles(CLEAN_SRT).to_dict()


def test_webvtt_style_and_region_blocks_skipped() -> None:
    text = (
        "WEBVTT\n\nSTYLE\n::cue { color: white }\n\nREGION\nid:r1\n\n"
        "00:01.000 --> 00:03.000\nHello there, friend.\n"
    )
    report = audit_subtitles(text)
    assert report.cue_count == 1
    assert report.passed is True


def test_cue_dicts_seconds_and_milliseconds() -> None:
    secs = [
        {"start_sec": 1.0, "end_sec": 3.0, "text": "Hello there, friend."},
        {"start_s": 3.5, "end_s": 6.0, "lines": ["Welcome to the valley.", "It is quiet tonight."]},
    ]
    ms = [
        {"start_ms": 1000, "end_ms": 3000, "text": "Hello there, friend."},
        {"start_ms": 3500, "end_ms": 6000, "text": "Welcome to the valley.\nIt is quiet tonight."},
    ]
    expected = audit_subtitles(CLEAN_SRT).to_dict()
    assert audit_subtitles(secs).to_dict() == expected
    assert audit_subtitles(ms).to_dict() == expected
    assert audit_subtitles({"cues": secs}).to_dict() == expected


def test_cue_timestamp_strings_in_dicts() -> None:
    cues = [{"start": "00:00:01,000", "end": "00:00:03,000", "text": "Hello there, friend."}]
    assert audit_subtitles(cues).passed is True
    bad = [{"start": "nope", "end": "00:00:03,000", "text": "Hello."}]
    assert _codes(audit_subtitles(bad)) == [(1, "invalid_timestamp")]


@dataclass(frozen=True)
class _ObjCue:
    index: int
    start_sec: float
    end_sec: float
    text: str


def test_cue_objects_and_tuples() -> None:
    objs = [
        _ObjCue(1, 1.0, 3.0, "Hello there, friend."),
        _ObjCue(2, 3.5, 6.0, "Welcome to the valley.\nIt is quiet tonight."),
    ]
    tuples = [
        (1.0, 3.0, "Hello there, friend."),
        (3.5, 6.0, "Welcome to the valley.\nIt is quiet tonight."),
    ]
    expected = audit_subtitles(CLEAN_SRT).to_dict()
    assert audit_subtitles(objs).to_dict() == expected
    assert audit_subtitles(tuples).to_dict() == expected


def test_cue_dict_missing_or_non_finite_time() -> None:
    report = audit_subtitles([{"start_sec": 1.0, "text": "Hello."}])
    assert _codes(report) == [(1, "invalid_timestamp")]
    report = audit_subtitles([{"start_sec": float("nan"), "end_sec": 2.0, "text": "Hello."}])
    assert _codes(report) == [(1, "invalid_timestamp")]
    report = audit_subtitles([{"start_sec": -1.0, "end_sec": 2.0, "text": "Hello."}])
    assert _codes(report) == [(1, "invalid_timestamp")]


def test_bad_containers_raise() -> None:
    with pytest.raises(SubtitleQaError):
        audit_subtitles(42)
    with pytest.raises(SubtitleQaError):
        audit_subtitles(b"1\n")
    with pytest.raises(SubtitleQaError):
        audit_subtitles(["bare string cue"])
    with pytest.raises(SubtitleQaError):
        audit_subtitles([(1.0, 2.0)])
    with pytest.raises(SubtitleQaError):
        audit_subtitles([{"start_sec": 1.0, "end_sec": 2.0, "text": 5}])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_cps": 0},
        {"max_cps": float("inf")},
        {"max_cps": True},
        {"max_line_length": 0},
        {"max_line_length": 1.5},
        {"max_lines": 0},
        {"min_duration_ms": -1},
        {"max_duration_ms": 0},
        {"min_gap_ms": -5},
        {"min_duration_ms": 8000, "max_duration_ms": 7000},
    ],
)
def test_invalid_limits_raise(kwargs: dict[str, object]) -> None:
    with pytest.raises(SubtitleQaError):
        audit_subtitles(CLEAN_SRT, **kwargs)


# --------------------------------------------------------------------------- determinism
def test_issue_order_is_by_cue_then_code() -> None:
    text = _srt(
        ("00:00:01,000", "00:00:01,200", "one\ntwo\n" + "x" * 50),
        ("00:00:01,100", "00:00:03,000", ""),
    )
    report = audit_subtitles(text)
    codes = _codes(report)
    assert codes == sorted(codes, key=lambda c: (c[0], sq._CODE_RANK[c[1]]))
    assert (1, "too_many_lines") in codes
    assert (1, "line_too_long") in codes
    assert (2, "empty_cue") in codes
    assert (2, "cue_overlap") in codes


def test_deterministic_json_output() -> None:
    text = _srt(
        ("00:00:01,000", "00:00:01,200", "one\ntwo\nthree"),
        ("00:00:01,100", "00:00:03,000", "Second cue text."),
    )
    first = audit_subtitles(text)
    second = audit_subtitles(text)
    assert first == second
    a = json.dumps(first.to_dict(), ensure_ascii=False)
    b = json.dumps(second.to_dict(), ensure_ascii=False)
    assert a == b
    assert first.to_json() == second.to_json()
    assert list(first.to_dict()) == [
        "passed",
        "cue_count",
        "error_count",
        "warning_count",
        "max_cps",
        "max_line_length",
        "max_line_count",
        "issues",
    ]
    assert list(first.issues[0].to_dict()) == [
        "cue_index",
        "code",
        "severity",
        "message",
        "actual_value",
        "limit_value",
    ]
    assert json.loads(a)["error_count"] == first.error_count


def test_report_counts_match_issues() -> None:
    text = _srt(
        ("00:00:01,000", "00:00:04,000", "First."),
        ("00:00:03,000", "00:00:03,200", ""),
    )
    report = audit_subtitles(text)
    assert report.error_count == sum(1 for i in report.issues if i.severity == "error")
    assert report.warning_count == sum(1 for i in report.issues if i.severity == "warn")
    assert report.passed is (report.error_count == 0)


# --------------------------------------------------------------------------- hygiene
def test_no_network_imports_suppressions_or_host_paths() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "aiohttp"}
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & banned
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned
        for token in ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma"):
            assert token not in text.lower()
        assert HOST not in text and HOME not in text


def test_no_private_or_retired_terms() -> None:
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        for term in hygiene.RETIRED_TERMS:
            assert term.lower() not in text.lower()


def test_module_imports_without_bytecode_side_effects() -> None:
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.qa.subtitle_qa as m; print(len(m.__all__))"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        encoding="utf-8",
    )
    assert proc.stdout.strip() == "4"
