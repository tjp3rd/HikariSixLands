"""Live, local MCP server for the 30Tics Fan Agent headless core (Slice A3).

Pure standard library. Speaks JSON-RPC 2.0 MCP over one transport-neutral
handler (``handle_jsonrpc_message``) reused by the line-delimited stdio loop
(``serve_stdio``) and, later, by an HTTP ``/mcp`` endpoint. Tool names, input
schemas, annotations and resources are taken verbatim from
``bot_surfaces.build_mcp_manifest()``. Every tool is read-only or draft-only:
nothing posts, spends, opens sockets or mutates state, and every response is
stamped ``allow_paid: false`` and ``auto_post: false``.
"""

from __future__ import annotations

import io
import json
import math
import re
from collections.abc import Callable, Mapping
from typing import IO, Any

from fan_agent_mvp import __version__
from fan_agent_mvp.bot_surfaces import build_agent_brief, build_llms_txt, build_mcp_manifest
from fan_agent_mvp.catalog_api import (
    CatalogError,
    build_catalog_v1,
    build_provenance_v1,
)
from fan_agent_mvp.config import ConfigError, FanAgentConfig, validate_durable_path
from fan_agent_mvp.draft_queue import ALLOWED_CHANNELS, DraftQueueError, create_yuna_draft
from fan_agent_mvp.schemas import SchemaError, assert_no_secrets

__all__ = ["PROTOCOL_VERSION", "FanAgentMcpServer", "McpServerError"]

PROTOCOL_VERSION = "2025-06-18"
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

DEMO_STUDIO = "Example Studio"
_MAX_LINE_BYTES = 1_000_000
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_DROP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_FORBIDDEN_TERMS = ("grant", "partner", "n8n", "private key", "seed phrase", "mnemonic")
# Compatibility aliases accepted by tools/call but not advertised by tools/list,
# so tools/list stays identical to build_mcp_manifest().
_EXTRA_TOOLS: dict[str, dict[str, Any]] = {
    "list_drops": {"inputSchema": {"type": "object", "properties": {}}},
    "verify_provenance": {
        "inputSchema": {
            "type": "object",
            "required": ["sha256"],
            "properties": {"sha256": {"type": "string"}},
        }
    },
}
_RESOURCE_ALIASES = {
    "fan-agent://llms.txt": "/llms.txt",
    "fan-agent://agent-brief.json": "/agent-brief.json",
}


class McpServerError(ValueError):
    """Raised when an MCP tool or resource request is invalid or unsafe."""


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _dumps(data: Any) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _guard_output(payload: Any) -> None:
    """Fail closed if a response carries secrets or forbidden terms."""
    text = _dumps(payload)
    try:
        assert_no_secrets(text, "mcp response")
    except SchemaError as exc:
        raise McpServerError("mcp response refused: secret-like content") from exc
    lowered = text.lower()
    for term in _FORBIDDEN_TERMS:
        if term in lowered:
            raise McpServerError("mcp response refused: forbidden term")


def _check_input_text(value: str, name: str) -> None:
    try:
        assert_no_secrets(value, name)
    except SchemaError as exc:
        raise McpServerError(f"{name} contains secret-like content; refused") from exc
    lowered = value.lower()
    for term in _FORBIDDEN_TERMS:
        if term in lowered:
            raise McpServerError(f"{name} contains a forbidden term; refused")


def _stamped(payload: dict[str, Any]) -> dict[str, Any]:
    payload["allow_paid"] = False
    payload["auto_post"] = False
    return payload


def _valid_id(msg_id: Any) -> bool:
    """JSON-RPC ids must be a string, an integer, null, or a finite float (never bool)."""
    if msg_id is None or isinstance(msg_id, str):
        return True
    if isinstance(msg_id, bool):
        return False
    if isinstance(msg_id, int):
        return True
    return isinstance(msg_id, float) and math.isfinite(msg_id)


class FanAgentMcpServer:
    """Read-only / draft-only MCP server backed by local config and bot surfaces."""

    def __init__(
        self,
        config: FanAgentConfig | None = None,
        *,
        demo_mode: bool = False,
        catalog_provider: Callable[[], Any] | None = None,
    ) -> None:
        if config is not None and not isinstance(config, FanAgentConfig):
            raise McpServerError("config must be a FanAgentConfig or None")
        if not isinstance(demo_mode, bool):
            raise McpServerError("demo_mode must be a boolean")
        if catalog_provider is not None and not callable(catalog_provider):
            raise McpServerError("catalog_provider must be callable or None")
        self.config = config
        self.demo_mode = demo_mode
        self.catalog_provider = catalog_provider
        self.initialized = False
        manifest = build_mcp_manifest()
        self._tools: dict[str, dict[str, Any]] = {t["name"]: t for t in manifest["tools"]}
        self._resources: dict[str, dict[str, Any]] = {r["uri"]: r for r in manifest["resources"]}
        self._server_name = str(manifest["name"])

    # ------------------------------------------------------------------
    # JSON-RPC 2.0 dispatch (transport neutral)
    # ------------------------------------------------------------------

    def handle_jsonrpc_message(self, raw_msg: Any) -> dict[str, Any] | None:
        """Handle one decoded JSON-RPC message; return a response dict or None."""
        if not isinstance(raw_msg, dict):
            return self._error(None, INVALID_REQUEST, "Invalid Request: expected a JSON object")
        is_notification = "id" not in raw_msg
        msg_id = raw_msg.get("id")
        if not is_notification and not _valid_id(msg_id):
            return self._error(None, INVALID_REQUEST, "Invalid Request: bad id")
        if raw_msg.get("jsonrpc") != "2.0" or not isinstance(raw_msg.get("method"), str):
            if is_notification:
                return None
            return self._error(msg_id, INVALID_REQUEST, "Invalid Request")
        method = raw_msg["method"]
        params = raw_msg.get("params", {})
        if is_notification:
            if method == "notifications/initialized":
                self.initialized = True
            return None
        try:
            if not isinstance(params, dict):
                raise _RpcError(INVALID_PARAMS, "Invalid params: params must be an object")
            result = self._dispatch(method, params)
        except _RpcError as exc:
            return self._error(msg_id, exc.code, exc.message)
        except Exception:
            return self._error(msg_id, INTERNAL_ERROR, "Internal error")
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}, "resources": {}},
                "serverInfo": {"name": self._server_name, "version": __version__},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": list(build_mcp_manifest()["tools"])}
        if method == "tools/call":
            return self._call_tool(params)
        if method == "resources/list":
            return {"resources": list(build_mcp_manifest()["resources"])}
        if method == "resources/read":
            return self._read_resource(params)
        raise _RpcError(METHOD_NOT_FOUND, f"Method not found: {method[:64]}")

    # ------------------------------------------------------------------
    # Tools and resources
    # ------------------------------------------------------------------

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str):
            raise _RpcError(INVALID_PARAMS, "Invalid params: tool name must be a string")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            raise _RpcError(INVALID_PARAMS, "Invalid params: arguments must be an object")
        handlers: dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
            "kiosk_health": self._tool_health,
            "list_approved_drops": self._tool_list_drops,
            "list_drops": self._tool_list_drops,
            "get_agent_brief": self._tool_agent_brief,
            "prepare_draft_pack": self._tool_prepare_draft,
            "verify_provenance": self._tool_verify_provenance,
        }
        if name not in handlers or (name not in self._tools and name not in _EXTRA_TOOLS):
            raise _RpcError(INVALID_PARAMS, f"Unknown tool: {name[:64]}")
        schema = self._tools.get(name, _EXTRA_TOOLS.get(name, {})).get("inputSchema", {})
        if sorted(set(args) - set(schema.get("properties", {}))):
            return self._tool_result({"error": "unexpected arguments for tool"}, is_error=True)
        missing = [k for k in schema.get("required", []) if k not in args]
        if missing:
            raise _RpcError(INVALID_PARAMS, f"Invalid params: missing {', '.join(missing)}")
        try:
            payload = handlers[name](args)
            _guard_output(payload)
        except _RpcError:
            raise
        except (McpServerError, DraftQueueError, ConfigError, SchemaError) as exc:
            return self._tool_result({"error": str(exc)}, is_error=True)
        except Exception:
            return self._tool_result({"error": "tool failed safely"}, is_error=True)
        return self._tool_result(_stamped(payload), is_error=False)

    @staticmethod
    def _tool_result(payload: dict[str, Any], *, is_error: bool) -> dict[str, Any]:
        if is_error:
            _stamped(payload)
        return {
            "content": [{"type": "text", "text": _dumps(payload)}],
            "structuredContent": payload,
            "isError": is_error,
        }

    def _tool_health(self, args: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "status": "ok",
            "server": self._server_name,
            "version": __version__,
            "demo_mode": self.demo_mode,
            "read_only_discovery": True,
        }

    def _tool_agent_brief(self, args: Mapping[str, Any]) -> dict[str, Any]:
        return {"agent_brief": build_agent_brief()}

    @staticmethod
    def _filter_approved_provider_rows(rows: list[Any]) -> list[dict[str, Any]]:
        """Fail-closed approval boundary for custom catalog_provider rows."""
        approved: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            drop_id = row.get("drop_id")
            if (
                not isinstance(drop_id, str)
                or not _DROP_ID_RE.fullmatch(drop_id)
                or ".." in drop_id
            ):
                continue
            cleared = row.get("cleared")
            status = row.get("status")
            status_norm = status.strip().lower() if isinstance(status, str) else ""
            if cleared is False or status_norm in {
                "pending",
                "blocked",
                "unapproved",
                "draft",
                "rejected",
            }:
                continue
            if cleared is True or status_norm in {"cleared", "approved"}:
                approved.append(dict(row))
        return approved

    def _provider_drops(self) -> list[dict[str, Any]]:
        assert self.catalog_provider is not None
        data = self.catalog_provider()
        if isinstance(data, Mapping):
            raw = data.get("drops", [])
            if not isinstance(raw, list):
                raise McpServerError("catalog_provider returned an unsupported value")
        elif isinstance(data, list):
            raw = data
        else:
            raise McpServerError("catalog_provider returned an unsupported value")
        return self._filter_approved_provider_rows(raw)

    def _tool_list_drops(self, args: Mapping[str, Any]) -> dict[str, Any]:
        if self.catalog_provider is not None:
            drops = self._provider_drops()
            return {"drops": drops, "count": len(drops), "source": "catalog_provider"}
        if self.demo_mode:
            demo = build_catalog_v1(".", demo_mode=True)
            drops = [dict(d) for d in demo.get("drops", []) if isinstance(d, Mapping)]
            return {"drops": drops, "count": len(drops), "source": DEMO_STUDIO, "demo_mode": True}
        return {**self._local_drops(), "source": "local_drafts"}

    def _approved_catalog(self) -> list[dict[str, Any]] | None:
        """Return fail-closed approved catalog drops, or None when unavailable."""
        if self.config is None:
            return None
        drafts_dir = self.config.drafts_dir
        if drafts_dir is not None and drafts_dir.is_symlink():
            raise McpServerError("refusing symlinked drafts directory")
        try:
            root = validate_durable_path(self.config.workspace_root)
            catalog = build_catalog_v1(root)
        except (ConfigError, CatalogError) as exc:
            raise McpServerError(f"catalog refused: {exc}") from exc
        drops = catalog.get("drops", [])
        return [dict(d) for d in drops if isinstance(d, Mapping)]

    def _approved_drop_ids(self) -> set[str]:
        if self.demo_mode and self.catalog_provider is None:
            demo = build_catalog_v1(".", demo_mode=True)
            return {str(d["drop_id"]) for d in demo["drops"]}
        if self.catalog_provider is not None:
            try:
                rows = self._provider_drops()
            except McpServerError:
                return set()
            return {str(r["drop_id"]) for r in rows}
        catalog = self._approved_catalog()
        return set() if catalog is None else {str(d["drop_id"]) for d in catalog}

    def _local_drops(self) -> dict[str, Any]:
        catalog = self._approved_catalog()
        if catalog is None:
            return {"drops": [], "count": 0}
        return {"drops": catalog, "count": len(catalog)}

    def _tool_prepare_draft(self, args: Mapping[str, Any]) -> dict[str, Any]:
        drop_id = args.get("drop_id")
        channel = args.get("channel")
        if not isinstance(drop_id, str) or not isinstance(channel, str):
            raise McpServerError("drop_id and channel must be strings")
        _check_input_text(drop_id, "drop_id")
        _check_input_text(channel, "channel")
        if not _DROP_ID_RE.fullmatch(drop_id) or ".." in drop_id:
            raise McpServerError("drop_id must be a single safe path component")
        if channel not in ALLOWED_CHANNELS:
            raise McpServerError(f"channel must be one of {sorted(ALLOWED_CHANNELS)}")
        if drop_id not in self._approved_drop_ids():
            raise _RpcError(
                INVALID_PARAMS, "Invalid params: drop_id is not an approved drop"
            )
        draft = create_yuna_draft(
            drop_id=drop_id,
            channel=channel,
            title=f"Draft pack for {drop_id}",
            body=(
                f"Local draft prepared by the 30Tics team for drop {drop_id} on {channel}. "
                "Draft only; requires 4-gate review and owner approval."
            ),
            artifact_ids=[],
        )
        data = draft.to_dict()
        data["created_at_utc"] = ""
        data["auto_post"] = False
        return {
            "draft": data,
            "status": "DRAFT ONLY - REQUIRES 4-GATE & OWNER APPROVAL (NEVER AUTO-POST)",
            "stored": False,
            "posted": False,
        }

    def _tool_verify_provenance(self, args: Mapping[str, Any]) -> dict[str, Any]:
        return self.verify_provenance(args.get("sha256"))

    def verify_provenance(self, sha256: Any) -> dict[str, Any]:
        """Structured provenance lookup via catalog_api (approved drops, disk re-hash)."""
        if not isinstance(sha256, str) or _SHA256_RE.fullmatch(sha256) is None:
            raise McpServerError("sha256 must be a 64-character hex digest")
        digest = sha256.lower()
        matches: list[dict[str, str]] = []
        if self.config is None or self.demo_mode:
            return _stamped(
                {"sha256": digest, "verified": False, "matches": matches,
                 "verification_status": "not_checked"}
            )
        try:
            root = validate_durable_path(self.config.workspace_root)
            found = build_provenance_v1(root, digest)
        except (ConfigError, CatalogError) as exc:
            raise McpServerError(f"provenance lookup refused: {exc}") from exc
        status = "unknown"
        verified = False
        if found is not None:
            record = found["provenance"]
            status = str(record.get("verification_status", "recorded"))
            verified = record.get("verified") is True
            matches.append(
                {
                    "source": str(record.get("receipt_source", "")),
                    "drop_id": str(record.get("drop_id", "")),
                    "verification_status": status,
                }
            )
        return _stamped(
            {
                "sha256": digest,
                "verified": verified,
                "matches": matches,
                "verification_status": status,
            }
        )

    def _read_resource(self, params: dict[str, Any]) -> dict[str, Any]:
        uri = params.get("uri")
        if not isinstance(uri, str):
            raise _RpcError(INVALID_PARAMS, "Invalid params: uri must be a string")
        canonical = _RESOURCE_ALIASES.get(uri, uri)
        if canonical not in self._resources:
            raise _RpcError(INVALID_PARAMS, f"Unknown resource: {uri[:80]}")
        resource = self._resources[canonical]
        if canonical == "/llms.txt":
            text = build_llms_txt()
        else:
            text = json.dumps(
                build_agent_brief(), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
            )
        return {"contents": [{"uri": uri, "mimeType": resource["mimeType"], "text": text}]}

    # ------------------------------------------------------------------
    # stdio transport
    # ------------------------------------------------------------------

    def serve_stdio(self, stdin: IO[Any], stdout: IO[Any]) -> None:
        """Run a line-delimited JSON-RPC loop until stdin reaches EOF.

        Reads are bounded to ``_MAX_LINE_BYTES + 1`` so an oversized line cannot
        exhaust memory, and undecodable (non-UTF-8) lines yield a -32700 parse
        error without stopping the loop.
        """
        binary_out = _is_binary(stdout)
        source: IO[Any] = (
            stdin.buffer
            if isinstance(stdin, io.TextIOWrapper) and getattr(stdin, "buffer", None) is not None
            else stdin
        )
        while True:
            try:
                raw = source.readline(_MAX_LINE_BYTES + 1)
            except UnicodeDecodeError:
                self._write(stdout, self._error(None, PARSE_ERROR, "Parse error"), binary_out)
                break
            if not raw:
                break
            newline = b"\n" if isinstance(raw, bytes) else "\n"
            terminated = raw.endswith(newline)
            oversized = len(raw) - (1 if terminated else 0) > _MAX_LINE_BYTES
            if oversized and not terminated:
                self._drain_line(source)
            response: dict[str, Any] | None
            if oversized:
                response = self._error(None, INVALID_REQUEST, "Invalid Request: message too large")
            else:
                if isinstance(raw, bytes):
                    try:
                        line = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        self._write(
                            stdout, self._error(None, PARSE_ERROR, "Parse error"), binary_out
                        )
                        continue
                else:
                    line = raw
                stripped = line.strip()
                if not stripped:
                    continue
                if any("\udc80" <= ch <= "\udcff" for ch in stripped):
                    # surrogateescape leftovers from undecodable bytes
                    response = self._error(None, PARSE_ERROR, "Parse error")
                else:
                    try:
                        message = json.loads(stripped)
                    except (json.JSONDecodeError, RecursionError, UnicodeDecodeError):
                        response = self._error(None, PARSE_ERROR, "Parse error")
                    else:
                        response = self.handle_jsonrpc_message(message)
            if response is not None:
                self._write(stdout, response, binary_out)

    @staticmethod
    def _drain_line(stdin: IO[Any]) -> None:
        while True:
            more = stdin.readline(_MAX_LINE_BYTES + 1)
            if not more or more.endswith(b"\n" if isinstance(more, bytes) else "\n"):
                return

    @staticmethod
    def _write(stdout: IO[Any], response: dict[str, Any], binary_out: bool) -> None:
        try:
            text = _dumps(response)
        except ValueError:
            text = _dumps(
                FanAgentMcpServer._error(None, INTERNAL_ERROR, "Internal error")
            )
        if binary_out:
            stdout.write((text + "\n").encode("utf-8"))
        else:
            stdout.write(text + "\n")
        stdout.flush()


def _is_binary(stream: IO[Any]) -> bool:
    if isinstance(stream, io.TextIOBase):
        return False
    if isinstance(stream, (io.BufferedIOBase, io.RawIOBase)):
        return True
    return isinstance(getattr(stream, "mode", ""), str) and "b" in stream.mode
