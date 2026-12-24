#!/usr/bin/env python3
"""Zero-dependency stdio MCP server for the offline Kling paid API connector.

Line-delimited JSON-RPC 2.0 over stdin/stdout. Supports initialize, ping,
tools/list, and tools/call. Every tool is offline and dry-run only: the server
never opens sockets, never submits or polls jobs, and never returns credential
values. Live calls and spend stay blocked until the owner explicitly approves.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _repo_root = str(Path(__file__).resolve().parents[3])
    if _repo_root not in sys.path:
        sys.path.insert(0, _repo_root)

from animepipe.connectors.kling_paid import client as kc
from animepipe.connectors.kling_paid import models as km

SERVER_NAME = "animepipe-kling-paid"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2025-06-18"
MAX_LINE_BYTES = 1_000_000

REQUEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "job_id": {"type": "string"},
        "kind": {"type": "string", "enum": [k.value for k in km.MediaKind]},
        "prompt": {"type": "string"},
        "model_name": {"type": "string"},
        "duration_s": {"type": "integer", "enum": list(km.DURATIONS_S)},
        "aspect_ratio": {"type": "string", "enum": list(km.ASPECT_RATIOS)},
        "resolution": {"type": "string", "enum": list(km.RESOLUTIONS)},
        "negative_prompt": {"type": "string"},
        "image_sha256": {"type": "string"},
        "external_task_id": {"type": "string"},
        "attestation": {
            "type": "object",
            "description": "Rights and provenance declarations. Omitted flags default to unapproved.",
            "properties": {
                "input_rights": {"type": "string", "enum": [r.value for r in km.InputRights]},
                "input_sha256": {"type": "array", "items": {"type": "string"}},
            },
            "additionalProperties": True,
        },
    },
    "required": ["job_id", "kind", "prompt"],
    "additionalProperties": False,
}

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Optional surface/base_url overrides for compliance checks. Live flags cannot be enabled here.",
    "properties": {
        "surface": {"type": "string", "enum": [s.value for s in km.ServiceSurface]},
        "base_url": {"type": "string"},
    },
    "additionalProperties": False,
}

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"request": REQUEST_SCHEMA, "config": CONFIG_SCHEMA},
    "required": ["request"],
    "additionalProperties": False,
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "kling_paid_validate_request",
        "description": "Validate a Kling paid API job request shape offline. No network, $0.",
        "inputSchema": INPUT_SCHEMA,
    },
    {
        "name": "kling_paid_check_compliance",
        "description": "Evaluate rights gates G2, G2-P, G2-in, N1, S7 and audio/voice/likeness separation offline.",
        "inputSchema": INPUT_SCHEMA,
    },
    {
        "name": "kling_paid_dry_run",
        "description": "Plan a paid API job offline: returns the request that would be sent, compliance verdict, and a $0 dry-run receipt. Never dispatches.",
        "inputSchema": INPUT_SCHEMA,
    },
    {
        "name": "kling_paid_status",
        "description": "Report connector mode: offline, dry-run, live calls blocked, and whether credentials are present (never their values).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


class ToolInputError(ValueError):
    pass


def _enum(cls: Any, value: Any, name: str) -> Any:
    try:
        return cls(value)
    except ValueError as exc:
        raise ToolInputError(f"{name} has an unknown value") from exc


def _build(arguments: Any) -> tuple[km.KlingPaidConfig, km.KlingJobRequest]:
    if not isinstance(arguments, dict):
        raise ToolInputError("arguments must be an object")
    km.ensure_finite_json(arguments, "arguments")
    extra = set(arguments) - {"request", "config"}
    if extra:
        raise ToolInputError("unknown argument keys: " + ", ".join(sorted(extra)))
    raw_cfg = arguments.get("config", {})
    if not isinstance(raw_cfg, dict):
        raise ToolInputError("config must be an object")
    cfg_extra = set(raw_cfg) - {"surface", "base_url"}
    if cfg_extra:
        raise ToolInputError("config only accepts surface and base_url")
    cfg_kwargs: dict[str, Any] = {}
    if "surface" in raw_cfg:
        cfg_kwargs["surface"] = _enum(km.ServiceSurface, raw_cfg["surface"], "surface")
    if "base_url" in raw_cfg:
        cfg_kwargs["base_url"] = raw_cfg["base_url"]
    config = km.KlingPaidConfig(**cfg_kwargs)

    raw = arguments.get("request")
    if not isinstance(raw, dict):
        raise ToolInputError("request must be an object")
    allowed = set(REQUEST_SCHEMA["properties"])
    req_extra = set(raw) - allowed
    if req_extra:
        raise ToolInputError("unknown request keys: " + ", ".join(sorted(req_extra)))
    kwargs = dict(raw)
    if "kind" in kwargs:
        kwargs["kind"] = _enum(km.MediaKind, kwargs["kind"], "kind")
    att_raw = kwargs.pop("attestation", {})
    if not isinstance(att_raw, dict):
        raise ToolInputError("attestation must be an object")
    att_fields = {f for f in km.KlingComplianceAttestation.__dataclass_fields__}
    att_extra = set(att_raw) - att_fields
    if att_extra:
        raise ToolInputError("unknown attestation keys: " + ", ".join(sorted(att_extra)))
    att_kwargs = dict(att_raw)
    if "input_rights" in att_kwargs:
        att_kwargs["input_rights"] = _enum(km.InputRights, att_kwargs["input_rights"], "input_rights")
    if "input_sha256" in att_kwargs and isinstance(att_kwargs["input_sha256"], list):
        att_kwargs["input_sha256"] = tuple(att_kwargs["input_sha256"])
    kwargs["attestation"] = km.KlingComplianceAttestation(**att_kwargs)
    try:
        request = km.KlingJobRequest(**kwargs)
    except TypeError as exc:
        raise ToolInputError(str(exc)) from exc
    return config, request


def _verdict_payload(config: km.KlingPaidConfig, request: km.KlingJobRequest) -> dict[str, Any]:
    from animepipe.connectors.kling_paid.compliance import evaluate_compliance

    verdict = evaluate_compliance(config, request)
    return {"request_valid": True, "request_hash": request.request_hash(), "compliance": verdict.to_dict()}


def call_tool(name: str, arguments: Any) -> dict[str, Any]:
    if name == "kling_paid_status":
        if arguments not in (None, {}):
            raise ToolInputError("kling_paid_status takes no arguments")
        cfg = km.KlingPaidConfig()
        return {
            "mode": "offline_dry_run",
            "allow_live_calls": cfg.allow_live_calls,
            "allow_paid": cfg.allow_paid,
            "dry_run": cfg.dry_run,
            "live_calls_blocked": True,
            "cost_usd": 0.0,
            "credentials_present": {
                "jwt_hs256": kc.credentials_present("jwt_hs256"),
                "api_key": kc.credentials_present("api_key"),
            },
            "owner_approval_required_for_live": True,
        }
    config, request = _build(arguments)
    if name == "kling_paid_validate_request":
        return {"request_valid": True, "request_hash": request.request_hash(), "api_payload": request.api_payload()}
    if name == "kling_paid_check_compliance":
        return _verdict_payload(config, request)
    if name == "kling_paid_dry_run":
        client = kc.KlingPaidClient(config)
        from animepipe.connectors.kling_paid.compliance import evaluate_compliance

        verdict = evaluate_compliance(config, request)
        plan = {
            "method": "POST",
            "url": client._url(km.CREATE_PATHS[request.kind]),
            "payload": request.api_payload(),
            "request_hash": request.request_hash(),
            "credentials_present": kc.credentials_present(config.auth_mode),
            "auth_mode": config.auth_mode,
            "compliance": verdict.to_dict(),
            "network_called": False,
            "cost_usd": 0.0,
        }
        receipt = client.receipt(request, verdict, status=km.JobStatus.DRY_RUN, network_called=False)
        return {"plan": plan, "receipt": receipt.to_dict(), "would_dispatch": False}
    raise ToolInputError(f"unknown tool {name!r}")


def _result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _valid_id(value: Any) -> bool:
    """JSON-RPC ids must be a string, an integer (never a bool), or null."""
    return value is None or isinstance(value, str) or type(value) is int


def handle(message: Any) -> dict[str, Any] | None:
    if (
        not isinstance(message, dict)
        or message.get("jsonrpc") != "2.0"
        or not isinstance(message.get("method"), str)
    ):
        return _error(None, -32600, "invalid request")
    method = message.get("method")
    msg_id = message.get("id")
    if "id" not in message:
        return None
    if not _valid_id(msg_id):
        return _error(None, -32600, "invalid request")
    if method == "initialize":
        return _result(
            msg_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": "Offline $0 dry-run and compliance checks only. Live Kling API calls are blocked until the owner approves.",
            },
        )
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name") if isinstance(params, dict) else None
        arguments = params.get("arguments", {}) if isinstance(params, dict) else {}
        try:
            payload = call_tool(str(name), arguments)
            is_error = False
        except (ToolInputError, km.RequestValidationError, kc.KlingApiError) as exc:
            payload = {"error": str(exc)}
            is_error = True
        text = json.dumps(payload, sort_keys=True, ensure_ascii=True)
        return _result(msg_id, {"content": [{"type": "text", "text": text}], "isError": is_error})
    return _error(msg_id, -32601, "method not found")


def _read_bounded_line(stream: Any) -> tuple[bytes, bool] | None:
    """Read one line holding at most MAX_LINE_BYTES + 1 bytes in memory.

    Returns (line, oversized) or None at EOF. An oversized line is drained in
    bounded chunks up to its newline (or EOF) and never buffered in full.
    """
    chunk = stream.readline(MAX_LINE_BYTES + 1)
    if not chunk:
        return None
    if len(chunk) <= MAX_LINE_BYTES or chunk.endswith(b"\n"):
        return chunk, False
    while True:
        rest = stream.readline(MAX_LINE_BYTES + 1)
        if not rest or rest.endswith(b"\n"):
            break
    return b"", True


def _silence_stdout() -> None:
    """Point fd 1 at devnull so interpreter shutdown does not re-raise BrokenPipeError."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except (OSError, ValueError, AttributeError):
        pass


def main() -> int:
    try:
        return _serve()
    except BrokenPipeError:  # client closed stdout: exit cleanly, no traceback
        _silence_stdout()
        return 0


def _serve() -> int:
    stream = sys.stdin.buffer
    while True:
        item = _read_bounded_line(stream)
        if item is None:
            break
        line, oversized = item
        if oversized:
            sys.stdout.write(json.dumps(_error(None, -32700, "parse error")) + "\n")
            sys.stdout.flush()
            continue
        if not line.strip():
            continue
        try:
            message = json.loads(
                line.decode("utf-8"),
                parse_constant=_reject_constant,
                object_pairs_hook=_no_duplicate_keys,
            )
        except (UnicodeDecodeError, ValueError, RecursionError):
            response: dict[str, Any] | None = _error(None, -32700, "parse error")
        else:
            try:
                response = handle(message)
            except Exception:  # never crash, never leak a traceback or host path
                msg_id = message.get("id") if isinstance(message, dict) else None
                response = _error(msg_id if _valid_id(msg_id) else None, -32603, "internal error")
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=True) + "\n")
            sys.stdout.flush()
    return 0


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant {value}")


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
