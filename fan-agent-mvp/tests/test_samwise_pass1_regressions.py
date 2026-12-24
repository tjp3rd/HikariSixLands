"""Regression locks for every samwise Pass 1 weed and nit on the NFT/demo layer.

Lore terms and secret-shaped fixtures are assembled at runtime so this file
holds no contiguous private-lore or secret literal.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest

from fan_agent_mvp.cash_tipping import (
    CashTipApprovals,
    CashTipConfig,
    CashTipError,
    build_cash_tip_widget_data,
)
from fan_agent_mvp.collectible_nft import (
    CollectibleApprovals,
    CollectibleNftDraft,
    CollectibleNftError,
    build_example_studio_collectible_draft,
    load_devnet_proofs,
    package_collectible_draft,
    validate_devnet_proof,
)
from fan_agent_mvp.hygiene import (
    EXPORTED_SURFACE_FILENAMES,
    TIER1_PRIVATE_LORE_TERMS,
    run_hygiene_audit,
)
from fan_agent_mvp.kling_demo import KlingDemoError, build_kling_pipeline_demo_v1
from fan_agent_mvp.landing_page import (
    HubLinks,
    LandingPageConfig,
    LandingPageError,
    export_static_site,
    render_landing_page_html,
)
from fan_agent_mvp.schemas import SchemaError, assert_no_secrets

BASE58_KEY = "5" * 88
HEX_KEY = "ab" * 32
PEM_BLOCK = "-----BEGIN " + "PRIVATE KEY-----"
LORE_A = "30" + "Tics"
LORE_B = "Hik" + "ari " + "Six Lands"
DEVNET_URL = "https://explorer.solana.com/tx/" + BASE58_KEY + "?cluster=devnet"
MINT = "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin"
SIG = "4" * 88
SIG_URL = f"https://explorer.solana.com/tx/{SIG}?cluster=devnet"


def _draft(**kwargs: Any) -> CollectibleNftDraft:
    base: dict[str, Any] = {
        "draft_id": "example-001",
        "name": "Example Collectible",
        "symbol": "EXST",
        "description": "Draft only.",
    }
    base.update(kwargs)
    return CollectibleNftDraft(**base)


def _approved_draft(**kwargs: Any) -> CollectibleNftDraft:
    approvals = CollectibleApprovals(
        elowen_approved=True,
        tashika_approved=True,
        mamori_approved=True,
        platform_conduct_approved=True,
        ai_disclosure_included=True,
        leo_approved=True,
    )
    draft = build_example_studio_collectible_draft(approvals=approvals)
    for name, value in kwargs.items():
        object.__setattr__(draft, name, value)
    return draft


def _proof(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "Example Studio Devnet Proof #1",
        "mint_or_asset_address": MINT,
        "signature": SIG,
        "explorer_url": SIG_URL,
        "network": "solana-devnet",
        "err": None,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Must-Fix #1 + Nit #2: metadata_extra secrets, freezing, JSON-safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"note": BASE58_KEY},
        {"private_key": HEX_KEY},
        {"pem": PEM_BLOCK},
        {"nested": [{"deeper": {"note": BASE58_KEY}}]},
        {"nested": [{"deeper": {"private_key": HEX_KEY}}]},
        {"nested": ({"list": [PEM_BLOCK]},)},
        {BASE58_KEY: "value"},
        {"outer": {"signing_key": HEX_KEY}},
    ],
)
def test_metadata_extra_rejects_secrets_anywhere(extra: dict[Any, Any]) -> None:
    with pytest.raises(CollectibleNftError):
        _draft(metadata_extra=extra)


def test_metadata_extra_is_deep_copied_and_frozen_against_caller_mutation() -> None:
    caller: dict[str, Any] = {"note": "ok", "nested": {"k": ["v"]}}
    draft = _draft(metadata_extra=caller)
    assert isinstance(draft.metadata_extra, Mapping)
    caller["note"] = BASE58_KEY
    caller["nested"]["k"].append(HEX_KEY)
    assert draft.to_metadata_dict()["extra"] == {"note": "ok", "nested": {"k": ["v"]}}

    frozen = cast(Any, draft.metadata_extra)
    with pytest.raises(TypeError):
        frozen["note"] = BASE58_KEY
    with pytest.raises(TypeError):
        frozen["nested"]["k"] = BASE58_KEY


@pytest.mark.parametrize(
    "tampered",
    [
        {"note": BASE58_KEY},
        {"private_key": HEX_KEY},
        {"nested": {"pem": PEM_BLOCK}},
        {"x": float("nan")},
    ],
)
def test_metadata_extra_tampering_after_construction_is_caught_at_package_time(
    tmp_path: Path, tampered: dict[str, Any]
) -> None:
    draft = _approved_draft(metadata_extra=tampered)
    out = tmp_path / "pkg"
    with pytest.raises(CollectibleNftError):
        package_collectible_draft(draft, out)
    assert not out.exists() or list(out.iterdir()) == []


@pytest.mark.parametrize(
    "extra",
    [
        {"x": float("nan")},
        {"x": float("inf")},
        {"x": float("-inf")},
        {"x": {1, 2}},
        {"x": b"bytes"},
        {"x": object()},
        {1: "non-string key"},
        {"nested": [{"deep": (1, {2: "k"})}]},
        {"x": [float("nan")]},
    ],
)
def test_metadata_extra_rejects_non_json_values_with_typed_error(extra: dict[Any, Any]) -> None:
    with pytest.raises(CollectibleNftError):
        _draft(metadata_extra=extra)


def test_metadata_extra_accepts_clean_json_values() -> None:
    draft = _draft(metadata_extra={"a": 1, "b": 1.5, "c": True, "d": None, "e": ["x", {"f": "g"}]})
    assert draft.to_metadata_dict()["extra"]["e"] == ["x", {"f": "g"}]


# ---------------------------------------------------------------------------
# Must-Fix #2: Devnet Explorer URL exemption boundaries
# ---------------------------------------------------------------------------

DEVNET_BYPASS_VARIANTS = [
    "https://evil.com/?" + DEVNET_URL,
    "https://evil.com/" + DEVNET_URL,
    "x" + DEVNET_URL,
    DEVNET_URL + "/",
    DEVNET_URL + "/../../x",
    DEVNET_URL + "&cluster=mainnet-beta",
]
DEVNET_CLEAN_VARIANTS = [
    DEVNET_URL,
    "see " + DEVNET_URL + " for details",
    "(" + DEVNET_URL + ")",
    '"' + DEVNET_URL + '"',
    "<" + DEVNET_URL + ">",
    "[" + DEVNET_URL + "]",
]


@pytest.mark.parametrize("text", DEVNET_BYPASS_VARIANTS)
def test_devnet_url_exemption_rejects_attached_prefix_path_or_query(text: str) -> None:
    with pytest.raises(SchemaError):
        assert_no_secrets(text)


@pytest.mark.parametrize("text", DEVNET_CLEAN_VARIANTS)
def test_devnet_url_exemption_allows_standalone_or_delimited_url(text: str) -> None:
    assert_no_secrets(text)


@pytest.mark.parametrize("text", DEVNET_BYPASS_VARIANTS)
def test_hygiene_flags_devnet_url_bypass_variants(tmp_path: Path, text: str) -> None:
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text(f"<p>{text}</p>\n", encoding="utf-8")
    report = run_hygiene_audit(root)
    assert report.passed is False
    assert any(v.code == "SECRET_LEAK" for v in report.violations)


@pytest.mark.parametrize("text", DEVNET_CLEAN_VARIANTS)
def test_hygiene_allows_clean_devnet_url_on_exported_surface(tmp_path: Path, text: str) -> None:
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text(f"<p>{text}</p>\n", encoding="utf-8")
    assert run_hygiene_audit(root).passed is True


# ---------------------------------------------------------------------------
# Should-Fix #3: normalized commercial-field denylist
# ---------------------------------------------------------------------------

COMMERCIAL_VARIANTS = [
    "royalty_split",
    "royalty-bps",
    "royaltyBps",
    "sellerFeeBasisPoints",
    "fees",
    "list_price",
    "creator_royalty",
    "ROYALTY",
    "Market Place",
    "payouts",
    "Sales",
    "\uff50\uff52\uff49\uff43\uff45",
]


@pytest.mark.parametrize("key", COMMERCIAL_VARIANTS)
def test_commercial_variants_rejected_in_metadata_extra_attributes_and_proofs(key: str) -> None:
    with pytest.raises(CollectibleNftError, match="forbidden commercial field"):
        _draft(metadata_extra={key: 1})
    with pytest.raises(CollectibleNftError, match="forbidden commercial field"):
        _draft(metadata_extra={"nested": [{"deep": {key: 1}}]})
    with pytest.raises(CollectibleNftError, match="forbidden commercial attribute"):
        _draft(attributes=((key, "1"),))
    with pytest.raises(CollectibleNftError, match="forbidden commercial field"):
        validate_devnet_proof(_proof(**{key: 1}))


@pytest.mark.parametrize("key", ["royalty_split", "sellerFeeBasisPoints", "payouts"])
def test_commercial_variants_rejected_in_top_level_transactions_file(
    tmp_path: Path, key: str
) -> None:
    top = tmp_path / "top.json"
    top.write_text(json.dumps({"transactions": [_proof()], key: 1}), encoding="utf-8")
    with pytest.raises(CollectibleNftError, match="forbidden commercial field"):
        load_devnet_proofs(top)

    inner = tmp_path / "inner.json"
    inner.write_text(json.dumps({"transactions": [_proof(**{key: 1})]}), encoding="utf-8")
    with pytest.raises(CollectibleNftError, match="forbidden commercial field"):
        load_devnet_proofs(inner)

    clean = tmp_path / "clean.json"
    clean.write_text(json.dumps({"transactions": [_proof()]}), encoding="utf-8")
    assert len(load_devnet_proofs(clean)) == 1


def test_non_commercial_fields_still_accepted() -> None:
    draft = _draft(metadata_extra={"edition": 1, "series": "demo"}, attributes=(("mood", "calm"),))
    assert draft.to_metadata_dict()["extra"]["edition"] == 1


# ---------------------------------------------------------------------------
# Should-Fix #4: Tier-1 lore isolation on caller-supplied text
# ---------------------------------------------------------------------------


def test_canonical_lore_terms_are_available_from_hygiene() -> None:
    assert LORE_A.lower() in TIER1_PRIVATE_LORE_TERMS
    assert any(LORE_B.lower().startswith(term) for term in TIER1_PRIVATE_LORE_TERMS)


@pytest.mark.parametrize(
    "lore", [LORE_A + " official drop", LORE_B + " hero", LORE_B.replace(" ", "_")]
)
def test_collectible_draft_and_proof_reject_private_lore(lore: str) -> None:
    with pytest.raises(CollectibleNftError, match="private lore"):
        _draft(name=lore)
    with pytest.raises(CollectibleNftError, match="private lore"):
        _draft(studio_label=lore)
    with pytest.raises(CollectibleNftError, match="private lore"):
        _draft(description=lore)
    with pytest.raises(CollectibleNftError, match="private lore"):
        _draft(metadata_extra={"nested": {"note": lore}})
    with pytest.raises(CollectibleNftError, match="private lore"):
        validate_devnet_proof(_proof(name=lore))


@pytest.mark.parametrize("lore", [LORE_A + " official", LORE_B + " hero"])
def test_landing_demo_config_rejects_private_lore(lore: str) -> None:
    for field_name in ("studio_label", "title", "description"):
        with pytest.raises(LandingPageError, match="private lore"):
            LandingPageConfig(**{field_name: lore})
    with pytest.raises(LandingPageError, match="private lore"):
        LandingPageConfig(hub_links=HubLinks(x_url="https://example.com/" + lore.replace(" ", "-")))


def test_landing_studio_mode_keeps_default_branding() -> None:
    cfg = LandingPageConfig(demo_mode=False)
    assert LORE_A.lower() in cfg.studio_label.lower()


@pytest.mark.parametrize("lore", [LORE_A + " lore", LORE_B + " lore"])
def test_landing_demo_render_rejects_lore_in_caller_payloads(lore: str) -> None:
    cfg = LandingPageConfig()
    with pytest.raises(LandingPageError, match="private lore"):
        render_landing_page_html(cfg, pipeline_demo={"kling_handoff_spec": {"label": lore}})
    with pytest.raises(LandingPageError, match="private lore"):
        render_landing_page_html(
            cfg,
            catalog={
                "drops": [
                    {"drop_id": "d1", "cleared": True, "status": "cleared", "title": lore}
                ]
            },
        )


def test_landing_demo_export_with_lore_proof_name_is_impossible(tmp_path: Path) -> None:
    with pytest.raises(CollectibleNftError, match="private lore"):
        validate_devnet_proof(_proof(name=LORE_A + " " + LORE_B + " lore"))
    summary = export_static_site(tmp_path / "site", config=LandingPageConfig())
    assert summary["hygiene_passed"] is True
    index = (tmp_path / "site" / "index.html").read_text(encoding="utf-8").lower()
    assert LORE_A.lower() not in index
    assert LORE_B.split(" ")[0].lower() not in index


def test_kling_demo_rejects_private_lore_in_base_url() -> None:
    with pytest.raises(KlingDemoError, match="private lore"):
        build_kling_pipeline_demo_v1(base_url="https://example.com/" + LORE_A.lower())


# ---------------------------------------------------------------------------
# Should-Fix #5: exported surfaces + private local paths
# ---------------------------------------------------------------------------


def test_index_html_and_feed_xml_are_exported_surfaces() -> None:
    assert "index.html" in EXPORTED_SURFACE_FILENAMES
    assert "feed.xml" in EXPORTED_SURFACE_FILENAMES


@pytest.mark.parametrize("filename", ["index.html", "feed.xml"])
@pytest.mark.parametrize("prefix", ["/workspace/", "/home/box/"])
def test_hygiene_flags_private_paths_in_index_and_feed(
    tmp_path: Path, filename: str, prefix: str
) -> None:
    root = tmp_path / "site"
    root.mkdir()
    (root / filename).write_text(f"<h3>{prefix}secret/path</h3>\n", encoding="utf-8")
    report = run_hygiene_audit(root)
    assert report.passed is False
    assert any(v.code == "SECRET_LEAK" and "box path" in v.message for v in report.violations)


@pytest.mark.parametrize("prefix", ["/workspace/", "/home/box/"])
def test_collectible_rejects_private_local_paths_in_draft_and_proof_text(prefix: str) -> None:
    with pytest.raises(CollectibleNftError, match="private local"):
        _draft(description=prefix + "secret/path")
    with pytest.raises(CollectibleNftError, match="private local"):
        _draft(metadata_extra={"note": prefix + "secret"})
    with pytest.raises(CollectibleNftError, match="private local"):
        validate_devnet_proof(_proof(name=prefix + "secret/path"))


def test_landing_demo_rejects_private_local_paths_in_caller_text() -> None:
    with pytest.raises(LandingPageError, match="private local"):
        LandingPageConfig(title="Demo /workspace/secret")


# ---------------------------------------------------------------------------
# Should-Fix #6: strict kling base_url validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://user:pass@example.com",
        "https://user:pass@example.com",
        "https://example.com?x=1",
        "https://example.com#f",
        "https://example.com:99999",
        "https://example.com:abc",
        "https://[::1",
        "https://example.com/" + BASE58_KEY,
        "https://example.com\\path",
        "http://example.com",
        "http://localhost:8080",
        "http://127.0.0.1:3847",
        "https://example.com/\u200b",
        "https://exa mple.com",
    ],
)
def test_kling_base_url_strict_https_validation(bad_url: str) -> None:
    with pytest.raises(KlingDemoError):
        build_kling_pipeline_demo_v1(base_url=bad_url)


@pytest.mark.parametrize("good_url", ["https://example.com", "https://example.com/", "https://demo.example.com:8443/hub"])
def test_kling_base_url_accepts_clean_https(good_url: str) -> None:
    payload = build_kling_pipeline_demo_v1(base_url=good_url)
    assert payload["endpoint"].startswith("https://")
    assert payload["endpoint"].endswith("/v1/pipeline-demo")


# ---------------------------------------------------------------------------
# Nit #1: hardlink rejection + atomic write
# ---------------------------------------------------------------------------


def test_package_collectible_draft_refuses_hardlinked_target(tmp_path: Path) -> None:
    draft = build_example_studio_collectible_draft(
        approvals=CollectibleApprovals(True, True, True, True, True, True)
    )
    out = tmp_path / "pkg"
    out.mkdir()
    victim = tmp_path / "victim.json"
    victim.write_text("original", encoding="utf-8")
    os.link(victim, out / f"{draft.draft_id}.collectible-draft.json")
    with pytest.raises(CollectibleNftError, match="hardlink"):
        package_collectible_draft(draft, out)
    assert victim.read_text(encoding="utf-8") == "original"


def test_package_collectible_draft_atomic_rewrite_leaves_no_temp_files(tmp_path: Path) -> None:
    draft = build_example_studio_collectible_draft(
        approvals=CollectibleApprovals(True, True, True, True, True, True)
    )
    out = tmp_path / "pkg"
    first = package_collectible_draft(draft, out)
    second = package_collectible_draft(draft, out)
    assert first["package_sha256"] == second["package_sha256"]
    assert sorted(p.name for p in out.iterdir()) == [f"{draft.draft_id}.collectible-draft.json"]
    assert (out / f"{draft.draft_id}.collectible-draft.json").stat().st_nlink == 1


# ---------------------------------------------------------------------------
# Nit #3: cash checkout URL hardening
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com/\u200bpay",
        "https://example.com/pay\u202e",
        "https://example.com/pay\u2066",
        "https://example.com/pay\ufeff",
        "https://example.com/pay?k=" + "xmsk" + "%5F" + "abc",
        "https://example.com/pay?k=" + "xmsk" + "_",
        "https://exa\\mple.com/pay",
        "https://example.com\\pay",
        "https://example.com:abc/pay",
        "https://example.com:99999/pay",
        "https://[::1",
    ],
)
def test_cash_checkout_url_hardening_rejects_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(CashTipError):
        CashTipConfig(verified_checkout_url=bad_url)


def test_cash_checkout_url_is_stored_stripped_and_served_stripped() -> None:
    approvals = CashTipApprovals(mamori_approved=True, kotoha_approved=True, leo_approved=True)
    cfg = CashTipConfig(
        enabled=True,
        verified_checkout_url="  https://example.com/checkout/demo  ",
        approvals=approvals,
    )
    assert cfg.verified_checkout_url == "https://example.com/checkout/demo"
    assert build_cash_tip_widget_data(cfg)["checkout_url"] == "https://example.com/checkout/demo"
