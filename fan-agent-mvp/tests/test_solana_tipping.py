"""Tests for the beta Solana tipping helpers (Slice 12)."""

from __future__ import annotations

import ast
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from fan_agent_mvp import solana_tipping as st
from fan_agent_mvp.schemas import BetaTippingConfig, SchemaError
from fan_agent_mvp.solana_tipping import (
    BETA_DISCLAIMER,
    QR_PLACEHOLDER_LABEL,
    USDC_MAINNET_MINT,
    ReadOnlyRpcVerifier,
    TippingError,
    build_kiosk_tipping_payload,
    build_solana_pay_uri,
    is_tipping_publicly_visible,
    render_deterministic_qr_svg,
    validate_solana_public_address,
)

RECIPIENT = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"
OTHER = "4Nd1mYQkq7hV4m5kTQZx9sJ2pLr8cVbWn3tYa6uFhKqE"
SENDER = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
PRIVATE_KEY_88 = "5" * 88
PRIVATE_KEY_87 = "3K" + "z" * 85
SEED_12 = " ".join(["abandon"] * 11 + ["about"])
EVM = "0x" + "aB3" * 13 + "c"
SIGNATURE = "4" * 64 + "5" * 24


def force(cfg: BetaTippingConfig, **changes: object) -> BetaTippingConfig:
    """Bypass schema construction checks to exercise the visibility defence in depth."""
    for name, value in changes.items():
        object.__setattr__(cfg, name, value)
    return cfg


def approved(**overrides: object) -> BetaTippingConfig:
    data: dict[str, object] = {
        "enabled": True,
        "public_recipient_address": RECIPIENT,
        "sns_name": "30tics.sol",
        "mamori_approved": True,
        "kotoha_approved": True,
        "leo_approved": True,
        "public_hosting_approved": True,
    }
    data.update(overrides)
    return BetaTippingConfig(**data)


# --- address validation -----------------------------------------------------


def test_valid_addresses_pass() -> None:
    assert validate_solana_public_address(RECIPIENT) == RECIPIENT
    assert validate_solana_public_address(USDC_MAINNET_MINT) == USDC_MAINNET_MINT


@pytest.mark.parametrize("addr", [EVM, "0X" + "1" * 40, "  " + EVM])
def test_rejects_evm_base_addresses(addr: str) -> None:
    with pytest.raises(TippingError, match="Base/EVM 0x addresses are not accepted"):
        validate_solana_public_address(addr)


@pytest.mark.parametrize("addr", [PRIVATE_KEY_88, PRIVATE_KEY_87])
def test_rejects_private_keys(addr: str) -> None:
    with pytest.raises(TippingError):
        validate_solana_public_address(addr)


@pytest.mark.parametrize(
    "addr",
    [SEED_12, "seed phrase: " + SEED_12, ", ".join(SEED_12.split() * 2)],
)
def test_rejects_seed_phrases(addr: str) -> None:
    with pytest.raises(TippingError):
        validate_solana_public_address(addr)


@pytest.mark.parametrize(
    "addr",
    ["", "abc", "0" * 40, "O" * 40, RECIPIENT + "!", "a" * 31, "a" * 45, " " + RECIPIENT],
)
def test_rejects_non_base58_or_bad_length(addr: str) -> None:
    with pytest.raises(TippingError):
        validate_solana_public_address(addr)


def test_rejects_non_string() -> None:
    with pytest.raises(TippingError):
        validate_solana_public_address(None)


def test_tipping_error_is_value_error() -> None:
    assert issubclass(TippingError, ValueError)


# --- visibility -------------------------------------------------------------


def test_hidden_by_default() -> None:
    visible, reasons = is_tipping_publicly_visible(BetaTippingConfig())
    assert visible is False
    assert reasons
    payload = build_kiosk_tipping_payload(BetaTippingConfig())
    assert payload == {"visible": False, "status": "hidden", "reasons": reasons}


def test_visible_when_all_gates_pass() -> None:
    assert is_tipping_publicly_visible(approved()) == (True, [])


@pytest.mark.parametrize(
    "gate", ["mamori_approved", "kotoha_approved", "leo_approved", "public_hosting_approved"]
)
def test_each_approval_required(gate: str) -> None:
    cfg = force(approved(), **{gate: False})
    visible, reasons = is_tipping_publicly_visible(cfg)
    assert visible is False
    assert len(reasons) == 1
    payload = build_kiosk_tipping_payload(cfg)
    assert payload["visible"] is False
    assert RECIPIENT not in json.dumps(payload)


def test_disabled_with_all_approvals_is_hidden() -> None:
    visible, reasons = is_tipping_publicly_visible(approved(enabled=False))
    assert visible is False
    assert any("disabled" in r for r in reasons)


def test_enabled_without_approvals_rejected_by_schema() -> None:
    with pytest.raises(SchemaError):
        BetaTippingConfig(enabled=True, public_recipient_address=RECIPIENT)


def test_enabled_without_address_is_hidden() -> None:
    visible, reasons = is_tipping_publicly_visible(approved(
        enabled=False, public_recipient_address=""
    ))
    assert visible is False
    assert any("missing" in r for r in reasons)


def test_wrong_config_type_rejected() -> None:
    with pytest.raises(TippingError):
        is_tipping_publicly_visible({"enabled": True})


def test_hidden_payload_never_exposes_wallet_even_with_address() -> None:
    cfg = approved(enabled=False)
    payload = build_kiosk_tipping_payload(cfg, asset="USDC", amount=2)
    text = json.dumps(payload)
    assert set(payload) == {"visible", "status", "reasons"}
    for leak in (RECIPIENT, "solana:", "<svg", "30tics.sol"):
        assert leak not in text


# --- Solana Pay URI ---------------------------------------------------------


def test_sol_uri() -> None:
    uri = build_solana_pay_uri(RECIPIENT, amount=1.5)
    parts = urlsplit(uri)
    assert uri.startswith(f"solana:{RECIPIENT}?")
    assert parts.scheme == "solana"
    q = parse_qs(uri.split("?", 1)[1])
    assert parts.scheme == "solana"
    assert q["amount"] == ["1.5"]
    assert q["label"] == ["30Tics Beta Support"]
    assert q["message"] == ["Optional BETA tip — no NFTs or tokens"]
    assert "spl-token" not in q


def test_usdc_uri() -> None:
    uri = build_solana_pay_uri(RECIPIENT, amount=5, spl_token=USDC_MAINNET_MINT, reference=OTHER)
    q = parse_qs(uri.split("?", 1)[1])
    assert q["spl-token"] == [USDC_MAINNET_MINT]
    assert q["reference"] == [OTHER]
    assert q["amount"] == ["5"]


def test_uri_is_deterministic() -> None:
    first = build_solana_pay_uri(RECIPIENT, amount=0.1)
    assert first == build_solana_pay_uri(RECIPIENT, amount=0.1)
    assert "amount=0.0000001" in build_solana_pay_uri(RECIPIENT, amount=1e-7)


@pytest.mark.parametrize("amount", [0, -1, 10_000.01, float("nan"), float("inf"), True, "2"])
def test_uri_rejects_bad_amount(amount: object) -> None:
    with pytest.raises(TippingError):
        build_solana_pay_uri(RECIPIENT, amount=amount)


def test_uri_accepts_max_amount() -> None:
    assert "amount=10000" in build_solana_pay_uri(RECIPIENT, amount=10_000)


def test_uri_rejects_bad_recipient_token_reference() -> None:
    with pytest.raises(TippingError):
        build_solana_pay_uri(EVM)
    with pytest.raises(TippingError, match="spl_token"):
        build_solana_pay_uri(RECIPIENT, spl_token=EVM)
    with pytest.raises(TippingError, match="reference"):
        build_solana_pay_uri(RECIPIENT, reference=PRIVATE_KEY_88)


def test_uri_rejects_secret_in_label() -> None:
    with pytest.raises(TippingError):
        build_solana_pay_uri(RECIPIENT, label="seed phrase " + SEED_12)


# --- QR SVG -----------------------------------------------------------------


def test_qr_svg_deterministic_and_labeled() -> None:
    uri = build_solana_pay_uri(RECIPIENT)
    a = render_deterministic_qr_svg(uri)
    b = render_deterministic_qr_svg(uri)
    assert a == b
    assert a != render_deterministic_qr_svg(build_solana_pay_uri(OTHER))
    root = ET.fromstring(a)
    ns = "{http://www.w3.org/2000/svg}"
    assert root.find(f"{ns}title").text == QR_PLACEHOLDER_LABEL
    desc = root.find(f"{ns}desc").text or ""
    assert QR_PLACEHOLDER_LABEL in desc and uri in desc
    assert "PLACEHOLDER" in QR_PLACEHOLDER_LABEL
    assert "PLAIN ADDRESS FALLBACK" in QR_PLACEHOLDER_LABEL


def test_qr_svg_has_finder_patterns() -> None:
    svg = render_deterministic_qr_svg(build_solana_pay_uri(RECIPIENT))
    root = ET.fromstring(svg)
    ns = "{http://www.w3.org/2000/svg}"
    cells = {
        (int(r.get("x", "0")) // 8 - 2, int(r.get("y", "0")) // 8 - 2)
        for g in root.findall(f"{ns}g")
        for r in g.findall(f"{ns}rect")
    }
    # top-left finder: outer corner dark, ring at offset 1 light, centre dark
    assert (0, 0) in cells
    assert (1, 1) not in cells
    assert (3, 3) in cells
    assert (24, 0) in cells and (0, 24) in cells
    assert all(0 <= x < 25 and 0 <= y < 25 for x, y in cells)


@pytest.mark.parametrize("uri", ["", "https://example.com", 5])
def test_qr_svg_rejects_bad_uri(uri: object) -> None:
    with pytest.raises(TippingError):
        render_deterministic_qr_svg(uri)


# --- read-only RPC verifier -------------------------------------------------


def make_tx(
    *,
    destination: str = RECIPIENT,
    lamports: int = 1_000_000,
    err: object = None,
    inner: bool = False,
) -> dict[str, object]:
    ix = {
        "program": "system",
        "programId": "11111111111111111111111111111111",
        "parsed": {
            "type": "transfer",
            "info": {"source": SENDER, "destination": destination, "lamports": lamports},
        },
    }
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "meta": {
                "err": err,
                "preBalances": [5_000_000, 0],
                "postBalances": [5_000_000 - lamports - 5000, lamports],
                "innerInstructions": [{"index": 0, "instructions": [ix]}] if inner else [],
            },
            "transaction": {
                "message": {
                    "accountKeys": [
                        {"pubkey": SENDER, "signer": True},
                        {"pubkey": destination, "signer": False},
                    ],
                    "instructions": [] if inner else [ix],
                }
            },
        },
    }


def test_rpc_payload_builders() -> None:
    v = ReadOnlyRpcVerifier()
    p = v.build_find_reference_payload(OTHER)
    assert p["jsonrpc"] == "2.0" and p["method"] == "getSignaturesForAddress"
    assert p["params"][0] == OTHER
    t = v.build_validate_transfer_payload(SIGNATURE)
    assert t["method"] == "getTransaction"
    assert t["params"][0] == SIGNATURE
    assert t["params"][1]["encoding"] == "jsonParsed"
    json.dumps([p, t])


def test_rpc_payload_builders_validate_inputs() -> None:
    v = ReadOnlyRpcVerifier()
    with pytest.raises(TippingError):
        v.build_find_reference_payload(EVM)
    with pytest.raises(TippingError):
        v.build_validate_transfer_payload("not base58 0OIl")
    with pytest.raises(TippingError):
        v.build_validate_transfer_payload(EVM)


def test_verify_pass() -> None:
    ok, msg = ReadOnlyRpcVerifier().verify_parsed_transfer(
        make_tx(), expected_recipient=RECIPIENT
    )
    assert ok is True and "1000000" in msg


def test_verify_pass_inner_instruction() -> None:
    ok, _ = ReadOnlyRpcVerifier().verify_parsed_transfer(
        make_tx(inner=True), expected_recipient=RECIPIENT
    )
    assert ok is True


def test_verify_wrong_recipient() -> None:
    ok, msg = ReadOnlyRpcVerifier().verify_parsed_transfer(
        make_tx(destination=OTHER), expected_recipient=RECIPIENT
    )
    assert ok is False and "recipient" in msg


def test_verify_failed_tx() -> None:
    ok, msg = ReadOnlyRpcVerifier().verify_parsed_transfer(
        make_tx(err={"InstructionError": [0, "Custom"]}), expected_recipient=RECIPIENT
    )
    assert ok is False and "failed" in msg


def test_verify_insufficient_lamports() -> None:
    ok, msg = ReadOnlyRpcVerifier().verify_parsed_transfer(
        make_tx(lamports=500), expected_recipient=RECIPIENT, min_lamports=1000
    )
    assert ok is False and "below minimum" in msg


def test_verify_balance_fallback() -> None:
    tx = make_tx()
    tx["result"]["transaction"]["message"]["instructions"] = []
    ok, _ = ReadOnlyRpcVerifier().verify_parsed_transfer(tx, expected_recipient=RECIPIENT)
    assert ok is True


@pytest.mark.parametrize(
    "resp",
    [{}, {"result": None}, {"error": {"code": -1}}, {"result": {"meta": {}}}, "junk", None],
)
def test_verify_malformed_fails_closed(resp: object) -> None:
    ok, _ = ReadOnlyRpcVerifier().verify_parsed_transfer(
        resp, expected_recipient=RECIPIENT
    )
    assert ok is False


def test_verify_bad_args() -> None:
    v = ReadOnlyRpcVerifier()
    with pytest.raises(TippingError):
        v.verify_parsed_transfer(make_tx(), expected_recipient=EVM)
    with pytest.raises(TippingError):
        v.verify_parsed_transfer(make_tx(), expected_recipient=RECIPIENT, min_lamports=0)


# --- kiosk payload ----------------------------------------------------------


def test_kiosk_payload_sol_visible() -> None:
    p = build_kiosk_tipping_payload(approved(), amount=2)
    assert p["visible"] is True and p["status"] == "beta"
    assert p["network"] == "solana-mainnet"
    assert p["disclaimer"] == BETA_DISCLAIMER
    assert p["recipient"] == RECIPIENT
    assert p["plain_address_fallback"] == RECIPIENT
    assert p["sns_name"] == "30tics.sol"
    assert p["solana_pay_uri"] == build_solana_pay_uri(RECIPIENT, amount=2)
    assert p["qr_svg"].startswith("<svg")
    assert "spl-token" not in p["solana_pay_uri"]


def test_kiosk_payload_usdc_visible() -> None:
    p = build_kiosk_tipping_payload(approved(), asset="usdc")
    q = parse_qs(p["solana_pay_uri"].split("?", 1)[1])
    assert q["spl-token"] == [USDC_MAINNET_MINT]
    assert p["asset"] == "USDC"


def test_kiosk_payload_bad_asset() -> None:
    with pytest.raises(TippingError):
        build_kiosk_tipping_payload(approved(), asset="ETH")


# --- static safety ----------------------------------------------------------


def test_module_is_offline_stdlib_only_and_clean() -> None:
    src = Path(st.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {
        "__future__", "hashlib", "math", "re", "decimal", "typing", "urllib", "fan_agent_mvp"
    }
    for banned in ("n8n", "coinbase", "grant", "kling", "fairground", "requests", "socket"):
        assert banned not in src.lower()


def test_balance_delta_rejects_boolean_balances() -> None:
    tx = {"transaction": {"message": {"accountKeys": [RECIPIENT]}}}
    meta_bool_pre = {"preBalances": [False], "postBalances": [1000]}
    meta_bool_post = {"preBalances": [0], "postBalances": [True]}
    assert st._balance_delta(tx, meta_bool_pre, RECIPIENT) is None
    assert st._balance_delta(tx, meta_bool_post, RECIPIENT) is None
