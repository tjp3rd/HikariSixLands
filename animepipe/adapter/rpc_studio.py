"""Headless JSON-RPC 2.0 studio method dispatcher for animepipe.

Transport-neutral and in-process: no network, HTTP, or socket access, no paid
services, and no retained state between calls. Requests are plain dicts, batch
lists, or JSON text. Every response is a standard JSON-RPC 2.0 object.

Built-in methods (all $0 and local):
  studio.ping              -> {"pong": "pong", "echo": <optional value>}
  studio.capabilities      -> protocol, transport, $0 ceiling, feature flags
  studio.list_methods      -> sorted method names with summaries
  studio.validate_contract -> contract.validation_gate.ValidationGate
  studio.plan_shot         -> deterministic stage plan for one ShotContract
  studio.health            -> ops.doctor.run_doctor()

The $0 ceiling is enforced before dispatch: any params value (at any nesting
depth) that sets "allow_paid" to true is rejected with -32602 Invalid params.

Notifications (requests without an "id" member) never produce a response; the
dispatcher returns None for a single notification and omits notifications from
batch responses (a batch of only notifications yields an empty list).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import asdict, is_dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from animepipe.contract.validation_gate import ValidationGate
from animepipe.ops.doctor import run_doctor

JSONRPC_VERSION = "2.0"
STUDIO_PROTOCOL = "animepipe.studio_rpc"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

MAX_BATCH_SIZE = 100

__all__ = [
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "JSONRPC_VERSION",
    "MAX_BATCH_SIZE",
    "METHOD_NOT_FOUND",
    "PARSE_ERROR",
    "STUDIO_PROTOCOL",
    "STUDIO_RPC_METHODS",
    "StudioRpcError",
    "dispatch_studio_rpc",
]

StudioHandler = Callable[[Any], Any]

_RENDER_STAGE_BY_ROUTE = {"PuppetRoute": "puppet_2d", "BlueprintRoute": "skinning"}
_REQUEST_MEMBERS = frozenset({"jsonrpc", "method", "params", "id"})
_MISSING = object()


class StudioRpcError(ValueError):
    """Raised for an invalid extra_handlers registry (a caller programming error)."""


class _RpcError(Exception):
    """Internal carrier for a JSON-RPC error object."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def _invalid_params(message: str) -> _RpcError:
    return _RpcError(INVALID_PARAMS, f"Invalid params: {message}")


def _is_request_id(value: Any) -> bool:
    # bool is a subclass of int, but JSON true/false is not a valid id.
    if isinstance(value, bool):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return value is None or isinstance(value, (str, int, float))


def _jsonable(value: Any) -> Any:
    """Convert dataclasses, Paths and containers into JSON-serialisable values."""
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict) and not isinstance(value, (dict, list, str, tuple)):
        return _jsonable(to_dict())
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    return value


def _requests_paid(value: Any) -> bool:
    """True when any nested mapping sets allow_paid to a value other than false/null."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key == "allow_paid" and item is not False and item is not None:
                return True
            if _requests_paid(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_requests_paid(item) for item in value)
    return False


# ------------------------------------------------------------------ params
def _bind(
    params: Any,
    positional: tuple[str, ...],
    allowed: frozenset[str],
    required: frozenset[str],
) -> dict[str, Any]:
    """Normalise by-position (list) or by-name (dict) params into a dict."""
    if params is None:
        bound: dict[str, Any] = {}
    elif isinstance(params, list):
        if len(params) > len(positional):
            raise _invalid_params(
                f"expected at most {len(positional)} positional value(s), got {len(params)}"
            )
        bound = dict(zip(positional, params, strict=False))
    elif isinstance(params, dict):
        unknown = sorted(str(k) for k in params if k not in allowed)
        if unknown:
            raise _invalid_params(f"unknown parameter(s): {', '.join(unknown)}")
        bound = dict(params)
    else:
        raise _invalid_params("params must be an object or an array")
    missing = sorted(name for name in required if name not in bound)
    if missing:
        raise _invalid_params(f"missing required parameter(s): {', '.join(missing)}")
    return bound


def _optional_bool(bound: Mapping[str, Any], name: str, default: bool) -> bool:
    if name not in bound:
        return default
    value = bound[name]
    if not isinstance(value, bool):
        raise _invalid_params(f"{name} must be a boolean")
    return value


# ----------------------------------------------------------------- methods
def _studio_ping(params: Any) -> Any:
    bound = _bind(params, ("echo",), frozenset({"echo"}), frozenset())
    result: dict[str, Any] = {"pong": "pong"}
    if "echo" in bound:
        result["echo"] = bound["echo"]
    return result


def _studio_capabilities(params: Any) -> Any:
    _bind(params, (), frozenset(), frozenset())
    return {
        "protocol": STUDIO_PROTOCOL,
        "jsonrpc": JSONRPC_VERSION,
        "transport": "in_process",
        "network": False,
        "allow_paid": False,
        "batch": True,
        "notifications": True,
        "max_batch_size": MAX_BATCH_SIZE,
        "methods": list(STUDIO_RPC_METHODS),
    }


def _studio_validate_contract(params: Any) -> Any:
    allowed = frozenset({"contract", "beat_sheet", "contracts", "check_files"})
    bound = _bind(params, ("contract", "check_files"), allowed, frozenset())
    if "contract" not in bound and "beat_sheet" not in bound:
        raise _invalid_params("provide contract and/or beat_sheet")
    check_files = _optional_bool(bound, "check_files", False)
    gate = ValidationGate()
    report: dict[str, Any] = {"passed": True, "check_files": check_files}

    if "contract" in bound:
        res = gate.validate_shot_contract(bound["contract"], check_files=check_files).to_dict()
        report["contract"] = res
        report["passed"] = report["passed"] and bool(res["passed"])

    if "beat_sheet" in bound:
        contracts = bound.get("contracts")
        if not isinstance(contracts, list):
            raise _invalid_params("beat_sheet requires contracts (an array of ShotContracts)")
        per_contract = []
        for doc in contracts:
            res = gate.validate_shot_contract(doc, check_files=check_files).to_dict()
            shot_id = doc.get("shot_id") if isinstance(doc, dict) else None
            per_contract.append({"shot_id": shot_id, **res})
        bs = gate.validate_beat_sheet(bound["beat_sheet"], contracts).to_dict()
        report["contracts"] = per_contract
        report["beat_sheet"] = bs
        report["passed"] = (
            report["passed"] and bool(bs["passed"]) and all(c["passed"] for c in per_contract)
        )
    elif "contracts" in bound:
        raise _invalid_params("contracts is only used together with beat_sheet")
    return report


def _studio_plan_shot(params: Any) -> Any:
    bound = _bind(params, ("contract",), frozenset({"contract"}), frozenset({"contract"}))
    contract = bound["contract"]
    res = ValidationGate().validate_shot_contract(contract, check_files=False).to_dict()
    plan: dict[str, Any] = {
        "planned": bool(res["passed"]),
        "dry_run": True,
        "allow_paid": False,
        "shot_id": None,
        "route": None,
        "stages": [],
        "errors": list(res.get("errors", [])),
        "warnings": list(res.get("warnings", [])),
    }
    if not res["passed"] or not isinstance(contract, dict):
        return plan
    route = contract["route"]
    render_stage = _RENDER_STAGE_BY_ROUTE[route]
    fps = contract.get("fps", 24)
    duration = float(contract["duration_s"])
    budget = contract.get("budget") or {}
    plan.update(
        {
            "shot_id": contract["shot_id"],
            "route": route,
            "render_stage": render_stage,
            "stages": ["validate", render_stage, "post", "assemble"],
            "duration_s": duration,
            "fps": fps,
            "frame_count": int(round(duration * fps)),
            "resolution": dict(contract["resolution"]),
            "max_cost_usd": float(budget.get("max_cost_usd", 0.0)),
            "estimated_cost_usd": float(budget.get("estimated_cost_usd", 0.0)),
        }
    )
    return plan


def _studio_health(params: Any) -> Any:
    _bind(params, (), frozenset(), frozenset())
    report = run_doctor()
    return {
        "healthy": bool(report.get("passed", False)),
        "allow_paid": False,
        "doctor": report,
    }


_BUILTINS: dict[str, tuple[StudioHandler, str]] = {
    "studio.ping": (_studio_ping, "Liveness check; optionally echoes an 'echo' value."),
    "studio.capabilities": (_studio_capabilities, "Report protocol, transport and $0 ceiling."),
    "studio.list_methods": (_studio_capabilities, "List registered studio methods with summaries."),
    "studio.validate_contract": (
        _studio_validate_contract,
        "Validate a ShotContract and/or BeatSheet with the validation gate.",
    ),
    "studio.plan_shot": (_studio_plan_shot, "Build a dry-run $0 stage plan for one ShotContract."),
    "studio.health": (_studio_health, "Run local environment health checks (doctor)."),
}

STUDIO_RPC_METHODS: Mapping[str, str] = MappingProxyType(
    {name: summary for name, (_handler, summary) in sorted(_BUILTINS.items())}
)


def _studio_list_methods_for(registry: Mapping[str, tuple[StudioHandler, str]]) -> StudioHandler:
    def handler(params: Any) -> Any:
        _bind(params, (), frozenset(), frozenset())
        methods = [{"name": name, "summary": summary} for name, (_h, summary) in sorted(registry.items())]
        return {"methods": methods, "count": len(methods)}

    return handler


# -------------------------------------------------------------- dispatcher
def _error_response(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = _jsonable(data)
    return {"jsonrpc": JSONRPC_VERSION, "error": error, "id": req_id}


def _build_registry(
    extra_handlers: Mapping[str, StudioHandler] | None,
) -> dict[str, tuple[StudioHandler, str]]:
    registry = dict(_BUILTINS)
    if extra_handlers is not None:
        if not isinstance(extra_handlers, Mapping):
            raise StudioRpcError("extra_handlers must be a mapping of method name to callable")
        for name in sorted(extra_handlers, key=str):
            handler = extra_handlers[name]
            if not isinstance(name, str) or not name:
                raise StudioRpcError("extra handler names must be non-empty strings")
            if name.startswith("rpc."):
                raise StudioRpcError(f"extra handler name is reserved: {name}")
            if name in _BUILTINS:
                raise StudioRpcError(f"extra handler may not override built-in method: {name}")
            if not callable(handler):
                raise StudioRpcError(f"extra handler for {name} must be callable")
            registry[name] = (handler, "Custom $0 studio handler.")
    registry["studio.list_methods"] = (
        _studio_list_methods_for(dict(registry)),
        _BUILTINS["studio.list_methods"][1],
    )
    return registry


def _handle_one(
    request: Any, registry: Mapping[str, tuple[StudioHandler, str]]
) -> dict[str, Any] | None:
    if not isinstance(request, dict):
        return _error_response(None, INVALID_REQUEST, "Invalid Request: request must be an object")

    is_notification = "id" not in request
    raw_id = request.get("id")
    req_id = raw_id if _is_request_id(raw_id) else None

    def fail(code: int, message: str, data: Any = None) -> dict[str, Any] | None:
        if is_notification:
            return None
        return _error_response(req_id, code, message, data)

    if request.get("jsonrpc") != JSONRPC_VERSION:
        return fail(INVALID_REQUEST, 'Invalid Request: jsonrpc must be "2.0"')
    unknown = sorted(str(k) for k in request if k not in _REQUEST_MEMBERS)
    if unknown:
        return fail(INVALID_REQUEST, f"Invalid Request: unknown member(s): {', '.join(unknown)}")
    if not is_notification and not _is_request_id(raw_id):
        return fail(INVALID_REQUEST, "Invalid Request: id must be a string, number, or null")
    method = request.get("method")
    if not isinstance(method, str) or not method:
        return fail(INVALID_REQUEST, "Invalid Request: method must be a non-empty string")

    params = request.get("params")
    if _requests_paid(params):
        return fail(
            INVALID_PARAMS,
            "Invalid params: allow_paid must remain false ($0 local ceiling)",
        )

    entry = registry.get(method)
    if entry is None:
        return fail(METHOD_NOT_FOUND, f"Method not found: {method}")

    try:
        result = _jsonable(entry[0](params))
        json.dumps(result, allow_nan=False)
    except _RpcError as exc:
        return fail(exc.code, exc.message, exc.data)
    except Exception as exc:  # handler faults map to -32603
        return fail(INTERNAL_ERROR, f"Internal error: {type(exc).__name__}: {exc}")

    if is_notification:
        return None
    return {"jsonrpc": JSONRPC_VERSION, "result": result, "id": req_id}


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite JSON constant not allowed: {name}")


def _parse(payload: Any) -> Any:
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = bytes(payload).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _RpcError(PARSE_ERROR, "Parse error: payload is not valid UTF-8") from exc
    if isinstance(payload, str):
        try:
            return json.loads(payload, parse_constant=_reject_constant)
        except ValueError as exc:
            raise _RpcError(PARSE_ERROR, f"Parse error: {exc}") from exc
    return payload


def dispatch_studio_rpc(
    request_payload: Any,
    *,
    extra_handlers: Mapping[str, StudioHandler] | None = None,
) -> dict[str, Any] | list[dict[str, Any]] | None:
    """Dispatch a JSON-RPC 2.0 request, batch, or JSON text to $0 studio handlers.

    Returns a response dict, a list of response dicts for a batch, or None when a
    single request is a notification. Raises StudioRpcError when extra_handlers is
    malformed, overrides a built-in method, or uses a reserved "rpc." name.
    """
    registry = _build_registry(extra_handlers)
    try:
        payload = _parse(request_payload)
    except _RpcError as exc:
        return _error_response(None, exc.code, exc.message)

    if isinstance(payload, list):
        if not payload:
            return _error_response(None, INVALID_REQUEST, "Invalid Request: empty batch")
        if len(payload) > MAX_BATCH_SIZE:
            return _error_response(
                None,
                INVALID_REQUEST,
                f"Invalid Request: batch exceeds {MAX_BATCH_SIZE} requests",
            )
        responses = [_handle_one(item, registry) for item in payload]
        return [resp for resp in responses if resp is not None]

    if not isinstance(payload, dict):
        return _error_response(
            None, INVALID_REQUEST, "Invalid Request: request must be an object or a batch array"
        )
    return _handle_one(payload, registry)
