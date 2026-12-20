"""Tests for animepipe.adapter.brief_intake (Wave 5 Slice 1)."""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from animepipe.adapter import brief_intake
from animepipe.adapter.brief_intake import (
    MAX_SHOT_DURATION_S,
    MAX_SHOTS,
    MAX_TOTAL_DURATION_S,
    BriefIntakeResult,
    BriefRequest,
    compile_brief_to_sequence,
    compile_brief_to_shot_contract,
    sanitize_safe_id,
    validate_brief_request,
)
from animepipe.contract.paths import resolve_contract_paths
from animepipe.contract.scaffold import build_asset_pack_sheet
from animepipe.contract.sequence import validate_sequence_contract
from animepipe.contract.validation_gate import ValidationGate

MODULE_PATH = Path(brief_intake.__file__)
ZERO_BUDGET = {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}


def _multi() -> dict:
    return {
        "brief_id": "teaser_01",
        "shots": [
            {"shot_id": "open", "duration_s": 3.0, "scene_id": "scene_a"},
            {"shot_id": "mid", "duration_s": 4.5, "scene_id": "scene_a"},
            {"shot_id": "end", "duration_s": 2.0, "scene_id": "scene_b"},
        ],
    }


def test_exports() -> None:
    assert brief_intake.__all__ == [
        "BriefIntakeResult",
        "BriefRequest",
        "compile_brief_to_sequence",
        "compile_brief_to_shot_contract",
        "validate_brief_request",
    ]


def test_validate_minimal_brief_defaults() -> None:
    res = validate_brief_request({})
    assert isinstance(res, BriefIntakeResult)
    assert res.accepted and res.errors == []
    assert isinstance(res.request, BriefRequest)
    assert res.request.brief_id == "brief"
    assert len(res.request.shots) == 1
    assert res.request.shots[0].shot_id == "brief"
    assert res.request.shots[0].route == "PuppetRoute"
    assert res.to_dict()["request"]["shots"][0]["duration_s"] == 2.0


@pytest.mark.parametrize("bad", [None, [], "brief", 3])
def test_validate_rejects_non_object(bad: object) -> None:
    res = validate_brief_request(bad)
    assert not res.accepted and res.request is None


@pytest.mark.parametrize("route", ["PuppetRoute", "BlueprintRoute"])
def test_single_shot_contract_passes_gate(route: str) -> None:
    contract = compile_brief_to_shot_contract({"brief_id": "s1", "route": route, "duration_s": 5})
    assert contract["route"] == route
    assert contract["shot_id"] == "s1"
    assert contract["duration_s"] == 5.0
    assert contract["budget"] == ZERO_BUDGET
    res = ValidationGate().validate_shot_contract(contract, check_files=False)
    assert res.passed, res.errors


def test_blueprint_prompt_is_carried() -> None:
    contract = compile_brief_to_shot_contract(
        {"route": "BlueprintRoute", "prompt": "wide view", "shots": [{"prompt": "close view"}]}
    )
    assert contract["blueprint"]["prompt"] == "close view"
    contract2 = compile_brief_to_shot_contract({"route": "BlueprintRoute", "prompt": "wide view"})
    assert contract2["blueprint"]["prompt"] == "wide view"


def test_shot_contract_rejects_multi_shot_brief() -> None:
    with pytest.raises(ValueError, match="exactly one shot"):
        compile_brief_to_shot_contract(_multi())


def test_sequence_bundle_passes_full_validation_on_disk(tmp_path: Path) -> None:
    bundle = compile_brief_to_sequence(_multi())
    seq = bundle["sequence_contract"]
    assert seq["sequence_id"] == "teaser_01"
    assert [s["shot_id"] for s in seq["shots"]] == ["open", "mid", "end"]
    assert [s["scene_id"] for s in seq["shots"]] == ["scene_a", "scene_a", "scene_b"]
    assert seq["budget"] == ZERO_BUDGET
    for sid, rel in bundle["contract_paths"].items():
        target = tmp_path / rel
        target.write_text(json.dumps(bundle["shot_contracts"][sid]), encoding="utf-8")
        pack = tmp_path / "asset_pack"
        if not pack.exists():
            pack.mkdir()
            (pack / "sheet.json").write_text(json.dumps(build_asset_pack_sheet(sid)), encoding="utf-8")
        checked = resolve_contract_paths(bundle["shot_contracts"][sid], tmp_path)
        gate = ValidationGate().validate_shot_contract(checked, check_files=True)
        assert gate.passed, gate.errors
    seq_path = tmp_path / "sequence_contract.json"
    seq_path.write_text(json.dumps(seq), encoding="utf-8")
    res = validate_sequence_contract(seq_path, check_files=True)
    assert res.passed, res.errors


def test_sequence_schema_valid_without_files() -> None:
    bundle = compile_brief_to_sequence({"brief_id": "one", "duration_s": 3})
    res = validate_sequence_contract(bundle["sequence_contract"], check_files=False)
    assert res.passed, res.errors
    assert bundle["contract_paths"] == {"one": "one.shot_contract.json"}


def test_mixed_routes_in_sequence() -> None:
    brief = {"shots": [{"route": "PuppetRoute"}, {"route": "BlueprintRoute", "prompt": "x"}]}
    bundle = compile_brief_to_sequence(brief)
    routes = {c["route"] for c in bundle["shot_contracts"].values()}
    assert routes == {"PuppetRoute", "BlueprintRoute"}


def test_resolution_and_fps_propagate() -> None:
    brief = {"fps": 30, "resolution": {"width": 1080, "height": 1920}, "shots": [{}, {}]}
    bundle = compile_brief_to_sequence(brief)
    assert bundle["sequence_contract"]["fps"] == 30
    for c in bundle["shot_contracts"].values():
        assert c["fps"] == 30
        assert c["resolution"] == {"width": 1080, "height": 1920}


@pytest.mark.parametrize(
    "brief",
    [
        {"allow_paid": True},
        {"budget": {"allow_paid": True}},
        {"budget": {"estimated_cost_usd": 1}},
        {"budget": {"max_cost_usd": 0.5}},
        {"budget": "free"},
        {"shots": [{"budget": {"allow_paid": True}}]},
        {"shots": [{"allow_paid": True}]},
    ],
)
def test_paid_requests_rejected(brief: dict) -> None:
    res = validate_brief_request(brief)
    assert not res.accepted
    assert any("budget_gate" in e for e in res.errors)
    with pytest.raises(ValueError, match="brief rejected"):
        compile_brief_to_sequence(brief)


def test_explicit_free_budget_accepted() -> None:
    assert validate_brief_request({"allow_paid": False, "budget": dict(ZERO_BUDGET)}).accepted


@pytest.mark.parametrize("duration", [MAX_SHOT_DURATION_S + 0.01, 60, 0, -1, "3", True, float("nan"), float("inf")])
def test_duration_cap_and_invalid_duration(duration: object) -> None:
    res = validate_brief_request({"duration_s": duration})
    assert not res.accepted


def test_duration_at_cap_accepted() -> None:
    contract = compile_brief_to_shot_contract({"duration_s": MAX_SHOT_DURATION_S})
    assert contract["duration_s"] == MAX_SHOT_DURATION_S
    assert ValidationGate().validate_shot_contract(contract).passed


def test_shot_count_cap() -> None:
    ok = validate_brief_request({"shots": [{} for _ in range(MAX_SHOTS)]})
    assert ok.accepted, ok.errors
    res = validate_brief_request({"shots": [{} for _ in range(MAX_SHOTS + 1)]})
    assert not res.accepted and any("shot_cap" in e for e in res.errors)


def test_total_duration_cap() -> None:
    count = int(MAX_TOTAL_DURATION_S // MAX_SHOT_DURATION_S) + 1
    res = validate_brief_request({"shots": [{"duration_s": MAX_SHOT_DURATION_S} for _ in range(count)]})
    assert not res.accepted and any("total duration" in e for e in res.errors)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("My Brief!", "My_Brief"),
        ("../../etc/passwd", "etc_passwd"),
        ("/abs/path", "abs_path"),
        ("...", "brief"),
        ("", "brief"),
        ("-lead", "lead"),
        ("ok_id.v1-2", "ok_id.v1-2"),
        ("a\\b", "a_b"),
    ],
)
def test_sanitize_safe_id(raw: str, expected: str) -> None:
    assert sanitize_safe_id(raw) == expected


def test_sanitized_ids_used_in_outputs_and_paths_safe() -> None:
    brief = {"brief_id": "../Seq 1", "shots": [{"shot_id": "../../x"}, {"shot_id": "a b/c"}]}
    res = validate_brief_request(brief)
    assert res.accepted, res.errors
    assert res.warnings
    bundle = compile_brief_to_sequence(brief)
    assert bundle["sequence_contract"]["sequence_id"] == "Seq_1"
    for rel in bundle["contract_paths"].values():
        assert ".." not in rel and not rel.startswith("/")
        assert len(Path(rel).parts) == 1
    assert bundle["contract_paths"]["x"] == "x.shot_contract.json"


def test_duplicate_shot_ids_after_sanitization_rejected() -> None:
    res = validate_brief_request({"shots": [{"shot_id": "a b"}, {"shot_id": "a_b"}]})
    assert not res.accepted and any("duplicate_shot_id" in e for e in res.errors)


def test_scene_reentry_rejected() -> None:
    res = validate_brief_request(
        {"shots": [{"scene_id": "a"}, {"scene_id": "b"}, {"scene_id": "a"}]}
    )
    assert not res.accepted and any("scene_order" in e for e in res.errors)


@pytest.mark.parametrize(
    "brief",
    [
        {"unknown": 1},
        {"route": "OtherRoute"},
        {"fps": 0},
        {"fps": 24.0},
        {"resolution": {"width": 1921, "height": 1080}},
        {"resolution": {"width": 1920}},
        {"asset_pack": "../outside"},
        {"asset_pack": "/abs"},
        {"shots": []},
        {"shots": ["x"]},
        {"shots": [{"nope": 1}]},
        {"shots": [{"seed": -1}]},
        {"shots": [{}], "duration_s": 2},
        {"shots": [{"scene_id": 5}]},
        {"cadence": "on_4s"},
        {"transition": "fade"},
        {"prompt": 7},
        {"brief_id": 4},
    ],
)
def test_invalid_briefs_rejected(brief: dict) -> None:
    res = validate_brief_request(brief)
    assert not res.accepted and res.errors


def test_input_not_mutated_and_deterministic() -> None:
    brief = _multi()
    snapshot = copy.deepcopy(brief)
    a = compile_brief_to_sequence(brief)
    b = compile_brief_to_sequence(brief)
    assert brief == snapshot
    assert a == b
    a["shot_contracts"]["open"]["budget"]["allow_paid"] = True
    assert compile_brief_to_sequence(brief)["shot_contracts"]["open"]["budget"] == ZERO_BUDGET


def test_compile_accepts_request_and_result_objects() -> None:
    res = validate_brief_request({"brief_id": "r1", "duration_s": 3})
    assert res.request is not None
    assert compile_brief_to_shot_contract(res.request)["shot_id"] == "r1"
    assert compile_brief_to_shot_contract(res)["shot_id"] == "r1"
    bad = validate_brief_request({"duration_s": 99})
    with pytest.raises(ValueError, match="brief rejected"):
        compile_brief_to_sequence(bad)


def test_hand_built_request_cannot_bypass_caps() -> None:
    good = validate_brief_request({"duration_s": 3}).request
    assert good is not None
    shot = good.shots[0]
    tampered = BriefRequest(
        brief_id=good.brief_id,
        fps=good.fps,
        resolution=good.resolution,
        shots=(type(shot)(**{**shot.__dict__, "duration_s": 99.0}),),
    )
    with pytest.raises(ValueError, match="brief rejected"):
        compile_brief_to_shot_contract(tampered)


def test_module_has_no_network_or_subprocess_imports() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned = {"urllib", "http", "requests", "httpx", "socket", "subprocess"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in banned
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned


def test_module_has_no_private_or_retired_terms() -> None:
    from private_term_hashes import private_term_hit_count

    text = MODULE_PATH.read_text(encoding="utf-8") + Path(__file__).read_text(encoding="utf-8")
    assert private_term_hit_count(text) == 0
    low = text.lower()
    for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
        assert term not in low
    assert ("/" + "workspace/") not in text and ("/" + "home/box") not in text
