"""Docs and scope guard for the 30Tics Fan Agent Lean MVP (Slice 18).

Checks that the three docs exist, are non-empty UTF-8, use the canonical
``animepipe`` spelling, document the 4-gate model and the localhost ``:3847``
bind, and leak no out-of-scope grant/partner names, forbidden tools, or
secret-like tokens.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = ROOT / "docs"
DOC_NAMES = ("ARCHITECTURE.md", "SAFETY_AND_GATES.md", "SOLANA_TIPPING_BETA.md")

# Out-of-scope grant/partner names (regex so spacing/case variants are caught).
FORBIDDEN_PARTNER_PATTERNS: dict[str, re.Pattern[str]] = {
    "Kling.ai": re.compile(r"kling\s*\.\s*ai", re.IGNORECASE),
    "Fairground.tv": re.compile(r"fairgrounds?\s*\.\s*tv", re.IGNORECASE),
    "Solana Foundation": re.compile(r"solana[\s_\-]+foundation", re.IGNORECASE),
}
FORBIDDEN_TOOL_PATTERNS: dict[str, re.Pattern[str]] = {
    "n8n": re.compile(r"\bn8n\b", re.IGNORECASE),
    "OneDrive": re.compile(r"one[\s_\-]?drive", re.IGNORECASE),
    "Moltbook": re.compile(r"molt[\s_\-]?book", re.IGNORECASE),
}
# The retired pipeline spelling: 'animpipe' not preceded by 'e'.
OLD_PIPELINE_NAME_RE = re.compile(r"(?<!e)animpipe", re.IGNORECASE)

SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "PEM private key": re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    "API key prefix": re.compile(
        r"(?<![A-Za-z0-9])(?:sk-|xai-|ghp_|github_pat_|xox[baprs]-|AKIA)[A-Za-z0-9_\-]{8,}"
    ),
    "EVM private key": re.compile(r"(?<![0-9A-Za-z])0x[0-9a-fA-F]{64}(?![0-9A-Za-z])"),
    "hex private key": re.compile(
        r"(?:private|secret|signing|wallet)[ _\-]?key[^\n]{0,40}(?<![0-9A-Za-z])"
        r"[0-9a-fA-F]{64}(?![0-9A-Za-z])",
        re.IGNORECASE,
    ),
    "base58 keypair": re.compile(
        r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{87,88}(?![1-9A-HJ-NP-Za-km-z])"
    ),
    "byte-array keypair": re.compile(r"\[\s*(?:\d{1,3}\s*,\s*){63}\d{1,3}\s*,?\s*\]"),
}
# A seed phrase assigned as a value: 12+ lowercase words after a seed/mnemonic marker.
SEED_VALUE_RE = re.compile(
    r"\b(?:seed|mnemonic|recovery)(?:[ _\-]?phrase)?\b[\s:=\"'`\-]+"
    r"((?:[a-z]{3,8}[\s,]+){11,}[a-z]{3,8})\b"
)

FOUR_GATE_MARKERS = (
    "Elowen",
    "Tashika",
    "Mamori",
    "LEO",
)


def _doc_path(name: str) -> Path:
    return DOCS_DIR / name


def _doc_text(name: str) -> str:
    return _doc_path(name).read_bytes().decode("utf-8")


def _flat(text: str) -> str:
    """Collapse whitespace so phrases split across line wraps still match."""
    return re.sub(r"\s+", " ", text)


# ---------------------------------------------------------------------------
# Existence, encoding, canonical naming
# ---------------------------------------------------------------------------


def test_docs_directory_exists() -> None:
    assert DOCS_DIR.is_dir()


@pytest.mark.parametrize("name", DOC_NAMES)
def test_doc_exists_and_is_non_empty_utf8(name: str) -> None:
    path = _doc_path(name)
    assert path.is_file(), f"missing doc: {path}"
    raw = path.read_bytes()
    assert raw.strip(), f"empty doc: {path}"
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{name} must not start with a UTF-8 BOM"
    text = raw.decode("utf-8")  # raises UnicodeDecodeError if not UTF-8
    assert text.lstrip().startswith("# "), f"{name} should start with a level-1 heading"


@pytest.mark.parametrize("name", DOC_NAMES)
def test_doc_references_animepipe(name: str) -> None:
    assert "animepipe" in _doc_text(name), f"{name} must reference animepipe"


@pytest.mark.parametrize("name", DOC_NAMES)
def test_doc_never_uses_old_pipeline_name(name: str) -> None:
    assert OLD_PIPELINE_NAME_RE.search(_doc_text(name)) is None, f"{name} uses the old name"


def test_old_name_detector_distinguishes_spellings() -> None:
    assert OLD_PIPELINE_NAME_RE.search("animepipe") is None
    assert OLD_PIPELINE_NAME_RE.search("run " + "anim" + "pipe now") is not None


# ---------------------------------------------------------------------------
# Required content
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", DOC_NAMES)
def test_doc_documents_four_gates(name: str) -> None:
    text = _doc_text(name)
    flat = _flat(text).lower()
    assert "4-gate" in flat or "four-gate" in flat or "four gates" in flat, name
    for marker in FOUR_GATE_MARKERS:
        assert marker in text, f"{name} must mention {marker}"


@pytest.mark.parametrize("name", DOC_NAMES)
def test_doc_documents_localhost_3847_bind(name: str) -> None:
    flat = _flat(_doc_text(name))
    assert ":3847" in flat, f"{name} must document the :3847 bind"
    assert "127.0.0.1" in flat, f"{name} must document the 127.0.0.1 bind"


def test_architecture_documents_dataflow_and_terms() -> None:
    flat = _flat(_doc_text("ARCHITECTURE.md"))
    stages = (
        "inbox",
        "media_processor",
        "clearance",
        "lore_gate",
        "four_gate",
        "yuna_bridge",
        "draft_queue",
        "telemetry",
        "bot_surfaces",
        "human_surfaces",
        "kiosk_server",
    )
    positions = [flat.find(stage) for stage in stages]
    assert all(p >= 0 for p in positions), dict(zip(stages, positions, strict=True))
    for term in ("animepipe", "Keeper", "ShotContract", "ValidationGate"):
        assert f"`{term}`" in flat, f"ARCHITECTURE.md must define canonical term {term}"
    assert "YunaHandoffManifest" in flat
    for flag in (
        "read_only_boundary",
        "can_publish",
        "can_spend",
        "can_access_windows",
        "can_access_lore_raw",
    ):
        assert flag in flat
    for folder in ("build/", "dist/", "out/", "coverage/", "target/"):
        assert f"`{folder}`" in flat, f"durable folder rule must name {folder}"
    for cache in (".cache", ".next", ".pytest_cache", "__pycache__"):
        assert cache in flat


def test_safety_doc_documents_guardrails_and_scope() -> None:
    flat = _flat(_doc_text("SAFETY_AND_GATES.md"))
    for needle in (
        "allow_paid=False",
        "auto_post=False",
        "127.0.0.1:3847",
        "Elowen -> Tashika",
        "pending",
        "Fish.audio",
        "BLOCKED",
        "Fantasy+",
        "HELD",
        "Suno",
        "ai_use_toggle",
        "AI-Disclosure",
        "zero grant/partner application material",
        "zero public website hosting",
        "zero GitHub push/PR",
        "zero Coinbase sign-in",
        "zero Windows PC access",
        "zero private keys or wallet recovery secrets",
    ):
        assert needle in flat, f"SAFETY_AND_GATES.md missing {needle!r}"


def test_tipping_doc_documents_hidden_default_and_approvals() -> None:
    flat = _flat(_doc_text("SOLANA_TIPPING_BETA.md"))
    for needle in (
        "HIDDEN by default",
        "GET /api/tipping",
        "403",
        "Mamori",
        "Kotoha",
        "LEO",
        "public_hosting_approved",
        "beta_tipping_visible=True",
        "base58",
        "0x",
        "solana:",
        "plain address fallback",
        "scannable QR encoder",
        "ReadOnlyRpcVerifier",
        "receive-only",
    ):
        assert needle in flat, f"SOLANA_TIPPING_BETA.md missing {needle!r}"


# ---------------------------------------------------------------------------
# Forbidden content
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", DOC_NAMES)
@pytest.mark.parametrize("label", sorted(FORBIDDEN_PARTNER_PATTERNS))
def test_doc_has_no_grant_or_partner_names(name: str, label: str) -> None:
    assert FORBIDDEN_PARTNER_PATTERNS[label].search(_doc_text(name)) is None, (
        f"{name} contains forbidden grant/partner name {label}"
    )


@pytest.mark.parametrize("name", DOC_NAMES)
@pytest.mark.parametrize("label", sorted(FORBIDDEN_TOOL_PATTERNS))
def test_doc_has_no_forbidden_tools(name: str, label: str) -> None:
    assert FORBIDDEN_TOOL_PATTERNS[label].search(_doc_text(name)) is None, (
        f"{name} contains forbidden term {label}"
    )


@pytest.mark.parametrize("name", DOC_NAMES)
@pytest.mark.parametrize("label", sorted(SECRET_PATTERNS))
def test_doc_has_no_secret_like_tokens(name: str, label: str) -> None:
    assert SECRET_PATTERNS[label].search(_doc_text(name)) is None, (
        f"{name} contains {label}-like content"
    )


@pytest.mark.parametrize("name", DOC_NAMES)
def test_doc_has_no_seed_phrase_values(name: str) -> None:
    assert SEED_VALUE_RE.search(_flat(_doc_text(name))) is None, f"{name} has a seed phrase"


@pytest.mark.parametrize("name", DOC_NAMES)
def test_doc_passes_schema_secret_guard(name: str) -> None:
    schemas = importlib.import_module("fan_agent_mvp.schemas")
    schemas.assert_no_secrets(_doc_text(name), name)


# ---------------------------------------------------------------------------
# Docs stay truthful to the code they describe
# ---------------------------------------------------------------------------


def test_config_defaults_match_docs() -> None:
    config = importlib.import_module("fan_agent_mvp.config")
    assert config.DEFAULT_KIOSK_HOST == "127.0.0.1"
    assert config.DEFAULT_KIOSK_PORT == 3847
    assert {"build", "dist", "out", "coverage", "target"} <= set(config.DISPOSABLE_DIR_NAMES)
    cfg = config.FanAgentConfig(workspace_root=ROOT)
    assert cfg.allow_paid is False
    assert cfg.auto_post is False
    assert cfg.beta_tipping_visible is False


def test_kiosk_tipping_hidden_payload_matches_doc() -> None:
    kiosk = importlib.import_module("fan_agent_mvp.kiosk_server")
    assert kiosk.TIPPING_HIDDEN_PAYLOAD["visible"] is False
    assert kiosk.TIPPING_HIDDEN_PAYLOAD["status"] == "hidden"
    assert (
        kiosk.TIPPING_HIDDEN_PAYLOAD["reason"]
        == "Requires Mamori + Kotoha + LEO + public_hosting approvals"
    )
    assert kiosk.TIPPING_HIDDEN_PAYLOAD["reason"] in _flat(_doc_text("SOLANA_TIPPING_BETA.md"))


def test_tipping_qr_placeholder_label_matches_doc() -> None:
    tipping = importlib.import_module("fan_agent_mvp.solana_tipping")
    assert tipping.QR_PLACEHOLDER_LABEL in _flat(_doc_text("SOLANA_TIPPING_BETA.md"))
    with pytest.raises(tipping.TippingError):
        tipping.validate_solana_public_address("0x" + "1" * 40)


def test_documented_kiosk_routes_exist_in_code() -> None:
    kiosk = importlib.import_module("fan_agent_mvp.kiosk_server")
    arch = _doc_text("ARCHITECTURE.md")
    for route in kiosk.STATIC_SURFACES:
        assert f"`{route}`" in arch, f"ARCHITECTURE.md must list kiosk route {route}"
