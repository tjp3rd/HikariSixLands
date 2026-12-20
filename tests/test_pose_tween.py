"""Tests for animepipe.performance.pose_tween (Wave 7 Slice 10).

Offline and deterministic. No subprocesses, no network, $0.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import math
from pathlib import Path

import pytest

from animepipe.performance import pose_tween
from animepipe.performance.pose_tween import (
    PoseKeyframe,
    PoseTweenError,
    TweenCurve,
    TweenCurveKind,
    evaluate_curve,
    interpolate_pose,
    sample_pose_track,
)

MODULE_PATH = Path(pose_tween.__file__)
TEST_PATH = Path(__file__)
NAN = float("nan")
INF = float("inf")


def kf(frame: int, **kw: object) -> PoseKeyframe:
    return PoseKeyframe(frame=frame, **kw)


# --------------------------------------------------------------------------- api / models


def test_public_api() -> None:
    assert pose_tween.__all__ == [
        "PoseTweenError",
        "TweenCurveKind",
        "TweenCurve",
        "PoseKeyframe",
        "evaluate_curve",
        "interpolate_pose",
        "sample_pose_track",
    ]
    assert issubclass(PoseTweenError, ValueError)
    assert {k.value for k in TweenCurveKind} == set(pose_tween.CURVE_KINDS)


def test_keyframe_defaults_frozen_and_immutable_joints() -> None:
    pose = kf(0)
    assert dict(pose.joints) == {}
    assert (pose.root_x, pose.root_y, pose.scale_x, pose.scale_y) == (0.0, 0.0, 1.0, 1.0)
    assert pose.curve == TweenCurve("linear")
    with pytest.raises(dataclasses.FrozenInstanceError):
        pose.frame = 3
    pose2 = kf(1, joints={"arm": 10})
    with pytest.raises(TypeError):
        pose2.joints["arm"] = 5


def test_keyframe_dict_roundtrip_sorted() -> None:
    pose = kf(4, joints={"b": 2, "a": {"y": 1, "angle_deg": 30}}, curve="ease_in")
    data = pose.to_dict()
    assert list(data["joints"]) == ["a", "b"]
    assert list(data["joints"]["a"]) == ["angle_deg", "y"]
    assert json.loads(json.dumps(data)) == data
    assert PoseKeyframe.from_dict(data) == pose
    assert PoseKeyframe.from_dict(pose) is pose


@pytest.mark.parametrize(
    "bad",
    [{"frame": 0, "extra": 1}, {"joints": {}}, "x", 5],
)
def test_keyframe_from_dict_rejects_bad(bad: object) -> None:
    with pytest.raises(PoseTweenError):
        PoseKeyframe.from_dict(bad)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"frame": -1},
        {"frame": 1.5},
        {"frame": True},
        {"frame": "1"},
        {"frame": 0, "root_x": NAN},
        {"frame": 0, "root_y": INF},
        {"frame": 0, "scale_x": -INF},
        {"frame": 0, "scale_y": True},
        {"frame": 0, "scale_y": "2"},
        {"frame": 0, "joints": [1]},
        {"frame": 0, "joints": {"": 1}},
        {"frame": 0, "joints": {"a b": 1}},
        {"frame": 0, "joints": {"arm": NAN}},
        {"frame": 0, "joints": {"arm": INF}},
        {"frame": 0, "joints": {"arm": "10"}},
        {"frame": 0, "joints": {"arm": [1, 2]}},
        {"frame": 0, "joints": {"arm": {}}},
        {"frame": 0, "joints": {"arm": {"x": NAN}}},
        {"frame": 0, "joints": {"arm": {"": 1}}},
        {"frame": 0, "curve": "warp"},
        {"frame": 0, "curve": 3},
    ],
)
def test_keyframe_rejects_bad_fields(kwargs: dict) -> None:
    with pytest.raises(PoseTweenError):
        PoseKeyframe(**kwargs)


def test_keyframe_rejects_huge_int() -> None:
    with pytest.raises(PoseTweenError):
        kf(0, root_x=10**400)


# --------------------------------------------------------------------------- curves


def test_curve_coercion_forms() -> None:
    assert TweenCurve.from_value("ease_out").kind == "ease_out"
    assert TweenCurve.from_value(TweenCurveKind.HOLD).kind == "hold"
    c = TweenCurve("power", power=3)
    assert TweenCurve.from_value(c) is c
    m = TweenCurve.from_value({"kind": "cubic_bezier", "bezier": [0.1, 0.2, 0.3, 0.4]})
    assert m.bezier == (0.1, 0.2, 0.3, 0.4)
    assert TweenCurve.from_value({"kind": "power", "power": 4}).power == 4.0
    assert c.to_dict() == {"kind": "power", "power": 3.0, "bezier": [0.25, 0.1, 0.25, 1.0]}


@pytest.mark.parametrize(
    "bad",
    [
        "warp",
        None,
        7,
        TweenCurve.__new__,  # not a curve
        {"power": 2},
        {"kind": "linear", "zzz": 1},
        {"kind": "cubic_bezier", "bezier": [0, 0, 1]},
        {"kind": "cubic_bezier", "bezier": 5},
        ("linear", 2.0),
        TweenCurve,
    ],
)
def test_curve_coercion_rejects(bad: object) -> None:
    with pytest.raises(PoseTweenError):
        TweenCurve.from_value(bad)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"kind": "power", "power": 0},
        {"kind": "power", "power": -1},
        {"kind": "power", "power": NAN},
        {"kind": "cubic_bezier", "bezier": [-0.1, 0, 1, 1]},
        {"kind": "cubic_bezier", "bezier": [0, 0, 1.1, 1]},
        {"kind": "cubic_bezier", "bezier": [0, INF, 1, 1]},
        {"kind": "cubic_bezier", "bezier": "abcd"},
    ],
)
def test_curve_rejects_bad_params(kwargs: dict) -> None:
    with pytest.raises(PoseTweenError):
        TweenCurve(**kwargs)


@pytest.mark.parametrize(
    "curve",
    ["linear", "ease_in", "ease_out", "ease_in_out", "step", "hold", "power", "cubic_bezier"],
)
def test_every_curve_endpoints_and_monotone(curve: str) -> None:
    assert evaluate_curve(curve, 0.0) == 0.0
    assert evaluate_curve(curve, 1.0) == 1.0
    assert evaluate_curve(curve, -5.0) == 0.0
    assert evaluate_curve(curve, 5.0) == 1.0
    values = [evaluate_curve(curve, i / 20) for i in range(21)]
    assert all(b >= a - 1e-12 for a, b in zip(values, values[1:], strict=False))


def test_curve_shapes() -> None:
    assert evaluate_curve("linear", 0.25) == pytest.approx(0.25)
    assert evaluate_curve("ease_in", 0.5) == pytest.approx(0.25)
    assert evaluate_curve("ease_out", 0.5) == pytest.approx(0.75)
    assert evaluate_curve("ease_in_out", 0.5) == pytest.approx(0.5)
    assert evaluate_curve("ease_in_out", 0.25) == pytest.approx(0.15625)
    assert evaluate_curve("step", 0.49) == 0.0
    assert evaluate_curve("step", 0.5) == 1.0
    assert evaluate_curve("hold", 0.99) == 0.0
    assert evaluate_curve(TweenCurve("power", power=3), 0.5) == pytest.approx(0.125)
    assert evaluate_curve(TweenCurve("power", power=1), 0.3) == pytest.approx(0.3)
    lin = TweenCurve("cubic_bezier", bezier=(0.0, 0.0, 1.0, 1.0))
    for t in (0.1, 0.37, 0.8):
        assert evaluate_curve(lin, t) == pytest.approx(t, abs=1e-9)
    ease = evaluate_curve("cubic_bezier", 0.5)
    assert 0.5 < ease < 1.0


@pytest.mark.parametrize("t", [NAN, INF, "0.5", None, True])
def test_evaluate_curve_rejects_bad_t(t: object) -> None:
    with pytest.raises(PoseTweenError):
        evaluate_curve("linear", t)


# --------------------------------------------------------------------------- interpolation


def test_linear_interpolation_all_fields() -> None:
    a = kf(0, joints={"arm": 0.0, "leg": {"x": 0.0, "rot_deg": 10.0}},
           root_x=0, root_y=10, scale_x=1, scale_y=1)
    b = kf(10, joints={"arm": 100.0, "leg": {"x": 5.0, "rot_deg": 30.0}},
           root_x=20, root_y=0, scale_x=2, scale_y=3)
    mid = interpolate_pose(a, b, 5)
    assert mid.frame == 5
    assert mid.joints["arm"] == pytest.approx(50.0)
    assert mid.joints["leg"]["x"] == pytest.approx(2.5)
    assert mid.joints["leg"]["rot_deg"] == pytest.approx(20.0)
    assert (mid.root_x, mid.root_y, mid.scale_x, mid.scale_y) == (10.0, 5.0, 1.5, 2.0)


def test_easing_applied_from_start_keyframe_curve() -> None:
    a = kf(0, joints={"arm": 0.0}, curve="ease_in")
    b = kf(10, joints={"arm": 100.0}, curve="step")
    assert interpolate_pose(a, b, 5).joints["arm"] == pytest.approx(25.0)
    c = kf(0, joints={"arm": 0.0}, curve={"kind": "power", "power": 3})
    assert interpolate_pose(c, b, 5).joints["arm"] == pytest.approx(12.5)
    d = kf(0, joints={"arm": 0.0}, curve=TweenCurve("cubic_bezier", bezier=(0, 0, 1, 1)))
    assert interpolate_pose(d, b, 5).joints["arm"] == pytest.approx(50.0, abs=1e-4)


def test_hold_and_step_curves() -> None:
    b = kf(10, joints={"arm": 90.0}, root_x=10)
    hold = kf(0, joints={"arm": 0.0}, root_x=0, curve="hold")
    for f in range(0, 10):
        got = interpolate_pose(hold, b, f)
        assert got.joints["arm"] == 0.0 and got.root_x == 0.0
    assert interpolate_pose(hold, b, 10).joints["arm"] == 90.0
    step = kf(0, joints={"arm": 0.0}, root_x=0, curve="step")
    for f in range(0, 5):
        assert interpolate_pose(step, b, f).joints["arm"] == 0.0
    for f in range(5, 11):
        assert interpolate_pose(step, b, f).joints["arm"] == 90.0


def test_shortest_angle_wrap_350_to_10() -> None:
    a = kf(0, joints={"head": 350.0, "neck": {"angle": 350.0, "x": 350.0}})
    b = kf(10, joints={"head": 10.0, "neck": {"angle": 10.0, "x": 10.0}})
    mid = interpolate_pose(a, b, 5)
    assert mid.joints["head"] == pytest.approx(0.0)
    assert mid.joints["neck"]["angle"] == pytest.approx(0.0)
    assert mid.joints["neck"]["x"] == pytest.approx(180.0)
    q = interpolate_pose(a, b, 2)
    assert q.joints["head"] == pytest.approx(-6.0)
    assert interpolate_pose(a, b, 0).joints["head"] == 350.0


def test_shortest_angle_negative_direction_and_long_way() -> None:
    a = kf(0, joints={"head": 10.0})
    b = kf(10, joints={"head": 350.0})
    assert interpolate_pose(a, b, 5).joints["head"] == pytest.approx(0.0)
    long = interpolate_pose(a, b, 5, shortest_angle=False)
    assert long.joints["head"] == pytest.approx(180.0)
    a2 = kf(0, joints={"head": 350.0})
    b2 = kf(10, joints={"head": 10.0})
    assert interpolate_pose(a2, b2, 5, shortest_angle=False).joints["head"] == pytest.approx(180.0)


def test_exactly_180_difference_is_deterministic_negative() -> None:
    a = kf(0, joints={"h": 0.0})
    b = kf(4, joints={"h": 180.0})
    assert interpolate_pose(a, b, 1).joints["h"] == pytest.approx(-45.0)
    out = interpolate_pose(a, b, 2).joints["h"]
    assert -180.0 <= out < 180.0


def test_boundary_clamping() -> None:
    a = kf(5, joints={"arm": 10.0}, root_x=1)
    b = kf(15, joints={"arm": 20.0}, root_x=2)
    before = interpolate_pose(a, b, 0)
    assert before.frame == 0 and before.joints["arm"] == 10.0 and before.root_x == 1.0
    at_a = interpolate_pose(a, b, 5)
    assert at_a.frame == 5 and at_a.joints["arm"] == 10.0
    at_b = interpolate_pose(a, b, 15)
    assert at_b.frame == 15 and at_b.joints["arm"] == 20.0
    after = interpolate_pose(a, b, 99)
    assert after.frame == 99 and after.joints["arm"] == 20.0 and after.root_x == 2.0


def test_interpolation_accepts_mappings() -> None:
    got = interpolate_pose({"frame": 0, "joints": {"a": 0}}, {"frame": 2, "joints": {"a": 10}}, 1)
    assert got.joints["a"] == pytest.approx(5.0)
    with pytest.raises(PoseTweenError, match="kf_a"):
        interpolate_pose({"joints": {}}, kf(2), 1)
    with pytest.raises(PoseTweenError):
        interpolate_pose(5, kf(2), 1)


@pytest.mark.parametrize(
    "a,b,frame,kw",
    [
        (kf(5), kf(5), 5, {}),
        (kf(5), kf(2), 3, {}),
        (kf(0), kf(2), -1, {}),
        (kf(0), kf(2), 1.0, {}),
        (kf(0), kf(2), True, {}),
        (kf(0), kf(2), 1, {"shortest_angle": 1}),
        (kf(0, joints={"a": 1}), kf(2, joints={"b": 1}), 1, {}),
        (kf(0, joints={"a": 1}), kf(2, joints={"a": {"x": 1}}), 1, {}),
        (kf(0, joints={"a": {"x": 1}}), kf(2, joints={"a": {"y": 1}}), 1, {}),
    ],
)
def test_interpolation_rejects_invalid(a: PoseKeyframe, b: PoseKeyframe, frame: object,
                                       kw: dict) -> None:
    with pytest.raises(PoseTweenError):
        interpolate_pose(a, b, frame, **kw)


def test_mismatched_joints_ok_when_clamped() -> None:
    a = kf(0, joints={"a": 1})
    b = kf(2, joints={"b": 1})
    assert interpolate_pose(a, b, 0).joints["a"] == 1


# --------------------------------------------------------------------------- track sampling


def track() -> list[PoseKeyframe]:
    return [
        kf(0, joints={"arm": 0.0}),
        kf(10, joints={"arm": 100.0}, curve="hold"),
        kf(20, joints={"arm": 120.0}),
    ]


def test_sample_track_basic() -> None:
    out = sample_pose_track(track(), 0, 20, step=5)
    assert [p.frame for p in out] == [0, 5, 10, 15, 20]
    assert [p.joints["arm"] for p in out] == [0.0, 50.0, 100.0, 100.0, 120.0]


def test_sample_track_clamps_outside_and_grid() -> None:
    t = [kf(5, joints={"arm": 1.0}), kf(9, joints={"arm": 5.0})]
    out = sample_pose_track(t, 3, 12, step=2)
    assert [p.frame for p in out] == [3, 5, 7, 9, 11]
    assert [p.joints["arm"] for p in out] == [1.0, 1.0, 3.0, 5.0, 5.0]
    single = sample_pose_track([kf(4, joints={"x": 2.0})], 0, 2)
    assert [p.joints["x"] for p in single] == [2.0, 2.0, 2.0]


def test_sample_track_exact_keyframe_and_mappings() -> None:
    out = sample_pose_track([{"frame": 0, "joints": {"a": 0}}, {"frame": 4, "joints": {"a": 4}},
                             {"frame": 8, "joints": {"a": 0}}], 4, 4)
    assert len(out) == 1 and out[0].joints["a"] == 4.0


def test_sample_track_shortest_flag() -> None:
    t = [kf(0, joints={"h": 350.0}), kf(10, joints={"h": 10.0})]
    assert sample_pose_track(t, 5, 5)[0].joints["h"] == pytest.approx(0.0)
    assert sample_pose_track(t, 5, 5, shortest_angle=False)[0].joints["h"] == pytest.approx(180.0)


@pytest.mark.parametrize(
    "keys,start,end,kw",
    [
        ([], 0, 5, {}),
        ([kf(0), kf(0)], 0, 5, {}),
        ([kf(5), kf(5)], 0, 5, {}),
        ([kf(5), kf(2)], 0, 5, {}),
        ("abc", 0, 5, {}),
        ({"frame": 0}, 0, 5, {}),
        ([kf(0), {"frame": -1}], 0, 5, {}),
        ([kf(0), 7], 0, 5, {}),
        ([kf(0)], 5, 2, {}),
        ([kf(0)], -1, 2, {}),
        ([kf(0)], 0, 2.5, {}),
        ([kf(0)], 0, 2, {"step": 0}),
        ([kf(0)], 0, 2, {"step": -1}),
        ([kf(0)], 0, 2, {"step": True}),
        ([kf(0)], 0, 2, {"shortest_angle": "yes"}),
        ([kf(0)], True, 2, {}),
    ],
)
def test_sample_track_rejects_invalid(keys: object, start: object, end: object, kw: dict) -> None:
    with pytest.raises(PoseTweenError):
        sample_pose_track(keys, start, end, **kw)


# --------------------------------------------------------------------------- determinism


def test_determinism_and_json_stable() -> None:
    t = track()
    first = [p.to_dict() for p in sample_pose_track(t, 0, 20)]
    second = [p.to_dict() for p in sample_pose_track(track(), 0, 20)]
    assert json.dumps(first) == json.dumps(second)
    assert len(first) == 21
    for item in first:
        for v in item["joints"].values():
            assert math.isfinite(v)


def test_outputs_rounded_and_no_negative_zero() -> None:
    a = kf(0, joints={"arm": 0.0})
    b = kf(3, joints={"arm": -1.0})
    got = interpolate_pose(a, b, 1).joints["arm"]
    assert got == pytest.approx(-0.333333)
    tiny = interpolate_pose(kf(0, joints={"a": -1e-9}), kf(2, joints={"a": -1e-9}), 1)
    assert math.copysign(1.0, tiny.joints["a"]) == 1.0


# --------------------------------------------------------------------------- guardrails


def test_no_network_imports_suppressions_or_host_paths() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "aiohttp",
              "subprocess"}
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert not imported & banned
        for token in ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma"):
            assert token not in text.lower()
        assert ("/" + "workspace" + "/") not in text and ("/" + "home/box") not in text


def test_no_private_or_retired_terms() -> None:
    from private_term_hashes import private_term_hit_count

    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        low = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in low
