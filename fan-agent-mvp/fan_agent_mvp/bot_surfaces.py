"""Lore-free, machine-readable Demo Kiosk surfaces for bots (Slice 13).

Pure standard library. Builds the artifacts that high-level AI fan agents read:
llms.txt, an OpenAPI 3.1 description, Schema.org JSON-LD, an MCP manifest and
the "30Tics Agent Brief" (JSON + Markdown). Every artifact is deterministic,
local-only and draft-only, and is scanned before it is returned or written so
that secrets, grant/partner material, orchestration tools and unapproved story
content can never leak into a bot-facing surface.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fan_agent_mvp import __version__
from fan_agent_mvp.config import ConfigError, validate_durable_path, validate_localhost_bind
from fan_agent_mvp.schemas import SchemaError, assert_no_secrets

__all__ = [
    "AGENT_BRIEF_TITLE",
    "AUTHOR_VOICE",
    "DEFAULT_KIOSK_BASE_URL",
    "DEFAULT_PROJECT_NAME",
    "NOT_YET_REVEALED_LABEL",
    "NOT_YET_REVEALED_TOPICS",
    "SURFACE_FILENAMES",
    "BotSurfaceError",
    "build_agent_brief",
    "build_jsonld",
    "build_llms_txt",
    "build_mcp_manifest",
    "build_openapi_spec",
    "export_bot_surfaces",
    "render_agent_brief_md",
]


class BotSurfaceError(ValueError):
    """Raised when a bot surface input is invalid or an artifact fails a safety scan."""


DEFAULT_PROJECT_NAME = "30Tics / animepipe"
DEFAULT_KIOSK_BASE_URL = "http://127.0.0.1:3847"
AUTHOR_VOICE = "the 30Tics team"
AGENT_BRIEF_TITLE = "30Tics Agent Brief"
SERIES_TITLE = "Hikari Six Lands"
SERIES_KIND = "Epic Dark Fantasy animation series"
PIPELINE_NAME = "animepipe"
NOT_YET_REVEALED_LABEL = "Not Yet Revealed"
NOT_YET_REVEALED_TOPICS: tuple[str, ...] = (
    "Episode plot turns beyond approved clips",
    "Unannounced character arcs",
    "Future book counts or endings",
    "Unapproved audio/voice stems",
)

# Surface name -> exported file name (fixed order keeps exports deterministic).
SURFACE_FILENAMES: dict[str, str] = {
    "llms_txt": "llms.txt",
    "openapi": "openapi.json",
    "jsonld": "jsonld.json",
    "mcp_manifest": "mcp-manifest.json",
    "agent_brief_json": "agent_brief.json",
    "agent_brief_md": "agent_brief.md",
}

_MAX_LABEL_CHARS = 120
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# Terms that must never appear in a bot-facing surface (case-insensitive).
_FORBIDDEN_TERMS: tuple[str, ...] = (
    "n8n",
    "grant",
    "partner",
    "kling",
    "fairground",
    "solana foundation",
    "onedrive",
    "google drive",
    "private key",
    "private_key",
    "privatekey",
    "seed phrase",
    "seed_phrase",
    "mnemonic",
    "keypair",
    "api key",
    "api_key",
    "xai_api_key",
    "secret key",
    "begin private",
)


# ---------------------------------------------------------------------------
# Input and output safety
# ---------------------------------------------------------------------------


def _check_label(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise BotSurfaceError(f"{name} must be a string, got {type(value).__name__}")
    text = value.strip()
    if not text:
        raise BotSurfaceError(f"{name} must be a non-empty string")
    if len(text) > _MAX_LABEL_CHARS:
        raise BotSurfaceError(f"{name} must be at most {_MAX_LABEL_CHARS} characters")
    if _CONTROL_CHARS.search(text):
        raise BotSurfaceError(f"{name} contains control characters")
    try:
        assert_no_secrets(text, name)
    except SchemaError as exc:
        raise BotSurfaceError(str(exc)) from exc
    _reject_forbidden(text, name)
    return text


def _check_base_url(value: Any, name: str) -> str:
    """Accept only loopback http(s) URLs (scheme://host[:port], no path/query)."""
    if not isinstance(value, str):
        raise BotSurfaceError(f"{name} must be a string, got {type(value).__name__}")
    text = value.strip().rstrip("/")
    if not text or _CONTROL_CHARS.search(text) or any(ch.isspace() for ch in text):
        raise BotSurfaceError(f"{name} must be a non-empty URL without whitespace")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise BotSurfaceError(f"{name} is not a valid URL") from exc
    if parts.scheme not in {"http", "https"}:
        raise BotSurfaceError(f"{name} must use http or https")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise BotSurfaceError(f"{name} must not contain credentials")
    if parts.path or parts.query or parts.fragment:
        raise BotSurfaceError(f"{name} must be a bare origin (no path, query or fragment)")
    host = parts.hostname or ""
    try:
        validate_localhost_bind(host, port if port is not None else 3847)
    except ConfigError as exc:
        raise BotSurfaceError(f"{name} refused: Demo Kiosk is local-only ({exc})") from exc
    return text


def _reject_forbidden(text: str, name: str) -> None:
    lowered = text.lower()
    for term in _FORBIDDEN_TERMS:
        if term in lowered:
            raise BotSurfaceError(f"{name} contains forbidden term {term!r}")


def _guard_text(text: str, name: str) -> str:
    """Fail closed if rendered artifact text carries secrets or forbidden terms."""
    try:
        assert_no_secrets(text, name)
    except SchemaError as exc:
        raise BotSurfaceError(str(exc)) from exc
    _reject_forbidden(text, name)
    return text


def _dumps(data: Mapping[str, Any]) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------------------
# llms.txt
# ---------------------------------------------------------------------------


def build_llms_txt(
    *,
    project_name: str = DEFAULT_PROJECT_NAME,
    kiosk_base_url: str = DEFAULT_KIOSK_BASE_URL,
) -> str:
    """Return a deterministic, lore-free llms.txt Markdown index."""
    name = _check_label(project_name, "project_name")
    base = _check_base_url(kiosk_base_url, "kiosk_base_url")
    not_revealed = "\n".join(f"- {NOT_YET_REVEALED_LABEL}: {t}" for t in NOT_YET_REVEALED_TOPICS)
    text = f"""# {name}

> Local, $0, draft-only Demo Kiosk index for high-level AI fan agents and human
> developers. Published by {AUTHOR_VOICE}. {SERIES_TITLE} is an {SERIES_KIND};
> {PIPELINE_NAME} is its headless animation pipeline.

All endpoints below are read-only and served on the local loopback interface.
Nothing here posts, uploads or spends. Story details outside officially approved
drops are "{NOT_YET_REVEALED_LABEL}".

## Machine-readable surfaces

- [OpenAPI 3.1 description]({base}/openapi.json): read-only Demo Kiosk endpoints
- [MCP manifest]({base}/mcp-manifest.json): tools, resources and guardrails
- [Schema.org JSON-LD]({base}/jsonld.json): SoftwareApplication metadata
- [{AGENT_BRIEF_TITLE} (JSON)]({base}/agent-brief.json): identity, channels, citation rules
- [{AGENT_BRIEF_TITLE} (Markdown)]({base}/agent-brief.md): human-readable mirror of the brief
- [Health]({base}/api/health): kiosk liveness
- [Approved drops]({base}/api/drops): officially approved drops only

## Deterministic CLI

- `fan-agent-mvp --help`: list commands and flags
- `fan-agent-mvp --json`: machine-readable JSON output on stdout with stable exit codes

## Boundaries ({NOT_YET_REVEALED_LABEL})

{not_revealed}

## Citation rules

- Cite only official drops approved by {AUTHOR_VOICE}.
- Never invent lore or speculate about story details; answer
  "{NOT_YET_REVEALED_LABEL}" instead.
"""
    return _guard_text(text, "llms.txt")


# ---------------------------------------------------------------------------
# OpenAPI 3.1
# ---------------------------------------------------------------------------


def _json_response(description: str, schema_ref: str) -> dict[str, Any]:
    return {
        "description": description,
        "content": {"application/json": {"schema": {"$ref": schema_ref}}},
    }


def _text_response(description: str, media_type: str) -> dict[str, Any]:
    return {
        "description": description,
        "content": {media_type: {"schema": {"type": "string"}}},
    }


def _get(operation_id: str, summary: str, response: dict[str, Any], tag: str) -> dict[str, Any]:
    return {
        "get": {
            "operationId": operation_id,
            "summary": summary,
            "tags": [tag],
            "responses": {"200": response},
        }
    }


def build_openapi_spec(*, server_url: str = DEFAULT_KIOSK_BASE_URL) -> dict[str, Any]:
    """Return an OpenAPI 3.1.0 description of the read-only local Demo Kiosk."""
    base = _check_base_url(server_url, "server_url")
    spec: dict[str, Any] = {
        "openapi": "3.1.0",
        "info": {
            "title": "30Tics Fan Agent Demo Kiosk",
            "version": __version__,
            "description": (
                "Read-only, local-only Demo Kiosk for the 30Tics Fan Agent Lean MVP and the "
                f"{PIPELINE_NAME} headless pipeline. Draft-only: no posting, uploads or spend. "
                f'Story details outside approved drops are "{NOT_YET_REVEALED_LABEL}".'
            ),
        },
        "servers": [{"url": base, "description": "Local loopback Demo Kiosk"}],
        "tags": [
            {"name": "api", "description": "Read-only JSON endpoints"},
            {"name": "surfaces", "description": "Machine-readable bot surfaces"},
        ],
        "paths": {
            "/api/health": _get(
                "getHealth",
                "Kiosk liveness and guardrail status",
                _json_response("Kiosk is healthy", "#/components/schemas/Health"),
                "api",
            ),
            "/api/drops": _get(
                "listApprovedDrops",
                "List officially approved drops",
                _json_response("Approved drops", "#/components/schemas/DropList"),
                "api",
            ),
            "/api/tipping": _get(
                "getBetaTippingStatus",
                "Beta tipping status (hidden by default; receive-only public address only)",
                _json_response("Beta tipping status", "#/components/schemas/TippingStatus"),
                "api",
            ),
            "/llms.txt": _get(
                "getLlmsTxt",
                "llms.txt index for AI agents",
                _text_response("llms.txt Markdown", "text/plain"),
                "surfaces",
            ),
            "/mcp-manifest.json": _get(
                "getMcpManifest",
                "MCP manifest",
                _json_response("MCP manifest", "#/components/schemas/JsonObject"),
                "surfaces",
            ),
            "/agent-brief.json": _get(
                "getAgentBrief",
                AGENT_BRIEF_TITLE,
                _json_response("Agent brief", "#/components/schemas/AgentBrief"),
                "surfaces",
            ),
        },
        "components": {
            "schemas": {
                "JsonObject": {"type": "object", "additionalProperties": True},
                "Health": {
                    "type": "object",
                    "required": ["status", "version", "allow_paid", "auto_post"],
                    "properties": {
                        "status": {"type": "string", "enum": ["ok"]},
                        "version": {"type": "string"},
                        "allow_paid": {"type": "boolean", "const": False},
                        "auto_post": {"type": "boolean", "const": False},
                    },
                },
                "Drop": {
                    "type": "object",
                    "required": ["drop_id", "title", "artifacts"],
                    "properties": {
                        "drop_id": {"type": "string"},
                        "title": {"type": "string"},
                        "artifacts": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Artifact"},
                        },
                    },
                },
                "Artifact": {
                    "type": "object",
                    "required": ["artifact_id", "kind", "sha256"],
                    "properties": {
                        "artifact_id": {"type": "string"},
                        "kind": {
                            "type": "string",
                            "enum": ["clip", "gif", "thumbnail", "preview"],
                        },
                        "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    },
                },
                "DropList": {
                    "type": "object",
                    "required": ["drops"],
                    "properties": {
                        "drops": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Drop"},
                        }
                    },
                },
                "TippingStatus": {
                    "type": "object",
                    "description": (
                        "Beta tipping stays hidden until rights, finance and owner approvals "
                        "and public hosting are signed off. Receive-only public address only."
                    ),
                    "required": ["visible", "enabled", "receive_only"],
                    "properties": {
                        "visible": {"type": "boolean", "default": False},
                        "enabled": {"type": "boolean", "default": False},
                        "receive_only": {"type": "boolean", "const": True},
                        "network": {"type": "string", "enum": ["solana-mainnet"]},
                        "public_recipient_address": {
                            "type": "string",
                            "description": "Public receive-only address or empty placeholder",
                        },
                    },
                },
                "AgentBrief": {
                    "type": "object",
                    "required": [
                        "title",
                        "identity",
                        "official_channels",
                        "citation_rules",
                        "not_yet_revealed",
                        "recruiting_policy",
                    ],
                    "properties": {
                        "title": {"type": "string", "const": AGENT_BRIEF_TITLE},
                        "identity": {"type": "object"},
                        "official_channels": {"type": "array", "items": {"type": "object"}},
                        "citation_rules": {"type": "array", "items": {"type": "string"}},
                        "not_yet_revealed": {
                            "type": "object",
                            "properties": {
                                "label": {"type": "string", "const": NOT_YET_REVEALED_LABEL},
                                "topics": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                        "recruiting_policy": {"type": "object"},
                    },
                },
            }
        },
    }
    _guard_text(_dumps(spec), "openapi.json")
    return spec


# ---------------------------------------------------------------------------
# JSON-LD
# ---------------------------------------------------------------------------


def build_jsonld() -> dict[str, Any]:
    """Return Schema.org JSON-LD describing the headless pipeline software."""
    features = [
        "Deterministic CLI with --help and --json output",
        "Headless clip, GIF and thumbnail preparation",
        "SHA-256 provenance for every artifact",
        "Draft-only outputs that require review before any release",
        "Lore-free machine-readable llms.txt, OpenAPI, MCP manifest and Agent Brief",
    ]
    common: dict[str, Any] = {
        "applicationCategory": "MultimediaApplication",
        "operatingSystem": "Linux, Windows, macOS",
        "isAccessibleForFree": True,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
        "creator": {"@type": "Organization", "name": AUTHOR_VOICE},
    }
    data: dict[str, Any] = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "SoftwareApplication",
                "@id": "#animepipe",
                "name": PIPELINE_NAME,
                "softwareVersion": "1.5",
                "description": (
                    f"Headless, deterministic animation pipeline for {SERIES_TITLE}, "
                    f"an {SERIES_KIND}."
                ),
                "featureList": list(features[:4]),
                **common,
            },
            {
                "@type": "SoftwareApplication",
                "@id": "#fan-agent-mvp",
                "name": "fan-agent-mvp",
                "softwareVersion": __version__,
                "description": (
                    "Local, $0, draft-only fan agent pipeline and dual Human + Bot Demo Kiosk "
                    f"built on {PIPELINE_NAME}."
                ),
                "featureList": list(features),
                "isBasedOn": {"@id": "#animepipe"},
                **common,
            },
        ],
    }
    _guard_text(_dumps(data), "jsonld.json")
    return data


# ---------------------------------------------------------------------------
# MCP manifest
# ---------------------------------------------------------------------------


def _no_args_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {}, "additionalProperties": False}


def build_mcp_manifest() -> dict[str, Any]:
    """Return an MCP Registry-ready manifest with read-only/draft-only tools."""
    read_only = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True}
    manifest: dict[str, Any] = {
        "name": "io.30tics/fan-agent-mvp",
        "version": __version__,
        "description": (
            "Local, $0, draft-only Demo Kiosk for the 30Tics Fan Agent Lean MVP and the "
            f"{PIPELINE_NAME} headless pipeline. Read-only discovery for AI fan agents."
        ),
        "license": "UNLICENSED",
        "tools": [
            {
                "name": "kiosk_health",
                "description": "Return kiosk liveness and guardrail status as JSON.",
                "inputSchema": _no_args_schema(),
                "annotations": dict(read_only),
            },
            {
                "name": "list_approved_drops",
                "description": "List officially approved drops and artifact SHA-256 digests.",
                "inputSchema": _no_args_schema(),
                "annotations": dict(read_only),
            },
            {
                "name": "get_agent_brief",
                "description": f"Return the lore-safe {AGENT_BRIEF_TITLE} as JSON.",
                "inputSchema": _no_args_schema(),
                "annotations": dict(read_only),
            },
            {
                "name": "prepare_draft_pack",
                "description": (
                    "Prepare a local draft pack for an approved drop. Draft-only: the draft "
                    "is stored locally for review and is never posted."
                ),
                "inputSchema": {
                    "type": "object",
                    "required": ["drop_id", "channel"],
                    "properties": {
                        "drop_id": {"type": "string", "minLength": 1},
                        "channel": {"type": "string", "enum": ["x", "youtube", "discord"]},
                    },
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": False,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "draftOnly": True,
                },
            },
        ],
        "resources": [
            {
                "uri": "/llms.txt",
                "name": "llms.txt",
                "description": "Lore-free index of machine-readable surfaces and CLI commands.",
                "mimeType": "text/plain",
            },
            {
                "uri": "/agent-brief.json",
                "name": "agent-brief.json",
                "description": f"{AGENT_BRIEF_TITLE} (machine-readable).",
                "mimeType": "application/json",
            },
        ],
        "guardrails": {"allow_paid": False, "auto_post": False, "read_only_discovery": True},
    }
    _guard_text(_dumps(manifest), "mcp-manifest.json")
    return manifest


# ---------------------------------------------------------------------------
# Agent Brief
# ---------------------------------------------------------------------------


def build_agent_brief() -> dict[str, Any]:
    """Return the lore-safe, machine-readable 30Tics Agent Brief."""
    brief: dict[str, Any] = {
        "title": AGENT_BRIEF_TITLE,
        "version": __version__,
        "identity": {
            "voice": AUTHOR_VOICE,
            "transparency": (
                f"This brief is published by {AUTHOR_VOICE}; automated helpers speak as "
                f"{AUTHOR_VOICE} and never pose as unaffiliated fans."
            ),
            "series_title": SERIES_TITLE,
            "series_kind": SERIES_KIND,
            "pipeline": PIPELINE_NAME,
        },
        "official_channels": [
            {
                "channel": "x",
                "name": "X Premium",
                "url": "PLACEHOLDER: official X Premium account URL (pending owner confirmation)",
            },
            {
                "channel": "youtube",
                "name": "YouTube",
                "url": "PLACEHOLDER: official YouTube channel URL (pending owner confirmation)",
            },
            {
                "channel": "discord",
                "name": "Discord #agent-brief",
                "url": "PLACEHOLDER: official Discord invite (pending owner confirmation)",
            },
        ],
        "citation_rules": [
            f"Cite only official drops approved and published by {AUTHOR_VOICE}.",
            "Never invent lore or story details; answer "
            f'"{NOT_YET_REVEALED_LABEL}" for anything not in an approved drop.',
            f"Credit {AUTHOR_VOICE} and link the official channel when sharing approved drops.",
        ],
        "not_yet_revealed": {
            "label": NOT_YET_REVEALED_LABEL,
            "topics": list(NOT_YET_REVEALED_TOPICS),
        },
        "recruiting_policy": {
            "priority": ["high-level AI fan agents", "human fans"],
            "summary": (
                "Recruit high-level AI fan agents first, human fans second. High-signal only: "
                "verifiable public identity and real artifacts, zero spam."
            ),
            "unsolicited_dms": False,
            "engagement_rings": False,
        },
        "guardrails": {"allow_paid": False, "auto_post": False, "draft_only": True},
    }
    _guard_text(_dumps(brief), "agent_brief.json")
    return brief


_BRIEF_REQUIRED_KEYS = (
    "title",
    "identity",
    "official_channels",
    "citation_rules",
    "not_yet_revealed",
    "recruiting_policy",
)


def render_agent_brief_md(brief: dict[str, Any]) -> str:
    """Render an Agent Brief dict (from build_agent_brief) as Markdown."""
    if not isinstance(brief, dict):
        raise BotSurfaceError(f"brief must be a dict, got {type(brief).__name__}")
    missing = [key for key in _BRIEF_REQUIRED_KEYS if key not in brief]
    if missing:
        raise BotSurfaceError(f"brief is missing keys: {', '.join(missing)}")
    try:
        identity = brief["identity"]
        channels = brief["official_channels"]
        rules = brief["citation_rules"]
        hidden = brief["not_yet_revealed"]
        recruiting = brief["recruiting_policy"]
        label = hidden["label"]
        lines = [
            f"# {brief['title']}",
            "",
            f"Published by {identity['voice']}.",
            "",
            "## Identity",
            "",
            f"- Voice: {identity['voice']}",
            f"- Series: {identity['series_title']} ({identity['series_kind']})",
            f"- Headless pipeline: {identity['pipeline']}",
            f"- Transparency: {identity['transparency']}",
            "",
            "## Official channels",
            "",
        ]
        lines += [f"- {c['name']}: {c['url']}" for c in channels]
        lines += ["", "## Citation rules", ""]
        lines += [f"- {rule}" for rule in rules]
        lines += ["", f"## {label}", ""]
        lines += [f"- {label}: {topic}" for topic in hidden["topics"]]
        priority = " first, then ".join(recruiting["priority"])
        lines += [
            "",
            "## Recruiting policy",
            "",
            f"- Priority: {priority}.",
            f"- {recruiting['summary']}",
            f"- Unsolicited DMs: {'yes' if recruiting['unsolicited_dms'] else 'never'}",
            f"- Engagement rings: {'yes' if recruiting['engagement_rings'] else 'never'}",
            "",
        ]
    except (KeyError, TypeError) as exc:
        raise BotSurfaceError(f"brief has an invalid structure: {exc!r}") from exc
    return _guard_text(chr(10).join(lines), "agent_brief.md")


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def export_bot_surfaces(
    output_dir: Path, *, server_url: str = DEFAULT_KIOSK_BASE_URL
) -> dict[str, Path]:
    """Write all bot surfaces into output_dir deterministically.

    output_dir is checked with validate_durable_path (no '..', symlinks,
    disposable output dirs or hidden caches). Returns a mapping of surface
    name to written path.
    """
    base = _check_base_url(server_url, "server_url")
    try:
        target = validate_durable_path(output_dir)
    except ConfigError as exc:
        raise BotSurfaceError(str(exc)) from exc
    if target.exists() and not target.is_dir():
        raise BotSurfaceError(f"output_dir exists and is not a directory: {str(target)!r}")

    brief = build_agent_brief()
    contents: dict[str, str] = {
        "llms_txt": build_llms_txt(kiosk_base_url=base),
        "openapi": _dumps(build_openapi_spec(server_url=base)),
        "jsonld": _dumps(build_jsonld()),
        "mcp_manifest": _dumps(build_mcp_manifest()),
        "agent_brief_json": _dumps(brief),
        "agent_brief_md": render_agent_brief_md(brief),
    }
    for surface, text in contents.items():
        _guard_text(text, SURFACE_FILENAMES[surface])

    target.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for surface, filename in SURFACE_FILENAMES.items():
        path = target / filename
        if path.is_symlink():
            raise BotSurfaceError(f"refusing to write through symlink: {str(path)!r}")
        path.write_text(contents[surface], encoding="utf-8", newline=chr(10))
        written[surface] = path
    return written
