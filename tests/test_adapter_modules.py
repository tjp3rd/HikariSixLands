"""Tests for the adapter package: JSON-RPC 2.0 dispatcher and batch planner.

Covers animepipe/adapter/json_rpc.py and animepipe/adapter/batch_planner.py.
Everything is offline and deterministic: fixtures are copied into tmp_path and
no network or paid service is touched.
"""

from __future__ import annotations

import importlib
import json
import shutil
from pathlib import Path

import pytest

import animepipe.adapter.json_rpc as json_rpc
from animepipe.adapter.batch_planner import STAGE_ORDER, BatchPlan, ShotPlanItem, plan_sequence
from animepipe.adapter.json_rpc import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    JSONRPC_VERSION,
    METHOD_NOT_FOUND,
    RPC_METHODS,
    handle_rpc_request,
)
from animepipe.ops.doctor import run_doctor
from animepipe.performance.enrich import enrich_prompt
from animepipe.performance.registry import list_recipes

TESTS_DIR = Path(__file__).resolve().parent
FIXTURES = TESTS_DIR / "fixtures" / "synthetic_3shot"
SMOKE_RUN = TESTS_DIR.parent / "runs" / "v0_smoke_clean"
SHOT_FILES = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
SHOT_IDS = ("syn_shot_01_dialogue", "syn_shot_02_bridge", "syn_shot_03_hold")


def _req(method: str, params: object = None, req_id: object = 1, **extra: object) -> dict:
    request: dict = {"jsonrpc": "2.0", "method": method, "id": req_id}
    if params is not None:
        request["params"] = params
    request.update(extra)
    return request


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def fixtures_copy(tmp_path: Path) -> Path:
    dest = tmp_path / "fixtures"
    shutil.copytree(FIXTURES, dest)
    return dest


@pytest.fixture
def smoke_copy(tmp_path: Path) -> Path:
    dest = tmp_path / "run"
    shutil.copytree(SMOKE_RUN, dest)
    return dest


def _contracts(fixtures: Path) -> list[Path]:
    return [fixtures / name for name in SHOT_FILES]


# ===========================================================================
# json_rpc: constants and surface
# ===========================================================================
def test_rpc_constants_and_methods() -> None:
    assert JSONRPC_VERSION == "2.0"
    assert (INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR) == (
        -32600,
        -32601,
        -32602,
        -32603,
    )
    assert RPC_METHODS == ("doctor", "enrich_prompt", "list_recipes", "plan_batch", "validate_contract")
    assert set(json_rpc.__all__) == {
        "INTERNAL_ERROR",
        "INVALID_PARAMS",
        "INVALID_REQUEST",
        "JSONRPC_VERSION",
        "METHOD_NOT_FOUND",
        "RPC_METHODS",
        "handle_rpc_request",
    }


# ===========================================================================
# json_rpc: envelope validation
# ===========================================================================
@pytest.mark.parametrize("bad", [[1], "text", 5, None])
def test_non_object_request_is_invalid(bad: object) -> None:
    resp = handle_rpc_request(bad)
    assert resp == {
        "jsonrpc": "2.0",
        "error": {"code": INVALID_REQUEST, "message": "Invalid Request: request must be an object"},
        "id": None,
    }


@pytest.mark.parametrize("version", [None, "1.0", 2.0])
def test_wrong_jsonrpc_version_is_invalid(version: object) -> None:
    request = {"method": "doctor", "id": 7}
    if version is not None:
        request["jsonrpc"] = version
    resp = handle_rpc_request(request)
    assert resp["error"]["code"] == INVALID_REQUEST
    assert resp["id"] == 7


@pytest.mark.parametrize("bad_id", [True, False, [1], {"a": 1}])
def test_invalid_id_types_are_rejected(bad_id: object) -> None:
    resp = handle_rpc_request({"jsonrpc": "2.0", "method": "doctor", "id": bad_id})
    assert resp["error"]["code"] == INVALID_REQUEST
    assert "id must be a string, number, or null" in resp["error"]["message"]
    assert resp["id"] is None


@pytest.mark.parametrize("good_id", ["abc", 0, 12, 1.5, None])
def test_valid_id_types_are_echoed(good_id: object) -> None:
    resp = handle_rpc_request({"jsonrpc": "2.0", "method": "doctor", "id": good_id})
    assert "result" in resp
    assert resp["id"] == good_id
    assert resp["jsonrpc"] == "2.0"


@pytest.mark.parametrize("method", [None, "", 5, ["doctor"]])
def test_bad_method_is_invalid_request(method: object) -> None:
    request: dict = {"jsonrpc": "2.0", "id": 1}
    if method is not None:
        request["method"] = method
    resp = handle_rpc_request(request)
    assert resp["error"]["code"] == INVALID_REQUEST
    assert "method must be a non-empty string" in resp["error"]["message"]


def test_unknown_method() -> None:
    resp = handle_rpc_request(_req("does_not_exist", req_id="x"))
    assert resp == {
        "jsonrpc": "2.0",
        "error": {"code": METHOD_NOT_FOUND, "message": "Method not found: does_not_exist"},
        "id": "x",
    }


def test_notification_produces_no_response_even_on_error() -> None:
    assert handle_rpc_request({"jsonrpc": "2.0", "method": "doctor"}) == {}
    assert handle_rpc_request({"jsonrpc": "2.0", "method": "does_not_exist"}) == {}
    assert handle_rpc_request({"jsonrpc": "2.0", "method": "doctor", "params": "bad"}) == {}
    assert handle_rpc_request({"jsonrpc": "1.0", "method": "doctor"}) == {}


def test_params_must_be_object_or_array() -> None:
    for params in ("text", 3, True):
        resp = handle_rpc_request(_req("doctor", params))
        assert resp["error"]["code"] == INVALID_PARAMS
        assert "params must be an object or an array" in resp["error"]["message"]


def test_internal_error_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> None:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(json_rpc, "run_doctor", boom)
    resp = handle_rpc_request(_req("doctor"))
    assert resp["error"]["code"] == INTERNAL_ERROR
    assert "RuntimeError: kaboom" in resp["error"]["message"]
    assert resp["id"] == 1


def test_request_dict_is_not_mutated() -> None:
    request = _req("list_recipes", {"details": False})
    before = json.dumps(request, sort_keys=True)
    handle_rpc_request(request)
    assert json.dumps(request, sort_keys=True) == before


# ===========================================================================
# json_rpc: doctor
# ===========================================================================
def test_doctor_matches_run_doctor() -> None:
    resp = handle_rpc_request(_req("doctor"))
    # doctor is returned with host paths sanitized (e.g. the interpreter path).
    expected = json_rpc._sanitize_report(json.loads(json.dumps(run_doctor(), default=str)))
    assert resp["result"] == expected
    assert "error" not in resp
    assert handle_rpc_request(_req("doctor", {}))["result"] == resp["result"]
    assert handle_rpc_request(_req("doctor", []))["result"] == resp["result"]


def test_doctor_rejects_any_params() -> None:
    resp = handle_rpc_request(_req("doctor", [1]))
    assert resp["error"]["code"] == INVALID_PARAMS
    assert "at most 0 positional" in resp["error"]["message"]
    resp = handle_rpc_request(_req("doctor", {"x": 1}))
    assert resp["error"]["code"] == INVALID_PARAMS
    assert "unknown parameter(s): x" in resp["error"]["message"]


# ===========================================================================
# json_rpc: list_recipes
# ===========================================================================
def test_list_recipes_ids_only() -> None:
    resp = handle_rpc_request(_req("list_recipes"))
    ids = list_recipes()
    assert resp["result"] == {"recipes": ids, "count": len(ids)}
    assert handle_rpc_request(_req("list_recipes", {"details": False}))["result"] == resp["result"]


@pytest.mark.parametrize("params", [{"details": True}, [True]])
def test_list_recipes_with_details(params: object) -> None:
    resp = handle_rpc_request(_req("list_recipes", params))
    result = resp["result"]
    ids = list_recipes()
    assert result["count"] == len(ids)
    assert [r["recipe_id"] for r in result["recipes"]] == ids
    assert all(isinstance(r, dict) and len(r) > 1 for r in result["recipes"])


def test_list_recipes_param_errors() -> None:
    resp = handle_rpc_request(_req("list_recipes", {"details": 1}))
    assert resp["error"] == {"code": INVALID_PARAMS, "message": "Invalid params: details must be a boolean"}
    resp = handle_rpc_request(_req("list_recipes", [True, False]))
    assert resp["error"]["code"] == INVALID_PARAMS
    assert "at most 1 positional" in resp["error"]["message"]
    resp = handle_rpc_request(_req("list_recipes", {"detail": True}))
    assert "unknown parameter(s): detail" in resp["error"]["message"]


# ===========================================================================
# json_rpc: enrich_prompt
# ===========================================================================
@pytest.mark.parametrize("include_codes", [False, True])
def test_enrich_prompt_matches_library(include_codes: bool) -> None:
    params = {"beat_text": "She looks away.", "recipe_id": "hope", "include_codes": include_codes}
    resp = handle_rpc_request(_req("enrich_prompt", params))
    assert resp["result"] == {
        "recipe_id": "hope",
        "prompt": enrich_prompt("She looks away.", "hope", include_codes=include_codes),
    }


def test_enrich_prompt_positional_defaults_codes_off() -> None:
    resp = handle_rpc_request(_req("enrich_prompt", ["She looks away.", "hope"]))
    assert resp["result"]["prompt"] == enrich_prompt("She looks away.", "hope")


def test_enrich_prompt_param_errors() -> None:
    cases = [
        ({"beat_text": "x"}, "missing required parameter(s): recipe_id"),
        ({"recipe_id": "hope"}, "missing required parameter(s): beat_text"),
        ({}, "missing required parameter(s): beat_text, recipe_id"),
        ({"beat_text": 5, "recipe_id": "hope"}, "beat_text must be a string"),
        ({"beat_text": "x", "recipe_id": 3}, "recipe_id must be a string"),
        ({"beat_text": "x", "recipe_id": "nope"}, "unknown recipe_id: 'nope'"),
        ({"beat_text": "x", "recipe_id": "hope", "include_codes": "y"}, "include_codes must be a boolean"),
        ({"beat_text": "x", "recipe_id": "hope", "extra": 1}, "unknown parameter(s): extra"),
    ]
    for params, fragment in cases:
        resp = handle_rpc_request(_req("enrich_prompt", params))
        assert resp["error"]["code"] == INVALID_PARAMS, params
        assert fragment in resp["error"]["message"], (params, resp)


# ===========================================================================
# json_rpc: validate_contract
# ===========================================================================
def test_validate_contract_valid_shot(fixtures_copy: Path) -> None:
    contract = _load(fixtures_copy / SHOT_FILES[0])
    resp = handle_rpc_request(_req("validate_contract", {"contract": contract}))
    assert resp["result"] == {
        "passed": True,
        "check_files": False,
        "contract": {"passed": True, "errors": [], "warnings": []},
    }


def test_validate_contract_invalid_shot_reports_errors() -> None:
    resp = handle_rpc_request(_req("validate_contract", {"contract": {}}))
    result = resp["result"]
    assert result["passed"] is False
    assert result["contract"]["passed"] is False
    assert result["contract"]["errors"]


def test_validate_contract_check_files_uses_cwd_relative_paths(fixtures_copy: Path) -> None:
    # Relative asset paths are resolved against the cwd, not the contract folder.
    contract = _load(fixtures_copy / SHOT_FILES[0])
    resp = handle_rpc_request(_req("validate_contract", [contract, True]))
    result = resp["result"]
    assert result["check_files"] is True
    assert result["passed"] is False
    assert any("not found" in e for e in result["contract"]["errors"])


def test_validate_contract_beat_sheet_with_contracts(fixtures_copy: Path) -> None:
    contracts = [_load(p) for p in _contracts(fixtures_copy)]
    beat_sheet = _load(fixtures_copy / "beat_sheet.json")
    resp = handle_rpc_request(_req("validate_contract", {"beat_sheet": beat_sheet, "contracts": contracts}))
    result = resp["result"]
    assert result["passed"] is True
    assert [c["shot_id"] for c in result["contracts"]] == list(SHOT_IDS)
    assert result["beat_sheet"]["passed"] is True
    assert "contract" not in result


def test_validate_contract_and_beat_sheet_together(fixtures_copy: Path) -> None:
    contracts = [_load(p) for p in _contracts(fixtures_copy)]
    params = {
        "contract": contracts[0],
        "beat_sheet": _load(fixtures_copy / "beat_sheet.json"),
        "contracts": contracts,
    }
    result = handle_rpc_request(_req("validate_contract", params))["result"]
    assert result["passed"] is True
    assert result["contract"]["passed"] is True
    assert result["beat_sheet"]["passed"] is True


def test_validate_contract_beat_sheet_missing_shots_fails(fixtures_copy: Path) -> None:
    params = {
        "beat_sheet": _load(fixtures_copy / "beat_sheet.json"),
        "contracts": [_load(fixtures_copy / SHOT_FILES[0])],
    }
    result = handle_rpc_request(_req("validate_contract", params))["result"]
    assert result["passed"] is False
    assert result["beat_sheet"]["passed"] is False


def test_validate_contract_non_object_contract_in_contracts(fixtures_copy: Path) -> None:
    params = {"beat_sheet": _load(fixtures_copy / "beat_sheet.json"), "contracts": ["x"]}
    result = handle_rpc_request(_req("validate_contract", params))["result"]
    assert result["passed"] is False
    assert result["contracts"][0]["shot_id"] is None
    assert result["contracts"][0]["passed"] is False


def test_validate_contract_param_errors(fixtures_copy: Path) -> None:
    contract = _load(fixtures_copy / SHOT_FILES[0])
    cases = [
        ({}, "provide contract and/or beat_sheet"),
        ({"contracts": []}, "provide contract and/or beat_sheet"),
        ({"beat_sheet": {}}, "beat_sheet requires contracts"),
        ({"beat_sheet": {}, "contracts": "x"}, "beat_sheet requires contracts"),
        ({"contract": contract, "contracts": []}, "contracts is only used together with beat_sheet"),
        ({"contract": contract, "check_files": "yes"}, "check_files must be a boolean"),
        ({"contract": contract, "bogus": 1}, "unknown parameter(s): bogus"),
    ]
    for params, fragment in cases:
        resp = handle_rpc_request(_req("validate_contract", params))
        assert resp["error"]["code"] == INVALID_PARAMS, params
        assert fragment in resp["error"]["message"], (params, resp)


# ===========================================================================
# json_rpc: plan_batch
# ===========================================================================
def test_plan_batch_returns_serialised_plan(fixtures_copy: Path, smoke_copy: Path) -> None:
    paths = [str(p) for p in _contracts(fixtures_copy)]
    resp = handle_rpc_request(_req("plan_batch", {"contract_paths": paths, "run_dir": str(smoke_copy)}))
    plan = plan_sequence(paths, str(smoke_copy))
    # to_dict() summaries, not dataclasses.asdict; structured BatchPlan fields match to_dict() 1:1
    # (consensus: only diagnostic error/warning text is host-path scrubbed).
    assert resp["result"] == json.loads(plan.to_json())
    assert resp["result"]["assemble"]["cache"] == "hit"
    assert [s["shot_id"] for s in resp["result"]["shots"]] == list(SHOT_IDS)
    json.dumps(resp, allow_nan=False)


def test_plan_batch_positional_params(fixtures_copy: Path, smoke_copy: Path) -> None:
    paths = [str(fixtures_copy / SHOT_FILES[0])]
    named = handle_rpc_request(_req("plan_batch", {"contract_paths": paths, "run_dir": str(smoke_copy)}))
    positional = handle_rpc_request(_req("plan_batch", [paths, str(smoke_copy)]))
    assert positional["result"] == named["result"]


def test_plan_batch_param_errors(tmp_path: Path) -> None:
    cases = [
        ({}, "missing required parameter(s): contract_paths, run_dir"),
        ({"contract_paths": []}, "missing required parameter(s): run_dir"),
        ({"contract_paths": "a", "run_dir": "r"}, "contract_paths must be an array of strings"),
        ({"contract_paths": [1], "run_dir": "r"}, "contract_paths must be an array of strings"),
        ({"contract_paths": [], "run_dir": 5}, "run_dir must be a string"),
        (
            {"contract_paths": [str(tmp_path / "missing.json")], "run_dir": str(tmp_path)},
            "plan_batch failed: ShotContract not found",
        ),
    ]
    for params, fragment in cases:
        resp = handle_rpc_request(_req("plan_batch", params))
        assert resp["error"]["code"] == INVALID_PARAMS, params
        assert fragment in resp["error"]["message"], (params, resp)


def test_plan_batch_invalid_json_contract_is_invalid_params(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    resp = handle_rpc_request(
        _req("plan_batch", {"contract_paths": [str(bad)], "run_dir": str(tmp_path)})
    )
    assert resp["error"]["code"] == INVALID_PARAMS
    assert "not valid JSON" in resp["error"]["message"]


def test_plan_batch_unavailable_planner(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = importlib.import_module

    def fake_import(name: str, package: str | None = None) -> object:
        if name == "animepipe.adapter.batch_planner":
            raise ImportError(name)
        return real_import(name, package)

    monkeypatch.setattr(json_rpc.importlib, "import_module", fake_import)
    resp = handle_rpc_request(_req("plan_batch", {"contract_paths": ["a.json"], "run_dir": "r"}))
    assert resp["result"] == {
        "available": False,
        "reason": "batch planner module is not installed",
        "contract_paths": ["a.json"],
        "run_dir": "r",
    }


def test_plan_batch_planner_without_plan_sequence(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = importlib.import_module

    class _Stub:
        pass

    def fake_import(name: str, package: str | None = None) -> object:
        if name == "animepipe.adapter.batch_planner":
            return _Stub()
        return real_import(name, package)

    monkeypatch.setattr(json_rpc.importlib, "import_module", fake_import)
    resp = handle_rpc_request(_req("plan_batch", {"contract_paths": [], "run_dir": "r"}))
    assert resp["result"]["available"] is False
    assert resp["result"]["reason"] == "batch planner does not expose plan_sequence"


# ===========================================================================
# batch_planner: records
# ===========================================================================
def _shot_item(**overrides: object) -> ShotPlanItem:
    base: dict = {
        "index": 0,
        "shot_id": "s1",
        "contract_path": "c.json",
        "route": "PuppetRoute",
        "stages": ["validate", "puppet_2d", "post", "assemble"],
        "cache": {"validate": "not_cached", "puppet_2d": "hit", "post": "miss", "assemble": "miss"},
        "valid": True,
    }
    base.update(overrides)
    return ShotPlanItem(**base)


def test_stage_order_constant() -> None:
    assert STAGE_ORDER == ("validate", "render/skinning", "post", "assemble")


def test_shot_plan_item_hits_misses_and_dict() -> None:
    item = _shot_item()
    assert item.cache_hits == ["puppet_2d"]
    assert item.cache_misses == ["post", "assemble"]
    d = item.to_dict()
    assert d["cache_hits"] == ["puppet_2d"]
    assert d["cache_misses"] == ["post", "assemble"]
    assert d["errors"] == []
    assert d["max_cost_usd"] == 0.0
    assert d["allow_paid"] is False
    d["errors"].append("x")
    d["stages"].append("y")
    assert item.errors == [] and len(item.stages) == 4


def test_batch_plan_properties_to_dict_and_json() -> None:
    shots = [_shot_item(), _shot_item(index=1, shot_id="s2", valid=False, errors=["bad"])]
    plan = BatchPlan(
        run_dir="run",
        runs_dir="run",
        shots=shots,
        stage_order=list(STAGE_ORDER),
        assemble_cache="miss",
        total_max_cost_usd=1.0,
        total_estimated_cost_usd=0.5,
        errors=["s2: bad"],
    )
    assert plan.valid is False
    assert plan.cache_hits == 2
    assert plan.cache_misses == 4
    d = plan.to_dict()
    assert d["dry_run"] is True
    assert d["valid"] is False
    assert d["shot_count"] == 2
    assert d["assemble"] == {"stage": "assemble", "cache": "miss"}
    assert d["cache_summary"] == {"hits": 2, "misses": 4}
    text = plan.to_json()
    assert text.endswith("\n")
    assert json.loads(text) == d
    assert text == json.dumps(d, indent=2, sort_keys=True) + "\n"
    assert BatchPlan("r", "r", [], list(STAGE_ORDER), "miss", 0.0, 0.0).valid is True


# ===========================================================================
# batch_planner: plan_sequence
# ===========================================================================
def test_plan_sequence_predicts_hits_from_existing_run(fixtures_copy: Path, smoke_copy: Path) -> None:
    plan = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    d = plan.to_dict()
    assert d["valid"] is True
    assert d["dry_run"] is True
    assert d["shot_count"] == 3
    assert d["assemble"] == {"stage": "assemble", "cache": "hit"}
    assert d["cache_summary"] == {"hits": 9, "misses": 0}
    assert d["stage_order"] == list(STAGE_ORDER)
    assert [s["route"] for s in d["shots"]] == ["PuppetRoute", "BlueprintRoute", "PuppetRoute"]
    assert d["shots"][0]["stages"] == ["validate", "puppet_2d", "post", "assemble"]
    assert d["shots"][1]["stages"] == ["validate", "skinning", "post", "assemble"]
    for shot in d["shots"]:
        assert shot["cache"]["validate"] == "not_cached"
        assert shot["cache"]["post"] == "hit"
        assert shot["cache"]["assemble"] == "hit"
        assert not Path(shot["contract_path"]).is_absolute()
    assert not Path(d["run_dir"]).is_absolute()
    assert plan.runs_dir.endswith("run/runs")


def test_plan_sequence_is_deterministic_and_read_only(fixtures_copy: Path, smoke_copy: Path) -> None:
    def snapshot(root: Path) -> dict[str, bytes]:
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

    before_run = snapshot(smoke_copy)
    before_fx = snapshot(fixtures_copy)
    first = plan_sequence([str(p) for p in _contracts(fixtures_copy)], str(smoke_copy)).to_json()
    second = plan_sequence(_contracts(fixtures_copy), smoke_copy).to_json()
    assert first == second
    assert snapshot(smoke_copy) == before_run
    assert snapshot(fixtures_copy) == before_fx


def test_plan_sequence_fresh_run_dir_all_misses(fixtures_copy: Path, tmp_path: Path) -> None:
    plan = plan_sequence(_contracts(fixtures_copy), tmp_path / "fresh_run")
    d = plan.to_dict()
    assert d["valid"] is True
    assert d["assemble"]["cache"] == "miss"
    assert d["cache_summary"] == {"hits": 0, "misses": 9}
    for shot in d["shots"]:
        assert set(shot["cache"].values()) == {"not_cached", "miss"}


def test_plan_sequence_locates_nested_runs_dir(fixtures_copy: Path, smoke_copy: Path) -> None:
    nested = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    inner = plan_sequence(_contracts(fixtures_copy), smoke_copy / "runs")
    assert Path(nested.runs_dir).name == "runs"
    assert Path(inner.runs_dir).name == "runs"
    assert nested.runs_dir == inner.runs_dir
    assert inner.shots[0].cache["puppet_2d"] == "hit"
    assert inner.assemble_cache == nested.assemble_cache == "hit"


def test_plan_sequence_subset_does_not_match_full_dailies(fixtures_copy: Path, smoke_copy: Path) -> None:
    plan = plan_sequence([fixtures_copy / SHOT_FILES[0]], smoke_copy)
    assert plan.shots[0].cache["post"] == "hit"
    assert plan.assemble_cache == "miss"


def test_plan_sequence_tampered_post_output_is_miss(fixtures_copy: Path, smoke_copy: Path) -> None:
    post = smoke_copy / "runs" / SHOT_IDS[0] / "post" / f"{SHOT_IDS[0]}_post.mp4"
    post.write_bytes(post.read_bytes() + b"x")
    plan = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    assert plan.shots[0].cache["puppet_2d"] == "hit"
    assert plan.shots[0].cache["post"] == "miss"
    assert plan.shots[1].cache["post"] == "hit"
    assert plan.assemble_cache == "miss"


def test_plan_sequence_missing_render_output_forces_post_miss(
    fixtures_copy: Path, smoke_copy: Path
) -> None:
    (smoke_copy / "runs" / SHOT_IDS[2] / "puppet_2d" / f"{SHOT_IDS[2]}_puppet.mp4").unlink()
    plan = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    shot = plan.shots[2]
    assert shot.cache["puppet_2d"] == "miss"
    assert shot.cache["post"] == "miss"
    assert plan.assemble_cache == "miss"


def test_plan_sequence_changed_contract_misses_render(fixtures_copy: Path, smoke_copy: Path) -> None:
    target = fixtures_copy / SHOT_FILES[1]
    doc = _load(target)
    doc["seed"] = doc["seed"] + 1
    target.write_text(json.dumps(doc), encoding="utf-8")
    plan = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    assert plan.shots[1].valid is True
    assert plan.shots[1].cache["skinning"] == "miss"
    assert plan.shots[1].cache["post"] == "miss"
    assert plan.shots[0].cache["puppet_2d"] == "hit"


def test_plan_sequence_missing_receipt_is_miss(fixtures_copy: Path, smoke_copy: Path) -> None:
    (smoke_copy / "runs" / "receipts" / SHOT_IDS[0] / "puppet_2d.receipt.json").unlink()
    plan = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    assert plan.shots[0].cache["puppet_2d"] == "miss"
    assert plan.shots[0].cache["post"] == "miss"


def test_plan_sequence_corrupt_dailies_receipt_is_assemble_miss(
    fixtures_copy: Path, smoke_copy: Path
) -> None:
    (smoke_copy / "dailies" / "dailies.receipt.json").write_text("{", encoding="utf-8")
    plan = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    assert all(s.cache["post"] == "hit" for s in plan.shots)
    assert plan.assemble_cache == "miss"


def test_plan_sequence_corrupt_receipt_is_miss(fixtures_copy: Path, smoke_copy: Path) -> None:
    (smoke_copy / "runs" / "receipts" / SHOT_IDS[0] / "post.receipt.json").write_text("{", encoding="utf-8")
    plan = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    assert plan.shots[0].cache["puppet_2d"] == "hit"
    assert plan.shots[0].cache["post"] == "miss"


def test_plan_sequence_missing_dailies_receipt_is_assemble_miss(
    fixtures_copy: Path, smoke_copy: Path
) -> None:
    (smoke_copy / "dailies" / "dailies.receipt.json").unlink()
    plan = plan_sequence(_contracts(fixtures_copy), smoke_copy)
    assert all(s.cache["post"] == "hit" for s in plan.shots)
    assert plan.assemble_cache == "miss"
    assert all(s.cache["assemble"] == "miss" for s in plan.shots)


def test_plan_sequence_invalid_contract_recorded(fixtures_copy: Path, tmp_path: Path) -> None:
    bad = fixtures_copy / "bad.json"
    bad.write_text(json.dumps({"shot_id": "bad_one"}), encoding="utf-8")
    plan = plan_sequence([bad], tmp_path / "run")
    shot = plan.shots[0]
    assert shot.shot_id == "bad_one"
    assert shot.valid is False
    assert shot.route is None
    assert shot.stages == ["validate", "render/skinning", "post", "assemble"]
    assert shot.errors
    assert plan.valid is False
    assert all(e.startswith("bad_one: ") for e in plan.errors)


def test_plan_sequence_non_object_contract_uses_file_stem(fixtures_copy: Path, tmp_path: Path) -> None:
    bad = fixtures_copy / "array_doc.json"
    bad.write_text("[1, 2]", encoding="utf-8")
    plan = plan_sequence([bad], tmp_path)
    assert plan.shots[0].shot_id == "array_doc"
    assert plan.shots[0].errors == ["ShotContract must be a JSON object"]
    assert plan.errors == ["array_doc: ShotContract must be a JSON object"]
    assert plan.valid is False


def test_plan_sequence_duplicate_shot_id(fixtures_copy: Path, smoke_copy: Path) -> None:
    path = fixtures_copy / SHOT_FILES[0]
    plan = plan_sequence([path, path], smoke_copy)
    assert plan.shots[0].valid is True
    assert plan.shots[1].valid is False
    assert plan.shots[1].errors == ["duplicate shot_id 'syn_shot_01_dialogue' (first at index 0)"]
    assert plan.errors == ["syn_shot_01_dialogue: duplicate shot_id 'syn_shot_01_dialogue' (first at index 0)"]
    assert plan.valid is False


def test_plan_sequence_missing_file_raises(fixtures_copy: Path, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="ShotContract not found"):
        plan_sequence([fixtures_copy / "nope.json"], tmp_path)


def test_plan_sequence_invalid_json_raises(fixtures_copy: Path, tmp_path: Path) -> None:
    bad = fixtures_copy / "broken.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        plan_sequence([bad], tmp_path)


def test_plan_sequence_empty_sequence(tmp_path: Path) -> None:
    plan = plan_sequence([], tmp_path)
    d = plan.to_dict()
    assert d["shots"] == []
    assert d["shot_count"] == 0
    assert d["valid"] is True
    assert d["assemble"]["cache"] == "miss"


def test_plan_sequence_budget_totals(fixtures_copy: Path, tmp_path: Path) -> None:
    target = fixtures_copy / SHOT_FILES[2]
    doc = _load(target)
    doc["budget"] = {"allow_paid": True, "max_cost_usd": 1.5, "estimated_cost_usd": 0.25}
    target.write_text(json.dumps(doc), encoding="utf-8")
    other = fixtures_copy / SHOT_FILES[0]
    doc0 = _load(other)
    doc0["budget"] = {"allow_paid": False, "max_cost_usd": 0.5, "estimated_cost_usd": 0.125}
    other.write_text(json.dumps(doc0), encoding="utf-8")
    plan = plan_sequence([other, target], tmp_path)
    assert plan.shots[0].allow_paid is False
    assert plan.shots[1].allow_paid is True
    assert plan.shots[1].max_cost_usd == 1.5
    assert plan.total_max_cost_usd == pytest.approx(2.0)
    assert plan.total_estimated_cost_usd == pytest.approx(0.375)


def test_plan_sequence_relative_paths_preserved(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    shutil.copytree(FIXTURES, tmp_path / "fx")
    monkeypatch.chdir(tmp_path)
    plan = plan_sequence(["fx/shot_01_dialogue.json"], "run")
    assert plan.shots[0].contract_path == "fx/shot_01_dialogue.json"
    assert plan.run_dir == "run"
    assert plan.runs_dir == "run"


# --- Pass 2 Should-Fix 8: doctor / plan_batch success host-path leaks -------------
_RPC_HOST_MARKERS = ("/tmp/", "/workspace", "/home/box", "../")


def test_rpc_doctor_does_not_leak_host_paths() -> None:
    resp = handle_rpc_request(_req("doctor"))
    assert "result" in resp and "checks" in resp["result"]
    text = json.dumps(resp)
    for marker in _RPC_HOST_MARKERS:
        assert marker not in text, (marker, text)
    python_check = next(c for c in resp["result"]["checks"] if c["name"] == "python")
    assert "requires >= 3.11" in python_check["detail"]


def test_rpc_doctor_sanitizes_hostile_doctor_report(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = {
        "passed": True,
        "checks": [{"name": "python", "detail": "3.12 (/tmp/eng-venv/bin/python); requires >= 3.11"},
                    {"name": "x", "detail": "see /workspace/a/b.txt and ../../home/box/c"}],
        "warnings": ["/home/box/warn"],
    }
    monkeypatch.setattr(json_rpc, "run_doctor", lambda: fake)
    resp = handle_rpc_request(_req("doctor"))
    text = json.dumps(resp)
    for marker in _RPC_HOST_MARKERS:
        assert marker not in text, (marker, text)
    assert resp["result"]["checks"][0]["detail"] == "3.12 (python); requires >= 3.11"


def test_rpc_plan_batch_success_does_not_leak_host_paths(
    fixtures_copy: Path, smoke_copy: Path, tmp_path: Path
) -> None:
    bad = json.loads((fixtures_copy / SHOT_FILES[0]).read_text())
    bad["asset_pack"] = "/workspace/secret/pack"
    (fixtures_copy / SHOT_FILES[0]).write_text(json.dumps(bad))
    bridge = json.loads((fixtures_copy / SHOT_FILES[1]).read_text())
    bridge["blueprint"]["image"] = "/home/box/secret/missing_hero.png"
    (fixtures_copy / SHOT_FILES[1]).write_text(json.dumps(bridge))
    paths = [str(p) for p in _contracts(fixtures_copy)]
    resp = handle_rpc_request(_req("plan_batch", {"contract_paths": paths, "run_dir": str(smoke_copy)}))
    assert "result" in resp, resp
    result = resp["result"]
    assert result["valid"] is False
    shot_errors = " ".join(e for s in result["shots"] for e in s["errors"])
    assert "pack" in shot_errors and "missing_hero.png" in shot_errors
    # Consensus: structured path fields stay 1:1 with plan_sequence(...).to_dict() (portable
    # relative paths); every diagnostic error string is still scrubbed of host paths.
    expected = plan_sequence(paths, str(smoke_copy)).to_dict()
    assert result["run_dir"] == expected["run_dir"]
    assert [s["contract_path"] for s in result["shots"]] == [s["contract_path"] for s in expected["shots"]]
    diagnostics = " ".join([*shot_errors.split("  "), *result["errors"], *result.get("warnings", [])])
    for marker in (*_RPC_HOST_MARKERS, str(tmp_path)):
        assert marker not in diagnostics, (marker, diagnostics)
    assert result == json_rpc._sanitize_plan_diagnostics(expected)
