"""Offline tests for animepipe.qa.screen_direction (Wave 4 Slice 17)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, cast

import pytest

from animepipe.qa.screen_direction import (
    AXIS_BRIDGE_TRANSITIONS,
    CODE_AXIS_CROSSING,
    CODE_EYELINE_MISMATCH,
    CODE_FACING_FLIP,
    CODE_KEY_LIGHT_FLIP,
    CODE_UNKNOWN_EYELINE_MODE,
    CODE_UNKNOWN_VALUE,
    ContinuityFinding,
    ContinuityReport,
    ScreenDirectionError,
    check_screen_direction,
    normalize_axis_side,
)


def _shot(shot_id: str, **fields: object) -> dict:
    base: dict = {
        "shot_id": shot_id,
        "route": "puppet_2d",
        "screen_direction": "L_to_R",
        "transition": "cut",
    }
    base.update(fields)
    return base


def _codes(report: ContinuityReport) -> list[str]:
    return [f.code for f in report.findings]


# ---------------------------------------------------------------- clean sequences


def test_consistent_sequence_passes_with_no_findings() -> None:
    shots = [
        _shot("s1", facing_direction="left", eyeline="right", key_light_side="left"),
        _shot("s2", facing_direction="left", eyeline="right", key_light_side="left"),
        _shot("s3", facing_direction="screen_left", eyeline="screen_right", key_light="left"),
    ]
    report = check_screen_direction(shots)
    assert report.passed is True
    assert report.findings == ()
    assert report.shots_checked == 3
    assert report.boundaries_checked == 2
    assert report.error_count == 0
    assert report.warning_count == 0


def test_empty_and_single_shot_sequences_pass() -> None:
    assert check_screen_direction([]).passed is True
    single = check_screen_direction([_shot("s1")])
    assert single.passed is True
    assert single.boundaries_checked == 0
    assert single.shots_checked == 1


def test_shots_without_optional_metadata_are_skipped() -> None:
    report = check_screen_direction([_shot("s1"), _shot("s2"), _shot("s3")])
    assert report.passed is True
    assert report.findings == ()


# ---------------------------------------------------------------- axis


def test_unmotivated_axis_crossing_is_error() -> None:
    report = check_screen_direction([_shot("s1"), _shot("s2", screen_direction="R_to_L")])
    assert report.passed is False
    assert _codes(report) == [CODE_AXIS_CROSSING]
    finding = report.findings[0]
    assert finding.severity == "error"
    assert finding.check == "axis"
    assert finding.index == 1
    assert finding.from_id == "s1"
    assert finding.to_id == "s2"
    assert finding.details["from_side"] == "left"
    assert finding.details["to_side"] == "right"


def test_neutral_bridge_shot_allows_axis_crossing() -> None:
    shots = [
        _shot("s1"),
        _shot("s2", screen_direction="neutral"),
        _shot("s3", screen_direction="R_to_L"),
    ]
    assert check_screen_direction(shots).passed is True


@pytest.mark.parametrize("transition", sorted(AXIS_BRIDGE_TRANSITIONS))
def test_bridge_transitions_allow_axis_crossing(transition: str) -> None:
    shots = [_shot("s1"), _shot("s2", screen_direction="R_to_L", transition=transition)]
    assert check_screen_direction(shots).passed is True


def test_motivated_flag_allows_axis_crossing() -> None:
    shots = [_shot("s1"), _shot("s2", screen_direction="R_to_L", axis_crossing_motivated=True)]
    assert check_screen_direction(shots).passed is True


def test_neutral_bridge_is_consumed_after_next_shot() -> None:
    shots = [
        _shot("s1"),
        _shot("s2", screen_direction="neutral"),
        _shot("s3", screen_direction="R_to_L"),
        _shot("s4", screen_direction="L_to_R"),
    ]
    report = check_screen_direction(shots)
    assert _codes(report) == [CODE_AXIS_CROSSING]
    assert report.findings[0].index == 3


def test_axis_side_fallback_keys_are_used_when_screen_direction_absent() -> None:
    shots = [
        {"shot_id": "s1", "axis_side": "left", "transition": "cut"},
        {"shot_id": "s2", "camera_side": "right", "transition": "cut"},
    ]
    report = check_screen_direction(shots)
    assert _codes(report) == [CODE_AXIS_CROSSING]


def test_unknown_axis_value_warns_and_does_not_fail() -> None:
    shots = [_shot("s1"), _shot("s2", screen_direction="sideways"), _shot("s3")]
    report = check_screen_direction(shots)
    assert report.passed is True
    assert _codes(report) == [CODE_UNKNOWN_VALUE]
    assert report.findings[0].severity == "warning"
    assert report.warning_count == 1


def test_scene_change_resets_axis_track() -> None:
    shots = [
        _shot("s1", scene_id="a"),
        _shot("s2", scene_id="b", screen_direction="R_to_L"),
    ]
    assert check_screen_direction(shots).passed is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("L_to_R", "left"),
        ("r-to-l", "right"),
        ("Neutral", "neutral"),
        ("camera_left", "left"),
        ("bogus", None),
        (None, None),
    ],
)
def test_normalize_axis_side(value: object, expected: str | None) -> None:
    assert normalize_axis_side(value) == expected


# ---------------------------------------------------------------- facing


def test_facing_direction_flip_is_error() -> None:
    shots = [_shot("s1", facing_direction="left"), _shot("s2", facing_direction="right")]
    report = check_screen_direction(shots)
    assert report.passed is False
    assert _codes(report) == [CODE_FACING_FLIP]
    assert report.findings_for("facing") == report.findings


def test_facing_flip_bridged_by_neutral_shot_between() -> None:
    shots = [
        _shot("s1", facing_direction="left"),
        _shot("s2", screen_direction="neutral"),
        _shot("s3", facing_direction="right"),
    ]
    assert check_screen_direction(shots).passed is True


def test_facing_flip_bridged_by_camera_cross() -> None:
    shots = [
        _shot("s1", facing="left"),
        _shot("s2", facing="right", transition="camera_cross"),
    ]
    assert check_screen_direction(shots).passed is True


def test_facing_neutral_value_bridges() -> None:
    shots = [
        _shot("s1", facing_direction="left"),
        _shot("s2", facing_direction="front"),
        _shot("s3", facing_direction="right"),
    ]
    assert check_screen_direction(shots).passed is True


def test_unknown_facing_value_warns() -> None:
    shots = [_shot("s1", facing_direction="left"), _shot("s2", facing_direction="diagonal")]
    report = check_screen_direction(shots)
    assert report.passed is True
    assert _codes(report) == [CODE_UNKNOWN_VALUE]
    assert report.findings[0].check == "facing"


# ---------------------------------------------------------------- eyeline


def test_same_mode_eyeline_change_is_mismatch() -> None:
    shots = [_shot("s1", eyeline="left"), _shot("s2", eyeline="right")]
    report = check_screen_direction(shots)
    assert _codes(report) == [CODE_EYELINE_MISMATCH]
    assert report.findings[0].details["mode"] == "same"
    assert report.findings[0].details["expected_side"] == "left"


def test_opposite_mode_reverse_shot_with_opposite_eyelines_passes() -> None:
    shots = [
        _shot("s1", eyeline="right"),
        _shot("s2", eyeline="left", eyeline_match="opposite"),
    ]
    assert check_screen_direction(shots).passed is True


def test_opposite_mode_with_same_eyelines_is_mismatch() -> None:
    shots = [
        _shot("s1", eyeline="right"),
        _shot("s2", eyeline_direction="right", eyeline_match="reverse"),
    ]
    report = check_screen_direction(shots)
    assert _codes(report) == [CODE_EYELINE_MISMATCH]
    finding = report.findings[0]
    assert finding.details["mode"] == "opposite"
    assert finding.details["expected_side"] == "left"


def test_reverse_shot_flag_selects_opposite_mode() -> None:
    shots = [_shot("s1", eyeline="left"), _shot("s2", eyeline="left", reverse_shot=True)]
    assert _codes(check_screen_direction(shots)) == [CODE_EYELINE_MISMATCH]
    ok = [_shot("s1", eyeline="left"), _shot("s2", eyeline="right", reverse_shot=True)]
    assert check_screen_direction(ok).passed is True


def test_eyeline_mismatch_bridged_by_whip_pan() -> None:
    shots = [
        _shot("s1", eyeline="left"),
        _shot("s2", eyeline="right", transition="whip_pan"),
    ]
    assert check_screen_direction(shots).passed is True


def test_non_lateral_eyeline_bridges() -> None:
    shots = [
        _shot("s1", eyeline="left"),
        _shot("s2", eyeline="camera"),
        _shot("s3", eyeline="right"),
    ]
    assert check_screen_direction(shots).passed is True


def test_unknown_eyeline_mode_warns_and_assumes_same() -> None:
    shots = [_shot("s1", eyeline="left"), _shot("s2", eyeline="left", eyeline_match="weird")]
    report = check_screen_direction(shots)
    assert report.passed is True
    assert _codes(report) == [CODE_UNKNOWN_EYELINE_MODE]


# ---------------------------------------------------------------- key light


def test_key_light_side_flip_is_error() -> None:
    shots = [_shot("s1", key_light_side="left"), _shot("s2", key_light_side="right")]
    report = check_screen_direction(shots)
    assert _codes(report) == [CODE_KEY_LIGHT_FLIP]
    assert report.findings[0].check == "key_light"


def test_key_light_flip_with_motivated_flag_passes() -> None:
    shots = [
        _shot("s1", key_light_side="left"),
        _shot("s2", key_light="right", axis_crossing_motivated=True),
    ]
    assert check_screen_direction(shots).passed is True


def test_key_light_scene_change_resets() -> None:
    shots = [
        _shot("s1", scene_id="x", key_light_side="left"),
        _shot("s2", scene_id="y", key_light_side="right"),
    ]
    assert check_screen_direction(shots).passed is True


# ---------------------------------------------------------------- ordering, inputs, beats


def test_multiple_findings_sorted_by_index_then_check() -> None:
    shots = [
        _shot("s1", facing_direction="left", eyeline="left", key_light_side="left"),
        _shot(
            "s2",
            screen_direction="R_to_L",
            facing_direction="right",
            eyeline="right",
            key_light_side="right",
        ),
    ]
    report = check_screen_direction(shots)
    assert _codes(report) == [
        CODE_AXIS_CROSSING,
        CODE_FACING_FLIP,
        CODE_EYELINE_MISMATCH,
        CODE_KEY_LIGHT_FLIP,
    ]
    assert report.error_count == 4


def test_beat_sheet_metadata_is_merged_by_shot_id() -> None:
    shots = [_shot("s1"), _shot("s2")]
    beats = {
        "beats": [
            {"beat_id": "b1", "shot_id": "s1", "facing_direction": "left"},
            {"beat_id": "b2", "shot_id": "s2", "facing_direction": "right"},
        ]
    }
    report = check_screen_direction(shots, beat_sheet=beats)
    assert _codes(report) == [CODE_FACING_FLIP]
    assert check_screen_direction(shots, beat_sheet=beats["beats"]).findings == report.findings


def test_sequence_mapping_with_nested_beat_sheet() -> None:
    container = {
        "shots": [_shot("s1"), _shot("s2")],
        "beat_sheet": {"beats": [
            {"shot_id": "s1", "key_light_side": "left"},
            {"shot_id": "s2", "key_light_side": "right"},
        ]},
    }
    assert _codes(check_screen_direction(container)) == [CODE_KEY_LIGHT_FLIP]


def test_nested_shot_contract_wrapper_is_read() -> None:
    shots = [
        {"shot_contract": _shot("s1")},
        {"shot_contract": _shot("s2", screen_direction="R_to_L")},
    ]
    assert _codes(check_screen_direction(shots)) == [CODE_AXIS_CROSSING]


@pytest.mark.parametrize(
    "bad",
    ["not a list", 42, {"no_shots": []}, [1, 2]],
)
def test_structurally_invalid_input_raises(bad: object) -> None:
    with pytest.raises(ScreenDirectionError):
        check_screen_direction(cast(Any, bad))


def test_invalid_beat_sheet_raises() -> None:
    with pytest.raises(ScreenDirectionError):
        check_screen_direction([_shot("s1")], beat_sheet={"beats": "nope"})


def test_input_is_not_mutated_and_repeat_runs_are_identical() -> None:
    shots = [_shot("s1", eyeline="left"), _shot("s2", eyeline="right")]
    snapshot = copy.deepcopy(shots)
    first = check_screen_direction(shots)
    second = check_screen_direction(shots)
    assert shots == snapshot
    assert first == second
    assert first.to_dict() == second.to_dict()


def test_to_dict_is_json_serializable_and_deterministic(tmp_path: Path) -> None:
    shots = [_shot("s1"), _shot("s2", screen_direction="R_to_L", facing_direction="zz")]
    report = check_screen_direction(shots)
    data = report.to_dict()
    out = tmp_path / "continuity.json"
    out.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["passed"] is False
    assert loaded["finding_count"] == 2
    assert loaded["error_count"] == 1
    assert loaded["warning_count"] == 1
    assert list(loaded["findings"][0]["details"]) == sorted(loaded["findings"][0]["details"])
    assert report.issues == report.findings
    assert isinstance(report.findings[0], ContinuityFinding)


def test_module_has_no_network_imports_or_forbidden_tokens() -> None:
    import animepipe.qa.screen_direction as mod

    source = Path(mod.__file__).read_text(encoding="utf-8")
    for banned in ("requests", "urllib", "http.client", "socket", "/" + "workspace/"):
        assert banned not in source
