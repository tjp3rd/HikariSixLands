"""Stateless JSON-RPC 2.0 dispatcher for the animepipe core.

Exposes the existing local pipeline functions over a transport-neutral
JSON-RPC 2.0 interface with zero LLM SDK lock-in. Every call is a pure
function of its request dict: no network access, no paid services, and no
retained state between calls.

Methods:
  doctor            -> ops.doctor.run_doctor()
  list_recipes      -> performance.registry.list_recipes() (+ optional details)
  enrich_prompt     -> performance.enrich.enrich_prompt(...)
  validate_contract -> contract.validation_gate.ValidationGate (ShotContract
                       and/or BeatSheet, mirroring the CLI validate command)
  plan_batch        -> adapter.batch_planner.plan_sequence(...) (lazy import)

Notifications (requests without an "id" member) follow the specification:
no response is produced, and the dispatcher returns an empty dict.
"""

from __future__ import annotations

import importlib
import json
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from animepipe.contract.validation_gate import ValidationGate
from animepipe.ops.doctor import run_doctor
from animepipe.performance.enrich import enrich_prompt
from animepipe.performance.registry import get_recipe, list_recipes, validate_recipe_id

JSONRPC_VERSION = "2.0"

INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

__all__ = [
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "JSONRPC_VERSION",
    "METHOD_NOT_FOUND",
    "RPC_METHODS",
    "handle_rpc_request",
]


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


def _jsonable(value: Any, _seen: set[int] | None = None) -> Any:
    """Convert dataclasses, Paths and containers into JSON-serialisable values."""
    seen = set() if _seen is None else _seen
    # Prefer an explicit to_dict(): dataclasses such as BatchPlan expose summary
    # fields (dry_run, valid, shot_count, cache_summary, ...) only through to_dict().
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict) and not isinstance(value, (dict, list, str, tuple)):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("circular reference in JSON-RPC payload")
        seen.add(obj_id)
        try:
            return _jsonable(to_dict(), seen)
        finally:
            seen.discard(obj_id)
    if is_dataclass(value) and not isinstance(value, type):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("circular reference in JSON-RPC payload")
        seen.add(obj_id)
        try:
            return _jsonable(asdict(value), seen)
        finally:
            seen.discard(obj_id)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("circular reference in JSON-RPC payload")
        seen.add(obj_id)
        try:
            return {str(k): _jsonable(v, seen) for k, v in value.items()}
        finally:
            seen.discard(obj_id)
    if isinstance(value, (list, tuple, set, frozenset)):
        obj_id = id(value)
        if obj_id in seen:
            raise ValueError("circular reference in JSON-RPC payload")
        seen.add(obj_id)
        try:
            return [_jsonable(v, seen) for v in value]
        finally:
            seen.discard(obj_id)
    return value


# ---------------------------------------------------------- path sanitising
# Host-path tokens: absolute POSIX/Windows paths, home-relative paths, and
# relative paths that climb out of the working directory with "..".
_PATH_TOKEN = re.compile(
    r"(?<![\w.])(?:[A-Za-z]:[\\/]|~[\\/]|/(?!/)|(?:\.\.[\\/])+)"
    r"[^\s'\"<>|,;:)\]}]*"
)


def _portable_token(token: str) -> str:
    trailing = ""
    while token and token[-1] in ".":
        trailing = token[-1] + trailing
        token = token[:-1]
    parts = [s for s in re.split(r"[\\/]+", token) if s not in ("", ".", "..")]
    return (parts[-1] if parts else "<path>") + trailing


def _sanitize_text(text: str) -> str:
    """Replace host-specific path tokens in a message with their basename."""
    return _PATH_TOKEN.sub(lambda m: _portable_token(m.group(0)), text)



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


def _require_str(bound: Mapping[str, Any], name: str) -> str:
    value = bound[name]
    if not isinstance(value, str):
        raise _invalid_params(f"{name} must be a string")
    return value


def _optional_bool(bound: Mapping[str, Any], name: str, default: bool) -> bool:
    if name not in bound:
        return default
    value = bound[name]
    if not isinstance(value, bool):
        raise _invalid_params(f"{name} must be a boolean")
    return value


# ----------------------------------------------------------------- methods
def _rpc_doctor(params: Any) -> Any:
    _bind(params, (), frozenset(), frozenset())
    # Sanitize recursively: the python check reports the interpreter's host path.
    return _sanitize_report(_jsonable(run_doctor()))


def _rpc_list_recipes(params: Any) -> Any:
    bound = _bind(params, ("details",), frozenset({"details"}), frozenset())
    details = _optional_bool(bound, "details", False)
    ids = list_recipes()
    if not details:
        return {"recipes": ids, "count": len(ids)}
    return {"recipes": [{"recipe_id": rid, **get_recipe(rid)} for rid in ids], "count": len(ids)}


def _rpc_enrich_prompt(params: Any) -> Any:
    allowed = frozenset({"beat_text", "recipe_id", "include_codes"})
    bound = _bind(
        params,
        ("beat_text", "recipe_id", "include_codes"),
        allowed,
        frozenset({"beat_text", "recipe_id"}),
    )
    beat_text = _require_str(bound, "beat_text")
    recipe_id = _require_str(bound, "recipe_id")
    include_codes = _optional_bool(bound, "include_codes", False)
    if not validate_recipe_id(recipe_id):
        raise _invalid_params(f"unknown recipe_id: {recipe_id!r}")
    return {
        "recipe_id": recipe_id,
        "prompt": enrich_prompt(beat_text, recipe_id, include_codes=include_codes),
    }


def _rpc_validate_contract(params: Any) -> Any:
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
        report["passed"] = report["passed"] and res["passed"]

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
            report["passed"] and bs["passed"] and all(c["passed"] for c in per_contract)
        )
    elif "contracts" in bound:
        raise _invalid_params("contracts is only used together with beat_sheet")
    return _sanitize_report(report)


def _sanitize_report(value: Any) -> Any:
    if isinstance(value, str):
        return _sanitize_text(value)
    if isinstance(value, Mapping):
        return {k: _sanitize_report(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_report(v) for v in value]
    return value


_PLAN_DIAGNOSTIC_KEYS = frozenset({"errors", "warnings", "reason", "message", "error"})


def _sanitize_plan_diagnostics(value: Any, *, diagnostic: bool = False) -> Any:
    """Scrub host paths only inside diagnostic/error text of a BatchPlan result."""
    if isinstance(value, str):
        return _sanitize_text(value) if diagnostic else value
    if isinstance(value, Mapping):
        return {
            k: _sanitize_plan_diagnostics(v, diagnostic=diagnostic or k in _PLAN_DIAGNOSTIC_KEYS)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_plan_diagnostics(v, diagnostic=diagnostic) for v in value]
    return value


def _rpc_plan_batch(params: Any) -> Any:
    bound = _bind(
        params,
        ("contract_paths", "run_dir"),
        frozenset({"contract_paths", "run_dir"}),
        frozenset({"contract_paths", "run_dir"}),
    )
    contract_paths = bound["contract_paths"]
    if not isinstance(contract_paths, list) or not all(isinstance(p, str) for p in contract_paths):
        raise _invalid_params("contract_paths must be an array of strings")
    run_dir = _require_str(bound, "run_dir")
    try:
        planner = importlib.import_module("animepipe.adapter.batch_planner")
    except ImportError:
        return {
            "available": False,
            "reason": "batch planner module is not installed",
            "contract_paths": list(contract_paths),
            "run_dir": run_dir,
        }
    plan_sequence = getattr(planner, "plan_sequence", None)
    if not callable(plan_sequence):
        return {
            "available": False,
            "reason": "batch planner does not expose plan_sequence",
            "contract_paths": list(contract_paths),
            "run_dir": run_dir,
        }
    try:
        plan = plan_sequence(list(contract_paths), run_dir)
    except (TypeError, ValueError, FileNotFoundError, OSError) as exc:
        raise _invalid_params(_sanitize_text(f"plan_batch failed: {exc}")) from exc
    # Structured BatchPlan path fields stay 1:1 with plan_sequence(...).to_dict();
    # only diagnostic text (errors/warnings/reason/message) is host-path scrubbed.
    return _sanitize_plan_diagnostics(_jsonable(plan))




_METHODS: dict[str, Callable[[Any], Any]] = {
    "doctor": _rpc_doctor,
    "list_recipes": _rpc_list_recipes,
    "enrich_prompt": _rpc_enrich_prompt,
    "validate_contract": _rpc_validate_contract,
    "plan_batch": _rpc_plan_batch,
}

RPC_METHODS: tuple[str, ...] = tuple(sorted(_METHODS))


# -------------------------------------------------------------- dispatcher
def _error_response(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = _jsonable(data)
    return {"jsonrpc": JSONRPC_VERSION, "error": error, "id": req_id}


def handle_rpc_request(request: dict[str, Any]) -> dict[str, Any]:
    """Dispatch one JSON-RPC 2.0 request object and return its response object.

    Returns an empty dict for notifications (requests without an "id").
    """
    if not isinstance(request, dict):
        return _error_response(None, INVALID_REQUEST, "Invalid Request: request must be an object")

    is_notification = "id" not in request
    raw_id = request.get("id")
    req_id = raw_id if _is_request_id(raw_id) else None

    def fail(code: int, message: str, data: Any = None) -> dict[str, Any]:
        if is_notification:
            return {}
        return _error_response(req_id, code, message, data)

    if request.get("jsonrpc") != JSONRPC_VERSION:
        return fail(INVALID_REQUEST, 'Invalid Request: jsonrpc must be "2.0"')
    if not is_notification and not _is_request_id(raw_id):
        return fail(INVALID_REQUEST, "Invalid Request: id must be a string, number, or null")
    method = request.get("method")
    if not isinstance(method, str) or not method:
        return fail(INVALID_REQUEST, "Invalid Request: method must be a non-empty string")

    handler = _METHODS.get(method)
    if handler is None:
        return fail(METHOD_NOT_FOUND, f"Method not found: {method}")

    try:
        result = _jsonable(handler(request.get("params")))
        json.dumps(result, allow_nan=False)
    except _RpcError as exc:
        return fail(exc.code, exc.message, exc.data)
    except Exception as exc:
        return fail(INTERNAL_ERROR, f"Internal error: {type(exc).__name__}: {exc}")

    if is_notification:
        return {}
    return {"jsonrpc": JSONRPC_VERSION, "result": result, "id": req_id}
