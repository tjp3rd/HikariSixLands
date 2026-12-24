#!/usr/bin/env python3
"""Zero-dependency stdio MCP server for the animepipe Solana collectible connector.

Line-delimited JSON-RPC 2.0 over stdin/stdout. Supports ``initialize``,
``ping``, ``tools/list`` and ``tools/call``. Every tool is offline and
read-only: no sockets are opened, nothing is signed or minted, and mainnet
endpoints are refused by the underlying connector.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _repo_root = str(Path(__file__).resolve().parents[3])
    if _repo_root not in sys.path:
        sys.path.insert(0, _repo_root)

from animepipe.connectors.solana_collectible import (
    SolanaConnectorError,
    load_proof_bundle,
    verify_proof_bundle,
)
from animepipe.connectors.solana_collectible import client as _client
from animepipe.connectors.solana_collectible import models as _models

SERVER_NAME = "animepipe-solana-collectible"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2025-06-18"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

#: Longest accepted stdin line, in characters (text streams) or bytes (binary streams).
MAX_LINE_BYTES = 1_048_576

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "connector_status",
        "description": "Report the connector safety posture: offline, read-only, Devnet only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": _READ_ONLY,
    },
    {
        "name": "describe_data_shapes",
        "description": "List the immutable connector domain types and their fields.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": _READ_ONLY,
    },
    {
        "name": "verify_devnet_proof_bundle",
        "description": (
            "Verify a recorded Solana Devnet collectible proof bundle offline. "
            "Provide exactly one of 'path' (local JSON file) or 'bundle' (inline object)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to a proof bundle JSON file."},
                "bundle": {"type": "object", "description": "Inline proof bundle object."},
                "expected_count": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "check_rpc_guard",
        "description": (
            "Report whether an RPC endpoint and method would pass the Devnet-only, "
            "read-only guards. No network request is made."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "endpoint": {"type": "string"},
                "method": {"type": "string"},
            },
            "required": ["endpoint", "method"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
]
_TOOL_NAMES = frozenset(t["name"] for t in TOOLS)


def _stamped(payload: dict[str, Any]) -> dict[str, Any]:
    payload.setdefault("allow_paid", False)
    payload.setdefault("auto_post", False)
    payload.setdefault("auto_mint", False)
    payload["network_calls"] = 0
    return payload


def _tool_status(_args: dict[str, Any]) -> dict[str, Any]:
    config = _models.SolanaConnectorConfig()
    return _stamped({
        "server": SERVER_NAME,
        "version": SERVER_VERSION,
        "network": config.network,
        "rpc_endpoint": config.rpc_endpoint,
        "offline": True,
        "read_only": True,
        "mainnet_blocked": True,
        "mint_sign_send_blocked": True,
        "read_only_methods": list(config.read_only_methods),
    })


def _tool_shapes(_args: dict[str, Any]) -> dict[str, Any]:
    shapes = {}
    for cls in (
        _models.MintRecord,
        _models.FundingRecord,
        _models.DevnetProofBundle,
        _models.CollectibleProof,
        _models.CollectionVerification,
        _models.SolanaConnectorConfig,
    ):
        shapes[cls.__name__] = [f.name for f in dataclasses.fields(cls)]
    return _stamped({"shapes": shapes})


def _tool_verify(args: dict[str, Any]) -> dict[str, Any]:
    has_path = "path" in args
    has_bundle = "bundle" in args
    if has_path == has_bundle:
        raise _client.ProofValidationError("provide exactly one of 'path' or 'bundle'")
    expected = args.get("expected_count")
    if has_path:
        path = args["path"]
        if not isinstance(path, str) or not path:
            raise _client.ProofValidationError("'path' must be a non-empty string")
        bundle: Any = load_proof_bundle(path)
    else:
        bundle = args["bundle"]
    if expected is None:
        result = verify_proof_bundle(bundle)
    else:
        result = verify_proof_bundle(bundle, expected_count=expected)
    return _stamped(result.to_dict())


def _tool_guard(args: dict[str, Any]) -> dict[str, Any]:
    endpoint = args.get("endpoint")
    method = args.get("method")
    decision: dict[str, Any] = {"endpoint": endpoint, "method": method}
    try:
        _client.assert_devnet_endpoint(endpoint)
        decision["endpoint_allowed"] = True
    except SolanaConnectorError as exc:
        decision["endpoint_allowed"] = False
        decision["endpoint_code"] = exc.code
        decision["endpoint_reason"] = str(exc)
    try:
        _client._assert_read_only_method(method, tuple(_models.SolanaConnectorConfig().read_only_methods))
        decision["method_allowed"] = True
    except SolanaConnectorError as exc:
        decision["method_allowed"] = False
        decision["method_code"] = exc.code
        decision["method_reason"] = str(exc)
    decision["allowed"] = decision["endpoint_allowed"] and decision["method_allowed"]
    return _stamped(decision)


_HANDLERS = {
    "connector_status": _tool_status,
    "describe_data_shapes": _tool_shapes,
    "verify_devnet_proof_bundle": _tool_verify,
    "check_rpc_guard": _tool_guard,
}


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_response(payload: dict[str, Any], is_error: bool) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2, sort_keys=True)}],
        "structuredContent": payload,
        "isError": is_error,
    }


def _call_tool(msg_id: Any, params: Any) -> dict[str, Any]:
    if not isinstance(params, dict) or not isinstance(params.get("name"), str):
        return _error(msg_id, INVALID_PARAMS, "tools/call requires a tool name")
    name = params["name"]
    if name not in _TOOL_NAMES:
        return _error(msg_id, INVALID_PARAMS, f"unknown tool: {name[:64]}")
    args = params.get("arguments", {})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _error(msg_id, INVALID_PARAMS, "arguments must be an object")
    schema_props = next(t for t in TOOLS if t["name"] == name)["inputSchema"]["properties"]
    extra = sorted(set(args) - set(schema_props))
    if extra:
        return _result(msg_id, _tool_response(_stamped({"error": f"unknown arguments: {extra}", "code": "invalid_arguments"}), True))
    try:
        payload = _HANDLERS[name](args)
    except SolanaConnectorError as exc:
        return _result(msg_id, _tool_response(_stamped({"error": str(exc), "code": exc.code}), True))
    except RecursionError:
        return _result(msg_id, _tool_response(_stamped({"error": "input nested too deeply", "code": "proof_validation_error"}), True))
    except Exception:  # hostile input must never crash the server or leak a traceback/host path
        return _result(msg_id, _tool_response(_stamped({"error": "internal error while handling tool call", "code": "internal_error"}), True))
    return _result(msg_id, _tool_response(payload, False))


def _valid_id(msg_id: Any) -> bool:
    """JSON-RPC ids must be a string, an integer (never bool), or null."""
    return msg_id is None or isinstance(msg_id, str) or (isinstance(msg_id, int) and not isinstance(msg_id, bool))


def handle_message(message: Any) -> dict[str, Any] | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _error(None, INVALID_REQUEST, "invalid JSON-RPC request")
    method = message["method"]
    if "id" not in message:
        return None
    msg_id = message["id"]
    if not _valid_id(msg_id):
        return _error(None, INVALID_REQUEST, "invalid JSON-RPC request id")
    params = message.get("params", {})
    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        return _result(msg_id, {
            "protocolVersion": requested if isinstance(requested, str) else PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        return _call_tool(msg_id, params)
    return _error(msg_id, METHOD_NOT_FOUND, f"method not found: {method[:64]}")


class _ParseError(ValueError):
    """Raised for duplicate keys or non-finite constants in an incoming JSON-RPC line."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _ParseError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(name: str) -> Any:
    raise _ParseError(f"non-finite JSON constant: {name}")


def _drain_rest_of_line(stdin: Any, chunk: Any) -> None:
    """Discard the remainder of an oversized line in bounded chunks until newline or EOF."""
    newline = b"\n" if isinstance(chunk, bytes) else "\n"
    while chunk and not chunk.endswith(newline):
        chunk = stdin.readline(MAX_LINE_BYTES + 1)


def _read_bounded_lines(stdin: Any) -> Any:
    """Yield ``(line, oversized)`` pairs without ever buffering more than MAX_LINE_BYTES + 1."""
    while True:
        chunk = stdin.readline(MAX_LINE_BYTES + 1)
        if not chunk:
            return
        newline = b"\n" if isinstance(chunk, bytes) else "\n"
        if len(chunk) > MAX_LINE_BYTES and not chunk.endswith(newline):
            _drain_rest_of_line(stdin, chunk)
            yield "", True
            continue
        if len(chunk) > MAX_LINE_BYTES + 1:
            yield "", True
            continue
        yield chunk, False


def serve_stdio(stdin: Any, stdout: Any) -> None:
    for line, oversized in _read_bounded_lines(stdin):
        if oversized:
            response: dict[str, Any] | None = _error(None, PARSE_ERROR, "parse error: line too long")
        else:
            if isinstance(line, bytes):
                try:
                    line = line.decode("utf-8")
                except UnicodeDecodeError:
                    stdout.write(json.dumps(_error(None, PARSE_ERROR, "parse error"), sort_keys=True) + "\n")
                    stdout.flush()
                    continue
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(
                    line, object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_constant
                )
            except (ValueError, RecursionError):
                response = _error(None, PARSE_ERROR, "parse error")
            else:
                try:
                    response = handle_message(message)
                except Exception:  # never crash, never leak a traceback or host path
                    msg_id = message.get("id") if isinstance(message, dict) else None
                    response = _error(msg_id if _valid_id(msg_id) else None, INTERNAL_ERROR, "internal error")
        if response is not None:
            try:
                encoded = json.dumps(response, sort_keys=True)
            except (TypeError, ValueError, RecursionError):
                encoded = json.dumps(_error(None, INTERNAL_ERROR, "internal error"), sort_keys=True)
            stdout.write(encoded + "\n")
            stdout.flush()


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


def main() -> None:
    try:
        serve_stdio(sys.stdin, sys.stdout)
    except BrokenPipeError:  # client closed stdout: exit cleanly, no traceback
        _silence_stdout()


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    main()
