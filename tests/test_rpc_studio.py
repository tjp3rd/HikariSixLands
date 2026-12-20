"""Tests for animepipe/adapter/rpc_studio.py (headless JSON-RPC 2.0 studio dispatcher).

Everything is offline and deterministic: fixtures are only read, never written,
and no network or paid service is touched.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import MappingProxyType

import pytest

from animepipe.adapter import rpc_studio
from animepipe.adapter.rpc_studio import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    STUDIO_RPC_METHODS,
    StudioRpcError,
    dispatch_studio_rpc,
)
from animepipe.contract.validation_gate import ValidationGate
from private_term_hashes import contains_private_term

TESTS_DIR = Path(__file__).resolve().parent
MODULE_PATH = TESTS_DIR.parent / "animepipe" / "adapter" / "rpc_studio.py"
FIXTURES = TESTS_DIR / "fixtures" / "synthetic_3shot"

BUILTINS = (
    "studio.capabilities",
    "studio.health",
    "studio.list_methods",
    "studio.ping",
    "studio.plan_shot",
    "studio.validate_contract",
)


def _req(method: str, params: object = None, req_id: object = 1) -> dict:
    request: dict = {"jsonrpc": "2.0", "method": method, "id": req_id}
    if params is not None:
        request["params"] = params
    return request


def _shot(name: str = "shot_01_dialogue.json") -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _err(response: object) -> dict:
    assert isinstance(response, dict)
    assert response["jsonrpc"] == "2.0"
    assert "result" not in response
    return response["error"]


# ------------------------------------------------------------------ registry
def test_registry_lists_builtin_methods_sorted() -> None:
    assert tuple(STUDIO_RPC_METHODS) == BUILTINS
    assert all(isinstance(v, str) and v for v in STUDIO_RPC_METHODS.values())


def test_registry_is_immutable() -> None:
    assert isinstance(STUDIO_RPC_METHODS, MappingProxyType)
    with pytest.raises(TypeError):
        STUDIO_RPC_METHODS["studio.other"] = "x"


def test_public_exports() -> None:
    for name in rpc_studio.__all__:
        assert hasattr(rpc_studio, name)
    assert "dispatch_studio_rpc" in rpc_studio.__all__
    assert "STUDIO_RPC_METHODS" in rpc_studio.__all__


# ------------------------------------------------------------ built-ins
def test_ping() -> None:
    assert dispatch_studio_rpc(_req("studio.ping")) == {
        "jsonrpc": "2.0",
        "result": {"pong": "pong"},
        "id": 1,
    }


def test_ping_echo_named_and_positional() -> None:
    named = dispatch_studio_rpc(_req("studio.ping", {"echo": [1, "a"]}))
    positional = dispatch_studio_rpc(_req("studio.ping", [{"k": 2}]))
    assert named["result"] == {"pong": "pong", "echo": [1, "a"]}
    assert positional["result"] == {"pong": "pong", "echo": {"k": 2}}


def test_ping_rejects_unknown_param() -> None:
    err = _err(dispatch_studio_rpc(_req("studio.ping", {"nope": 1})))
    assert err["code"] == INVALID_PARAMS


def test_capabilities() -> None:
    result = dispatch_studio_rpc(_req("studio.capabilities", req_id="cap"))["result"]
    assert result["jsonrpc"] == "2.0"
    assert result["transport"] == "in_process"
    assert result["network"] is False
    assert result["allow_paid"] is False
    assert result["batch"] is True
    assert result["methods"] == list(BUILTINS)
    assert dispatch_studio_rpc(_req("studio.capabilities", req_id="cap"))["id"] == "cap"


def test_capabilities_rejects_params() -> None:
    assert _err(dispatch_studio_rpc(_req("studio.capabilities", {"x": 1})))["code"] == INVALID_PARAMS


def test_list_methods() -> None:
    result = dispatch_studio_rpc(_req("studio.list_methods"))["result"]
    assert result["count"] == len(BUILTINS)
    assert [m["name"] for m in result["methods"]] == list(BUILTINS)
    assert result["methods"][0]["summary"] == STUDIO_RPC_METHODS["studio.capabilities"]


def test_list_methods_rejects_params() -> None:
    assert _err(dispatch_studio_rpc(_req("studio.list_methods", [1])))["code"] == INVALID_PARAMS


@pytest.mark.parametrize("name", ["shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json"])
def test_validate_contract_matches_gate(name: str) -> None:
    shot = _shot(name)
    expected = ValidationGate().validate_shot_contract(shot, check_files=False).to_dict()
    result = dispatch_studio_rpc(_req("studio.validate_contract", {"contract": shot}))["result"]
    assert result["contract"] == expected
    assert result["passed"] is expected["passed"]
    assert result["check_files"] is False


def test_validate_contract_positional() -> None:
    shot = _shot()
    a = dispatch_studio_rpc(_req("studio.validate_contract", [shot]))
    b = dispatch_studio_rpc(_req("studio.validate_contract", {"contract": shot}))
    assert a["result"] == b["result"]


def test_validate_contract_invalid_document_reports_failure() -> None:
    result = dispatch_studio_rpc(_req("studio.validate_contract", {"contract": {"shot_id": "x"}}))
    assert result["result"]["passed"] is False
    assert result["result"]["contract"]["errors"]


def test_validate_contract_beat_sheet() -> None:
    beat_sheet = json.loads((FIXTURES / "beat_sheet.json").read_text(encoding="utf-8"))
    contracts = [_shot(n) for n in ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")]
    params = {"beat_sheet": beat_sheet, "contracts": contracts}
    result = dispatch_studio_rpc(_req("studio.validate_contract", params))["result"]
    assert "beat_sheet" in result
    assert [c["shot_id"] for c in result["contracts"]] == [c["shot_id"] for c in contracts]


def test_validate_contract_param_errors() -> None:
    for params in ({}, {"beat_sheet": {}}, {"contracts": []}, {"contract": {}, "bogus": 1},
                   {"contract": {}, "check_files": "yes"}, "text", 5):
        assert _err(dispatch_studio_rpc(_req("studio.validate_contract", params)))["code"] == INVALID_PARAMS


def test_plan_shot_puppet_and_blueprint_routes() -> None:
    for name in ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json"):
        shot = _shot(name)
        result = dispatch_studio_rpc(_req("studio.plan_shot", {"contract": shot}))["result"]
        render = "puppet_2d" if shot["route"] == "PuppetRoute" else "skinning"
        assert result["planned"] is True
        assert result["dry_run"] is True
        assert result["allow_paid"] is False
        assert result["shot_id"] == shot["shot_id"]
        assert result["route"] == shot["route"]
        assert result["stages"] == ["validate", render, "post", "assemble"]
        assert result["frame_count"] == round(shot["duration_s"] * shot.get("fps", 24))
        assert result["resolution"] == shot["resolution"]


def test_plan_shot_positional_and_deterministic() -> None:
    shot = _shot()
    a = dispatch_studio_rpc(_req("studio.plan_shot", [shot]))
    b = dispatch_studio_rpc(json.dumps(_req("studio.plan_shot", {"contract": shot})))
    assert a == b
    assert json.dumps(a, sort_keys=True) == json.dumps(
        dispatch_studio_rpc(_req("studio.plan_shot", [shot])), sort_keys=True
    )


def test_plan_shot_invalid_contract_not_planned() -> None:
    result = dispatch_studio_rpc(_req("studio.plan_shot", {"contract": {"route": "PuppetRoute"}}))["result"]
    assert result["planned"] is False
    assert result["stages"] == []
    assert result["errors"]


def test_plan_shot_param_errors() -> None:
    for params in (None, {}, {"other": 1}, {"contract": {}, "x": 1}):
        req = _req("studio.plan_shot")
        if params is not None:
            req["params"] = params
        assert _err(dispatch_studio_rpc(req))["code"] == INVALID_PARAMS


def test_health() -> None:
    result = dispatch_studio_rpc(_req("studio.health"))["result"]
    assert isinstance(result["healthy"], bool)
    assert result["allow_paid"] is False
    assert "checks" in result["doctor"]


def test_health_rejects_params() -> None:
    assert _err(dispatch_studio_rpc(_req("studio.health", {"v": 1})))["code"] == INVALID_PARAMS


# ------------------------------------------------------------ input forms
def test_json_string_and_utf8_bytes() -> None:
    text = json.dumps(_req("studio.ping"))
    assert dispatch_studio_rpc(text) == dispatch_studio_rpc(_req("studio.ping"))
    assert dispatch_studio_rpc(text.encode("utf-8")) == dispatch_studio_rpc(_req("studio.ping"))


def test_parse_error() -> None:
    for bad in ("{not json", "", b"\xff\xfe"):
        resp = dispatch_studio_rpc(bad)
        assert _err(resp)["code"] == PARSE_ERROR
        assert resp["id"] is None


def test_non_finite_json_constant_is_parse_error() -> None:
    assert _err(dispatch_studio_rpc('{"jsonrpc":"2.0","method":"studio.ping","id":NaN}'))["code"] == PARSE_ERROR


@pytest.mark.parametrize("payload", [5, None, 3.5, True])
def test_non_object_payload_is_invalid_request(payload: object) -> None:
    assert _err(dispatch_studio_rpc(payload))["code"] == INVALID_REQUEST


def test_json_scalar_string_is_invalid_request() -> None:
    assert _err(dispatch_studio_rpc("42"))["code"] == INVALID_REQUEST


@pytest.mark.parametrize(
    "request_obj",
    [
        {"method": "studio.ping", "id": 1},
        {"jsonrpc": "1.0", "method": "studio.ping", "id": 1},
        {"jsonrpc": "2.0", "id": 1},
        {"jsonrpc": "2.0", "method": "", "id": 1},
        {"jsonrpc": "2.0", "method": 7, "id": 1},
        {"jsonrpc": "2.0", "method": "studio.ping", "id": True},
        {"jsonrpc": "2.0", "method": "studio.ping", "id": [1]},
        {"jsonrpc": "2.0", "method": "studio.ping", "id": 1, "extra": 2},
    ],
)
def test_invalid_requests(request_obj: dict) -> None:
    resp = dispatch_studio_rpc(request_obj)
    assert _err(resp)["code"] == INVALID_REQUEST


def test_invalid_request_with_bad_id_returns_null_id() -> None:
    resp = dispatch_studio_rpc({"jsonrpc": "2.0", "method": "studio.ping", "id": True})
    assert resp["id"] is None


def test_null_and_string_ids_are_valid() -> None:
    assert dispatch_studio_rpc(_req("studio.ping", req_id=None))["id"] is None
    assert dispatch_studio_rpc(_req("studio.ping", req_id="abc"))["id"] == "abc"


def test_method_not_found() -> None:
    resp = dispatch_studio_rpc(_req("studio.unknown", req_id=9))
    assert _err(resp)["code"] == METHOD_NOT_FOUND
    assert resp["id"] == 9
    assert "studio.unknown" in resp["error"]["message"]


def test_params_wrong_type_is_invalid_params() -> None:
    assert _err(dispatch_studio_rpc(_req("studio.ping", "str")))["code"] == INVALID_PARAMS
    assert _err(dispatch_studio_rpc(_req("studio.ping", [1, 2])))["code"] == INVALID_PARAMS


# ------------------------------------------------------------ $0 ceiling
def test_allow_paid_true_rejected() -> None:
    resp = dispatch_studio_rpc(_req("studio.ping", {"allow_paid": True}))
    assert _err(resp)["code"] == INVALID_PARAMS
    assert "$0" in resp["error"]["message"]


def test_allow_paid_true_nested_rejected() -> None:
    shot = _shot()
    shot["budget"] = {**shot.get("budget", {}), "allow_paid": True}
    for method in ("studio.plan_shot", "studio.validate_contract"):
        resp = dispatch_studio_rpc(_req(method, {"contract": shot}))
        assert _err(resp)["code"] == INVALID_PARAMS
    resp = dispatch_studio_rpc(_req("studio.ping", {"echo": [{"deep": {"allow_paid": True}}]}))
    assert _err(resp)["code"] == INVALID_PARAMS


def test_allow_paid_non_boolean_truthy_rejected() -> None:
    for value in ("true", 1):
        resp = dispatch_studio_rpc(_req("studio.ping", {"echo": {"allow_paid": value}}))
        assert _err(resp)["code"] == INVALID_PARAMS


def test_allow_paid_false_accepted() -> None:
    shot = _shot()
    assert shot.get("budget", {}).get("allow_paid", False) is False
    resp = dispatch_studio_rpc(_req("studio.plan_shot", {"contract": shot}))
    assert resp["result"]["planned"] is True
    resp = dispatch_studio_rpc(_req("studio.ping", {"echo": {"allow_paid": False}}))
    assert resp["result"]["echo"] == {"allow_paid": False}


# ------------------------------------------------------------ notifications
def test_notification_returns_none() -> None:
    assert dispatch_studio_rpc({"jsonrpc": "2.0", "method": "studio.ping"}) is None


def test_notification_errors_return_none() -> None:
    assert dispatch_studio_rpc({"jsonrpc": "2.0", "method": "studio.missing"}) is None
    assert dispatch_studio_rpc({"jsonrpc": "1.0", "method": "studio.ping"}) is None
    assert dispatch_studio_rpc({"jsonrpc": "2.0", "method": "studio.ping", "params": {"allow_paid": True}}) is None


# ------------------------------------------------------------ batches
def test_batch_dispatch_preserves_order_and_ids() -> None:
    batch = [_req("studio.ping", req_id=1), _req("studio.capabilities", req_id=2), _req("nope", req_id=3)]
    responses = dispatch_studio_rpc(batch)
    assert [r["id"] for r in responses] == [1, 2, 3]
    assert responses[0]["result"] == {"pong": "pong"}
    assert responses[2]["error"]["code"] == METHOD_NOT_FOUND
    assert dispatch_studio_rpc(json.dumps(batch)) == responses


def test_batch_omits_notifications() -> None:
    batch = [{"jsonrpc": "2.0", "method": "studio.ping"}, _req("studio.ping", req_id=4)]
    assert [r["id"] for r in dispatch_studio_rpc(batch)] == [4]


def test_batch_of_only_notifications_returns_empty_list() -> None:
    assert dispatch_studio_rpc([{"jsonrpc": "2.0", "method": "studio.ping"}]) == []


def test_empty_batch_is_invalid_request() -> None:
    assert _err(dispatch_studio_rpc([]))["code"] == INVALID_REQUEST
    assert _err(dispatch_studio_rpc("[]"))["code"] == INVALID_REQUEST


def test_batch_with_non_object_items() -> None:
    responses = dispatch_studio_rpc([1, _req("studio.ping", req_id=2)])
    assert responses[0]["error"]["code"] == INVALID_REQUEST
    assert responses[1]["id"] == 2


def test_oversized_batch_is_invalid_request() -> None:
    batch = [_req("studio.ping", req_id=i) for i in range(rpc_studio.MAX_BATCH_SIZE + 1)]
    assert _err(dispatch_studio_rpc(batch))["code"] == INVALID_REQUEST


def test_batch_allow_paid_rejected_per_item() -> None:
    batch = [_req("studio.ping", {"allow_paid": True}, req_id=1), _req("studio.ping", req_id=2)]
    responses = dispatch_studio_rpc(batch)
    assert responses[0]["error"]["code"] == INVALID_PARAMS
    assert "result" in responses[1]


# ------------------------------------------------------------ extra handlers
def test_custom_extra_handler() -> None:
    def echo_upper(params: object) -> dict:
        assert isinstance(params, dict)
        return {"upper": str(params["text"]).upper()}

    extra = {"studio.echo_upper": echo_upper}
    resp = dispatch_studio_rpc(_req("studio.echo_upper", {"text": "abc"}), extra_handlers=extra)
    assert resp["result"] == {"upper": "ABC"}
    listed = dispatch_studio_rpc(_req("studio.list_methods"), extra_handlers=extra)["result"]
    assert "studio.echo_upper" in [m["name"] for m in listed["methods"]]
    assert listed["count"] == len(BUILTINS) + 1
    # Without the extra registry the custom method is unknown.
    assert _err(dispatch_studio_rpc(_req("studio.echo_upper", {"text": "abc"})))["code"] == METHOD_NOT_FOUND


def test_custom_extra_handler_still_under_paid_ceiling() -> None:
    extra = {"studio.custom": lambda params: {"ok": True}}
    resp = dispatch_studio_rpc(_req("studio.custom", {"allow_paid": True}), extra_handlers=extra)
    assert _err(resp)["code"] == INVALID_PARAMS


def test_custom_extra_handler_dataclass_result_is_jsonable() -> None:
    from dataclasses import dataclass

    @dataclass
    class Out:
        a: int
        p: Path

    extra = {"studio.dc": lambda params: Out(1, Path("rel/file.txt"))}
    resp = dispatch_studio_rpc(_req("studio.dc"), extra_handlers=extra)
    assert resp["result"] == {"a": 1, "p": "rel/file.txt"}


def test_custom_extra_handler_exception_is_internal_error() -> None:
    def boom(params: object) -> None:
        raise RuntimeError("boom")

    resp = dispatch_studio_rpc(_req("studio.boom"), extra_handlers={"studio.boom": boom})
    assert _err(resp)["code"] == INTERNAL_ERROR
    assert "boom" in resp["error"]["message"]


def test_custom_extra_handler_non_json_result_is_internal_error() -> None:
    extra = {"studio.nan": lambda params: {"v": float("nan")}}
    resp = dispatch_studio_rpc(_req("studio.nan"), extra_handlers=extra)
    assert _err(resp)["code"] == INTERNAL_ERROR


@pytest.mark.parametrize(
    "extra",
    [
        ["studio.x"],
        {"studio.ping": lambda p: None},
        {"rpc.internal": lambda p: None},
        {"": lambda p: None},
        {"studio.x": 5},
        {3: lambda p: None},
    ],
)
def test_bad_extra_handlers_raise(extra: object) -> None:
    with pytest.raises(StudioRpcError):
        dispatch_studio_rpc(_req("studio.ping"), extra_handlers=extra)


# ------------------------------------------------------------ hygiene
def test_sources_have_no_private_retired_or_host_terms() -> None:
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"]
    hosts = ["/" + "work" + "space/", "/" + "home" + "/box"]
    for path in (MODULE_PATH, Path(__file__).resolve()):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        low = text.lower()
        for term in retired:
            assert term not in low
        for host in hosts:
            assert host not in text


def test_no_lint_suppression_comments() -> None:
    pattern = re.compile(r"#\s*(" + "no" + "qa" + r"|type:\s*ignore|pragma)", re.IGNORECASE)
    for path in (MODULE_PATH, Path(__file__).resolve()):
        assert not pattern.search(path.read_text(encoding="utf-8"))


def test_module_has_no_network_imports() -> None:
    banned = {"socket", "http", "urllib", "urllib3", "requests", "httpx", "aiohttp", "ftplib", "smtplib"}
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in banned
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned


def test_responses_are_json_serialisable() -> None:
    for method in BUILTINS:
        params = {"contract": _shot()} if method in ("studio.plan_shot", "studio.validate_contract") else None
        json.dumps(dispatch_studio_rpc(_req(method, params)), allow_nan=False)
