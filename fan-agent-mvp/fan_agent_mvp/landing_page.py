"""Hybrid headless landing page renderer and static site exporter for fan-core.

Pure standard library, fully offline, zero external CDNs or trackers.
Provides:

* HubLinks and LandingPageConfig with strict https:// URL validation and a
  clean, lore-free "Example Studio" public-good demo mode by default.
* render_landing_page_html: mobile-first dark-fantasy HTML with Open Graph /
  X Card meta tags, Demo Kiosk showcase cards from catalog_api, headless
  AI-agent discovery links, official hub links, fail-closed receive-only Solana
  tipping widget (hidden by default; requires Mamori + Kotoha + LEO +
  public_hosting approvals), and built-in studio/demo footer.
* export_static_site: one-command $0 static bundle exporter gated by
  validate_durable_path and hygiene.run_hygiene_audit (fail-closed).
"""

from __future__ import annotations

import html
import json
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fan_agent_mvp.bot_surfaces import (
    DEFAULT_KIOSK_BASE_URL,
    BotSurfaceError,
    build_agent_brief,
    build_llms_txt,
    build_mcp_manifest,
    build_openapi_spec,
)
from fan_agent_mvp.cash_tipping import (
    CashTipApprovals,
    CashTipConfig,
    CashTipDisabledError,
    build_cash_tip_widget_data,
)
from fan_agent_mvp.catalog_api import (
    DEMO_STUDIO,
    CatalogError,
    build_cards_v1,
    build_catalog_v1,
    build_drop_detail_v1,
    render_rss_feed,
)
from fan_agent_mvp.collectible_nft import (
    CollectibleNftError,
    DevnetCollectibleProof,
    default_example_studio_devnet_proofs,
    validate_devnet_proof,
)
from fan_agent_mvp.config import ConfigError, validate_durable_path
from fan_agent_mvp.hygiene import (
    contains_private_local_path,
    contains_tier1_private_lore,
    run_hygiene_audit,
)
from fan_agent_mvp.kling_demo import KlingDemoError, build_kling_pipeline_demo_v1
from fan_agent_mvp.schemas import BetaTippingConfig, SchemaError, assert_no_secrets
from fan_agent_mvp.solana_tipping import TippingError, build_kiosk_tipping_payload

__all__ = [
    "DEFAULT_DEMO_BASE_URL",
    "DEFAULT_DEMO_HUB_LINKS",
    "HubLinks",
    "LandingPageConfig",
    "LandingPageError",
    "export_static_site",
    "render_landing_page_html",
]

DEFAULT_DEMO_BASE_URL = "https://example.com"
STUDIO_TEAM_LABEL = "the 30Tics team"
_MAX_URL_LEN = 2048
_MAX_TEXT_LEN = 300
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DROP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REQUIRED_APPROVAL_KEYS: tuple[str, ...] = (
    "mamori_approved",
    "kotoha_approved",
    "leo_approved",
)

_DISCOVERY_LINKS: tuple[tuple[str, str, str], ...] = (
    ("/llms.txt", "llms.txt", "Concise plain-text guide for LLM and AI agents"),
    ("/openapi.json", "OpenAPI 3.1", "Machine-readable REST endpoint specification"),
    ("/mcp-manifest.json", "MCP Manifest", "Model Context Protocol tools and resources"),
    ("/v1/catalog", "Catalog v1 JSON", "Fail-closed cleared drops feed with ETag"),
    (
        "/v1/pipeline-demo",
        "Pipeline Demo v1 JSON",
        "Lore-free Kling AI + animepipe ShotContract demo",
    ),
    ("/feed.xml", "RSS 2.0 Feed", "Syndication feed of cleared drops"),
    ("/agent-brief.json", "Agent Brief JSON", "Structured scope and safety rules for bots"),
)

_DARK_FANTASY_CSS = (
    ":root{--bg:#0b0c10;--surface:#14161f;--border:#262a3a;--text:#e6e8ef;"
    "--muted:#9aa1b5;--accent:#c8a45d;--accent-dim:#3a2f1a;--ok:#5ab88a}"
    "*{box-sizing:border-box}"
    "body{margin:0;background:radial-gradient(circle at top,#171a26 0%,var(--bg) 60%);"
    "color:var(--text);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;"
    "line-height:1.55}"
    "main{max-width:60rem;margin:0 auto;padding:1.25rem 1rem 3rem}"
    "header.hero{padding:2rem 1.25rem;border:1px solid var(--border);border-radius:12px;"
    "background:linear-gradient(160deg,#181b28,#10121a);margin-bottom:1.5rem}"
    ".eyebrow{font-size:.78rem;letter-spacing:.12em;text-transform:uppercase;color:var(--accent);"
    "margin:0 0 .4rem}"
    "h1{margin:0 0 .6rem;font-size:clamp(1.6rem,4vw,2.35rem);line-height:1.2}"
    "h2{margin:2rem 0 .85rem;font-size:1.25rem;border-bottom:1px solid var(--border);"
    "padding-bottom:.35rem;color:var(--accent)}"
    "p.lead{margin:0;color:var(--muted);max-width:44rem}"
    ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(16rem,1fr));gap:1rem}"
    ".card{background:var(--surface);border:1px solid var(--border);border-radius:10px;"
    "padding:1rem;display:flex;flex-direction:column;gap:.45rem}"
    ".card h3{margin:0;font-size:1.05rem}"
    ".meta{font-size:.8rem;color:var(--muted);word-break:break-all}"
    ".badge{display:inline-block;font-size:.72rem;padding:.15rem .45rem;border-radius:999px;"
    "background:var(--accent-dim);color:var(--accent);border:1px solid var(--accent);"
    "margin-right:.35rem}"
    ".badge.ok{background:#12291f;color:var(--ok);border-color:var(--ok)}"
    "ul.links{list-style:none;padding:0;margin:0;display:grid;"
    "grid-template-columns:repeat(auto-fit,minmax(14rem,1fr));gap:.75rem}"
    "ul.links li{background:var(--surface);border:1px solid var(--border);border-radius:8px;"
    "padding:.75rem .9rem}"
    "a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}"
    "code{background:#1d2030;padding:.1rem .3rem;border-radius:4px;font-size:.85em}"
    ".tip-box{background:var(--surface);border:1px solid var(--accent);border-radius:10px;"
    "padding:1rem;margin-top:.5rem}"
    ".qr-wrap{max-width:240px;margin:.75rem 0}"
    "footer{margin-top:2.5rem;padding-top:1rem;border-top:1px solid var(--border);"
    "font-size:.85rem;color:var(--muted)}"
)


class LandingPageError(ValueError):
    """Raised when landing page configuration, rendering, or static export fails."""


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise LandingPageError(f"{name} must be a boolean")
    return value


def _validate_text(value: object, name: str, *, max_len: int = _MAX_TEXT_LEN) -> str:
    if not isinstance(value, str):
        raise LandingPageError(f"{name} must be a string")
    text = value.strip()
    if not text or len(text) > max_len:
        raise LandingPageError(f"{name} must be a non-empty string of at most {max_len} chars")
    if _CONTROL_RE.search(text):
        raise LandingPageError(f"{name} must not contain control characters")
    try:
        assert_no_secrets(text, name)
    except SchemaError as exc:
        raise LandingPageError(str(exc)) from exc
    return text


_MAX_DEMO_SCAN_DEPTH = 16


def _assert_demo_public_text(value: str, name: str) -> None:
    """Tier-1 demo isolation: reject private lore terms and private local paths."""
    if contains_tier1_private_lore(value):
        raise LandingPageError(
            f"{name} must not contain private lore terms (Tier-1 public-good isolation)"
        )
    if contains_private_local_path(value):
        raise LandingPageError(f"{name} must not contain private local filesystem paths")


def _assert_demo_public_payload(obj: Any, name: str, *, depth: int = 0) -> None:
    """Recursively apply Tier-1 demo isolation to caller-supplied text."""
    if depth > _MAX_DEMO_SCAN_DEPTH:
        raise LandingPageError(f"{name} is nested too deeply")
    if isinstance(obj, str):
        _assert_demo_public_text(obj, name)
    elif isinstance(obj, Mapping):
        for key, item in obj.items():
            if isinstance(key, str):
                _assert_demo_public_text(key, f"{name}.<key>")
            _assert_demo_public_payload(item, name, depth=depth + 1)
    elif isinstance(obj, list | tuple):
        for item in obj:
            _assert_demo_public_payload(item, name, depth=depth + 1)


def _validate_https_url(
    value: object, name: str, *, allow_query_or_fragment: bool = True
) -> str:
    if not isinstance(value, str):
        raise LandingPageError(f"{name} must be a string")
    if not value or len(value) > _MAX_URL_LEN:
        raise LandingPageError(f"{name} must be a non-empty https:// URL")
    if _CONTROL_RE.search(value) or any(ch.isspace() for ch in value):
        raise LandingPageError(f"{name} must not contain whitespace or control characters")
    try:
        assert_no_secrets(value, name)
    except SchemaError as exc:
        raise LandingPageError(str(exc)) from exc
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError as exc:
        raise LandingPageError(f"{name} is not a valid URL") from exc
    if parts.scheme != "https":
        raise LandingPageError(f"{name} must use https://")
    if not parts.netloc or not parts.hostname:
        raise LandingPageError(f"{name} must include a hostname")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise LandingPageError(f"{name} must not contain credentials")
    if not allow_query_or_fragment and (parts.query or parts.fragment):
        raise LandingPageError(f"{name} must not contain query or fragment")
    return value


@dataclass(frozen=True)
class HubLinks:
    """Official external hub links; every URL must be strictly https://."""

    x_url: str = "https://example.com/x"
    youtube_url: str = "https://example.com/youtube"
    discord_url: str = "https://example.com/discord"
    site_url: str | None = None
    og_image_url: str | None = None

    def __post_init__(self) -> None:
        _validate_https_url(self.x_url, "x_url")
        _validate_https_url(self.youtube_url, "youtube_url")
        _validate_https_url(self.discord_url, "discord_url")
        if self.site_url is not None:
            _validate_https_url(self.site_url, "site_url", allow_query_or_fragment=False)
        if self.og_image_url is not None:
            _validate_https_url(self.og_image_url, "og_image_url")


DEFAULT_DEMO_HUB_LINKS = HubLinks()


@dataclass(frozen=True)
class LandingPageConfig:
    """Configuration for the hybrid headless landing page (safe demo defaults)."""

    demo_mode: bool = True
    studio_label: str = ""
    title: str = ""
    description: str = ""
    base_url: str = DEFAULT_DEMO_BASE_URL
    hub_links: HubLinks = field(default_factory=HubLinks)
    tipping_enabled: bool = False

    def __post_init__(self) -> None:
        demo = _require_bool(self.demo_mode, "demo_mode")
        _require_bool(self.tipping_enabled, "tipping_enabled")
        if not isinstance(self.hub_links, HubLinks):
            raise LandingPageError("hub_links must be a HubLinks instance")

        base = _validate_https_url(
            self.base_url, "base_url", allow_query_or_fragment=False
        ).rstrip("/")
        object.__setattr__(self, "base_url", base)

        raw_studio = self.studio_label
        if raw_studio == "":
            raw_studio = DEMO_STUDIO if demo else STUDIO_TEAM_LABEL
        studio = _validate_text(raw_studio, "studio_label", max_len=120)

        raw_title = self.title
        if raw_title == "":
            raw_title = f"{studio} — Headless Fan Hub"
        title = _validate_text(raw_title, "title", max_len=160)

        raw_desc = self.description
        if raw_desc == "":
            raw_desc = (
                f"Cleared showcase drops and headless AI-agent discovery endpoints from {studio}."
            )
        desc = _validate_text(raw_desc, "description", max_len=300)

        if demo:
            for field_name, value in (
                ("studio_label", studio),
                ("title", title),
                ("description", desc),
                ("base_url", base),
                ("x_url", self.hub_links.x_url),
                ("youtube_url", self.hub_links.youtube_url),
                ("discord_url", self.hub_links.discord_url),
                ("site_url", self.hub_links.site_url or ""),
                ("og_image_url", self.hub_links.og_image_url or ""),
            ):
                if value:
                    _assert_demo_public_text(value, field_name)

        object.__setattr__(self, "studio_label", studio)
        object.__setattr__(self, "title", title)
        object.__setattr__(self, "description", desc)


def _resolve_tipping_payload(
    config: LandingPageConfig,
    tip_config: BetaTippingConfig | None,
    approvals: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Fail-closed gate for the receive-only Solana tipping widget."""
    if config.tipping_enabled is not True:
        return None
    if not isinstance(tip_config, BetaTippingConfig):
        return None
    if tip_config.enabled is not True:
        return None
    if not (
        tip_config.mamori_approved is True
        and tip_config.kotoha_approved is True
        and tip_config.leo_approved is True
        and tip_config.public_hosting_approved is True
    ):
        return None
    if approvals is not None:
        if not isinstance(approvals, Mapping):
            raise LandingPageError("approvals must be a mapping when provided")
        if not all(approvals.get(key) is True for key in _REQUIRED_APPROVAL_KEYS):
            return None
    try:
        payload = build_kiosk_tipping_payload(tip_config)
    except TippingError:
        return None
    if payload.get("visible") is not True:
        return None
    return payload


def _validate_drop_id(value: object) -> str:
    if not isinstance(value, str) or not _DROP_ID_RE.fullmatch(value) or ".." in value:
        raise LandingPageError("unsafe drop_id in catalog")
    return value


def _resolve_drops(
    config: LandingPageConfig,
    catalog: Mapping[str, Any] | None,
    workspace_root: str | Path | None,
) -> list[dict[str, Any]]:
    if catalog is not None:
        if not isinstance(catalog, Mapping):
            raise LandingPageError("catalog must be a mapping")
        raw = catalog.get("drops", [])
        if not isinstance(raw, list):
            raise LandingPageError("catalog.drops must be a list")
        approved: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            if item.get("cleared") is not True or item.get("status") != "cleared":
                continue
            drop_id = item.get("drop_id", "")
            if drop_id != "":
                _validate_drop_id(drop_id)
            approved.append(dict(item))
        return approved

    if config.demo_mode:
        built = build_catalog_v1(".", demo_mode=True, base_url=config.base_url)
        return [dict(d) for d in built.get("drops", []) if isinstance(d, Mapping)]

    if workspace_root is None:
        return []
    try:
        built = build_catalog_v1(workspace_root, demo_mode=False, base_url=config.base_url)
    except CatalogError as exc:
        raise LandingPageError(f"failed to load workspace catalog: {exc}") from exc
    return [dict(d) for d in built.get("drops", []) if isinstance(d, Mapping)]


def _resolve_devnet_proofs(
    devnet_proofs: Sequence[DevnetCollectibleProof] | None,
    *,
    demo_mode: bool = False,
) -> list[DevnetCollectibleProof]:
    if devnet_proofs is None:
        if demo_mode:
            return list(default_example_studio_devnet_proofs())
        return []
    if isinstance(devnet_proofs, str | bytes) or not isinstance(devnet_proofs, Sequence):
        raise LandingPageError("devnet_proofs must be a sequence of DevnetCollectibleProof or None")
    validated: list[DevnetCollectibleProof] = []
    for item in devnet_proofs:
        try:
            validated.append(validate_devnet_proof(item))
        except CollectibleNftError as exc:
            raise LandingPageError(f"invalid devnet proof: {exc}") from exc
    return validated


def _resolve_cash_tip_payload(
    cash_tip_config: CashTipConfig | None,
    cash_tip_approvals: CashTipApprovals | None,
) -> dict[str, Any] | None:
    if cash_tip_config is not None and not isinstance(cash_tip_config, CashTipConfig):
        raise LandingPageError("cash_tip_config must be a CashTipConfig or None")
    if cash_tip_approvals is not None and not isinstance(cash_tip_approvals, CashTipApprovals):
        raise LandingPageError("cash_tip_approvals must be a CashTipApprovals or None")
    try:
        return build_cash_tip_widget_data(cash_tip_config, cash_tip_approvals)
    except CashTipDisabledError:
        return None


def _resolve_pipeline_demo(
    config: LandingPageConfig,
    pipeline_demo: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if pipeline_demo is not None:
        if not isinstance(pipeline_demo, Mapping):
            raise LandingPageError("pipeline_demo must be a mapping or None")
        return dict(pipeline_demo)
    try:
        return build_kling_pipeline_demo_v1(base_url=config.base_url)
    except KlingDemoError as exc:
        raise LandingPageError(f"failed to build pipeline demo: {exc}") from exc


def render_landing_page_html(
    config: LandingPageConfig,
    *,
    catalog: Mapping[str, Any] | None = None,
    workspace_root: str | Path | None = None,
    tip_config: BetaTippingConfig | None = None,
    approvals: Mapping[str, Any] | None = None,
    static_export: bool = False,
    devnet_proofs: Sequence[DevnetCollectibleProof] | None = None,
    cash_tip_config: CashTipConfig | None = None,
    cash_tip_approvals: CashTipApprovals | None = None,
    pipeline_demo: Mapping[str, Any] | None = None,
) -> str:
    """Render the mobile-first dark-fantasy hybrid headless landing page."""
    if not isinstance(config, LandingPageConfig):
        raise LandingPageError("config must be a LandingPageConfig")
    if tip_config is not None and not isinstance(tip_config, BetaTippingConfig):
        raise LandingPageError("tip_config must be a BetaTippingConfig or None")
    _require_bool(static_export, "static_export")
    catalog_suffix = ".json" if static_export else ""

    canonical_url = config.hub_links.site_url or config.base_url
    og_image = config.hub_links.og_image_url or f"{config.base_url}/og-preview.png"
    drops = _resolve_drops(config, catalog, workspace_root)
    tip_payload = _resolve_tipping_payload(config, tip_config, approvals)
    validated_proofs = _resolve_devnet_proofs(devnet_proofs, demo_mode=config.demo_mode)
    cash_tip_payload = _resolve_cash_tip_payload(cash_tip_config, cash_tip_approvals)
    demo_payload = _resolve_pipeline_demo(config, pipeline_demo)
    if config.demo_mode:
        for drop in drops:
            _assert_demo_public_payload(drop, "catalog drop")
        for proof in validated_proofs:
            _assert_demo_public_payload(proof.to_dict(), "devnet proof")
        _assert_demo_public_payload(demo_payload, "pipeline_demo")
        for tip in (tip_payload, cash_tip_payload):
            if tip is not None:
                _assert_demo_public_payload(
                    {k: v for k, v in tip.items() if k != "qr_svg"}, "tip payload"
                )
    mode_suffix = " · Demo Mode" if config.demo_mode else ""

    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_esc(config.title)}</title>",
        f'<meta name="description" content="{_esc(config.description)}">',
        f'<meta property="og:title" content="{_esc(config.title)}">',
        f'<meta property="og:description" content="{_esc(config.description)}">',
        '<meta property="og:type" content="website">',
        f'<meta property="og:url" content="{_esc(canonical_url)}">',
        f'<meta property="og:image" content="{_esc(og_image)}">',
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{_esc(config.title)}">',
        f'<meta name="twitter:description" content="{_esc(config.description)}">',
        f'<meta name="twitter:image" content="{_esc(og_image)}">',
        f"<style>{_DARK_FANTASY_CSS}</style>",
        "</head>",
        "<body>",
        "<main>",
        '<header class="hero">',
        f'<p class="eyebrow">{_esc(config.studio_label)}{mode_suffix}</p>',
        f"<h1>{_esc(config.title)}</h1>",
        f'<p class="lead">{_esc(config.description)}</p>',
        "</header>",
        '<section id="demo-kiosk" aria-label="Demo Kiosk Showcase">',
        "<h2>Demo Kiosk — Cleared Showcase</h2>",
    ]

    if not drops:
        parts.append('<p class="meta">No cleared showcase drops published yet.</p>')
    else:
        parts.append('<div class="grid">')
        for drop in drops:
            drop_id = str(drop.get("drop_id", ""))
            if drop_id:
                _validate_drop_id(drop.get("drop_id"))
            title = str(drop.get("title", drop_id))
            preview = str(drop.get("body_preview", ""))
            sha = str(drop.get("sha256", ""))
            ai_flag = drop.get("ai_disclosure") is True
            parts.append('<article class="card">')
            parts.append(f"<h3>{_esc(title)}</h3>")
            parts.append(f"<p>{_esc(preview)}</p>")
            parts.append("<div>")
            parts.append('<span class="badge ok">Cleared</span>')
            if ai_flag:
                parts.append('<span class="badge">AI-Assisted</span>')
            parts.append("</div>")
            if drop_id:
                parts.append(
                    f'<p class="meta">Drop ID: <code>{_esc(drop_id)}</code> · '
                    f'<a href="/v1/drops/{_esc(drop_id)}{catalog_suffix}">JSON detail</a></p>'
                )
            if sha:
                parts.append(f'<p class="meta">SHA-256: <code>{_esc(sha[:16])}…</code></p>')
            parts.append("</article>")
        parts.append("</div>")
    parts.append("</section>")

    if validated_proofs:
        parts.append(
            '<section id="devnet-collectibles" '
            'aria-label="Solana Devnet Collectible Proofs">'
        )
        parts.append("<h2>Solana Devnet Collectible Proofs ($0 Preview)</h2>")
        parts.append('<div class="grid">')
        for proof in validated_proofs:
            parts.append('<article class="card">')
            parts.append(f"<h3>{_esc(proof.name)}</h3>")
            parts.append(
                '<div><span class="badge ok">$0 Devnet</span>'
                f'<span class="badge">{_esc(config.studio_label)}</span></div>'
            )
            parts.append(
                f'<p class="meta">Mint/Asset: <code>{_esc(proof.mint_or_asset_address)}</code></p>'
            )
            parts.append(
                f'<p class="meta">Signature: <code>{_esc(proof.signature[:20])}…</code></p>'
            )
            parts.append(
                f'<p class="meta"><a href="{_esc(proof.explorer_url)}" '
                'target="_blank" rel="noopener noreferrer">Verify on Solana Devnet Explorer</a></p>'
            )
            parts.append("</article>")
        parts.append("</div>")
        parts.append("</section>")

    handoff = demo_payload.get("kling_handoff_spec", {})
    modes = handoff.get("control_modes", []) if isinstance(handoff, Mapping) else []
    ladder = handoff.get("fallback_ladder", []) if isinstance(handoff, Mapping) else []
    qa_checks = handoff.get("qa_checks", []) if isinstance(handoff, Mapping) else []
    live_slot = demo_payload.get("live_clip_slot", {})
    slot_status = (
        str(live_slot.get("status", "awaiting_owner_kling_clip"))
        if isinstance(live_slot, Mapping)
        else "awaiting_owner_kling_clip"
    )
    demo_href = f"/v1/pipeline-demo{catalog_suffix}"
    parts.append(
        '<section id="kling-pipeline-demo" '
        'aria-label="Kling AI and animepipe Pipeline Demo">'
    )
    parts.append("<h2>Kling AI + animepipe Pipeline Demo</h2>")
    parts.append(
        f'<p class="meta">Synthetic <code>ShotContract</code> &rarr; '
        f'<code>kling_handoff_spec.json</code> ($0 dry-run, <code>allow_paid=False</code>, '
        f'<code>auto_post=False</code>) · <a href="{_esc(demo_href)}">Pipeline Demo JSON</a></p>'
    )
    parts.append('<div class="grid">')
    for mode in modes:
        if not isinstance(mode, Mapping):
            continue
        m_name = str(mode.get("mode", ""))
        m_label = str(mode.get("label", m_name))
        m_summary = str(mode.get("summary", ""))
        parts.append('<article class="card">')
        parts.append(f"<h3>{_esc(m_label)}</h3>")
        parts.append(f"<p>{_esc(m_summary)}</p>")
        parts.append(
            f'<div><span class="badge"><code>{_esc(m_name)}</code></span>'
            '<span class="badge ok">$0 Dry-Run</span></div>'
        )
        parts.append("</article>")
    parts.append("</div>")
    parts.append("<h3>4-Rung Fallback Ladder</h3>")
    parts.append('<ul class="links">')
    for rung in ladder:
        if not isinstance(rung, Mapping):
            continue
        r_num = str(rung.get("rung", ""))
        r_name = str(rung.get("name", ""))
        r_trigger = str(rung.get("trigger", ""))
        parts.append(
            f"<li><strong>Rung {_esc(r_num)}: {_esc(r_name)}</strong>"
            f'<br><span class="meta">{_esc(r_trigger)}</span></li>'
        )
    parts.append("</ul>")
    parts.append(
        f'<p class="meta">QA Validation Gate: <strong>{len(qa_checks)} deterministic '
        f'animepipe QA modules</strong> · Live Kling Clip Slot: '
        f'<code>{_esc(slot_status)}</code> (ready for owner clip drop-in).</p>'
    )
    parts.append("</section>")

    parts.append('<section id="agent-discovery" aria-label="Headless AI-Agent Discovery">')
    parts.append("<h2>Headless AI-Agent Discovery</h2>")
    parts.append('<ul class="links">')
    for href, label, summary in _DISCOVERY_LINKS:
        if static_export and href in {"/v1/catalog", "/v1/pipeline-demo"}:
            href = f"{href}.json"
        parts.append(
            f'<li><a href="{_esc(href)}"><strong>{_esc(label)}</strong></a>'
            f'<br><span class="meta"><code>{_esc(href)}</code> — {_esc(summary)}</span></li>'
        )
    parts.append("</ul>")
    parts.append("</section>")

    parts.append('<section id="official-hubs" aria-label="Official Hub Links">')
    parts.append("<h2>Official Hub Links</h2>")
    parts.append('<ul class="links">')
    for label, url in (
        ("X (Official Updates)", config.hub_links.x_url),
        ("YouTube (Showcase & Premieres)", config.hub_links.youtube_url),
        ("Discord (Community Hub)", config.hub_links.discord_url),
    ):
        parts.append(
            f'<li><a href="{_esc(url)}" target="_blank" rel="noopener noreferrer">'
            f"<strong>{_esc(label)}</strong></a>"
            f'<br><span class="meta">{_esc(url)}</span></li>'
        )
    parts.append("</ul>")
    parts.append("</section>")

    if tip_payload is not None:
        recipient = str(tip_payload["recipient"])
        uri = str(tip_payload["solana_pay_uri"])
        network = str(tip_payload["network"])
        sns_name = tip_payload.get("sns_name")
        qr_svg = str(tip_payload["qr_svg"])
        parts.append('<section id="solana-tipping" aria-label="Voluntary Receive-Only Tipping">')
        parts.append("<h2>Voluntary Receive-Only Solana Tipping</h2>")
        parts.append('<div class="tip-box">')
        parts.append(
            "<p>Voluntary, receive-only support. No private keys are stored or served, "
            "no wallet drain, and no automated spending.</p>"
        )
        parts.append(f"<p>Network: <code>{_esc(network)}</code></p>")
        parts.append(f"<p>Recipient address: <code>{_esc(recipient)}</code></p>")
        if sns_name:
            parts.append(f"<p>SNS: <code>{_esc(sns_name)}</code></p>")
        parts.append(f'<p>Solana Pay URI: <a href="{_esc(uri)}"><code>{_esc(uri)}</code></a></p>')
        parts.append(f'<div class="qr-wrap">{qr_svg}</div>')
        parts.append("</div>")
        parts.append("</section>")

    if cash_tip_payload is not None:
        c_label = str(cash_tip_payload["provider_label"])
        c_url = str(cash_tip_payload["checkout_url"])
        c_disclaimer = str(cash_tip_payload["disclaimer"])
        parts.append(
            '<section id="cash-tipping" aria-label="Voluntary Receive-Only Cash Tipping">'
        )
        parts.append(f"<h2>Voluntary Receive-Only {_esc(c_label)}</h2>")
        parts.append('<div class="tip-box">')
        parts.append(f"<p>{_esc(c_disclaimer)}</p>")
        parts.append(
            f'<p>Verified checkout link: <a href="{_esc(c_url)}" '
            f'target="_blank" rel="noopener noreferrer"><code>{_esc(c_url)}</code></a></p>'
        )
        parts.append("</div>")
        parts.append("</section>")

    parts.append("<footer>")
    if config.demo_mode:
        parts.append(
            f"<p>Published by <strong>{_esc(config.studio_label)}</strong> — neutral public-good "
            "demo mode (read-only, zero tracking, zero automated posting or spending).</p>"
        )
    else:
        parts.append(
            f"<p>Created by <strong>{_esc(config.studio_label)}</strong>. "
            "AI-assisted creation disclosure: selected showcase media and drafts are produced "
            "with AI-assisted workflows under human review. Any tipping surface, when enabled, "
            "is strictly voluntary and receive-only with zero promises of tokens, NFTs, or "
            "governance.</p>"
        )
    parts.append("</footer>")
    parts.append("</main>")
    parts.append("</body>")
    parts.append("</html>")
    return "\n".join(parts) + "\n"


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"


def _write_text_safe(root: Path, rel_path: str, content: str) -> str:
    target = root / rel_path
    if target.is_symlink():
        raise LandingPageError(f"refusing to write through symlink: {rel_path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.is_symlink():
        raise LandingPageError(f"refusing to write into symlinked directory: {target.parent}")
    if not target.parent.resolve().is_relative_to(root.resolve()):
        raise LandingPageError(f"refusing to write outside export root: {rel_path}")
    target.write_text(content, encoding="utf-8")
    return rel_path


def _build_static_openapi(base_url: str) -> dict[str, Any]:
    spec = build_openapi_spec()
    spec["servers"] = [{"url": base_url, "description": "Static hybrid headless hub"}]
    paths = spec.setdefault("paths", {})
    for route, summary in (
        ("/v1/catalog", "Versioned catalog of cleared drops (with ETag)"),
        ("/v1/drops/{drop_id}", "Single cleared drop detail (with ETag)"),
        ("/v1/cards", "Off-chain playable card gallery feed (with ETag)"),
        ("/v1/provenance/{sha256}", "Provenance verification record for a SHA-256 digest"),
        ("/feed.xml", "Deterministic RSS 2.0 feed of cleared drops"),
        ("/v1/pipeline-demo", "Lore-free Kling AI + animepipe ShotContract pipeline demo"),
        ("/v1/tips/cash", "Fail-closed receive-only cash-format tipping status (HTTP 403)"),
    ):
        paths.setdefault(
            route,
            {
                "get": {
                    "summary": summary,
                    "responses": {"200": {"description": "OK"}},
                }
            },
        )
    return spec


def _require_hygiene(root: Path, label: str) -> Any:
    report = run_hygiene_audit(root)
    if not report.passed:
        summary = "; ".join(f"[{v.code}] {v.path}: {v.message}" for v in report.violations[:5])
        raise LandingPageError(f"hygiene gate failed on {label}: {summary}")
    return report


def _publish_staged_site(stage: Path, resolved_out: Path, written: list[str]) -> None:
    """Copy audited staged files into resolved_out without following symlinks."""
    resolved_out.mkdir(parents=True, exist_ok=True)
    for rel in written:
        src = stage / rel
        dst = resolved_out / rel
        if dst.is_symlink():
            raise LandingPageError(f"refusing to write through symlink: {rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.parent.is_symlink() or not dst.parent.resolve().is_relative_to(
            resolved_out.resolve()
        ):
            raise LandingPageError(f"refusing to write outside export root: {rel}")
        if dst.exists() and not dst.is_file():
            raise LandingPageError(f"refusing to overwrite non-file: {rel}")
        shutil.copyfile(src, dst)


def export_static_site(
    output_dir: str | Path,
    *,
    config: LandingPageConfig | None = None,
    workspace_root: str | Path | None = None,
    tip_config: BetaTippingConfig | None = None,
    approvals: Mapping[str, Any] | None = None,
    devnet_proofs: Sequence[DevnetCollectibleProof] | None = None,
    cash_tip_config: CashTipConfig | None = None,
    cash_tip_approvals: CashTipApprovals | None = None,
) -> dict[str, Any]:
    """Export a complete $0 static bundle and gate it with hygiene.run_hygiene_audit."""
    cfg = LandingPageConfig() if config is None else config
    if not isinstance(cfg, LandingPageConfig):
        raise LandingPageError("config must be a LandingPageConfig or None")
    if tip_config is not None and not isinstance(tip_config, BetaTippingConfig):
        raise LandingPageError("tip_config must be a BetaTippingConfig or None")

    try:
        resolved_out = validate_durable_path(Path(output_dir))
    except ConfigError as exc:
        raise LandingPageError(f"invalid output_dir: {exc}") from exc

    if resolved_out.exists() and not resolved_out.is_dir():
        raise LandingPageError(f"output_dir exists and is not a directory: {output_dir}")
    if resolved_out.exists():
        _require_hygiene(resolved_out, "existing output_dir")

    source_root: str | Path = "." if cfg.demo_mode else (workspace_root or ".")
    try:
        catalog = build_catalog_v1(source_root, demo_mode=cfg.demo_mode, base_url=cfg.base_url)
        cards = build_cards_v1(source_root, demo_mode=cfg.demo_mode)
        rss_xml = render_rss_feed(catalog, site_url=cfg.base_url)
        llms_txt = build_llms_txt(project_name=cfg.studio_label).replace(
            DEFAULT_KIOSK_BASE_URL, cfg.base_url
        )
        openapi = _build_static_openapi(cfg.base_url)
        mcp_manifest = build_mcp_manifest()
        agent_brief = build_agent_brief()
        pipeline_demo = build_kling_pipeline_demo_v1(base_url=cfg.base_url)
    except (CatalogError, BotSurfaceError, KlingDemoError) as exc:
        raise LandingPageError(f"failed to build static site artifacts: {exc}") from exc

    validated_proofs = _resolve_devnet_proofs(devnet_proofs, demo_mode=cfg.demo_mode)
    index_html = render_landing_page_html(
        cfg,
        catalog=catalog,
        workspace_root=workspace_root,
        tip_config=tip_config,
        approvals=approvals,
        static_export=True,
        devnet_proofs=validated_proofs,
        cash_tip_config=cash_tip_config,
        cash_tip_approvals=cash_tip_approvals,
        pipeline_demo=pipeline_demo,
    )
    tipping_active = _resolve_tipping_payload(cfg, tip_config, approvals) is not None
    cash_tip_active = _resolve_cash_tip_payload(cash_tip_config, cash_tip_approvals) is not None

    written: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="fan-site-stage-") as stage_name:
            stage = Path(stage_name)
            written.append(_write_text_safe(stage, "index.html", index_html))
            written.append(_write_text_safe(stage, "llms.txt", llms_txt))
            written.append(_write_text_safe(stage, "openapi.json", _dump_json(openapi)))
            written.append(
                _write_text_safe(stage, "mcp-manifest.json", _dump_json(mcp_manifest))
            )
            written.append(
                _write_text_safe(stage, "agent-brief.json", _dump_json(agent_brief))
            )
            written.append(_write_text_safe(stage, "v1/catalog.json", _dump_json(catalog)))
            written.append(_write_text_safe(stage, "v1/cards.json", _dump_json(cards)))
            written.append(
                _write_text_safe(stage, "v1/pipeline-demo.json", _dump_json(pipeline_demo))
            )
            written.append(_write_text_safe(stage, "feed.xml", rss_xml))

            for drop in catalog.get("drops", []):
                drop_id = _validate_drop_id(str(drop.get("drop_id", "")))
                detail = build_drop_detail_v1(source_root, drop_id, demo_mode=cfg.demo_mode)
                if detail is not None:
                    written.append(
                        _write_text_safe(stage, f"v1/drops/{drop_id}.json", _dump_json(detail))
                    )

            report = _require_hygiene(stage, "staged export")
            _publish_staged_site(stage, resolved_out, written)
    except (CatalogError, OSError) as exc:
        raise LandingPageError(f"failed to stage static site export: {exc}") from exc

    return {
        "output_dir": str(resolved_out),
        "files_written": sorted(written),
        "file_count": len(written),
        "drop_count": len(catalog.get("drops", [])),
        "hygiene_passed": True,
        "hygiene_files_scanned": report.files_scanned,
        "demo_mode": cfg.demo_mode,
        "tipping_enabled": tipping_active,
        "cash_tipping_enabled": cash_tip_active,
        "devnet_proof_count": len(validated_proofs),
    }
