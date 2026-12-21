"""Read-only localhost Demo Kiosk server for the 30Tics Fan Agent Lean MVP.

Pure standard library. The kiosk binds to loopback only (production default
``127.0.0.1:3847``), answers ``GET`` only, serves a fixed allow-list of exported
static surfaces from ``config.kiosk_dir``, lists local drafts, and keeps the beta
tipping surface fail-closed (HTTP 403) unless every approval is present.

The server deliberately reads exported files and ``BetaTippingConfig`` directly
instead of importing sibling modules, so it has no cross-slice coupling.
"""

from __future__ import annotations

import html
import json
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

from fan_agent_mvp.config import (
    LOCALHOST_HOSTS,
    ConfigError,
    FanAgentConfig,
    validate_localhost_bind,
)
from fan_agent_mvp.schemas import BetaTippingConfig
from fan_agent_mvp.solana_tipping import TippingError, build_kiosk_tipping_payload

__all__ = [
    "BANNER",
    "STATIC_SURFACES",
    "TIPPING_HIDDEN_PAYLOAD",
    "KioskServerError",
    "create_kiosk_server",
    "tipping_is_visible",
]

BANNER = "LOCALHOST PREVIEW ONLY \u2014 NOT PUBLICLY HOSTED"

TIPPING_HIDDEN_PAYLOAD: dict[str, Any] = {
    "visible": False,
    "status": "hidden",
    "reason": "Requires Mamori + Kotoha + LEO + public_hosting approvals",
}

_TIPPING_ENRICHED_KEYS: tuple[str, ...] = (
    "solana_pay_uri",
    "qr_svg",
    "plain_address_fallback",
)

BETA_TIPPING_DISCLAIMER = (
    "Beta tipping preview only. Receive-only public address; no private keys or seed "
    "phrases are stored or served. Not publicly hosted."
)

_JSON = "application/json"
_TEXT = "text/plain; charset=utf-8"
_MARKDOWN = "text/markdown; charset=utf-8"
_HTML = "text/html; charset=utf-8"

# URL path -> (file name inside kiosk_dir, Content-Type). Exact matches only.
STATIC_SURFACES: dict[str, tuple[str, str]] = {
    "/llms.txt": ("llms.txt", _TEXT),
    "/openapi.json": ("openapi.json", _JSON),
    "/mcp-manifest.json": ("mcp-manifest.json", _JSON),
    "/jsonld.json": ("jsonld.json", _JSON),
    "/agent-brief.json": ("agent_brief.json", _JSON),
    "/agent-brief.md": ("agent_brief.md", _MARKDOWN),
    "/QUICKSTART.md": ("QUICKSTART.md", _MARKDOWN),
    "/HOWTO_60S_SCRIPT.md": ("HOWTO_60S_SCRIPT.md", _MARKDOWN),
    "/howto_60s.srt": ("howto_60s.srt", _TEXT),
}

_BOT_ENDPOINTS = (
    "/llms.txt",
    "/openapi.json",
    "/mcp-manifest.json",
    "/agent-brief.json",
    "/jsonld.json",
)
_HUMAN_ENDPOINTS = (
    ("/QUICKSTART.md", "Human quickstart"),
    ("/HOWTO_60S_SCRIPT.md", "60-second how-to script"),
    ("/howto_60s.srt", "60-second how-to subtitles"),
)

_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Cache-Control", "no-store"),
    ("Referrer-Policy", "no-referrer"),
    (
        "Content-Security-Policy",
        "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    ),
)

_MAX_LISTED_FILES = 50


class KioskServerError(RuntimeError):
    """Raised when the kiosk cannot be created safely (bad bind, bad inputs)."""


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def tipping_is_visible(config: FanAgentConfig, tipping_config: BetaTippingConfig | None) -> bool:
    """Return True only when every beta-tipping approval is present (fail-closed)."""
    if not isinstance(tipping_config, BetaTippingConfig):
        return False
    if config.beta_tipping_visible is not True or tipping_config.enabled is not True:
        return False
    approvals = (
        tipping_config.mamori_approved,
        tipping_config.kotoha_approved,
        tipping_config.leo_approved,
        tipping_config.public_hosting_approved,
    )
    if not all(flag is True for flag in approvals):
        return False
    return bool(tipping_config.public_recipient_address)


def _safe_file(directory: Path, name: str, workspace_root: Path) -> Path | None:
    """Return ``directory/name`` if it is a regular, non-symlink file inside both roots."""
    if "/" in name or "\\" in name or name in {"", ".", ".."}:
        return None
    if directory.is_symlink() or workspace_root.is_symlink():
        return None
    try:
        base = directory.resolve(strict=True)
        root = workspace_root.resolve(strict=True)
    except OSError:
        return None
    if not _within(base, root):
        return None
    candidate = base / name
    if candidate.is_symlink() or not candidate.is_file():
        return None
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not (_within(resolved, base) and _within(resolved, root)):
        return None
    return resolved


def _list_drops(config: FanAgentConfig) -> dict[str, Any]:
    """List local drafts grouped by drop id, never leaving ``workspace_root``."""
    empty: dict[str, Any] = {"drops": [], "count": 0}
    drafts_dir = config.drafts_dir
    if drafts_dir is None:
        return empty
    try:
        root = config.workspace_root.resolve(strict=True)
        base = drafts_dir.resolve(strict=True)
    except OSError:
        return empty
    if drafts_dir.is_symlink() or not base.is_dir() or not _within(base, root):
        return empty

    grouped: dict[str, list[str]] = {}
    for path in sorted(base.rglob("*"), key=lambda p: p.as_posix()):
        rel = path.relative_to(base)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        try:
            resolved = path.resolve(strict=True)
        except OSError:
            continue
        if not (_within(resolved, base) and _within(resolved, root)):
            continue
        drop_id = rel.parts[0] if len(rel.parts) > 1 else "(root)"
        grouped.setdefault(drop_id, []).append(rel.as_posix())

    drops = [
        {
            "drop_id": drop_id,
            "files": files[:_MAX_LISTED_FILES],
            "file_count": len(files),
        }
        for drop_id, files in sorted(grouped.items())
    ]
    return {"drops": drops, "count": len(drops)}


def _tipping_payload(
    config: FanAgentConfig, tipping_config: BetaTippingConfig | None
) -> dict[str, Any]:
    if not tipping_is_visible(config, tipping_config) or tipping_config is None:
        return dict(TIPPING_HIDDEN_PAYLOAD)
    payload: dict[str, Any] = {
        "visible": True,
        "status": "beta_visible",
        "network": "solana-mainnet",
        "recipient": tipping_config.public_recipient_address,
        "sns_name": tipping_config.sns_name,
        "disclaimer": BETA_TIPPING_DISCLAIMER,
    }
    # Enrich with the Solana Pay URI, placeholder QR SVG and plain address fallback
    # from solana_tipping. Fail closed: if the tipping module disagrees that the
    # config is public or rejects it, serve the unchanged hidden payload instead.
    try:
        enriched = build_kiosk_tipping_payload(tipping_config)
    except TippingError:
        return dict(TIPPING_HIDDEN_PAYLOAD)
    if enriched.get("visible") is not True:
        return dict(TIPPING_HIDDEN_PAYLOAD)
    for key in _TIPPING_ENRICHED_KEYS:
        payload[key] = enriched[key]
    return payload


def _render_index(config: FanAgentConfig, tipping_config: BetaTippingConfig | None) -> str:
    esc = html.escape
    drops = _list_drops(config)
    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>30Tics Demo Kiosk \u2014 Localhost Preview</title>",
        "<style>body{font-family:system-ui,sans-serif;max-width:52rem;margin:2rem auto;"
        "padding:0 1rem;line-height:1.5}.banner{background:#222;color:#ffd54a;padding:.75rem;"
        "font-weight:700;text-align:center}code{background:#f2f2f2;padding:0 .2rem}</style>",
        "</head><body>",
        f'<div class="banner" role="note">{esc(BANNER)}</div>',
        "<h1>30Tics Demo Kiosk \u2014 Human + Bot Preview</h1>",
        "<p>Read-only local preview. Nothing here is posted, uploaded or hosted publicly. "
        "Every draft still requires the 4-gate review and LEO approval.</p>",
        "<h2>For humans</h2><ul>",
    ]
    for href, label in _HUMAN_ENDPOINTS:
        parts.append(f'<li><a href="{esc(href)}">{esc(label)}</a> (<code>{esc(href)}</code>)</li>')
    parts.append("</ul><h2>For bots and agents</h2><ul>")
    for href in _BOT_ENDPOINTS:
        parts.append(f'<li><a href="{esc(href)}"><code>{esc(href)}</code></a></li>')
    parts.append('<li><a href="/agent-brief.md"><code>/agent-brief.md</code></a></li>')
    parts.append('<li>Health: <a href="/api/health"><code>/api/health</code></a></li>')
    parts.append("</ul><h2>Local drops</h2>")
    if drops["count"] == 0:
        parts.append("<p>No local drops yet.</p>")
    else:
        parts.append("<ul>")
        for drop in drops["drops"]:
            files = ", ".join(esc(f) for f in drop["files"])
            parts.append(f"<li><code>{esc(drop['drop_id'])}</code>: {files}</li>")
        parts.append("</ul>")
    parts.append('<p>Machine-readable list: <a href="/api/drops"><code>/api/drops</code></a></p>')
    payload = _tipping_payload(config, tipping_config)
    if payload.get("visible") is True:
        parts.append('<section id="beta-tipping"><h2>Beta tipping (approved preview)</h2>')
        parts.append(f"<p>Network: <code>{esc(payload['network'])}</code></p>")
        parts.append(f"<p>Recipient: <code>{esc(payload['recipient'])}</code></p>")
        if payload["sns_name"]:
            parts.append(f"<p>SNS: <code>{esc(payload['sns_name'])}</code></p>")
        parts.append(f"<p>{esc(payload['disclaimer'])}</p></section>")
    parts.append("</body></html>\n")
    return "".join(parts)


class _KioskHandler(BaseHTTPRequestHandler):
    server_version = "FanAgentKiosk/0.1"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # -- response helpers ---------------------------------------------------
    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in _SECURITY_HEADERS + extra:
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(
        self, status: int, payload: dict[str, Any], extra: tuple[tuple[str, str], ...] = ()
    ) -> None:
        body = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode(
            "utf-8"
        )
        self._send(status, body, "application/json; charset=utf-8", extra)

    def _error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message, "status": status})

    def log_message(self, format: str, *args: Any) -> None:
        return

    # -- routing ------------------------------------------------------------
    @property
    def _kiosk(self) -> _KioskHTTPServer:
        return cast(_KioskHTTPServer, self.server)

    def _reject_method(self) -> None:
        self.close_connection = True
        self._send_json(
            405,
            {"error": "Method Not Allowed: the kiosk is read-only (GET only)", "status": 405},
            (("Allow", "GET"), ("Connection", "close")),
        )

    do_POST = _reject_method
    do_PUT = _reject_method
    do_DELETE = _reject_method
    do_PATCH = _reject_method
    do_HEAD = _reject_method
    do_OPTIONS = _reject_method

    def _unsafe_path(self, raw_path: str) -> bool:
        decoded = raw_path
        for _ in range(3):
            nxt = urllib.parse.unquote(decoded)
            if nxt == decoded:
                break
            decoded = nxt
        probe = raw_path + "\n" + decoded
        if "\x00" in probe or "\\" in probe:
            return True
        if ".." in probe:
            return True
        return any(seg.startswith(".") for seg in decoded.split("/") if seg)

    def do_GET(self) -> None:
        raw_path = self.path.split("?", 1)[0].split("#", 1)[0]
        if self._unsafe_path(raw_path):
            self._error(400, "Bad Request: path traversal is not allowed")
            return
        path = urllib.parse.unquote(raw_path)
        config = self._kiosk.config
        tipping = self._kiosk.tipping_config

        if path == "/":
            body = _render_index(config, tipping).encode("utf-8")
            self._send(200, body, _HTML)
            return
        if path == "/api/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "mode": "localhost_preview_only",
                    "auto_post": False,
                    "allow_paid": False,
                    "tipping_visible": tipping_is_visible(config, tipping),
                },
            )
            return
        if path == "/api/drops":
            self._send_json(200, _list_drops(config))
            return
        if path == "/api/tipping":
            tipping_payload = _tipping_payload(config, tipping)
            if tipping_payload.get("visible") is True:
                self._send_json(200, tipping_payload)
            else:
                self._send_json(403, dict(TIPPING_HIDDEN_PAYLOAD))
            return
        surface = STATIC_SURFACES.get(path)
        if surface is not None:
            name, content_type = surface
            kiosk_dir = config.kiosk_dir
            target = (
                None
                if kiosk_dir is None
                else _safe_file(kiosk_dir, name, config.workspace_root)
            )
            if target is None:
                self._error(404, f"Not Found: {name} has not been exported yet")
                return
            try:
                data = target.read_bytes()
            except OSError:
                self._error(404, f"Not Found: {name} is unavailable")
                return
            self._send(200, data, content_type)
            return
        self._error(404, "Not Found")


class _KioskHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        config: FanAgentConfig,
        tipping_config: BetaTippingConfig | None,
    ) -> None:
        self.config = config
        self.tipping_config = tipping_config
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, _KioskHandler)


def _resolve_bind(
    config: FanAgentConfig, port: int | None, allow_ephemeral_port: bool
) -> tuple[str, int]:
    if not isinstance(allow_ephemeral_port, bool):
        raise KioskServerError("allow_ephemeral_port must be a boolean")
    host = config.kiosk_host
    effective = config.kiosk_port if port is None else port
    if isinstance(effective, bool) or not isinstance(effective, int):
        raise KioskServerError(f"kiosk port must be an integer, got {type(effective).__name__}")
    if effective == 0:
        if not allow_ephemeral_port:
            raise KioskServerError(
                "kiosk port 0 (ephemeral) is only allowed with allow_ephemeral_port=True"
            )
        if not isinstance(host, str) or host not in LOCALHOST_HOSTS:
            raise KioskServerError(
                f"kiosk host {host!r} refused: only 127.0.0.1, localhost or ::1 are allowed"
            )
        return host, 0
    try:
        return validate_localhost_bind(host, effective)
    except ConfigError as exc:
        raise KioskServerError(str(exc)) from exc


def create_kiosk_server(
    config: FanAgentConfig,
    *,
    tipping_config: BetaTippingConfig | None = None,
    port: int | None = None,
    allow_ephemeral_port: bool = False,
) -> ThreadingHTTPServer:
    """Create (bind) the read-only localhost kiosk server without starting it.

    Production default is ``127.0.0.1:3847``. ``port=0`` is accepted only when
    ``allow_ephemeral_port=True`` (tests). Any non-loopback host is refused.
    """
    if not isinstance(config, FanAgentConfig):
        raise KioskServerError("config must be a FanAgentConfig")
    if tipping_config is not None and not isinstance(tipping_config, BetaTippingConfig):
        raise KioskServerError("tipping_config must be a BetaTippingConfig or None")
    host, bind_port = _resolve_bind(config, port, allow_ephemeral_port)
    try:
        return _KioskHTTPServer((host, bind_port), config, tipping_config)
    except OSError as exc:
        raise KioskServerError(f"cannot bind kiosk on {host}:{bind_port}: {exc}") from exc
