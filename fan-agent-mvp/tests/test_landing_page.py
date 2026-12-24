"""Tests for the hybrid headless landing page and $0 static site exporter (Wave B)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from fan_agent_mvp.cli import EXIT_OK, main
from fan_agent_mvp.landing_page import (
    HubLinks,
    LandingPageConfig,
    LandingPageError,
    export_static_site,
    render_landing_page_html,
)
from fan_agent_mvp.schemas import BetaTippingConfig

RECIPIENT = "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin"


def _approved_tipping() -> BetaTippingConfig:
    return BetaTippingConfig(
        enabled=True,
        public_recipient_address=RECIPIENT,
        sns_name="exampletip",
        mamori_approved=True,
        kotoha_approved=True,
        leo_approved=True,
        public_hosting_approved=True,
    )


# -- URL & config validation ------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/x",
        "javascript:alert(1)",
        "data:text/html,<svg>",
        "ftp://example.com/x",
        "https://example.com/with space",
        "https://example.com/line\nbreak",
        "https://example.com/cr\rbreak",
        "https://user:pass@example.com/x",
        "https://",
        "",
        123,
    ],
)
def test_hub_links_reject_unsafe_urls(bad_url: Any) -> None:
    with pytest.raises(LandingPageError):
        HubLinks(x_url=bad_url)


def test_config_defaults_are_lore_free_demo_mode() -> None:
    cfg = LandingPageConfig()
    assert cfg.demo_mode is True
    assert cfg.studio_label == "Example Studio"
    assert cfg.tipping_enabled is False
    assert "30tics" not in cfg.title.lower()
    assert "30tics" not in cfg.description.lower()


def test_demo_mode_rejects_studio_branding() -> None:
    with pytest.raises(LandingPageError, match="private lore terms"):
        LandingPageConfig(demo_mode=True, studio_label="the 30Tics team")


def test_studio_mode_defaults_to_30tics_team() -> None:
    cfg = LandingPageConfig(demo_mode=False)
    assert cfg.studio_label == "the 30Tics team"
    assert cfg.tipping_enabled is False


# -- HTML rendering ---------------------------------------------------------


def test_render_demo_landing_page_has_og_discovery_hubs_and_no_tipping() -> None:
    cfg = LandingPageConfig(
        demo_mode=True,
        base_url="https://demo.example.com",
        hub_links=HubLinks(
            x_url="https://x.example.com/demo",
            youtube_url="https://youtube.example.com/demo",
            discord_url="https://discord.example.com/demo",
            og_image_url="https://demo.example.com/preview.png",
        ),
    )
    doc = render_landing_page_html(cfg)
    assert doc.startswith("<!DOCTYPE html>")
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in doc
    assert '<meta property="og:title"' in doc
    assert '<meta property="og:description"' in doc
    assert '<meta property="og:type" content="website">' in doc
    assert '<meta property="og:url" content="https://demo.example.com">' in doc
    assert '<meta property="og:image" content="https://demo.example.com/preview.png">' in doc
    assert '<meta name="twitter:card" content="summary_large_image">' in doc
    assert '<meta name="twitter:title"' in doc
    assert '<meta name="twitter:image" content="https://demo.example.com/preview.png">' in doc
    assert "<script" not in doc.lower()
    assert "fonts.googleapis.com" not in doc
    assert "Example Studio" in doc
    assert "30Tics" not in doc
    assert "example-001" in doc
    for endpoint in (
        "/llms.txt",
        "/openapi.json",
        "/mcp-manifest.json",
        "/v1/catalog",
        "/feed.xml",
        "/agent-brief.json",
    ):
        assert f'href="{endpoint}"' in doc
    assert 'rel="noopener noreferrer"' in doc
    assert "solana-tipping" not in doc
    assert "solana:" not in doc
    assert RECIPIENT not in doc


def test_render_escapes_xss_in_title_description_and_drops() -> None:
    cfg = LandingPageConfig(
        demo_mode=True,
        title='Demo <script>alert(1)</script> "Quoted"',
        description="Safe & <img src=x onerror=alert(1)>",
    )
    custom_catalog = {
        "drops": [
            {
                "drop_id": "drop-safe",
                "title": "<b>Drop</b> & 'quotes'",
                "body_preview": "<script>evil()</script>",
                "status": "cleared",
                "cleared": True,
                "sha256": "a" * 64,
                "ai_disclosure": True,
            },
            {
                "drop_id": "drop-pending",
                "title": "MUST NOT APPEAR",
                "body_preview": "pending",
                "status": "pending",
                "cleared": False,
            },
        ]
    }
    doc = render_landing_page_html(cfg, catalog=custom_catalog)
    assert "<script>" not in doc
    assert "<img src=x" not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
    assert "&quot;Quoted&quot;" in doc
    assert "MUST NOT APPEAR" not in doc
    assert "drop-safe" in doc


def test_render_studio_footer_includes_ai_and_voluntary_tip_disclosure() -> None:
    cfg = LandingPageConfig(demo_mode=False, base_url="https://hub.example.com")
    doc = render_landing_page_html(cfg)
    assert "the 30Tics team" in doc
    assert "AI-assisted creation disclosure" in doc
    assert "voluntary and receive-only" in doc


def test_tipping_widget_fail_closed_without_all_three_approvals() -> None:
    cfg = LandingPageConfig(demo_mode=False, tipping_enabled=True)
    tip = _approved_tipping()
    # Missing any single approval in the explicit approvals map hides the widget.
    for missing in ("mamori_approved", "kotoha_approved", "leo_approved"):
        approvals = {
            "mamori_approved": True,
            "kotoha_approved": True,
            "leo_approved": True,
            missing: False,
        }
        doc = render_landing_page_html(cfg, tip_config=tip, approvals=approvals)
        assert "solana-tipping" not in doc
        assert RECIPIENT not in doc
    # Missing tip_config also hides the widget.
    assert "solana-tipping" not in render_landing_page_html(cfg, tip_config=None)


def test_tipping_widget_renders_only_when_enabled_and_all_approved() -> None:
    cfg = LandingPageConfig(demo_mode=False, tipping_enabled=True)
    tip = _approved_tipping()
    approvals = {
        "mamori_approved": True,
        "kotoha_approved": True,
        "leo_approved": True,
    }
    doc = render_landing_page_html(cfg, tip_config=tip, approvals=approvals)
    assert 'id="solana-tipping"' in doc
    assert RECIPIENT in doc
    assert f"solana:{RECIPIENT}" in doc
    assert "No private keys" in doc
    assert "no wallet drain" in doc


# -- Static site export & hygiene gate --------------------------------------


def test_export_static_site_demo_bundle_passes_hygiene(tmp_path: Path) -> None:
    out_dir = tmp_path / "static-site"
    summary = export_static_site(out_dir)
    assert summary["hygiene_passed"] is True
    assert summary["demo_mode"] is True
    assert summary["tipping_enabled"] is False
    assert summary["drop_count"] == 3
    expected = {
        "index.html",
        "llms.txt",
        "openapi.json",
        "mcp-manifest.json",
        "agent-brief.json",
        "v1/catalog.json",
        "v1/cards.json",
        "feed.xml",
        "v1/drops/example-001.json",
        "v1/drops/example-002.json",
        "v1/drops/example-003.json",
    }
    assert expected.issubset(set(summary["files_written"]))
    for rel in expected:
        assert (out_dir / rel).is_file()
    catalog_data = json.loads((out_dir / "v1/catalog.json").read_text(encoding="utf-8"))
    assert catalog_data["drops_count"] == 3
    assert "<?xml" in (out_dir / "feed.xml").read_text(encoding="utf-8")


@pytest.mark.parametrize("bad_name", ["build", "dist", "out", "coverage", "target"])
def test_export_static_site_refuses_forbidden_ephemeral_dirs(
    tmp_path: Path, bad_name: str
) -> None:
    with pytest.raises(LandingPageError, match="invalid output_dir"):
        export_static_site(tmp_path / bad_name)


def test_export_static_site_refuses_symlink_output_dir(tmp_path: Path) -> None:
    real = tmp_path / "real-site"
    real.mkdir()
    link = tmp_path / "linked-site"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(LandingPageError, match="invalid output_dir"):
        export_static_site(link)


def test_export_static_site_fails_closed_on_hygiene_violation(tmp_path: Path) -> None:
    out_dir = tmp_path / "dirty-site"
    out_dir.mkdir()
    # Plant a synthetic secret-like API key before export so hygiene gate must fail closed.
    fake_key = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    (out_dir / "leaked.txt").write_text(f"token={fake_key}\n", encoding="utf-8")
    with pytest.raises(LandingPageError, match="hygiene gate failed"):
        export_static_site(out_dir)


# -- CLI build-site E2E -----------------------------------------------------


def test_cli_build_site_demo_and_studio_e2e(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo_out = tmp_path / "site-demo"
    code = main(
        [
            "build-site",
            "--output",
            str(demo_out),
            "--demo",
            "--base-url",
            "https://demo.example.com",
            "--json",
        ]
    )
    assert code == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["command"] == "build-site"
    assert payload["hygiene_passed"] is True
    assert payload["demo_mode"] is True
    assert (demo_out / "index.html").is_file()

    ws = tmp_path / "ws"
    ws.mkdir()
    studio_out = tmp_path / "site-studio"
    code2 = main(
        [
            "build-site",
            "--output",
            str(studio_out),
            "--studio",
            "--workspace",
            str(ws),
            "--json",
        ]
    )
    assert code2 == EXIT_OK
    payload2 = json.loads(capsys.readouterr().out)
    assert payload2["ok"] is True
    assert payload2["demo_mode"] is False
    assert payload2["hygiene_passed"] is True

    bad_code = main(["build-site", "--output", str(tmp_path / "dist"), "--json"])
    assert bad_code != EXIT_OK


# -- Wave B Pass 1 fixes ----------------------------------------------------

_EXPORTED_FILES = (
    "index.html",
    "llms.txt",
    "openapi.json",
    "mcp-manifest.json",
    "agent-brief.json",
    "v1/catalog.json",
    "v1/cards.json",
    "feed.xml",
)


def _fake_secret() -> str:
    return "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"


def test_export_hygiene_failure_on_existing_dirty_output_writes_nothing(tmp_path: Path) -> None:
    out_dir = tmp_path / "dirty-site"
    out_dir.mkdir()
    (out_dir / "leaked.txt").write_text(f"token={_fake_secret()}\n", encoding="utf-8")
    before = sorted(p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*"))
    with pytest.raises(LandingPageError, match="hygiene gate failed"):
        export_static_site(out_dir)
    after = sorted(p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*"))
    assert after == before == ["leaked.txt"]
    for rel in _EXPORTED_FILES:
        assert not (out_dir / rel).exists()


def test_export_hygiene_failure_on_staged_content_leaves_output_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    import fan_agent_mvp.landing_page as lp

    real_llms = lp.build_llms_txt

    def dirty_llms(*args: Any, **kwargs: Any) -> str:
        return real_llms(*args, **kwargs) + f"\ntoken={_fake_secret()}\n"

    monkeypatch.setattr(lp, "build_llms_txt", dirty_llms)

    fresh = tmp_path / "fresh-site"
    with pytest.raises(LandingPageError, match="hygiene gate failed on staged export"):
        export_static_site(fresh)
    assert not fresh.exists()

    existing = tmp_path / "existing-site"
    existing.mkdir()
    (existing / "keep.txt").write_text("keep me\n", encoding="utf-8")
    with pytest.raises(LandingPageError, match="hygiene gate failed on staged export"):
        export_static_site(existing)
    assert sorted(p.name for p in existing.iterdir()) == ["keep.txt"]
    for rel in _EXPORTED_FILES:
        assert not (existing / rel).exists()

    assert list(Path(tempfile.gettempdir()).glob("fan-site-stage-*")) == []


def test_export_static_index_internal_links_resolve_to_files(tmp_path: Path) -> None:
    import re
    from html.parser import HTMLParser

    class _Links(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.hrefs: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            for name, value in attrs:
                if name == "href" and value is not None:
                    self.hrefs.append(value)

    out_dir = tmp_path / "static-site"
    export_static_site(out_dir)
    doc = (out_dir / "index.html").read_text(encoding="utf-8")
    parser = _Links()
    parser.feed(doc)
    internal = [h for h in parser.hrefs if h.startswith("/")]
    assert internal
    assert "/v1/catalog.json" in internal
    assert "/v1/catalog" not in internal
    assert any(re.fullmatch(r"/v1/drops/[A-Za-z0-9._-]+\.json", h) for h in internal)
    for href in internal:
        target = out_dir / href.lstrip("/")
        assert target.is_file(), f"broken static link: {href}"

    live = render_landing_page_html(LandingPageConfig())
    assert 'href="/v1/catalog"' in live
    assert 'href="/v1/drops/example-001"' in live
    static_doc = render_landing_page_html(LandingPageConfig(), static_export=True)
    assert 'href="/v1/catalog.json"' in static_doc
    assert 'href="/v1/drops/example-001.json"' in static_doc
    with pytest.raises(LandingPageError):
        render_landing_page_html(LandingPageConfig(), static_export=cast(bool, 1))


@pytest.mark.parametrize(
    "bad_id",
    ["../evil?x=1", "..", "a..b", "/abs", "a/b", "a b", "", 123, None, ["x"], "a\x00"],
)
def test_render_rejects_unsafe_drop_id_in_direct_catalog(bad_id: Any) -> None:
    catalog = {
        "drops": [
            {"drop_id": bad_id, "title": "Bad", "status": "cleared", "cleared": True},
        ]
    }
    if bad_id == "":
        doc = render_landing_page_html(LandingPageConfig(), catalog=catalog)
        assert "/v1/drops/" not in doc
        return
    with pytest.raises(LandingPageError, match="unsafe drop_id"):
        render_landing_page_html(LandingPageConfig(), catalog=catalog)


def test_write_text_safe_refuses_paths_outside_root(tmp_path: Path) -> None:
    import fan_agent_mvp.landing_page as lp

    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "outside").mkdir()
    (root / "v1").symlink_to(tmp_path / "outside", target_is_directory=True)
    with pytest.raises(LandingPageError):
        lp._write_text_safe(root, "v1/x.json", "{}")
    assert not (tmp_path / "outside" / "x.json").exists()
    with pytest.raises(LandingPageError):
        lp._write_text_safe(root, "../escape.txt", "x")
    assert not (tmp_path / "escape.txt").exists()
    assert lp._write_text_safe(root, "ok/inside.txt", "x") == "ok/inside.txt"


# -- Devnet proofs, cash tipping slot, and Kling AI + animepipe demo --------


def _sample_devnet_proofs() -> list[Any]:
    from fan_agent_mvp.collectible_nft import DevnetCollectibleProof

    proofs = []
    for idx in (1, 2, 3):
        sig = str(idx) * 88
        proofs.append(
            DevnetCollectibleProof(
                name=f"Example Studio Collectible Proof #{idx}",
                mint_or_asset_address=RECIPIENT,
                signature=sig,
                explorer_url=f"https://explorer.solana.com/tx/{sig}?cluster=devnet",
            )
        )
    return proofs


def test_landing_page_renders_devnet_proofs_and_escapes_html() -> None:
    from fan_agent_mvp.collectible_nft import DevnetCollectibleProof

    sig = "7" * 88
    proofs = [
        *_sample_devnet_proofs(),
        DevnetCollectibleProof(
            name="Example <script>alert(1)</script> Collectible",
            mint_or_asset_address=RECIPIENT,
            signature=sig,
            explorer_url=f"https://explorer.solana.com/tx/{sig}?cluster=devnet",
        ),
    ]
    doc = render_landing_page_html(LandingPageConfig(), devnet_proofs=proofs)
    assert 'id="devnet-collectibles"' in doc
    assert "$0 Devnet" in doc
    assert "Example Studio Collectible Proof #1" in doc
    assert f"https://explorer.solana.com/tx/{'1' * 88}?cluster=devnet" in doc
    assert "<script>alert(1)</script>" not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc


def test_landing_page_rejects_invalid_devnet_proof_fail_closed() -> None:
    bad_proof = {
        "name": "Mainnet Leak",
        "mint_or_asset_address": RECIPIENT,
        "signature": "8" * 88,
        "explorer_url": f"https://explorer.solana.com/tx/{'8' * 88}?cluster=mainnet-beta",
        "network": "solana-mainnet",
        "err": None,
    }
    with pytest.raises(LandingPageError, match="invalid devnet proof"):
        render_landing_page_html(LandingPageConfig(), devnet_proofs=cast(Any, [bad_proof]))


def test_landing_page_cash_tipping_slot_is_hidden_by_default_and_gated() -> None:
    from fan_agent_mvp.cash_tipping import CashTipApprovals, CashTipConfig

    default_doc = render_landing_page_html(LandingPageConfig())
    assert 'id="cash-tipping"' not in default_doc

    disabled_doc = render_landing_page_html(
        LandingPageConfig(),
        cash_tip_config=CashTipConfig(enabled=False),
    )
    assert 'id="cash-tipping"' not in disabled_doc

    unapproved_doc = render_landing_page_html(
        LandingPageConfig(),
        cash_tip_config=CashTipConfig(
            enabled=True,
            verified_checkout_url="https://example.com/pay/example-studio",
            approvals=CashTipApprovals(
                mamori_approved=True, kotoha_approved=True, leo_approved=False
            ),
        ),
    )
    assert 'id="cash-tipping"' not in unapproved_doc

    approved_doc = render_landing_page_html(
        LandingPageConfig(),
        cash_tip_config=CashTipConfig(
            enabled=True,
            provider_label="X Money Hosted Tip",
            verified_checkout_url="https://example.com/pay/example-studio",
            approvals=CashTipApprovals(
                mamori_approved=True, kotoha_approved=True, leo_approved=True
            ),
        ),
    )
    assert 'id="cash-tipping"' in approved_doc
    assert "https://example.com/pay/example-studio" in approved_doc


def test_landing_page_renders_kling_pipeline_demo_and_exports_static_json(
    tmp_path: Path,
) -> None:
    live_doc = render_landing_page_html(LandingPageConfig())
    assert 'id="kling-pipeline-demo"' in live_doc
    for mode in ("ref_image", "start_end_frame", "video_to_video", "motion_control"):
        assert mode in live_doc
    assert "4-Rung Fallback Ladder" in live_doc
    assert "14 deterministic animepipe QA modules" in live_doc
    assert "awaiting_owner_kling_clip" in live_doc
    assert 'href="/v1/pipeline-demo"' in live_doc

    out_dir = tmp_path / "poc-site"
    summary = export_static_site(out_dir, devnet_proofs=_sample_devnet_proofs())
    assert "v1/pipeline-demo.json" in summary["files_written"]
    assert summary["devnet_proof_count"] == 3
    assert summary["cash_tipping_enabled"] is False
    demo_data = json.loads((out_dir / "v1/pipeline-demo.json").read_text(encoding="utf-8"))
    assert demo_data["kling_handoff_spec"]["qa_module_count"] == 14
    assert demo_data["live_clip_slot"]["status"] == "awaiting_owner_kling_clip"
    static_html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert 'href="/v1/pipeline-demo.json"' in static_html


def _default_proof_urls() -> list[str]:
    from fan_agent_mvp.collectible_nft import default_example_studio_devnet_proofs

    return [p.explorer_url for p in default_example_studio_devnet_proofs()]


def test_default_demo_landing_page_shows_three_verified_devnet_proofs() -> None:
    doc = render_landing_page_html(LandingPageConfig())
    assert 'id="devnet-collectibles"' in doc
    for idx, url in enumerate(_default_proof_urls(), start=1):
        assert f'href="{url}"' in doc
        assert f"Example Studio Collectible #{idx}" in doc
    assert doc.count("$0 Devnet") == 3
    assert "30tics" not in doc.lower()
    assert "hikari" not in doc.lower()


def test_explicit_empty_devnet_proofs_omit_section_even_in_demo_mode() -> None:
    doc = render_landing_page_html(LandingPageConfig(), devnet_proofs=())
    assert 'id="devnet-collectibles"' not in doc
    for url in _default_proof_urls():
        assert url not in doc


def test_studio_mode_does_not_default_to_example_studio_devnet_proofs() -> None:
    doc = render_landing_page_html(LandingPageConfig(demo_mode=False))
    assert 'id="devnet-collectibles"' not in doc


def test_default_static_export_includes_three_devnet_links_and_passes_hygiene(
    tmp_path: Path,
) -> None:
    from fan_agent_mvp.hygiene import run_hygiene_audit

    out_dir = tmp_path / "default-poc-site"
    summary = export_static_site(out_dir)
    assert summary["devnet_proof_count"] == 3
    assert summary["hygiene_passed"] is True
    index = (out_dir / "index.html").read_text(encoding="utf-8")
    for url in _default_proof_urls():
        assert f'href="{url}"' in index
    report = run_hygiene_audit(out_dir)
    assert report.passed is True
    assert report.violations == ()

    empty_dir = tmp_path / "empty-proofs-site"
    empty_summary = export_static_site(empty_dir, devnet_proofs=())
    assert empty_summary["devnet_proof_count"] == 0
    assert 'id="devnet-collectibles"' not in (empty_dir / "index.html").read_text(encoding="utf-8")
