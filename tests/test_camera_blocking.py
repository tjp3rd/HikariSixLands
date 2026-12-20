"""Tests for animepipe.performance.camera_blocking (180-degree blocking planner)."""

from __future__ import annotations

import ast
import json
import math
from dataclasses import replace
from pathlib import Path

import pytest

from animepipe.performance import camera_blocking as cb
from animepipe.performance.camera_blocking import (
    BlockingPlan,
    CameraSetup,
    StageActor,
    plan_dialogue_blocking,
    validate_blocking_plan,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(cb.__file__)
TEST_PATH = Path(__file__)

HOST = "/" + "workspace" + "/"
HOME = "/" + "home" + "/"
RETIRED = ("ani" + "mpipe", "Shot" + "Manifest", "Sheet" + "Manifest", "I" + "GS")

REQUIRED_EXPORTS = {
    "StageActor",
    "CameraSetup",
    "BlockingPlan",
    "plan_dialogue_blocking",
    "validate_blocking_plan",
}


def _two() -> list[StageActor]:
    return [StageActor("a", 0.0, 0.0), StageActor("b", 2.0, 0.0)]


def _codes(report: dict) -> list[str]:
    return [f["code"] for f in report["findings"]]


def _flip(setup: CameraSetup) -> CameraSetup:
    """Mirror a setup across the horizontal line of action y = 0."""
    return replace(setup, y=-setup.y, look_at_y=-setup.look_at_y)


def _pos(setup: CameraSetup, actor_id: str) -> dict:
    return next(p for p in setup.screen_positions if p["actor_id"] == actor_id)


def _eye(setup: CameraSetup, actor_id: str) -> str:
    return next(e["eyeline"] for e in setup.eyelines if e["actor_id"] == actor_id)


# --------------------------------------------------------------------------- #
# Exports and data types
# --------------------------------------------------------------------------- #
def test_required_exports_in_all() -> None:
    assert REQUIRED_EXPORTS <= set(cb.__all__)
    for name in cb.__all__:
        assert hasattr(cb, name)


def test_stage_actor_from_dict_and_round_trip() -> None:
    actor = StageActor.from_dict({"actor_id": "a", "x": 1, "y": 2, "facing_deg": 450})
    assert actor.facing_deg == 90.0
    assert StageActor.from_dict(actor.to_dict()) == actor


@pytest.mark.parametrize(
    "bad",
    [
        {"actor_id": "", "x": 0, "y": 0},
        {"actor_id": "a b", "x": 0, "y": 0},
        {"actor_id": "a", "x": float("nan"), "y": 0},
        {"actor_id": "a", "x": True, "y": 0},
        {"actor_id": "a", "x": 0},
        {"actor_id": "a", "x": 0, "y": 0, "extra": 1},
        {"actor_id": "a", "x": 0, "y": 0, "facing_deg": float("inf")},
    ],
)
def test_stage_actor_rejects_bad_input(bad: dict) -> None:
    with pytest.raises(cb.CameraBlockingError):
        StageActor.from_dict(bad)


def test_camera_setup_rejects_bad_values() -> None:
    setup = plan_dialogue_blocking(_two()).setups[0]
    with pytest.raises(cb.CameraBlockingError):
        replace(setup, shot_type="crane")
    with pytest.raises(cb.CameraBlockingError):
        replace(setup, lens_fov_deg=180.0)
    with pytest.raises(cb.CameraBlockingError):
        replace(setup, subject_ids=("a", "a"))
    with pytest.raises(cb.CameraBlockingError):
        replace(setup, axis_crossing_motivated="yes")
    with pytest.raises(cb.CameraBlockingError):
        CameraSetup.from_dict({**setup.to_dict(), "unknown": 1})


# --------------------------------------------------------------------------- #
# Planning geometry
# --------------------------------------------------------------------------- #
def test_plan_structure_and_order() -> None:
    plan = plan_dialogue_blocking(_two(), scene_id="scene-1")
    assert isinstance(plan, BlockingPlan)
    assert plan.scene_id == "scene-1"
    assert plan.primary_pair == ("a", "b")
    assert plan.axis_side == "left"
    assert [s.setup_id for s in plan.setups] == ["master", "ots_a_a", "ots_b_b"]
    assert plan.shot_order == ("master", "ots_a_a", "ots_b_b")
    assert [s.shot_type for s in plan.setups] == ["master", "over_the_shoulder",
                                                   "over_the_shoulder"]
    assert plan.setups[1].foreground_id == "b"
    assert plan.setups[2].foreground_id == "a"
    assert plan.allow_paid is False
    assert plan.line_of_action["length"] == 2.0
    assert plan.line_of_action["angle_deg"] == 0.0


def test_left_side_places_all_cameras_left_with_opposed_eyelines() -> None:
    plan = plan_dialogue_blocking(_two(), axis_side="left")
    master, shot_a, shot_b = plan.setups
    for setup in plan.setups:
        assert setup.axis_side == "left"
        assert setup.side_offset > 0
        assert setup.y > 0
    assert _pos(master, "a")["screen_side"] == "right"
    assert _pos(master, "b")["screen_side"] == "left"
    assert plan.screen_direction == "R_to_L"
    assert _eye(shot_a, "a") == "left"
    assert _eye(shot_b, "b") == "right"


def test_right_side_mirrors_left_side() -> None:
    plan = plan_dialogue_blocking(_two(), axis_side="right")
    master, shot_a, shot_b = plan.setups
    for setup in plan.setups:
        assert setup.axis_side == "right"
        assert setup.side_offset < 0
        assert setup.y < 0
    assert _pos(master, "a")["screen_side"] == "left"
    assert _pos(master, "b")["screen_side"] == "right"
    assert plan.screen_direction == "L_to_R"
    assert _eye(shot_a, "a") == "right"
    assert _eye(shot_b, "b") == "left"


def test_over_the_shoulder_keeps_foreground_partner_in_frame_and_closer() -> None:
    _, shot_a, shot_b = plan_dialogue_blocking(_two()).setups
    fg_b = _pos(shot_a, "b")
    assert fg_b["in_frame"] is True
    assert fg_b["depth"] < _pos(shot_a, "a")["depth"]
    assert _pos(shot_a, "a")["screen_side"] == "center"
    fg_a = _pos(shot_b, "a")
    assert fg_a["in_frame"] is True
    assert fg_a["depth"] < _pos(shot_b, "b")["depth"]


def test_single_coverage_style() -> None:
    plan = plan_dialogue_blocking(_two(), coverage_style="single")
    assert [s.setup_id for s in plan.setups] == ["master", "single_a_a", "single_b_b"]
    _, shot_a, shot_b = plan.setups
    assert shot_a.foreground_id is None
    assert _pos(shot_a, "b")["in_frame"] is False
    assert _eye(shot_a, "a") == "left"
    assert _eye(shot_b, "b") == "right"
    assert validate_blocking_plan(plan)["passed"] is True


@pytest.mark.parametrize("angle", [0, 30, 90, 135, 180, 250, 315])
@pytest.mark.parametrize("side", ["left", "right"])
def test_plan_is_rotation_invariant(angle: int, side: str) -> None:
    rad = math.radians(angle)
    def rot(x: float, y: float) -> tuple[float, float]:
        return (x * math.cos(rad) - y * math.sin(rad), x * math.sin(rad) + y * math.cos(rad))

    base = plan_dialogue_blocking(_two(), axis_side=side)
    ax, ay = rot(0.0, 0.0)
    bx, by = rot(2.0, 0.0)
    turned = plan_dialogue_blocking(
        [StageActor("a", ax, ay), StageActor("b", bx, by)], axis_side=side
    )
    assert turned.screen_direction == base.screen_direction
    for s0, s1 in zip(base.setups, turned.setups, strict=True):
        assert s1.axis_side == s0.axis_side
        assert s1.screen_direction == s0.screen_direction
        for actor_id in ("a", "b"):
            assert _pos(s1, actor_id)["screen_x"] == pytest.approx(
                _pos(s0, actor_id)["screen_x"], abs=1e-5
            )
            assert _eye(s1, actor_id) == _eye(s0, actor_id)
    assert validate_blocking_plan(turned)["passed"] is True


def test_three_actors_with_explicit_primary_pair() -> None:
    actors = [
        {"actor_id": "a", "x": 0, "y": 0},
        {"actor_id": "c", "x": 1, "y": -3},
        {"actor_id": "b", "x": 2, "y": 0},
    ]
    plan = plan_dialogue_blocking(actors, primary_pair=["b", "a"])
    assert plan.primary_pair == ("b", "a")
    master = plan.setups[0]
    assert set(master.subject_ids) == {"a", "b", "c"}
    for setup in plan.setups:
        assert setup.axis_side == "left"
    assert all(_pos(master, i)["in_frame"] for i in ("a", "b", "c"))
    assert validate_blocking_plan(plan)["passed"] is True


def test_explicit_facing_changes_eyeline() -> None:
    # Actor a faces away from b (toward -x); on the left side that reads screen right.
    actors = [StageActor("a", 0.0, 0.0, facing_deg=180.0), StageActor("b", 2.0, 0.0)]
    _, shot_a, _ = plan_dialogue_blocking(actors).setups
    assert _eye(shot_a, "a") == "right"


def test_plan_is_deterministic_and_json_serializable() -> None:
    first = plan_dialogue_blocking(_two()).to_dict()
    second = plan_dialogue_blocking(_two()).to_dict()
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert BlockingPlan.from_dict(first).to_dict() == first
    assert first["schema"] == cb.PLAN_SCHEMA


@pytest.mark.parametrize(
    "kwargs",
    [
        {"allow_paid": True},
        {"allow_paid": "no"},
        {"axis_side": "center"},
        {"coverage_style": "drone"},
        {"lens_fov_deg": 0},
        {"lens_fov_deg": 200},
        {"master_margin": 0.5},
        {"scene_id": "bad id"},
        {"primary_pair": ["a"]},
        {"primary_pair": ["a", "a"]},
        {"primary_pair": ["a", "zz"]},
    ],
)
def test_plan_rejects_bad_options(kwargs: dict) -> None:
    with pytest.raises(cb.CameraBlockingError):
        plan_dialogue_blocking(_two(), **kwargs)


@pytest.mark.parametrize(
    "actors",
    [
        [],
        [StageActor("a", 0, 0)],
        [StageActor("a", 0, 0), StageActor("a", 1, 0)],
        [StageActor("a", 1, 1), StageActor("b", 1, 1)],
        "ab",
        [StageActor("a", 0, 0), 5],
    ],
)
def test_plan_rejects_bad_actors(actors: object) -> None:
    with pytest.raises(cb.CameraBlockingError):
        plan_dialogue_blocking(actors)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("style", ["over_the_shoulder", "single"])
def test_planned_output_validates_clean(side: str, style: str) -> None:
    plan = plan_dialogue_blocking(_two(), axis_side=side, coverage_style=style)
    report = validate_blocking_plan(plan)
    assert report == {
        "passed": True,
        "errors": [],
        "warnings": [],
        "findings": [],
        "setups_checked": 3,
    }
    assert validate_blocking_plan(plan.to_dict()) == report


def test_validate_detects_unbridged_axis_crossing() -> None:
    plan = plan_dialogue_blocking(_two())
    master, shot_a, shot_b = plan.setups
    report = validate_blocking_plan(replace(plan, setups=(master, shot_a, _flip(shot_b))))
    assert report["passed"] is False
    assert "axis_180_crossing" in _codes(report)
    crossing = next(f for f in report["findings"] if f["code"] == "axis_180_crossing")
    assert crossing["setup_id"] == shot_b.setup_id


@pytest.mark.parametrize(
    "bridge",
    [
        {"axis_crossing_motivated": True},
        {"transition": "whip_pan"},
        {"transition": "camera_cross"},
        {"screen_direction": "neutral"},
    ],
)
def test_validate_accepts_bridged_axis_crossing(bridge: dict) -> None:
    plan = plan_dialogue_blocking(_two())
    master, shot_a, shot_b = plan.setups
    crossed = replace(_flip(shot_b), **bridge)
    report = validate_blocking_plan(replace(plan, setups=(master, shot_a, crossed)))
    assert "axis_180_crossing" not in _codes(report)
    assert report["passed"] is True


def test_validate_neutral_bridge_setup_between_sides() -> None:
    plan = plan_dialogue_blocking(_two())
    master, shot_a, shot_b = plan.setups
    on_line = replace(shot_a, setup_id="neutral_bridge", y=0.0, shot_type="neutral",
                      screen_direction="neutral")
    crossed = replace(_flip(shot_b))
    report = validate_blocking_plan(replace(plan, setups=(master, shot_a, on_line, crossed)))
    assert "axis_180_crossing" not in _codes(report)


def test_validate_respects_shot_order() -> None:
    plan = plan_dialogue_blocking(_two())
    master, shot_a, shot_b = plan.setups
    crossed = _flip(shot_b)
    reordered = replace(plan, setups=(master, shot_a, crossed),
                        shot_order=(master.setup_id, crossed.setup_id, shot_a.setup_id))
    assert "axis_180_crossing" in _codes(validate_blocking_plan(reordered))


def test_validate_detects_matching_reverse_eyelines() -> None:
    plan = plan_dialogue_blocking(_two())
    master, shot_a, shot_b = plan.setups
    bad = replace(shot_b, eyelines=({"actor_id": "a", "eyeline": "left"},
                                    {"actor_id": "b", "eyeline": "left"}))
    report = validate_blocking_plan(replace(plan, setups=(master, shot_a, bad)))
    assert report["passed"] is False
    assert "eyeline_not_opposite" in _codes(report)
    assert "eyeline_geography_mismatch" in _codes(report)


def test_validate_warns_on_camera_on_axis() -> None:
    plan = plan_dialogue_blocking(_two())
    master, shot_a, shot_b = plan.setups
    report = validate_blocking_plan(replace(plan, setups=(master, shot_a, replace(shot_b, y=0.0))))
    assert "camera_on_axis" in _codes(report)
    assert report["passed"] is True


def test_validate_reports_structural_problems() -> None:
    plan = plan_dialogue_blocking(_two())
    assert "paid_not_allowed" in _codes(validate_blocking_plan(replace(plan, allow_paid=True)))
    dup = replace(plan, setups=plan.setups + (plan.setups[0],))
    assert "duplicate_setup" in _codes(validate_blocking_plan(dup))
    assert "no_setups" in _codes(validate_blocking_plan(replace(plan, setups=())))
    unknown = replace(plan, shot_order=("master", "ghost"))
    assert "unknown_shot_order" in _codes(validate_blocking_plan(unknown))
    bad_pair = replace(plan, primary_pair=("a", "zz"))
    assert "invalid_primary_pair" in _codes(validate_blocking_plan(bad_pair))
    ghost = replace(plan.setups[1], subject_ids=("ghost",))
    assert "unknown_actor" in _codes(
        validate_blocking_plan(replace(plan, setups=(plan.setups[0], ghost)))
    )


def test_validate_rejects_unreadable_plan() -> None:
    with pytest.raises(cb.CameraBlockingError):
        validate_blocking_plan({"scene_id": "s"})
    with pytest.raises(cb.CameraBlockingError):
        validate_blocking_plan([1, 2])
    with pytest.raises(cb.CameraBlockingError):
        validate_blocking_plan({**plan_dialogue_blocking(_two()).to_dict(), "surprise": 1})


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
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
        for term in RETIRED:
            assert term.lower() not in text.lower()


def test_no_paid_or_subprocess_usage() -> None:
    text = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(text)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "subprocess" not in imported
    assert imported <= {"__future__", "math", "re", "collections", "dataclasses", "typing"}
