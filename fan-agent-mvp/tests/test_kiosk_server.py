"""Tests for the read-only localhost Demo Kiosk server (Slice 15)."""

from __future__ import annotations

import dataclasses
import http.client
import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from fan_agent_mvp.bot_surfaces import build_mcp_manifest, export_bot_surfaces
from fan_agent_mvp.config import FanAgentConfig
from fan_agent_mvp.kiosk_server import (
    BANNER,
    STATIC_SURFACES,
    TIPPING_HIDDEN_PAYLOAD,
    KioskServerError,
    create_kiosk_server,
    tipping_is_visible,
)
from fan_agent_mvp.schemas import BetaTippingConfig
from fan_agent_mvp.solana_tipping import build_kiosk_tipping_payload

RECIPIENT = "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin"
APPROVALS = ("mamori_approved", "kotoha_approved", "leo_approved", "public_hosting_approved")


@contextmanager
def running(server: Any) -> Iterator[Any]:
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.daemon = True
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(
    server: Any, method: str, path: str, body: bytes | None = None
) -> tuple[int, dict[str, str], bytes]:
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request(method, path, body=body)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def get_json(server: Any, path: str) -> tuple[int, dict[str, str], Any]:
    status, headers, data = request(server, "GET", path)
    return status, headers, json.loads(data.decode("utf-8"))


@pytest.fixture
def config(tmp_path: Path) -> FanAgentConfig:
    root = tmp_path / "workspace"
    root.mkdir()
    return FanAgentConfig(workspace_root=root)


@pytest.fixture
def server(config: FanAgentConfig) -> Iterator[Any]:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True)
    with running(srv) as s:
        yield s


def approved_tipping(**overrides: Any) -> BetaTippingConfig:
    data: dict[str, Any] = {
        "enabled": True,
        "public_recipient_address": RECIPIENT,
        "sns_name": "30tics",
        **{name: True for name in APPROVALS},
    }
    data.update(overrides)
    return BetaTippingConfig(**data)


def visible_config(config: FanAgentConfig) -> FanAgentConfig:
    return dataclasses.replace(config, beta_tipping_visible=True)


def assert_security_headers(headers: dict[str, str]) -> None:
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["cache-control"] == "no-store"


# -- bind safety ------------------------------------------------------------


def test_server_binds_ephemeral_loopback(server: Any) -> None:
    host, port = server.server_address[:2]
    assert host == "127.0.0.1"
    assert port > 0


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "", "::"])
def test_non_loopback_host_refused(config: FanAgentConfig, host: str) -> None:
    tampered = dataclasses.replace(config)
    object.__setattr__(tampered, "kiosk_host", host)
    with pytest.raises(KioskServerError):
        create_kiosk_server(tampered)
    with pytest.raises(KioskServerError):
        create_kiosk_server(tampered, port=0, allow_ephemeral_port=True)


def test_port_zero_requires_test_helper_flag(config: FanAgentConfig) -> None:
    with pytest.raises(KioskServerError, match="allow_ephemeral_port"):
        create_kiosk_server(config, port=0)


@pytest.mark.parametrize("port", [80, 65536, -1, True, "3847"])
def test_invalid_ports_refused(config: FanAgentConfig, port: Any) -> None:
    with pytest.raises(KioskServerError):
        create_kiosk_server(config, port=port, allow_ephemeral_port=True)


def test_default_port_is_config_port(config: FanAgentConfig) -> None:
    try:
        srv = create_kiosk_server(config)
    except KioskServerError:
        pytest.skip("default port 3847 already in use on this box")
    try:
        assert srv.server_address[1] == 3847
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


def test_bad_inputs_refused(config: FanAgentConfig) -> None:
    with pytest.raises(KioskServerError):
        create_kiosk_server("nope")
    with pytest.raises(KioskServerError):
        create_kiosk_server(config, tipping_config={"enabled": True})
    with pytest.raises(KioskServerError):
        create_kiosk_server(config, port=0, allow_ephemeral_port="yes")


def test_error_is_runtime_error() -> None:
    assert issubclass(KioskServerError, RuntimeError)


# -- index page -------------------------------------------------------------


def test_index_page(server: Any) -> None:
    status, headers, data = request(server, "GET", "/")
    body = data.decode("utf-8")
    assert status == 200
    assert headers["content-type"].startswith("text/html")
    assert_security_headers(headers)
    assert BANNER in body
    assert body.startswith("<!DOCTYPE html>")
    for href in (*STATIC_SURFACES, "/api/drops", "/api/health"):
        assert f'href="{href}"' in body
    assert "beta-tipping" not in body
    assert RECIPIENT not in body
    assert "http://" not in body and "https://" not in body


def test_index_shows_local_drops_escaped(config: FanAgentConfig) -> None:
    drop = config.drafts_dir / "drop-001"
    drop.mkdir(parents=True)
    (drop / "x_draft.json").write_text("{}", encoding="utf-8")
    with running(create_kiosk_server(config, port=0, allow_ephemeral_port=True)) as srv:
        _, _, data = request(srv, "GET", "/")
    body = data.decode("utf-8")
    assert "drop-001" in body
    assert "drop-001/x_draft.json" in body


# -- health -----------------------------------------------------------------


def test_health(server: Any) -> None:
    status, headers, payload = get_json(server, "/api/health")
    assert status == 200
    assert headers["content-type"] == "application/json; charset=utf-8"
    assert_security_headers(headers)
    assert payload == {
        "status": "ok",
        "mode": "localhost_preview_only",
        "auto_post": False,
        "allow_paid": False,
        "tipping_visible": False,
    }


# -- drops ------------------------------------------------------------------


def test_drops_empty_when_no_drafts_dir(server: Any) -> None:
    status, headers, payload = get_json(server, "/api/drops")
    assert status == 200
    assert_security_headers(headers)
    assert payload == {"drops": [], "count": 0}


def test_drops_lists_grouped_drafts(config: FanAgentConfig) -> None:
    for drop_id, channel in (("drop-b", "x"), ("drop-a", "discord")):
        d = config.drafts_dir / drop_id
        d.mkdir(parents=True)
        (d / f"{channel}_draft.json").write_text("{}", encoding="utf-8")
        (d / f"{channel}_draft.md").write_text("# draft", encoding="utf-8")
    (config.drafts_dir / ".hidden").write_text("x", encoding="utf-8")
    with running(create_kiosk_server(config, port=0, allow_ephemeral_port=True)) as srv:
        status, _, payload = get_json(srv, "/api/drops")
    assert status == 200
    assert payload["count"] == 2
    assert [d["drop_id"] for d in payload["drops"]] == ["drop-a", "drop-b"]
    assert payload["drops"][0]["files"] == [
        "drop-a/discord_draft.json",
        "drop-a/discord_draft.md",
    ]


def test_drops_never_lists_outside_workspace(config: FanAgentConfig, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside", encoding="utf-8")
    config.drafts_dir.mkdir(parents=True)
    (config.drafts_dir / "link").symlink_to(outside, target_is_directory=True)
    (config.drafts_dir / "leak.txt").symlink_to(outside / "secret.txt")
    with running(create_kiosk_server(config, port=0, allow_ephemeral_port=True)) as srv:
        _, _, payload = get_json(srv, "/api/drops")
    assert payload == {"drops": [], "count": 0}

    external_cfg = dataclasses.replace(config)
    object.__setattr__(external_cfg, "drafts_dir", outside)
    with running(create_kiosk_server(external_cfg, port=0, allow_ephemeral_port=True)) as srv:
        _, _, payload = get_json(srv, "/api/drops")
    assert payload == {"drops": [], "count": 0}


# -- tipping ----------------------------------------------------------------


def test_tipping_hidden_by_default(server: Any) -> None:
    status, headers, payload = get_json(server, "/api/tipping")
    assert status == 403
    assert_security_headers(headers)
    assert payload == TIPPING_HIDDEN_PAYLOAD
    assert payload["reason"] == "Requires Mamori + Kotoha + LEO + public_hosting approvals"


def test_tipping_visible_only_with_all_approvals(config: FanAgentConfig) -> None:
    cfg = visible_config(config)
    with running(
        create_kiosk_server(
            cfg, tipping_config=approved_tipping(), port=0, allow_ephemeral_port=True
        )
    ) as srv:
        status, _, payload = get_json(srv, "/api/tipping")
        _, _, health = get_json(srv, "/api/health")
        _, _, index = request(srv, "GET", "/")
    assert status == 200
    assert payload["visible"] is True
    assert payload["network"] == "solana-mainnet"
    assert payload["recipient"] == RECIPIENT
    assert payload["sns_name"] == "30tics"
    assert "disclaimer" in payload
    text = json.dumps(payload).lower()
    assert "no private keys" in text
    assert health["tipping_visible"] is True
    assert b"beta-tipping" in index
    assert RECIPIENT.encode() in index


@pytest.mark.parametrize("missing", APPROVALS)
def test_tipping_hidden_when_any_approval_missing(config: FanAgentConfig, missing: str) -> None:
    # Schema refuses enabled=True without all approvals, so bypass validation to prove
    # the server itself re-checks every flag (defence in depth).
    tipping = approved_tipping()
    object.__setattr__(tipping, missing, False)
    with running(
        create_kiosk_server(
            visible_config(config), tipping_config=tipping, port=0, allow_ephemeral_port=True
        )
    ) as srv:
        status, _, payload = get_json(srv, "/api/tipping")
    assert status == 403
    assert payload == TIPPING_HIDDEN_PAYLOAD


def test_tipping_hidden_when_config_flag_false(config: FanAgentConfig) -> None:
    with running(
        create_kiosk_server(
            config, tipping_config=approved_tipping(), port=0, allow_ephemeral_port=True
        )
    ) as srv:
        status, _, payload = get_json(srv, "/api/tipping")
        _, _, index = request(srv, "GET", "/")
    assert status == 403
    assert payload["visible"] is False
    assert b"beta-tipping" not in index


def test_tipping_hidden_when_disabled_or_missing(config: FanAgentConfig) -> None:
    cfg = visible_config(config)
    for tipping in (None, BetaTippingConfig()):
        with running(
            create_kiosk_server(cfg, tipping_config=tipping, port=0, allow_ephemeral_port=True)
        ) as srv:
            status, _, payload = get_json(srv, "/api/tipping")
        assert status == 403
        assert payload == TIPPING_HIDDEN_PAYLOAD


def test_tipping_hidden_when_enabled_false_but_approved(config: FanAgentConfig) -> None:
    tipping = approved_tipping(enabled=False)
    assert not tipping_is_visible(visible_config(config), tipping)
    with running(
        create_kiosk_server(
            visible_config(config), tipping_config=tipping, port=0, allow_ephemeral_port=True
        )
    ) as srv:
        assert get_json(srv, "/api/tipping")[0] == 403


def test_tipping_hidden_when_recipient_empty(config: FanAgentConfig) -> None:
    tipping = approved_tipping()
    object.__setattr__(tipping, "public_recipient_address", "")
    assert not tipping_is_visible(visible_config(config), tipping)


# -- static surfaces --------------------------------------------------------


@pytest.mark.parametrize(("url", "spec"), sorted(STATIC_SURFACES.items()))
def test_static_surface_served(config: FanAgentConfig, url: str, spec: tuple[str, str]) -> None:
    name, content_type = spec
    config.kiosk_dir.mkdir(parents=True)
    (config.kiosk_dir / name).write_text(f"content of {name}", encoding="utf-8")
    with running(create_kiosk_server(config, port=0, allow_ephemeral_port=True)) as srv:
        status, headers, data = request(srv, "GET", url)
    assert status == 200
    assert headers["content-type"] == content_type
    assert_security_headers(headers)
    assert data.decode("utf-8") == f"content of {name}"


def test_static_content_types_exact() -> None:
    assert STATIC_SURFACES["/llms.txt"][1] == "text/plain; charset=utf-8"
    assert STATIC_SURFACES["/howto_60s.srt"][1] == "text/plain; charset=utf-8"
    for url in ("/openapi.json", "/mcp-manifest.json", "/jsonld.json", "/agent-brief.json"):
        assert STATIC_SURFACES[url][1] == "application/json"
    for url in ("/agent-brief.md", "/QUICKSTART.md", "/HOWTO_60S_SCRIPT.md"):
        assert STATIC_SURFACES[url][1] == "text/markdown; charset=utf-8"


@pytest.mark.parametrize("url", sorted(STATIC_SURFACES))
def test_static_surface_404_when_not_exported(server: Any, url: str) -> None:
    status, headers, payload = get_json(server, url)
    assert status == 404
    assert_security_headers(headers)
    assert payload["status"] == 404


def test_static_surface_symlink_not_served(config: FanAgentConfig, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET", encoding="utf-8")
    config.kiosk_dir.mkdir(parents=True)
    (config.kiosk_dir / "llms.txt").symlink_to(secret)
    with running(create_kiosk_server(config, port=0, allow_ephemeral_port=True)) as srv:
        status, _, data = request(srv, "GET", "/llms.txt")
    assert status == 404
    assert b"SECRET" not in data


def test_unknown_path_404(server: Any) -> None:
    status, _, payload = get_json(server, "/nope")
    assert status == 404
    assert payload["status"] == 404


def test_query_string_ignored(server: Any) -> None:
    assert request(server, "GET", "/api/health?x=1")[0] == 200


# -- methods ----------------------------------------------------------------


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
@pytest.mark.parametrize("path", ["/", "/api/tipping", "/llms.txt"])
def test_non_get_methods_rejected(server: Any, method: str, path: str) -> None:
    status, headers, data = request(server, method, path, body=b"{}" if method != "HEAD" else None)
    assert status == 405
    assert headers["allow"] == "GET"
    assert_security_headers(headers)
    if method != "HEAD":
        assert json.loads(data)["status"] == 405


# -- traversal --------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/../config.py",
        "/../../etc/passwd",
        "/%2e%2e/etc/passwd",
        "/%2E%2E/%2E%2E/etc/passwd",
        "/..%2f..%2fetc/passwd",
        "/%252e%252e/etc/passwd",
        "/llms.txt/../../schemas.py",
        "/kiosk/../fan_agent_mvp/config.py",
        "/.env",
        "/etc/passwd",
        "/..\\windows",
        "/%00",
    ],
)
def test_path_traversal_blocked(server: Any, path: str) -> None:
    status, headers, data = request(server, "GET", path)
    assert status in (400, 404)
    assert_security_headers(headers)
    assert b"root:" not in data


# -- Slice 21 cross-slice integration ---------------------------------------


def test_visible_tipping_includes_solana_pay_uri_qr_and_fallback(config: FanAgentConfig) -> None:
    tipping = approved_tipping()
    with running(
        create_kiosk_server(
            visible_config(config),
            tipping_config=tipping,
            port=0,
            allow_ephemeral_port=True,
        )
    ) as srv:
        status, headers, payload = get_json(srv, "/api/tipping")
    expected = build_kiosk_tipping_payload(tipping)
    assert status == 200
    assert headers["content-type"] == "application/json; charset=utf-8"
    assert payload["visible"] is True
    assert payload["status"] == "beta_visible"
    assert payload["recipient"] == RECIPIENT
    assert payload["solana_pay_uri"].startswith(f"solana:{RECIPIENT}")
    assert payload["solana_pay_uri"] == expected["solana_pay_uri"]
    assert payload["qr_svg"] == expected["qr_svg"]
    assert payload["qr_svg"].lstrip().startswith("<svg")
    assert payload["plain_address_fallback"] == RECIPIENT


def test_hidden_tipping_never_exposes_enriched_fields(server: Any) -> None:
    status, _, payload = get_json(server, "/api/tipping")
    assert status == 403
    assert payload == TIPPING_HIDDEN_PAYLOAD
    for key in ("solana_pay_uri", "qr_svg", "plain_address_fallback", "recipient"):
        assert key not in payload


def test_visible_tipping_fails_closed_on_tampered_invalid_address(
    config: FanAgentConfig,
) -> None:
    tipping = approved_tipping()
    object.__setattr__(tipping, "public_recipient_address", "0x" + "1" * 40)
    with running(
        create_kiosk_server(
            visible_config(config),
            tipping_config=tipping,
            port=0,
            allow_ephemeral_port=True,
        )
    ) as srv:
        status, _, payload = get_json(srv, "/api/tipping")
        _, _, index = request(srv, "GET", "/")
    assert status == 403
    assert payload == TIPPING_HIDDEN_PAYLOAD
    assert b"beta-tipping" not in index


def test_exported_mcp_manifest_is_served_with_200(config: FanAgentConfig) -> None:
    written = export_bot_surfaces(config.kiosk_dir)
    assert written["mcp_manifest"].name == "mcp-manifest.json"
    assert not (config.kiosk_dir / "mcp_manifest.json").exists()
    with running(create_kiosk_server(config, port=0, allow_ephemeral_port=True)) as srv:
        status, headers, data = request(srv, "GET", "/mcp-manifest.json")
    assert status == 200
    assert headers["content-type"] == "application/json"
    assert json.loads(data.decode("utf-8")) == build_mcp_manifest()


def test_symlinked_kiosk_dir_is_refused(config: FanAgentConfig, tmp_path: Path) -> None:
    outside = tmp_path / "outside_kiosk"
    outside.mkdir()
    (outside / "llms.txt").write_text("ESCAPED_SECRET", encoding="utf-8")
    config.kiosk_dir.symlink_to(outside, target_is_directory=True)
    with running(create_kiosk_server(config, port=0, allow_ephemeral_port=True)) as srv:
        status, _, data = request(srv, "GET", "/llms.txt")
    assert status == 404
    assert b"ESCAPED_SECRET" not in data


# -- Wave B: hybrid landing page, /v1/* catalog, ETag/304, /feed.xml, POST /mcp, rate limit --


def _request_with_headers(
    server: Any,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def test_landing_page_served_on_root_when_configured(config: FanAgentConfig) -> None:
    from fan_agent_mvp.landing_page import LandingPageConfig

    landing = LandingPageConfig(demo_mode=True, base_url="https://demo.example.com")
    srv = create_kiosk_server(
        config, port=0, allow_ephemeral_port=True, landing_config=landing, demo_mode=True
    )
    with running(srv) as s:
        status, headers, data = request(s, "GET", "/")
    body = data.decode("utf-8")
    assert status == 200
    assert headers["content-type"] == "text/html; charset=utf-8"
    assert '<meta property="og:title"' in body
    assert 'href="/v1/catalog"' in body
    assert "Example Studio" in body


def test_v1_catalog_cards_drops_provenance_and_etag_304(config: FanAgentConfig) -> None:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True, demo_mode=True)
    with running(srv) as s:
        status, headers, cat = get_json(s, "/v1/catalog")
        assert status == 200
        assert cat["drops_count"] == 3
        etag = headers["etag"]
        assert etag.startswith('"') and etag.endswith('"')

        # If-None-Match exact quoted ETag -> 304 Not Modified
        s304, h304, b304 = _request_with_headers(
            s, "GET", "/v1/catalog", headers={"If-None-Match": etag}
        )
        assert s304 == 304
        assert b304 == b""
        assert h304["etag"] == etag

        # /v1/cards with ETag
        sc, hc, cards = get_json(s, "/v1/cards")
        assert sc == 200
        assert cards["cards_count"] == 3
        assert _request_with_headers(
            s, "GET", "/v1/cards", headers={"If-None-Match": hc["etag"]}
        )[0] == 304

        # /v1/drops/{id}: 200, 304, 404, 400
        drop_id = cat["drops"][0]["drop_id"]
        sd, hd, detail = get_json(s, f"/v1/drops/{drop_id}")
        assert sd == 200
        assert detail["drop"]["drop_id"] == drop_id
        assert _request_with_headers(
            s, "GET", f"/v1/drops/{drop_id}", headers={"If-None-Match": hd["etag"]}
        )[0] == 304
        assert get_json(s, "/v1/drops/does-not-exist")[0] == 404
        assert get_json(s, "/v1/drops/bad!id")[0] == 400

        # /v1/provenance/{sha256}: 200, 400, 404
        sha = cat["drops"][0]["sha256"]
        sp, _, prov = get_json(s, f"/v1/provenance/{sha}")
        assert sp == 200
        assert prov["provenance"]["sha256"] == sha
        assert get_json(s, "/v1/provenance/not-a-sha")[0] == 400
        assert get_json(s, f"/v1/provenance/{'0' * 64}")[0] == 404

        # /feed.xml
        sf, hf, feed_bytes = request(s, "GET", "/feed.xml")
        assert sf == 200
        assert hf["content-type"] == "application/rss+xml; charset=utf-8"
        assert b"<rss" in feed_bytes and drop_id.encode() in feed_bytes


def test_post_mcp_jsonrpc_and_bounds(config: FanAgentConfig) -> None:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True, demo_mode=True)
    with running(srv) as s:
        # Valid JSON-RPC tools/call
        req_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_approved_drops", "arguments": {}},
            }
        ).encode("utf-8")
        st, hdrs, data = _request_with_headers(
            s,
            "POST",
            "/mcp",
            body=req_body,
            headers={"Content-Type": "application/json"},
        )
        assert st == 200
        assert hdrs["content-type"] == "application/json; charset=utf-8"
        resp = json.loads(data.decode("utf-8"))
        assert resp["id"] == 1
        assert resp["result"]["isError"] is False
        structured = resp["result"]["structuredContent"]
        assert structured["auto_post"] is False
        assert structured["allow_paid"] is False
        assert structured["count"] == 3

        # Notification -> 204 No Content
        notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
        sn, _, bn = _request_with_headers(s, "POST", "/mcp", body=notif)
        assert sn == 204
        assert bn == b""

        # Invalid JSON -> 400 with -32700
        sb, _, bb = _request_with_headers(s, "POST", "/mcp", body=b"{not-json")
        assert sb == 400
        assert json.loads(bb.decode("utf-8"))["error"]["code"] == -32700

        # Oversized Content-Length -> 413 Payload Too Large (send header only without 1MB body)
        host, port = s.server_address[:2]
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.putrequest("POST", "/mcp")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", "1000001")
            conn.endheaders()
            r413 = conn.getresponse()
            r413.read()
            assert r413.status == 413
        finally:
            conn.close()


def test_token_bucket_rate_limiter_unit_and_http_429(config: FanAgentConfig) -> None:
    from fan_agent_mvp.kiosk_server import TokenBucketRateLimiter

    # Invalid parameters refused
    for kwargs in (
        {"rate_per_sec": 0},
        {"rate_per_sec": -1.0},
        {"rate_per_sec": float("nan")},
        {"rate_per_sec": float("inf")},
        {"rate_per_sec": True},
        {"burst": 0},
        {"burst": True},
        {"max_clients": 0},
        {"max_clients": False},
    ):
        with pytest.raises(KioskServerError):
            TokenBucketRateLimiter(**kwargs)

    # Bounded LRU eviction prevents unbounded memory growth under hostile IP floods
    now = [100.0]
    limiter = TokenBucketRateLimiter(rate_per_sec=1.0, burst=2, max_clients=3, clock=lambda: now[0])
    for i in range(10):
        ok, retry = limiter.allow(f"10.0.0.{i}")
        assert ok is True and retry == 0.0
    assert limiter.client_count == 3

    # Live HTTP 429 + Retry-After header
    http_limiter = TokenBucketRateLimiter(rate_per_sec=0.5, burst=2, max_clients=16)
    srv = create_kiosk_server(
        config, port=0, allow_ephemeral_port=True, rate_limiter=http_limiter
    )
    with running(srv) as s:
        assert request(s, "GET", "/api/health")[0] == 200
        assert request(s, "GET", "/api/health")[0] == 200
        s429, h429, b429 = request(s, "GET", "/api/health")
        assert s429 == 429
        assert int(h429["retry-after"]) >= 1
        assert json.loads(b429.decode("utf-8"))["status"] == 429


# -- Wave B Pass 1 fixes ----------------------------------------------------


def _raw_exchange(server: Any, payload: bytes) -> bytes:
    host, port = server.server_address[:2]
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(payload)
        sock.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    return b"".join(chunks)


@pytest.mark.parametrize(
    "bad_len",
    [b"\xb2", b"\xb9", b"-1", b"", b"   ", b"+2", b"1_0", b"2\xb2", b"\xd9\xa2"],
)
def test_post_mcp_rejects_non_ascii_or_invalid_content_length(
    config: FanAgentConfig, bad_len: bytes
) -> None:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True, demo_mode=True)
    with running(srv) as s:
        raw = _raw_exchange(
            s,
            b"POST /mcp HTTP/1.1\r\nHost: localhost\r\nContent-Length: "
            + bad_len
            + b"\r\nConnection: close\r\n\r\n{}",
        )
        assert raw, "connection dropped without an HTTP response"
        head, _, body = raw.partition(b"\r\n\r\n")
        assert head.split(b"\r\n", 1)[0].split()[1] == b"400"
        assert json.loads(body.decode("utf-8"))["error"] == "Invalid Content-Length"
        # Server stays healthy afterwards.
        assert request(s, "GET", "/api/health")[0] == 200


def test_post_mcp_missing_content_length_returns_400(config: FanAgentConfig) -> None:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True, demo_mode=True)
    with running(srv) as s:
        raw = _raw_exchange(
            s, b"POST /mcp HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        )
        assert raw.split(b"\r\n", 1)[0].split()[1] == b"400"


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_post_mcp_rejects_non_standard_json_constants(
    config: FanAgentConfig, constant: bytes
) -> None:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True, demo_mode=True)
    body = b'{"jsonrpc": "2.0", "id": 1, "method": ' + constant + b"}"
    with running(srv) as s:
        status, _, data = _request_with_headers(s, "POST", "/mcp", body=body)
    assert status == 400
    assert b"NaN" not in data and b"Infinity" not in data
    parsed = json.loads(data.decode("utf-8"))
    assert parsed["error"]["code"] == -32700


@pytest.mark.parametrize(
    ("method", "path", "expected_allow"),
    [
        ("PUT", "/mcp", "GET, POST"),
        ("DELETE", "/mcp", "GET, POST"),
        ("OPTIONS", "/mcp", "GET, POST"),
        ("PUT", "/", "GET"),
        ("POST", "/v1/catalog", "GET"),
    ],
)
def test_method_not_allowed_advertises_post_only_on_mcp(
    config: FanAgentConfig, method: str, path: str, expected_allow: str
) -> None:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True, demo_mode=True)
    with running(srv) as s:
        status, headers, _ = request(s, method, path)
    assert status == 405
    assert headers["allow"] == expected_allow


def test_kiosk_module_docstring_mentions_post_mcp() -> None:
    import fan_agent_mvp.kiosk_server as ks

    assert "POST /mcp" in (ks.__doc__ or "")
    assert "answers ``GET`` only" not in (ks.__doc__ or "")


def _sentinel_workspace(tmp_path: Path) -> tuple[FanAgentConfig, Path]:
    root = tmp_path / "ws_bad_hostpath_sentinel"
    root.mkdir()
    cfg = FanAgentConfig(workspace_root=root)
    outside = tmp_path / "outside_drafts_target"
    outside.mkdir()
    (root / "drafts").symlink_to(outside, target_is_directory=True)
    return cfg, root


@pytest.mark.parametrize(
    ("path", "expected_status", "expected_error"),
    [
        ("/v1/catalog", 400, "Catalog unavailable"),
        ("/v1/cards", 400, "Catalog unavailable"),
        ("/feed.xml", 400, "Feed unavailable"),
        ("/", 500, "Landing page unavailable"),
    ],
)
def test_error_responses_never_leak_host_paths(
    tmp_path: Path, path: str, expected_status: int, expected_error: str
) -> None:
    from fan_agent_mvp.landing_page import LandingPageConfig

    cfg, root = _sentinel_workspace(tmp_path)
    landing = LandingPageConfig(demo_mode=False)
    srv = create_kiosk_server(
        cfg, port=0, allow_ephemeral_port=True, landing_config=landing, demo_mode=False
    )
    with running(srv) as s:
        status, _, data = request(s, "GET", path)
    body = data.decode("utf-8")
    assert status == expected_status
    assert json.loads(body)["error"] == expected_error
    assert "ws_bad_hostpath_sentinel" not in body
    assert str(root) not in body
    assert str(tmp_path) not in body
    assert "/" not in json.loads(body)["error"]


def test_drop_and_provenance_errors_are_generic(tmp_path: Path) -> None:
    cfg, root = _sentinel_workspace(tmp_path)
    srv = create_kiosk_server(cfg, port=0, allow_ephemeral_port=True, demo_mode=False)
    with running(srv) as s:
        results = [
            request(s, "GET", p)
            for p in (
                "/v1/drops/bad!id",
                "/v1/drops/some-drop",
                "/v1/provenance/not-a-sha",
                "/v1/provenance/" + "a" * 64,
            )
        ]
    for status, _, blob in results:
        text = blob.decode("utf-8")
        assert status == 400
        assert "ws_bad_hostpath_sentinel" not in text
        assert str(root) not in text
    errors = [json.loads(blob.decode("utf-8"))["error"] for _, _, blob in results]
    assert errors[1] == "Drop unavailable"
    assert errors[3] == "Provenance unavailable"


# -- /v1/tips/cash and /v1/pipeline-demo endpoints --------------------------


def test_kiosk_cash_tip_endpoint_is_403_fail_closed_by_default(config: FanAgentConfig) -> None:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True, demo_mode=True)
    with running(srv) as s:
        status, _, data = request(s, "GET", "/v1/tips/cash")
    assert status == 403
    payload = json.loads(data.decode("utf-8"))
    assert payload["visible"] is False
    assert payload["enabled"] is False
    assert payload["status_code"] == 403


def test_kiosk_cash_tip_endpoint_returns_200_only_when_enabled_and_all_three_approved(
    config: FanAgentConfig,
) -> None:
    from fan_agent_mvp.cash_tipping import CashTipApprovals, CashTipConfig

    partial = CashTipConfig(
        enabled=True,
        verified_checkout_url="https://example.com/pay/example-studio",
        approvals=CashTipApprovals(mamori_approved=True, kotoha_approved=False, leo_approved=True),
    )
    srv_denied = create_kiosk_server(
        config, port=0, allow_ephemeral_port=True, demo_mode=True, cash_tip_config=partial
    )
    with running(srv_denied) as s:
        status_denied, _, _ = request(s, "GET", "/v1/tips/cash")
    assert status_denied == 403

    approved = CashTipConfig(
        enabled=True,
        provider_label="X Money Hosted Checkout",
        verified_checkout_url="https://example.com/pay/example-studio",
        approvals=CashTipApprovals(mamori_approved=True, kotoha_approved=True, leo_approved=True),
    )
    srv_ok = create_kiosk_server(
        config, port=0, allow_ephemeral_port=True, demo_mode=True, cash_tip_config=approved
    )
    with running(srv_ok) as s:
        status_ok, _, data_ok = request(s, "GET", "/v1/tips/cash")
    assert status_ok == 200
    payload = json.loads(data_ok.decode("utf-8"))
    assert payload["visible"] is True
    assert payload["mode"] == "receive_only"
    assert payload["checkout_url"] == "https://example.com/pay/example-studio"
    assert payload["static_uri_scheme_supported"] is False


def test_kiosk_pipeline_demo_endpoint_supports_etag_and_304(config: FanAgentConfig) -> None:
    srv = create_kiosk_server(config, port=0, allow_ephemeral_port=True, demo_mode=True)
    with running(srv) as s:
        status, headers, data = request(s, "GET", "/v1/pipeline-demo")
        assert status == 200
        etag = headers["etag"]
        assert etag
        payload = json.loads(data.decode("utf-8"))
        assert payload["pipeline"] == "animepipe"
        assert payload["kling_handoff_spec"]["control_mode_names"] == [
            "ref_image",
            "start_end_frame",
            "video_to_video",
            "motion_control",
        ]
        assert payload["kling_handoff_spec"]["fallback_rung_count"] == 4
        assert payload["kling_handoff_spec"]["qa_module_count"] == 14
        assert payload["live_clip_slot"]["status"] == "awaiting_owner_kling_clip"

        status_304, _, data_304 = _request_with_headers(
            s, "GET", "/v1/pipeline-demo", headers={"If-None-Match": etag}
        )
        assert status_304 == 304
        assert data_304 == b""


def test_kiosk_landing_page_wires_devnet_proofs_and_validates_inputs(
    config: FanAgentConfig,
) -> None:
    from typing import cast

    from fan_agent_mvp.collectible_nft import DevnetCollectibleProof
    from fan_agent_mvp.landing_page import LandingPageConfig

    sig = "9" * 88
    proof = DevnetCollectibleProof(
        name="Example Studio Devnet Proof #1",
        mint_or_asset_address="9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin",
        signature=sig,
        explorer_url=f"https://explorer.solana.com/tx/{sig}?cluster=devnet",
    )
    srv = create_kiosk_server(
        config,
        port=0,
        allow_ephemeral_port=True,
        landing_config=LandingPageConfig(),
        demo_mode=True,
        devnet_proofs=[proof],
    )
    with running(srv) as s:
        status, _, data = request(s, "GET", "/")
    assert status == 200
    body = data.decode("utf-8")
    assert 'id="devnet-collectibles"' in body
    assert 'id="kling-pipeline-demo"' in body
    assert 'id="cash-tipping"' not in body

    with pytest.raises(KioskServerError):
        create_kiosk_server(
            config, port=0, allow_ephemeral_port=True, cash_tip_config=cast(Any, "bad")
        )
    with pytest.raises(KioskServerError):
        create_kiosk_server(
            config, port=0, allow_ephemeral_port=True, devnet_proofs=cast(Any, "not-a-seq")
        )


def test_kiosk_default_demo_landing_shows_three_devnet_proofs_and_empty_tuple_omits(
    config: FanAgentConfig,
) -> None:
    from fan_agent_mvp.collectible_nft import default_example_studio_devnet_proofs
    from fan_agent_mvp.landing_page import LandingPageConfig

    urls = [p.explorer_url for p in default_example_studio_devnet_proofs()]
    srv = create_kiosk_server(
        config,
        port=0,
        allow_ephemeral_port=True,
        landing_config=LandingPageConfig(),
        demo_mode=True,
    )
    with running(srv) as s:
        status, _, data = request(s, "GET", "/")
    assert status == 200
    body = data.decode("utf-8")
    assert 'id="devnet-collectibles"' in body
    for url in urls:
        assert f'href="{url}"' in body

    srv_empty = create_kiosk_server(
        config,
        port=0,
        allow_ephemeral_port=True,
        landing_config=LandingPageConfig(),
        demo_mode=True,
        devnet_proofs=(),
    )
    with running(srv_empty) as s:
        status_empty, _, data_empty = request(s, "GET", "/")
    assert status_empty == 200
    body_empty = data_empty.decode("utf-8")
    assert 'id="devnet-collectibles"' not in body_empty
