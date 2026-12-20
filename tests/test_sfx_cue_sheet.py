"""Tests for contract/sfx_cue_sheet.py: SFX cue-sheet validation, timecodes and EDL markers."""

from __future__ import annotations

import ast
import dataclasses
import json
import re
import sys
from pathlib import Path

import pytest

from animepipe.contract import sfx_cue_sheet as scs
from animepipe.contract.sfx_cue_sheet import (
    GAIN_DB_MAX,
    GAIN_DB_MIN,
    SFX_CATEGORIES,
    SfxCue,
    SfxCueSheet,
    SfxCueSheetError,
    export_sfx_edl_markers,
    ms_to_timecode,
    validate_sfx_cue_sheet,
)
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "animepipe" / "contract" / "sfx_cue_sheet.py"
TEST_PATH = Path(__file__).resolve()

TC_RE = re.compile(r"^\d{2}:\d{2}:\d{2}:\d{2}$")
EVENT_RE = re.compile(
    r"^(\d{3})  (\S+)\s+A\s+C\s+(\S+) (\S+) (\S+) (\S+)$"
)


def _cues() -> tuple[SfxCue, ...]:
    return (
        SfxCue("amb_wind", "ambience", 0, 10000, -18.0, "AMB", "audio/wind.wav", "loop"),
        SfxCue("step_01", "foley", 1000, 250, 0.0, "FOL", "audio/step.wav", "left foot"),
        SfxCue("hit_01", "impact", 2500, 500, 3.0, "SFX", None, ""),
        SfxCue("spark_01", "magic", 4000, 1500, -6.0, "SFX", "audio/spark.wav", "glow"),
    )


def _sheet(fps: float = 24.0) -> SfxCueSheet:
    return SfxCueSheet("ep01_sfx", fps, 10000, _cues())


def _replace_cue(index: int, **changes: object) -> SfxCueSheet:
    cues = list(_cues())
    cues[index] = dataclasses.replace(cues[index], **changes)
    return dataclasses.replace(_sheet(), cues=tuple(cues))


def test_public_api_exports():
    assert set(scs.__all__) == {
        "DEFAULT_EDL_TITLE",
        "GAIN_DB_MAX",
        "GAIN_DB_MIN",
        "MAX_EDL_EVENTS",
        "SFX_CATEGORIES",
        "SFX_CUE_SHEET_VERSION",
        "SfxCue",
        "SfxCueSheet",
        "SfxCueSheetError",
        "export_sfx_edl_markers",
        "ms_to_timecode",
        "validate_sfx_cue_sheet",
    }
    for name in scs.__all__:
        assert getattr(scs, name) is not None
    assert SFX_CATEGORIES == ("foley", "ambience", "impact", "ui", "magic")


def test_dataclasses_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        _cues()[0].cue_id = "x"
    with pytest.raises(dataclasses.FrozenInstanceError):
        _sheet().fps = 30.0


def test_valid_sheet_passes():
    assert validate_sfx_cue_sheet(_sheet()) == []
    assert validate_sfx_cue_sheet(_sheet().to_dict()) == []
    empty = SfxCueSheet("empty", 25, 1000, ())
    assert validate_sfx_cue_sheet(empty) == []
    ui = SfxCueSheet("ui", 30, 1000, (SfxCue("click", "ui", 999, 1),))
    assert validate_sfx_cue_sheet(ui) == []


def test_gain_bounds_inclusive():
    assert validate_sfx_cue_sheet(_replace_cue(0, gain_db=GAIN_DB_MIN)) == []
    assert validate_sfx_cue_sheet(_replace_cue(0, gain_db=GAIN_DB_MAX)) == []


@pytest.mark.parametrize(
    "sheet,fragment",
    [
        (dataclasses.replace(_sheet(), sheet_id=""), "sheet_id must be a non-empty"),
        (dataclasses.replace(_sheet(), sheet_id="  "), "sheet_id must be a non-empty"),
        (dataclasses.replace(_sheet(), sheet_id=5), "sheet_id must be a non-empty"),
        (dataclasses.replace(_sheet(), sheet_id="bad id"), "sheet_id must match"),
        (dataclasses.replace(_sheet(), fps=0), "fps must be a positive"),
        (dataclasses.replace(_sheet(), fps=-24), "fps must be a positive"),
        (dataclasses.replace(_sheet(), fps=float("nan")), "fps must be a positive"),
        (dataclasses.replace(_sheet(), fps=float("inf")), "fps must be a positive"),
        (dataclasses.replace(_sheet(), fps="24"), "fps must be a positive"),
        (dataclasses.replace(_sheet(), fps=True), "fps must be a positive"),
        (dataclasses.replace(_sheet(), fps=0.2), "fps must round to at least 1"),
        (dataclasses.replace(_sheet(), total_duration_ms=0), "total_duration_ms"),
        (dataclasses.replace(_sheet(), total_duration_ms=10.5), "total_duration_ms"),
        (dataclasses.replace(_sheet(), total_duration_ms=True), "total_duration_ms"),
        (_replace_cue(1, cue_id=""), "cue_id must be a non-empty"),
        (_replace_cue(1, cue_id="a b"), "cue_id must match"),
        (_replace_cue(1, category="music"), "category must be one of"),
        (_replace_cue(1, start_ms=-1), "start_ms must be a non-negative integer"),
        (_replace_cue(1, start_ms=1.5), "start_ms must be a non-negative integer"),
        (_replace_cue(1, start_ms=True), "start_ms must be a non-negative integer"),
        (_replace_cue(1, duration_ms=0), "duration_ms must be a positive integer"),
        (_replace_cue(1, duration_ms=-5), "duration_ms must be a positive integer"),
        (_replace_cue(1, duration_ms=2.5), "duration_ms must be a positive integer"),
        (_replace_cue(0, duration_ms=10001), "cue ends after total_duration_ms"),
        (_replace_cue(3, start_ms=9000, duration_ms=1001), "cue ends after total_duration_ms"),
        (_replace_cue(1, gain_db=GAIN_DB_MAX + 0.1), "gain_db must be within"),
        (_replace_cue(1, gain_db=GAIN_DB_MIN - 0.1), "gain_db must be within"),
        (_replace_cue(1, gain_db=float("nan")), "gain_db must be a finite number"),
        (_replace_cue(1, gain_db="0"), "gain_db must be a finite number"),
        (_replace_cue(1, track=""), "track must be a non-empty string"),
        (_replace_cue(1, track=3), "track must be a non-empty string"),
        (_replace_cue(1, asset_ref=""), "asset_ref must be null"),
        (_replace_cue(1, notes=None), "notes must be a string"),
        (_replace_cue(2, cue_id="step_01"), "duplicate cue_id 'step_01'"),
    ],
)
def test_validation_failure_modes(sheet, fragment):
    errors = validate_sfx_cue_sheet(sheet)
    assert errors
    assert any(fragment in e for e in errors), errors


def test_cue_ending_exactly_at_total_is_valid():
    assert validate_sfx_cue_sheet(_replace_cue(3, start_ms=8500, duration_ms=1500)) == []


def test_ordering_must_be_deterministic():
    cues = _cues()
    shuffled = dataclasses.replace(_sheet(), cues=(cues[1], cues[0], cues[2], cues[3]))
    errors = validate_sfx_cue_sheet(shuffled)
    assert any("ordered by start_ms" in e for e in errors)


def test_same_start_orders_by_track_then_cue_id():
    a = SfxCue("b_cue", "foley", 100, 50, track="A")
    b = SfxCue("a_cue", "foley", 100, 50, track="B")
    assert validate_sfx_cue_sheet(SfxCueSheet("s", 24, 1000, (a, b))) == []
    assert validate_sfx_cue_sheet(SfxCueSheet("s", 24, 1000, (b, a))) != []
    c = SfxCue("a_cue", "foley", 100, 50, track="A")
    assert validate_sfx_cue_sheet(SfxCueSheet("s", 24, 1000, (c, a))) == []
    assert validate_sfx_cue_sheet(SfxCueSheet("s", 24, 1000, (a, c))) != []


def test_validation_never_raises_on_bad_types():
    for bad in (None, 5, "x", [], object()):
        assert validate_sfx_cue_sheet(bad)
    assert validate_sfx_cue_sheet(dataclasses.replace(_sheet(), cues=("nope",)))
    assert validate_sfx_cue_sheet(dataclasses.replace(_sheet(), cues="nope"))
    assert validate_sfx_cue_sheet({"sheet_id": "s"})
    assert validate_sfx_cue_sheet({"sheet_id": "s", "fps": 24, "total_duration_ms": 1, "cues": [1]})


def test_json_round_trip():
    sheet = _sheet(29.97)
    doc = sheet.to_dict()
    text = json.dumps(doc, sort_keys=True)
    again = SfxCueSheet.from_dict(json.loads(text))
    assert again == sheet
    assert again.to_dict() == doc
    assert json.dumps(SfxCueSheet.from_dict(doc).to_dict(), sort_keys=True) == text
    assert doc["sheet_version"] == "1.0"
    assert SfxCue.from_dict(doc["cues"][0]) == sheet.cues[0]


def test_from_dict_structural_errors():
    base = _sheet().to_dict()
    for bad in (
        [],
        {**base, "extra": 1},
        {**base, "sheet_version": "9.9"},
        {k: v for k, v in base.items() if k != "fps"},
        {**base, "cues": "x"},
        {**base, "cues": [{"cue_id": "a"}]},
        {**base, "cues": [{**base["cues"][0], "zz": 1}]},
    ):
        with pytest.raises(SfxCueSheetError):
            SfxCueSheet.from_dict(bad)
    with pytest.raises(SfxCueSheetError):
        SfxCue.from_dict("x")


@pytest.mark.parametrize(
    "ms,fps,expected",
    [
        (0, 24, "00:00:00:00"),
        (500, 24, "00:00:00:12"),
        (1000, 24, "00:00:01:00"),
        (1000, 25, "00:00:01:00"),
        (1000, 30, "00:00:01:00"),
        (1040, 25, "00:00:01:01"),
        (1020, 24, "00:00:01:00"),
        (1021, 24, "00:00:01:01"),
        (1500, 30, "00:00:01:15"),
        (60000, 24, "00:01:00:00"),
        (3600000, 30, "01:00:00:00"),
        (3661500, 25, "01:01:01:13"),
        (1000, 23.976, "00:00:01:00"),
        (1000, 29.97, "00:00:01:00"),
    ],
)
def test_smpte_timecode_conversion(ms, fps, expected):
    tc = ms_to_timecode(ms, fps)
    assert tc == expected
    assert TC_RE.match(tc)


@pytest.mark.parametrize("ms,fps", [(-1, 24), (1.5, 24), (True, 24), (0, 0), (0, -1), (0, "24")])
def test_smpte_timecode_rejects_bad_input(ms, fps):
    with pytest.raises(SfxCueSheetError):
        ms_to_timecode(ms, fps)


def test_smpte_timecode_rejects_beyond_99_hours():
    with pytest.raises(SfxCueSheetError):
        ms_to_timecode(100 * 3600 * 1000, 24)


def test_edl_marker_export_format():
    text = export_sfx_edl_markers(_sheet())
    lines = text.split("\n")
    assert lines[0] == "TITLE: EP01_SFX"
    assert lines[1] == "FCM: NON-DROP FRAME"
    assert lines[2] == ""
    assert text.endswith("\n")
    events = [m for m in (EVENT_RE.match(line) for line in lines) if m]
    assert [m.group(1) for m in events] == ["001", "002", "003", "004"]
    assert events[0].group(2) == "AMB"
    assert events[1].group(3) == "00:00:01:00"
    assert events[1].group(4) == "00:00:01:06"
    assert events[1].group(3) == events[1].group(5)
    assert events[1].group(4) == events[1].group(6)
    for m in events:
        for g in m.groups()[2:]:
            assert TC_RE.match(g)
    assert "* FROM CLIP NAME: audio/step.wav" in lines
    assert "* FROM CLIP NAME: hit_01" in lines
    assert "* COMMENT: [FOLEY] step_01 gain=+0.0dB | left foot" in lines
    assert "* COMMENT: [IMPACT] hit_01 gain=+3.0dB" in lines
    assert "* LOC: 00:00:01:00 FOLEY step_01" in lines


@pytest.mark.parametrize(
    "fps,step_out",
    [(24, "00:00:01:06"), (25, "00:00:01:06"), (30, "00:00:01:08")],
)
def test_edl_timecodes_follow_fps(fps, step_out):
    text = export_sfx_edl_markers(_sheet(fps))
    line = next(line for line in text.split("\n") if line.startswith("002"))
    assert line.split()[-3] == step_out


def test_edl_short_cue_is_at_least_one_frame():
    sheet = SfxCueSheet("s", 24, 1000, (SfxCue("tiny", "ui", 0, 1),))
    line = export_sfx_edl_markers(sheet).split("\n")[3]
    assert line.split()[-3] == "00:00:00:01"


def test_edl_export_is_deterministic_and_title_option():
    a = export_sfx_edl_markers(_sheet())
    b = export_sfx_edl_markers(SfxCueSheet.from_dict(json.loads(json.dumps(_sheet().to_dict()))))
    assert a == b
    assert export_sfx_edl_markers(_sheet().to_dict()) == a
    assert export_sfx_edl_markers(_sheet(), title="My  Cues").startswith("TITLE: My Cues\n")
    assert export_sfx_edl_markers(_sheet(), title="  ").startswith("TITLE: SFX_CUES\n")
    with pytest.raises(SfxCueSheetError):
        export_sfx_edl_markers(_sheet(), title=7)


def test_edl_export_rejects_invalid_sheet():
    with pytest.raises(SfxCueSheetError, match="invalid SFX cue sheet"):
        export_sfx_edl_markers(_replace_cue(1, duration_ms=0))
    with pytest.raises(SfxCueSheetError):
        export_sfx_edl_markers({"sheet_id": "s"})


def test_edl_export_rejects_too_many_cues():
    cues = tuple(SfxCue(f"c{i:04d}", "foley", i, 1) for i in range(1000))
    with pytest.raises(SfxCueSheetError, match="999"):
        export_sfx_edl_markers(SfxCueSheet("big", 24, 5000, cues))


def test_edl_sanitizes_track_and_notes():
    sheet = SfxCueSheet(
        "s", 24, 1000, (SfxCue("c1", "foley", 0, 100, track="fx track-1", notes="a\n*b"),)
    )
    text = export_sfx_edl_markers(sheet)
    assert "FX_TRACK" in text
    assert "* COMMENT: [FOLEY] c1 gain=+0.0dB | a b" in text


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
        for sup in ("# " + "noqa", "# " + "type:", "# " + "pragma"):
            assert sup not in text
