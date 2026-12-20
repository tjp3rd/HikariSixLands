"""Offline tests for animepipe.qa.safe_zone (Wave 5 Slice 12)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import animepipe.qa.safe_zone as safe_zone
from animepipe.qa.safe_zone import (
    KIND_INSET_MARGIN,
    KIND_OUTSIDE_FRAME,
    KIND_UI_OCCLUSION,
    PLATFORM_SAFE_ZONES,
    SafeZoneError,
    SafeZoneReport,
    SafeZoneSpec,
    SafeZoneViolation,
    audit_frame_safe_zones,
    check_box_safe_zone,
)
from tests.private_term_hashes import contains_private_term

EXPECTED_EXPORTS = {
    "PLATFORM_SAFE_ZONES",
    "SafeZoneReport",
    "SafeZoneSpec",
    "SafeZoneViolation",
    "audit_frame_safe_zones",
    "check_box_safe_zone",
}


def _kinds(report: SafeZoneReport) -> list[tuple[str, str]]:
    return [(v.kind, v.zone) for v in report.violations]


def test_exports_match_slice_contract() -> None:
    assert set(safe_zone.__all__) == EXPECTED_EXPORTS
    for name in EXPECTED_EXPORTS:
        assert hasattr(safe_zone, name)


def test_platform_presets_present_and_read_only() -> None:
    assert set(PLATFORM_SAFE_ZONES) == {
        "broadcast_16_9",
        "vertical_short",
        "square_feed",
        "portrait_4_5",
    }
    assert PLATFORM_SAFE_ZONES["broadcast_16_9"].aspect_ratio == "16:9"
    assert PLATFORM_SAFE_ZONES["vertical_short"].aspect_ratio == "9:16"
    assert PLATFORM_SAFE_ZONES["square_feed"].aspect_ratio == "1:1"
    assert PLATFORM_SAFE_ZONES["portrait_4_5"].aspect_ratio == "4:5"
    assert PLATFORM_SAFE_ZONES["broadcast_16_9"].occluded_regions == ()
    for name in ("vertical_short", "square_feed", "portrait_4_5"):
        assert PLATFORM_SAFE_ZONES[name].occluded_regions
    with pytest.raises(TypeError):
        PLATFORM_SAFE_ZONES["other"] = PLATFORM_SAFE_ZONES["square_feed"]


def test_preset_dicts_are_deterministic_and_json_safe() -> None:
    for spec in PLATFORM_SAFE_ZONES.values():
        first = json.dumps(spec.to_dict(), sort_keys=True)
        assert first == json.dumps(spec.to_dict(), sort_keys=True)
        data = json.loads(first)
        assert data["platform"] == spec.platform
        assert data["frame_width"] is None


def test_broadcast_safe_box_passes() -> None:
    report = audit_frame_safe_zones(
        [{"id": "title", "x": 200, "y": 200, "width": 400, "height": 100}],
        "broadcast_16_9",
        1920,
        1080,
    )
    assert report.passed
    assert report.violations == ()
    assert report.elements_checked == 1
    assert report.safe_rect == (96, 54, 1824, 1026)
    assert report.to_dict()["safe_rect_px"] == {
        "x": 96,
        "y": 54,
        "width": 1728,
        "height": 972,
        "area": 1679616,
    }
    assert report.to_dict()["occluded_area_px"] == 1920 * 1080 - 1728 * 972


def test_touching_safe_edge_is_not_a_violation() -> None:
    report = audit_frame_safe_zones([(96, 54, 100, 100)], "broadcast_16_9", 1920, 1080)
    assert report.passed


def test_corner_margin_overlap_reports_exact_pixels_and_union() -> None:
    report = audit_frame_safe_zones([(90, 50, 100, 100)], "broadcast_16_9", 1920, 1080)
    assert not report.passed
    assert _kinds(report) == [(KIND_INSET_MARGIN, "left"), (KIND_INSET_MARGIN, "top")]
    left, top = (v.to_dict()["overlap_px"] for v in report.violations)
    assert left == {"x": 90, "y": 50, "width": 6, "height": 100, "area": 600}
    assert top == {"x": 90, "y": 50, "width": 100, "height": 4, "area": 400}
    element = report.to_dict()["elements"][0]
    # 600 + 400 minus the 6x4 corner counted twice.
    assert element["violated_area_px"] == 976
    assert element["violated_fraction"] == pytest.approx(0.0976)


def test_vertical_top_bar_and_left_inset() -> None:
    report = audit_frame_safe_zones(
        [{"id": "t", "x": 10, "y": 100, "width": 200, "height": 50}],
        "vertical_short",
        1080,
        1920,
    )
    assert _kinds(report) == [(KIND_INSET_MARGIN, "left"), (KIND_UI_OCCLUSION, "top_bar")]
    assert report.violations[0].to_dict()["overlap_px"]["width"] == 33.2
    assert report.violations[0].overlap_area_px == 1660
    assert report.violations[1].overlap_area_px == 10000
    assert report.elements[0].to_dict()["violated_area_px"] == 10000


def test_vertical_right_actions_and_right_inset() -> None:
    report = audit_frame_safe_zones([[900, 700, 170, 600]], "vertical_short", 1080, 1920)
    assert _kinds(report) == [
        (KIND_INSET_MARGIN, "right"),
        (KIND_UI_OCCLUSION, "right_actions"),
    ]
    actions = report.violations[1].to_dict()["overlap_px"]
    assert actions == {"x": 918, "y": 700, "width": 152, "height": 600, "area": 91200}
    assert report.elements[0].to_dict()["violated_area_px"] == 91200


def test_bottom_caption_regions() -> None:
    square = audit_frame_safe_zones([(300, 950, 200, 50)], "square_feed", 1080, 1080)
    assert _kinds(square) == [(KIND_UI_OCCLUSION, "bottom_caption")]
    assert square.violations[0].overlap_area_px == 200 * 28  # caption starts at 0.90 * 1080 = 972
    portrait = audit_frame_safe_zones([(300, 1300, 200, 20)], "portrait_4_5", 1080, 1350)
    assert _kinds(portrait) == [(KIND_INSET_MARGIN, "bottom"), (KIND_UI_OCCLUSION, "bottom_caption")]
    assert portrait.violations[0].to_dict()["overlap_px"]["y"] == 1300


def test_outside_frame_reports_outside_area_only() -> None:
    report = audit_frame_safe_zones([(-20, 500, 100, 100)], "vertical_short", 1080, 1920)
    assert _kinds(report) == [(KIND_OUTSIDE_FRAME, "frame"), (KIND_INSET_MARGIN, "left")]
    outside = report.violations[0]
    assert outside.to_dict()["overlap_px"] == {
        "x": -20,
        "y": 500,
        "width": 20,
        "height": 100,
        "area": 2000,
    }
    assert report.violations[1].overlap_area_px == pytest.approx(4320)
    assert report.elements[0].to_dict()["violated_area_px"] == pytest.approx(6320)


def test_box_outside_on_two_sides_uses_exact_non_rectangular_area() -> None:
    # Extends 10 px past the left edge and 10 px past the top edge.
    report = audit_frame_safe_zones([(-10, -10, 30, 30)], "broadcast_16_9", 1920, 1080)
    outside = report.violations[0]
    assert outside.kind == KIND_OUTSIDE_FRAME
    # Left strip 10x30 plus top strip 20x10 = 300 + 200.
    assert outside.overlap_area_px == 500
    assert outside.to_dict()["overlap_px"]["area"] == 500


def test_box_entirely_outside_frame() -> None:
    report = audit_frame_safe_zones([(2000, 2000, 10, 10)], "broadcast_16_9", 1920, 1080)
    assert _kinds(report) == [(KIND_OUTSIDE_FRAME, "frame")]
    assert report.violations[0].overlap_area_px == 100
    assert report.elements[0].to_dict()["violated_fraction"] == 1.0


def test_box_formats_are_equivalent() -> None:
    expected = audit_frame_safe_zones([(90, 50, 100, 100)], "broadcast_16_9", 1920, 1080)
    variants = [
        {"x": 90, "y": 50, "w": 100, "h": 100},
        {"left": 90, "top": 50, "right": 190, "bottom": 150},
        {"bbox": [90, 50, 100, 100]},
        {"box": {"x": 90, "y": 50, "width": 100, "height": 100}},
        {"x": "90", "y": 50.0, "width": 100, "height": 100},
    ]
    for variant in variants:
        got = audit_frame_safe_zones([variant], "broadcast_16_9", 1920, 1080)
        assert got.to_dict() == expected.to_dict()


def test_single_mapping_element_and_empty_elements() -> None:
    single = audit_frame_safe_zones({"name": "logo", "x": 0, "y": 0, "width": 10, "height": 10}, "square_feed", 1080, 1080)
    assert single.elements_checked == 1
    assert single.elements[0].element_id == "logo"
    empty = audit_frame_safe_zones([], "square_feed", 1080, 1080)
    assert empty.passed and empty.elements_checked == 0
    none = audit_frame_safe_zones(None, "square_feed", 1080, 1080)
    assert none.passed and none.elements_checked == 0


def test_platform_name_normalization_and_spec_argument() -> None:
    a = audit_frame_safe_zones([(200, 200, 50, 50)], "Broadcast-16-9", 1920, 1080)
    b = audit_frame_safe_zones([(200, 200, 50, 50)], PLATFORM_SAFE_ZONES["broadcast_16_9"], 1920, 1080)
    assert a.to_dict() == b.to_dict()


def test_check_box_safe_zone_with_bound_spec() -> None:
    spec = PLATFORM_SAFE_ZONES["broadcast_16_9"].with_frame(1920, 1080)
    assert isinstance(spec, SafeZoneSpec)
    assert spec.frame_width == 1920 and spec.frame_height == 1080
    report = check_box_safe_zone({"element_id": "sub", "x": 90, "y": 50, "width": 100, "height": 100}, spec)
    audit = audit_frame_safe_zones(
        [{"element_id": "sub", "x": 90, "y": 50, "width": 100, "height": 100}],
        "broadcast_16_9",
        1920,
        1080,
    )
    assert report.to_dict() == audit.to_dict()
    assert all(isinstance(v, SafeZoneViolation) for v in report.violations)
    assert report.violations_for("sub") == report.violations
    assert report.violation_count == 2


def test_check_box_safe_zone_requires_frame_and_spec_type() -> None:
    with pytest.raises(SafeZoneError):
        check_box_safe_zone((0, 0, 10, 10), PLATFORM_SAFE_ZONES["square_feed"])
    with pytest.raises(SafeZoneError):
        check_box_safe_zone((0, 0, 10, 10), "square_feed")


@pytest.mark.parametrize(
    "box",
    [
        (0, 0, 0, 10),
        (0, 0, 10, -1),
        (0, 0, 10),
        {"x": 1, "y": 2},
        {"left": 10, "top": 0, "right": 5, "bottom": 5},
        {"x": True, "y": 0, "width": 5, "height": 5},
        {"x": float("nan"), "y": 0, "width": 5, "height": 5},
        {"x": float("inf"), "y": 0, "width": 5, "height": 5},
        "0,0,10,10",
        None,
    ],
)
def test_invalid_boxes_raise(box: object) -> None:
    with pytest.raises(SafeZoneError):
        audit_frame_safe_zones([box], "square_feed", 1080, 1080)


@pytest.mark.parametrize("width,height", [(0, 1080), (1920, -1), (1920.5, 1080), (True, 1080), ("1920", 1080)])
def test_invalid_frame_sizes_raise(width: object, height: object) -> None:
    with pytest.raises(SafeZoneError):
        audit_frame_safe_zones([], "broadcast_16_9", width, height)


def test_unknown_platform_and_bad_elements_raise() -> None:
    with pytest.raises(SafeZoneError, match="unknown platform"):
        audit_frame_safe_zones([], "cinema", 1920, 1080)
    with pytest.raises(SafeZoneError):
        audit_frame_safe_zones([], 5, 1920, 1080)
    with pytest.raises(SafeZoneError):
        audit_frame_safe_zones("not elements", "square_feed", 1080, 1080)


def test_invalid_custom_specs_raise() -> None:
    base = PLATFORM_SAFE_ZONES["square_feed"]
    bad_inset = SafeZoneSpec("custom", "1:1", 0.6, 0.05, 0.5, 0.05)
    with pytest.raises(SafeZoneError):
        audit_frame_safe_zones([], bad_inset, 100, 100)
    negative = SafeZoneSpec("custom", "1:1", -0.1, 0.05, 0.05, 0.05)
    with pytest.raises(SafeZoneError):
        audit_frame_safe_zones([], negative, 100, 100)
    outside = SafeZoneSpec(
        "custom", "1:1", 0.05, 0.05, 0.05, 0.05, (safe_zone.OccludedRegion("r", 0.9, 0.0, 0.2, 0.1),)
    )
    with pytest.raises(SafeZoneError):
        audit_frame_safe_zones([], outside, 100, 100)
    dup = SafeZoneSpec(
        "custom",
        "1:1",
        0.05,
        0.05,
        0.05,
        0.05,
        (safe_zone.OccludedRegion("r", 0.0, 0.0, 0.2, 0.1), safe_zone.OccludedRegion("r", 0.5, 0.5, 0.2, 0.1)),
    )
    with pytest.raises(SafeZoneError):
        audit_frame_safe_zones([], dup, 100, 100)
    assert base.platform == "square_feed"


def test_custom_spec_is_honoured() -> None:
    spec = SafeZoneSpec("custom", "1:1", 0.0, 0.0, 0.0, 0.0, ())
    report = audit_frame_safe_zones([(0, 0, 10, 10)], spec, 100, 100)
    assert report.passed
    assert report.platform == "custom"
    assert report.to_dict()["occluded_area_px"] == 0


def test_report_dict_is_deterministic_and_inputs_not_mutated() -> None:
    elements = [
        {"id": "b", "x": 0, "y": 0, "width": 100, "height": 100},
        {"id": "a", "x": 500, "y": 500, "width": 50, "height": 50},
    ]
    snapshot = copy.deepcopy(elements)
    first = audit_frame_safe_zones(elements, "vertical_short", 1080, 1920).to_dict()
    second = audit_frame_safe_zones(elements, "vertical_short", 1080, 1920).to_dict()
    assert json.dumps(first) == json.dumps(second)
    assert elements == snapshot
    assert first["failing_element_ids"] == ["b"]
    assert first["violations_by_kind"] == dict(sorted(first["violations_by_kind"].items()))
    json.loads(json.dumps(first))


def test_module_source_has_no_private_terms_or_network() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/qa/safe_zone.py", "tests/test_safe_zone.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert not contains_private_term(text)
    source = (root / "animepipe/qa/safe_zone.py").read_text(encoding="utf-8")
    for banned in ("import socket", "import urllib", "import http", "import requests", "import httpx"):
        assert banned not in source
