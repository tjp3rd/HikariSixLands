"""Tests for the read-only localhost Demo Kiosk server (Slice 15)."""

from __future__ import annotations

import dataclasses
import http.client
import json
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
