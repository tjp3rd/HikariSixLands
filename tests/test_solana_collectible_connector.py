"""Tests for the read-only Solana collectible connector (offline, $0, Devnet only).

All fixtures are synthetic "Example Studio" bundles built in tmp_path. Base58
addresses and signatures are constructed dynamically so no real signature-like
literal appears in this file.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from animepipe.connectors.solana_collectible import (
    AutoMintBlockedError,
    CollectibleProof,
    CollectionVerification,
    DevnetProofBundle,
    MainnetBlockedError,
    MintRecord,
    ProofValidationError,
    SolanaCollectibleConnector,
    SolanaConnectorConfig,
    SolanaConnectorError,
    load_proof_bundle,
    parse_proof_bundle,
    verify_proof_bundle,
)
from animepipe.connectors.solana_collectible import client as _client
from animepipe.connectors.solana_collectible.client import validate_https_url
from animepipe.connectors.solana_collectible.models import READ_ONLY_RPC_METHODS
from animepipe.connectors.solana_collectible.models import METAPLEX_CORE_PROGRAM_ID


def _b58(seed: int, size: int) -> str:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    raw = bytes(((seed * 37 + i * 11) % 251) + 1 for i in range(size))
    number = int.from_bytes(raw, "big")
    out = ""
    while number:
        number, rem = divmod(number, 58)
        out = alphabet[rem] + out
    return out


def _sig(seed: int) -> str:
    return _b58(seed, 64)


def _key(seed: int) -> str:
    return _b58(seed, 32)


def _record(index: int) -> dict[str, Any]:
    sig = _sig(index)
    addr = _key(index + 10)
    return {
        "index": index,
        "name": f"Example Studio Collectible #{index}",
        "metadata_uri": f"https://example.com/v1/drops/example-00{index}.json",
        "mint_or_asset_address": addr,
        "signature": sig,
        "explorer_url": f"https://explorer.solana.com/tx/{sig}?cluster=devnet",
        "asset_explorer_url": f"https://explorer.solana.com/address/{addr}?cluster=devnet",
        "slot": 1000 + index,
        "confirmation_status": "finalized",
        "err": None,
        "instruction": "CreateV2 (Metaplex Core)",
    }


def _bundle() -> dict[str, Any]:
    funding_sig = _sig(99)
    return {
        "network": "solana-devnet",
        "rpc_endpoint": "https://api.devnet.solana.com",
        "standard": "metaplex-core",
        "core_program_id": METAPLEX_CORE_PROGRAM_ID,
        "wallet_public_key": _key(50),
        "funding": {
            "method": "Example Studio devnet faucet",
            "amount_sol": 0.1,
            "signature": funding_sig,
            "explorer_url": f"https://explorer.solana.com/tx/{funding_sig}?cluster=devnet",
        },
        "verified_at_utc": "2026-01-01T00:00:00Z",
        "collectibles": [_record(1), _record(2), _record(3)],
    }


def _write(tmp_path: Path, data: Any, name: str = "proofs.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class MockTransport:
    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, Any], float]] = []

    def __call__(self, endpoint: str, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        self.calls.append((endpoint, request, timeout))
        return self.responses[request["method"]]


# ------------------------------------------------------------------ data shapes


def test_domain_types_are_frozen() -> None:
    bundle = parse_proof_bundle(_bundle())
    assert isinstance(bundle, DevnetProofBundle)
    assert isinstance(bundle.collectibles[0], MintRecord)
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(bundle, "network", "x")
    verification = verify_proof_bundle(bundle)
    assert isinstance(verification, CollectionVerification)
    assert isinstance(verification.proofs[0], CollectibleProof)
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(verification, "ok", False)
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(SolanaConnectorConfig(), "network", "devnet")


def test_default_config_is_devnet_and_locked_off() -> None:
    config = SolanaConnectorConfig()
    assert config.network == "devnet"
    assert config.rpc_endpoint == "https://api.devnet.solana.com"
    assert (config.allow_paid, config.auto_post, config.auto_mint) == (False, False, False)


def test_synthetic_values_have_expected_lengths() -> None:
    assert 64 <= len(_sig(1)) <= 90
    assert 32 <= len(_key(1)) <= 44


# ------------------------------------------------------------------ verification


def test_verify_synthetic_bundle_ok() -> None:
    result = verify_proof_bundle(_bundle(), expected_count=3)
    assert result.ok is True
    assert result.collectible_count == 3
    assert result.verified_count == 3
    assert result.issues == ()
    assert all(p.verified for p in result.proofs)
    data = result.to_dict()
    assert data["ok"] is True
    assert data["allow_paid"] is False and data["auto_mint"] is False and data["auto_post"] is False
    json.dumps(data)


def test_load_and_verify_file(tmp_path: Path) -> None:
    path = _write(tmp_path, _bundle())
    connector = SolanaCollectibleConnector()
    result = connector.verify_bundle_file(path, expected_count=3)
    assert result.ok is True
    assert load_proof_bundle(path).collectibles[2].index == 3


def test_bundle_without_funding_ok() -> None:
    data = _bundle()
    del data["funding"]
    assert verify_proof_bundle(data).ok is True


MUTATIONS: list[tuple[str, Any, str]] = [
    ("confirmation_status", "confirmed", "finalized"),
    ("err", {"InstructionError": [0, "Custom"]}, "error"),
    ("signature", "not-base58-0OIl", "signature"),
    ("mint_or_asset_address", "abc", "asset address"),
    ("instruction", "Transfer", "CreateV2"),
    ("metadata_uri", "http://example.com/x.json", "metadata_uri"),
]


def test_verify_detects_tampered_record() -> None:
    for key, value, needle in MUTATIONS:
        data = _bundle()
        data["collectibles"][1][key] = value
        result = verify_proof_bundle(data)
        assert result.ok is False, key
        assert result.proofs[1].verified is False, key
        assert any(needle in issue for issue in result.proofs[1].issues), (key, result.proofs[1].issues)


def test_verify_detects_mainnet_explorer_link() -> None:
    data = _bundle()
    rec = data["collectibles"][0]
    rec["explorer_url"] = rec["explorer_url"].replace("cluster=devnet", "cluster=mainnet-beta")
    result = verify_proof_bundle(data)
    assert result.ok is False
    assert any("mainnet" in i for i in result.proofs[0].issues)


def test_verify_detects_mismatched_explorer_link() -> None:
    data = _bundle()
    data["collectibles"][0]["asset_explorer_url"] = data["collectibles"][1]["asset_explorer_url"]
    result = verify_proof_bundle(data)
    assert result.ok is False
    assert any("does not match" in i for i in result.proofs[0].issues)


def test_verify_detects_duplicates_and_wrong_count() -> None:
    data = _bundle()
    data["collectibles"][2] = copy.deepcopy(data["collectibles"][1])
    data["collectibles"][2]["index"] = 3
    result = verify_proof_bundle(data)
    assert result.ok is False
    assert any("duplicate" in i for i in result.issues)
    assert verify_proof_bundle(_bundle(), expected_count=4).ok is False


def test_verify_detects_bundle_level_issues() -> None:
    data = _bundle()
    data["network"] = "solana-testnet"
    assert verify_proof_bundle(data).ok is False
    data = _bundle()
    data["standard"] = "other"
    assert verify_proof_bundle(data).ok is False
    data = _bundle()
    data["core_program_id"] = _key(7)
    assert verify_proof_bundle(data).ok is False
    data = _bundle()
    data["wallet_public_key"] = "zz"
    assert verify_proof_bundle(data).ok is False
    data = _bundle()
    data["collectibles"][0]["index"] = 5
    assert verify_proof_bundle(data).ok is False


def test_mainnet_bundle_blocked() -> None:
    data = _bundle()
    data["network"] = "solana-mainnet-beta"
    with pytest.raises(MainnetBlockedError):
        verify_proof_bundle(data)
    data = _bundle()
    data["rpc_endpoint"] = "https://api.mainnet-beta.solana.com"
    with pytest.raises(MainnetBlockedError):
        verify_proof_bundle(data)


MALFORMED: list[Any] = [
    [],
    {},
    {"collectibles": []},
    "text",
]


def test_malformed_bundles_raise_proof_validation_error() -> None:
    for bad in MALFORMED:
        with pytest.raises(ProofValidationError):
            parse_proof_bundle(bad)
    for key, value in (("index", "1"), ("index", True), ("slot", -1), ("name", "")):
        data = _bundle()
        data["collectibles"][0][key] = value
        with pytest.raises(ProofValidationError):
            parse_proof_bundle(data)
    data = _bundle()
    del data["collectibles"][0]["err"]
    with pytest.raises(ProofValidationError):
        parse_proof_bundle(data)
    data = _bundle()
    data["funding"]["amount_sol"] = -1
    with pytest.raises(ProofValidationError):
        parse_proof_bundle(data)


def test_circular_and_non_finite_inputs_rejected() -> None:
    data = _bundle()
    data["loop"] = data
    with pytest.raises(ProofValidationError, match="circular"):
        parse_proof_bundle(data)
    data = _bundle()
    data["collectibles"].append(data["collectibles"])
    with pytest.raises(ProofValidationError):
        parse_proof_bundle(data)
    for bad in (math.nan, math.inf, -math.inf):
        data = _bundle()
        data["funding"]["amount_sol"] = bad
        with pytest.raises(ProofValidationError):
            parse_proof_bundle(data)


def test_file_guards(tmp_path: Path) -> None:
    good = _write(tmp_path, _bundle())
    link = tmp_path / "link.json"
    link.symlink_to(good)
    with pytest.raises(ProofValidationError, match="symlink"):
        load_proof_bundle(link)
    hard = tmp_path / "hard.json"
    os.link(good, hard)
    with pytest.raises(ProofValidationError, match="hardlink"):
        load_proof_bundle(hard)
    hard.unlink()
    with pytest.raises(ProofValidationError):
        load_proof_bundle(tmp_path / "missing.json")
    with pytest.raises(ProofValidationError):
        load_proof_bundle(tmp_path)
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(ProofValidationError, match="JSON"):
        load_proof_bundle(bad_json)
    nan_json = tmp_path / "nan.json"
    nan_json.write_text('{"network": NaN}', encoding="utf-8")
    with pytest.raises(ProofValidationError, match="non-finite"):
        load_proof_bundle(nan_json)
    dup = tmp_path / "dup.json"
    dup.write_text('{"network": "a", "network": "b"}', encoding="utf-8")
    with pytest.raises(ProofValidationError, match="duplicate"):
        load_proof_bundle(dup)
    big = tmp_path / "big.json"
    big.write_bytes(b" " * 1_048_577)
    with pytest.raises(ProofValidationError, match="too large"):
        load_proof_bundle(big)


# ------------------------------------------------------------------ URL guards


def test_validate_https_url_accepts_clean_url() -> None:
    assert validate_https_url("https://example.com/a.json") == "https://example.com/a.json"


BAD_URLS = [
    "http://example.com/a",
    "https://user:pw@example.com/a",
    "https://example.com\\a",
    "https://example.com/\u202ea",
    "https://example.com/\u200ba",
    "https://example.com/\x00",
    "https://example.com:99999/a",
    "https://example.com:abc/a",
    "https://example.com/a b",
    "https:///nohost",
    "",
    5,
]


def test_validate_https_url_rejects_unsafe_urls() -> None:
    for bad in BAD_URLS:
        with pytest.raises(ProofValidationError):
            validate_https_url(bad)


# ------------------------------------------------------------------ RPC + guards


def test_offline_without_transport() -> None:
    with pytest.raises(SolanaConnectorError, match="offline"):
        SolanaCollectibleConnector().rpc("getSlot")


def test_mock_rpc_read_only_calls() -> None:
    proof = verify_proof_bundle(_bundle()).proofs[0]
    transport = MockTransport({
        "getSignatureStatuses": {
            "jsonrpc": "2.0",
            "result": {"value": [{"slot": proof.slot, "confirmationStatus": "finalized", "err": None}]},
        },
        "getAccountInfo": {
            "jsonrpc": "2.0",
            "result": {"value": {"owner": METAPLEX_CORE_PROGRAM_ID, "lamports": 1}},
        },
    })
    connector = SolanaCollectibleConnector(transport=transport)
    status = connector.get_signature_status(proof.signature)
    assert status is not None and status["confirmationStatus"] == "finalized"
    check = connector.check_proof_on_chain(proof)
    assert check["ok"] is True and check["issues"] == []
    assert all(call[0] == "https://api.devnet.solana.com" for call in transport.calls)
    assert {call[1]["method"] for call in transport.calls} == {"getSignatureStatuses", "getAccountInfo"}


def test_mock_rpc_reports_mismatch() -> None:
    proof = verify_proof_bundle(_bundle()).proofs[0]
    transport = MockTransport({
        "getSignatureStatuses": {"result": {"value": [None]}},
        "getAccountInfo": {"result": {"value": {"owner": _key(3)}}},
    })
    check = SolanaCollectibleConnector(transport=transport).check_proof_on_chain(proof)
    assert check["ok"] is False
    assert "signature not found" in check["issues"]
    assert any("Metaplex Core" in i for i in check["issues"])


def test_rpc_error_and_bad_shapes() -> None:
    connector = SolanaCollectibleConnector(
        transport=MockTransport({"getSlot": {"error": {"code": -1, "message": "boom"}}})
    )
    with pytest.raises(SolanaConnectorError, match="boom"):
        connector.rpc("getSlot")
    connector = SolanaCollectibleConnector(transport=MockTransport({"getSlot": {"jsonrpc": "2.0"}}))
    with pytest.raises(SolanaConnectorError, match="no result"):
        connector.rpc("getSlot")
    connector = SolanaCollectibleConnector(
        transport=MockTransport({"getSignatureStatuses": {"result": {"value": []}}})
    )
    with pytest.raises(SolanaConnectorError, match="shape"):
        connector.get_signature_status(_sig(1))
    with pytest.raises(ProofValidationError):
        connector.get_signature_status("bad")
    with pytest.raises(ProofValidationError):
        connector.get_account_info("bad")
    with pytest.raises(SolanaConnectorError, match="params"):
        SolanaCollectibleConnector(transport=MockTransport({})).rpc("getSlot", cast(Any, "x"))


def test_mainnet_endpoints_blocked() -> None:
    for endpoint in (
        "https://api.mainnet-beta.solana.com",
        "https://api.devnet.solana.com?cluster=mainnet-beta",
        "https://solana-mainnet.example.com",
        "https://rpc.example.com",
        "http://api.devnet.solana.com",
        "https://user@api.devnet.solana.com",
    ):
        with pytest.raises(MainnetBlockedError):
            SolanaCollectibleConnector(SolanaConnectorConfig(rpc_endpoint=endpoint))
    with pytest.raises(MainnetBlockedError):
        SolanaCollectibleConnector(SolanaConnectorConfig(network=cast(Any, "mainnet")))


def test_loopback_mock_endpoint_allowed() -> None:
    connector = SolanaCollectibleConnector(
        SolanaConnectorConfig(rpc_endpoint="http://127.0.0.1:8899"),
        transport=MockTransport({"getSlot": {"result": 42}}),
    )
    assert connector.rpc("getSlot") == 42


def test_write_sign_mint_methods_blocked() -> None:
    transport = MockTransport({})
    connector = SolanaCollectibleConnector(transport=transport)
    for method in (
        "sendTransaction",
        "sendRawTransaction",
        "requestAirdrop",
        "signTransaction",
        "mintAsset",
        "createAccount",
    ):
        with pytest.raises(AutoMintBlockedError):
            connector.rpc(method)
    with pytest.raises(SolanaConnectorError, match="allowlist"):
        connector.rpc("getProgramAccounts")
    with pytest.raises(SolanaConnectorError):
        connector.rpc("")
    assert transport.calls == []


def test_explicit_mint_sign_send_refused() -> None:
    connector = SolanaCollectibleConnector()
    for call in (connector.mint, connector.send_transaction, connector.sign):
        with pytest.raises(AutoMintBlockedError):
            call()


def test_safety_flags_strict_bool() -> None:
    for flag in ("allow_paid", "auto_post", "auto_mint"):
        for bad in (1, "true", "false", None, 0):
            with pytest.raises(SolanaConnectorError):
                SolanaCollectibleConnector(**{flag: cast(Any, bad)})
        with pytest.raises(SolanaConnectorError):
            SolanaCollectibleConnector(SolanaConnectorConfig(**{flag: cast(Any, 1)}))
    with pytest.raises(AutoMintBlockedError):
        SolanaCollectibleConnector(auto_mint=True)
    with pytest.raises(SolanaConnectorError):
        SolanaCollectibleConnector(allow_paid=True)
    with pytest.raises(SolanaConnectorError):
        SolanaCollectibleConnector(auto_post=True)


def test_bad_config_rejected() -> None:
    for timeout in (0, -1, math.nan, math.inf, "5", True):
        with pytest.raises(SolanaConnectorError):
            SolanaCollectibleConnector(SolanaConnectorConfig(timeout_seconds=cast(Any, timeout)))
    with pytest.raises(SolanaConnectorError):
        SolanaCollectibleConnector(cast(Any, {"network": "devnet"}))
    with pytest.raises(SolanaConnectorError):
        SolanaCollectibleConnector(transport=cast(Any, "nope"))
    with pytest.raises(SolanaConnectorError):
        verify_proof_bundle(_bundle(), expected_count=True)


def test_error_hierarchy_and_codes() -> None:
    for cls, code in (
        (MainnetBlockedError, "mainnet_blocked"),
        (AutoMintBlockedError, "auto_mint_blocked"),
        (ProofValidationError, "proof_validation_error"),
    ):
        assert issubclass(cls, SolanaConnectorError)
        assert cls.code == code


# ------------------------------------------------------------------ review regressions

REPO_ROOT = Path(__file__).resolve().parents[1]
CONNECTOR_SERVER = (
    REPO_ROOT
    / "animepipe"
    / "connectors"
    / "solana_collectible"
    / "server.py"
)


def _recording_transport() -> tuple[Any, list[Any]]:
    calls: list[Any] = []

    def transport(endpoint: str, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        calls.append(request)
        return {"result": 1}

    return transport, calls


def test_regression_read_only_methods_override_cannot_enable_writes() -> None:
    transport, calls = _recording_transport()
    for bad in ("sendTransaction", "signTransaction", "requestAirdrop", "mintAsset"):
        with pytest.raises(AutoMintBlockedError):
            SolanaCollectibleConnector(
                SolanaConnectorConfig(read_only_methods=(bad,)), transport=transport
            )
    for bad in ("getProgramAccounts", "getHealth"):
        with pytest.raises(SolanaConnectorError):
            SolanaCollectibleConnector(
                SolanaConnectorConfig(read_only_methods=(bad,)), transport=transport
            )
    for bad_type in (["getSlot"], "getSlot", (1,), (None,)):
        with pytest.raises(SolanaConnectorError):
            SolanaCollectibleConnector(
                SolanaConnectorConfig(read_only_methods=cast(Any, bad_type)), transport=transport
            )
    assert calls == []


def test_regression_dispatch_rechecks_builtin_allowlist_even_if_config_tampered() -> None:
    transport, calls = _recording_transport()
    connector = SolanaCollectibleConnector(transport=transport)
    object.__setattr__(connector.config, "read_only_methods", ("sendTransaction", "getProgramAccounts"))
    with pytest.raises(AutoMintBlockedError):
        connector.rpc("sendTransaction")
    with pytest.raises(SolanaConnectorError):
        connector.rpc("getProgramAccounts")
    assert calls == []


def test_regression_config_subset_narrows_but_keeps_read_methods() -> None:
    transport, calls = _recording_transport()
    connector = SolanaCollectibleConnector(
        SolanaConnectorConfig(read_only_methods=("getSlot",)), transport=transport
    )
    assert connector.rpc("getSlot") == 1
    with pytest.raises(SolanaConnectorError, match="disabled by config"):
        connector.rpc("getAccountInfo")
    assert len(calls) == 1
    assert "getSignatureStatuses" in READ_ONLY_RPC_METHODS


def _tamper_first(field: str, value: str) -> dict[str, Any]:
    data = _bundle()
    data["collectibles"][0][field] = value
    return data


def test_regression_explorer_url_boundaries() -> None:
    base = _bundle()["collectibles"][0]
    sig = base["signature"]
    addr = base["mint_or_asset_address"]
    bad_tx = [
        f"https://explorer.solana.com/tx/{sig}?cluster=devnet#mainnet",
        f"https://explorer.solana.com/tx/{sig}?cluster=devnet#",
        f"https://explorer.solana.com/tx/{sig}?cluster=devnet&redirect=https://example.com",
        f"https://explorer.solana.com/tx/{sig}?redirect=1&cluster=devnet",
        f"https://explorer.solana.com/tx/{sig}/?cluster=devnet",
        f"https://explorer.solana.com//tx//{sig}?cluster=devnet",
        f"https://explorer.solana.com/tx/../tx/{sig}?cluster=devnet",
        f"https://explorer.solana.com/tx/{sig}?cluster=devnet&cluster=devnet",
        f"https://explorer.solana.com:443/tx/{sig}?cluster=devnet",
    ]
    for url in bad_tx:
        result = verify_proof_bundle(_tamper_first("explorer_url", url))
        assert result.ok is False, url
        assert result.proofs[0].verified is False, url
    for url in (
        f"https://explorer.solana.com/address/{addr}/?cluster=devnet",
        f"https://explorer.solana.com//address/{addr}?cluster=devnet",
        f"https://explorer.solana.com/address/{addr}?cluster=devnet#x",
    ):
        assert verify_proof_bundle(_tamper_first("asset_explorer_url", url)).ok is False, url
    data = _bundle()
    data["funding"]["explorer_url"] += "&x=1"
    assert verify_proof_bundle(data).ok is False


def test_regression_rpc_endpoint_boundaries() -> None:
    for endpoint in (
        "https://api.devnet.solana.com#mainnet",
        "https://api.devnet.solana.com/#",
        "https://api.devnet.solana.com/../",
        "https://api.devnet.solana.com/a/..",
        "https://api.devnet.solana.com//",
        "https://api.devnet.solana.com/rpc",
        "https://api.devnet.solana.com?foo=1",
        "https://api.devnet.solana.com/?",
        "http://127.0.0.1:8899/#mainnet",
        "http://127.0.0.1:8899/../x",
    ):
        with pytest.raises(MainnetBlockedError):
            SolanaCollectibleConnector(SolanaConnectorConfig(rpc_endpoint=endpoint))
    for endpoint in ("https://api.devnet.solana.com", "https://api.devnet.solana.com/", "http://127.0.0.1:8899"):
        SolanaCollectibleConnector(SolanaConnectorConfig(rpc_endpoint=endpoint))


def _private_term_from_hashes() -> str:
    """Brute-force a lowercase ascii term matching a stored private-term hash (no plaintext in repo)."""
    import itertools
    import string

    for size in range(3, 9):
        for combo in itertools.product(string.ascii_lowercase, repeat=size):
            term = "".join(combo)
            if hashlib.sha256(term.encode()).hexdigest() in _client._PRIVATE_TERM_HASHES:
                return term
    raise AssertionError("no private term recovered")


def test_regression_private_lore_terms_rejected_in_bundle_text() -> None:
    term = _private_term_from_hashes()
    variants = [term, term.upper(), " ".join(term), "\u200b".join(term)]
    for value in variants:
        for field in ("name", "instruction"):
            with pytest.raises(ProofValidationError, match="private lore"):
                parse_proof_bundle(_tamper_first(field, f"Example {value}"))
    with pytest.raises(ProofValidationError, match="private lore"):
        parse_proof_bundle(_tamper_first("metadata_uri", f"https://example.com/{term}.json"))
    data = _bundle()
    data["extra_" + term] = "x"
    with pytest.raises(ProofValidationError, match="private lore"):
        parse_proof_bundle(data)


def test_regression_local_paths_rejected_in_bundle_text() -> None:
    ws = "/work" + "space/x"
    hb = "/ho" + "me/" + "box/x"
    for value in (
        "Example " + ws,
        hb,
        "C:" + "/secret",
        "D:" + "\\" + "secret",
        "/work" + "\u200b" + "space/x",
        "\uff0f" + "workspace/x",
        "/work" + "space//x",
    ):
        for field in ("name", "instruction"):
            with pytest.raises(ProofValidationError, match="local box paths"):
                parse_proof_bundle(_tamper_first(field, value))
        with pytest.raises(ProofValidationError, match="local box paths"):
            parse_proof_bundle(_tamper_first("metadata_uri", "https://example.com" + (value if value.startswith("/") else "/" + value)))


def test_regression_secret_named_keys_and_pem_rejected() -> None:
    for key in ("private_key", "secretKey", "seed_phrase", "mnemonic", "keypair", "seed"):
        data = _bundle()
        data[key] = "x"
        with pytest.raises(ProofValidationError, match="secret-named"):
            parse_proof_bundle(data)
        data = _bundle()
        data["collectibles"][0][key] = "x"
        with pytest.raises(ProofValidationError, match="secret-named"):
            parse_proof_bundle(data)
    pem = "-----BEGIN " + "PRIVATE" + " KEY-----"
    with pytest.raises(ProofValidationError, match="secret key material"):
        parse_proof_bundle(_tamper_first("name", pem))


def test_regression_parsed_dataclass_bundle_is_scanned_on_verify() -> None:
    parsed = parse_proof_bundle(_bundle())
    bad = dataclasses.replace(parsed.collectibles[0], name="Example " + "/work" + "space/x")
    tampered = dataclasses.replace(parsed, collectibles=(bad,) + parsed.collectibles[1:])
    with pytest.raises(ProofValidationError, match="local box paths"):
        verify_proof_bundle(tampered)


def test_regression_real_signatures_are_not_flagged_as_secrets() -> None:
    assert verify_proof_bundle(_bundle()).ok is True


def _run_server(lines: list[str]) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, str(CONNECTOR_SERVER)],
        input="".join(line + "\n" for line in lines),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        cwd=str(CONNECTOR_SERVER.parent),
    )


def test_regression_mcp_deeply_nested_json_returns_parse_error() -> None:
    deep = "[" * 200_000 + "]" * 200_000
    proc = _run_server([deep, '{"jsonrpc":"2.0","id":1,"method":"ping"}'])
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert out[0]["error"]["code"] == -32700
    assert out[1]["id"] == 1 and out[1]["result"] == {}


def test_regression_mcp_duplicate_keys_and_non_finite_return_parse_error() -> None:
    proc = _run_server([
        '{"jsonrpc":"2.0","id":1,"method":"ping","method":"tools/list"}',
        '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"connector_status","arguments":{"a":1,"a":2}}}',
        '{"jsonrpc":"2.0","id":3,"method":"ping","params":{"x":NaN}}',
        '{"jsonrpc":"2.0","id":4,"method":"ping"}',
    ])
    assert proc.returncode == 0, proc.stderr
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [o.get("error", {}).get("code") for o in out[:3]] == [-32700, -32700, -32700]
    assert out[3]["id"] == 4 and out[3]["result"] == {}


def test_regression_mcp_verify_tool_rejects_unsafe_bundle_text() -> None:
    bundle = _tamper_first("name", "Example " + "/work" + "space/x")
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "verify_devnet_proof_bundle", "arguments": {"bundle": bundle}}}
    proc = _run_server([json.dumps(msg)])
    out = json.loads(proc.stdout.splitlines()[0])
    assert out["result"]["isError"] is True
    assert out["result"]["structuredContent"]["code"] == "proof_validation_error"


# ------------------------------------------------------------------ review Pass 1 Slice 2 regressions

_PING = '{"jsonrpc":"2.0","id":99,"method":"ping"}'
_HOST_MARKERS = ("/work" + "space", "/home/" + "box", "Traceback")


def _verify_call(msg_id: int, arguments: dict[str, Any]) -> str:
    return json.dumps({
        "jsonrpc": "2.0",
        "id": msg_id,
        "method": "tools/call",
        "params": {"name": "verify_devnet_proof_bundle", "arguments": arguments},
    })


def _assert_clean_tool_error(out: dict[str, Any], msg_id: int, code: str) -> None:
    assert out["id"] == msg_id
    assert out["result"]["isError"] is True
    assert out["result"]["structuredContent"]["code"] == code
    text = json.dumps(out)
    assert not any(marker in text for marker in _HOST_MARKERS)


def test_regression_huge_funding_amount_raises_proof_validation_error() -> None:
    for amount in (10**400, -(10**400)):
        bundle = _bundle()
        bundle["funding"]["amount_sol"] = amount
        with pytest.raises(ProofValidationError):
            parse_proof_bundle(bundle)


def test_regression_huge_timeout_raises_connector_error_not_overflow() -> None:
    config = dataclasses.replace(SolanaConnectorConfig(), timeout_seconds=10**400)
    transport, calls = _recording_transport()
    with pytest.raises(SolanaConnectorError, match="too large"):
        SolanaCollectibleConnector(config, transport)
    assert calls == []


def test_regression_invalid_bundle_paths_raise_proof_validation_error() -> None:
    for bad in (chr(0xD800), "x\x00y"):
        with pytest.raises(ProofValidationError, match="not a valid filesystem path") as info:
            load_proof_bundle(bad)
        assert not any(marker in str(info.value) for marker in _HOST_MARKERS)


def test_regression_symlinked_parent_directory_rejected(tmp_path: Path) -> None:
    real = tmp_path / "real"
    nested = real / "nested"
    nested.mkdir(parents=True)
    (real / "proofs.json").write_text(json.dumps(_bundle()), encoding="utf-8")
    (nested / "proofs.json").write_text(json.dumps(_bundle()), encoding="utf-8")
    assert load_proof_bundle(real / "proofs.json").network == "solana-devnet"
    link = tmp_path / "linkdir"
    link.symlink_to(real, target_is_directory=True)
    for bad in (link / "proofs.json", link / "nested" / "proofs.json", tmp_path / "linkdir" / "." / "proofs.json"):
        with pytest.raises(ProofValidationError, match="symlinked directory") as info:
            load_proof_bundle(bad)
        assert not any(marker in str(info.value) for marker in _HOST_MARKERS)


def test_regression_symlinked_parent_hidden_by_dotdot_rejected(tmp_path: Path) -> None:
    (tmp_path / "x" / "y").mkdir(parents=True)
    (tmp_path / "z" / "w").mkdir(parents=True)
    (tmp_path / "z" / "proofs.json").write_text(json.dumps(_bundle()), encoding="utf-8")
    (tmp_path / "x" / "y" / "l").symlink_to(tmp_path / "z" / "w", target_is_directory=True)
    sneaky = str(tmp_path / "x" / "y" / "l" / ".." / "proofs.json")
    assert os.path.exists(sneaky)  # the kernel reaches z/proofs.json through the symlink
    with pytest.raises(ProofValidationError, match="symlinked directory"):
        load_proof_bundle(sneaky)
    assert load_proof_bundle(tmp_path / "z" / "proofs.json").network == "solana-devnet"


def test_regression_empty_trailing_colon_port_rejected() -> None:
    for url in ("https://example.com:", "https://example.com:/x", "https://[::1]:"):
        with pytest.raises(ProofValidationError, match="empty port"):
            validate_https_url(url)
    for endpoint in ("https://api.devnet.solana.com:", "https://api.devnet.solana.com:/"):
        with pytest.raises(MainnetBlockedError, match="empty port"):
            _client.assert_devnet_endpoint(endpoint)
    assert validate_https_url("https://example.com:443/x") == "https://example.com:443/x"
    assert _client.assert_devnet_endpoint("https://api.devnet.solana.com") == "https://api.devnet.solana.com"


_MISSING = object()


class _SlotTransport:
    def __init__(self, slot: Any) -> None:
        self.slot = slot

    def __call__(self, endpoint: str, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        if request["method"] == "getSignatureStatuses":
            entry: dict[str, Any] = {"confirmationStatus": "finalized", "err": None}
            if self.slot is not _MISSING:
                entry["slot"] = self.slot
            return {"result": {"value": [entry]}}
        return {"result": {"value": {"owner": METAPLEX_CORE_PROGRAM_ID}}}


def test_regression_non_int_rpc_slot_is_reported() -> None:
    proof = verify_proof_bundle(_bundle()).proofs[0]
    ok = SolanaCollectibleConnector(transport=_SlotTransport(proof.slot)).check_proof_on_chain(proof)
    assert ok["ok"] is True and ok["issues"] == []
    bad_slots: tuple[Any, ...] = (str(proof.slot), float(proof.slot), True, None, _MISSING, [proof.slot])
    for slot in bad_slots:
        check = SolanaCollectibleConnector(transport=_SlotTransport(slot)).check_proof_on_chain(proof)
        assert check["ok"] is False, slot
        assert "rpc slot is missing or not an integer" in check["issues"], slot
    mismatch = SolanaCollectibleConnector(transport=_SlotTransport(proof.slot + 1)).check_proof_on_chain(proof)
    assert "slot differs from recorded proof" in mismatch["issues"]


def test_regression_mcp_hostile_tool_inputs_do_not_crash_server() -> None:
    huge = _bundle()
    huge["funding"]["amount_sol"] = 10**400
    proc = _run_server([
        _verify_call(1, {"bundle": huge}),
        _verify_call(2, {"path": chr(0xD800)}),
        _verify_call(3, {"path": "x\x00y"}),
        _PING,
    ])
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert len(out) == 4
    for msg_id, item in zip((1, 2, 3), out[:3], strict=True):
        _assert_clean_tool_error(item, msg_id, "proof_validation_error")
    assert out[3]["id"] == 99 and out[3]["result"] == {}


def test_regression_mcp_hostile_inputs_module_invocation_matches() -> None:
    lines = [_verify_call(2, {"path": chr(0xD800)}), _verify_call(3, {"path": "x\x00y"}), _PING]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(REPO_ROOT))
    proc = subprocess.run(
        [sys.executable, "-m", "animepipe.connectors.solana_collectible.server"],
        input="".join(line + "\n" for line in lines),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        cwd=str(REPO_ROOT),
    )
    assert proc.returncode == 0 and proc.stderr == ""
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    _assert_clean_tool_error(out[0], 2, "proof_validation_error")
    _assert_clean_tool_error(out[1], 3, "proof_validation_error")
    assert out[2]["result"] == {}


def _load_server_module() -> Any:
    from animepipe.connectors.solana_collectible import server

    return server


def test_regression_mcp_unexpected_exception_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    server = _load_server_module()
    leak = "boom at " + "/work" + "space/secret/file.py"

    def explode(_args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError(leak)

    monkeypatch.setitem(server._HANDLERS, "connector_status", explode)
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "connector_status"}}
    reply = server.handle_message(call)
    _assert_clean_tool_error(reply, 1, "internal_error")

    def explode_handle(_message: Any) -> dict[str, Any]:
        raise RuntimeError(leak)

    monkeypatch.setattr(server, "handle_message", explode_handle)
    stdout = io.StringIO()
    server.serve_stdio(io.StringIO(json.dumps(call) + "\n" + _PING + "\n"), stdout)
    out = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert out[0]["error"]["code"] == -32603 and out[0]["id"] == 1
    assert not any(marker in stdout.getvalue() for marker in _HOST_MARKERS)


def test_regression_mcp_invalid_request_ids_rejected() -> None:
    bad_ids = ["true", "false", "1.5", "[1]", '{"a":1}']
    lines = ['{"jsonrpc":"2.0","id":' + raw + ',"method":"ping"}' for raw in bad_ids]
    lines += ['{"jsonrpc":"2.0","id":"s","method":"ping"}', '{"jsonrpc":"2.0","id":null,"method":"ping"}',
              '{"jsonrpc":"2.0","id":7,"method":"ping"}', '{"jsonrpc":"2.0","method":"ping"}']
    proc = _run_server(lines)
    assert proc.returncode == 0 and proc.stderr == ""
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert len(out) == len(bad_ids) + 3  # notification without id gets no reply
    for item in out[: len(bad_ids)]:
        assert item["error"]["code"] == -32600
        assert item["id"] is None
    assert out[len(bad_ids)]["id"] == "s" and out[len(bad_ids)]["result"] == {}
    assert out[len(bad_ids) + 1]["id"] is None and out[len(bad_ids) + 1]["result"] == {}
    assert out[len(bad_ids) + 2]["id"] == 7


def test_regression_mcp_oversized_line_is_bounded_and_recovers() -> None:
    import io

    server = _load_server_module()

    class SizedStream(io.StringIO):
        def __iter__(self) -> Any:
            raise AssertionError("unbounded iteration over stdin")

        def readline(self, size: Any = -1) -> str:
            assert size is not None and 0 < size <= server.MAX_LINE_BYTES + 1
            return super().readline(size)

    big = " " * (server.MAX_LINE_BYTES + 5) + "x" * (3 * server.MAX_LINE_BYTES)
    stream = SizedStream(big + "\n" + _PING + "\n" + "y" * (server.MAX_LINE_BYTES + 1))
    stdout = io.StringIO()
    server.serve_stdio(stream, stdout)
    out = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert len(out) == 3
    assert out[0]["error"]["code"] == -32700 and out[0]["id"] is None
    assert out[1]["id"] == 99 and out[1]["result"] == {}
    assert out[2]["error"]["code"] == -32700

    exact = '{"jsonrpc":"2.0","id":5,"method":"ping"}'
    padded = exact + " " * (server.MAX_LINE_BYTES - len(exact))
    stdout = io.StringIO()
    server.serve_stdio(io.StringIO(padded + "\n"), stdout)
    assert json.loads(stdout.getvalue())["id"] == 5


def test_regression_closed_stdout_pipe_exits_cleanly() -> None:
    import os

    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.Popen(
        [sys.executable, str(CONNECTOR_SERVER)],
        cwd=CONNECTOR_SERVER.parent,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    proc.stdout.close()
    try:
        proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n").encode())
        proc.stdin.flush()
    except BrokenPipeError:
        pass
    proc.stdin.close()
    try:
        err = proc.stderr.read()
        rc = proc.wait(timeout=30)
    finally:
        proc.stderr.close()
    assert rc == 0, err
    assert err == b""
