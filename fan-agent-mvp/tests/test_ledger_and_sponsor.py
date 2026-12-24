"""Tests for the read-only ownership ledgers and the capped sponsorship guard."""

from __future__ import annotations

import ast
import copy
import dataclasses
import json
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from fan_agent_mvp import ledger_adapter, sponsor_guard
from fan_agent_mvp.ledger_adapter import (
    LedgerError,
    OfflineFixtureLedger,
    OwnershipLedger,
    OwnershipReceipt,
    ReceiptIntent,
    SolanaLedgerAdapter,
)
from fan_agent_mvp.sponsor_guard import (
    SponsorGuard,
    SponsorGuardError,
    SponsorPolicy,
)

PKG = Path(__file__).resolve().parents[1] / "fan_agent_mvp"
OWNER = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
OTHER = "So11111111111111111111111111111111111111112"
ASSET_A = "4Nd1mYQ4kq9ZxJ2mPvT8sYbWcRfHgMnK3pQxVzAaBbCc"
ASSET_B = "5Nd1mYQ4kq9ZxJ2mPvT8sYbWcRfHgMnK3pQxVzAaBbCc"
ASSET_C = "6Nd1mYQ4kq9ZxJ2mPvT8sYbWcRfHgMnK3pQxVzAaBbCc"
SHA = "a" * 64
EVM = "0x" + "1" * 40
URI = "https://example.org/meta.json"


def receipt(asset: str = ASSET_A, owner: str = OWNER, verified: bool = True) -> OwnershipReceipt:
    return OwnershipReceipt(
        f"r-{asset[:4]}", owner, asset, "offline-fixture", "offline-fixture", verified, SHA, 7
    )


def item(
    asset: str = ASSET_A,
    owner: str = OWNER,
    *,
    compressed: Any = False,
    interface: str = "MplCoreAsset",
    **extra: Any,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": asset,
        "interface": interface,
        "ownership": {"owner": owner},
        "compression": {"compressed": compressed},
        "content": {"json_uri": "https://example.org/a.json"},
    }
    data.update(extra)
    return data


def das(*items: dict[str, Any], slot: Any = 250) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"context": {"slot": slot}, "total": len(items), "items": list(items)},
    }


# ---------------------------------------------------------------------------
# Receipts and intents
# ---------------------------------------------------------------------------


def test_receipt_is_frozen_and_metadata_is_read_only_copy() -> None:
    source = {"k": "v"}
    rec = dataclasses.replace(receipt(), metadata=source)
    source["k"] = "changed"
    assert rec.metadata["k"] == "v"
    with pytest.raises(TypeError):
        rec.metadata["k"] = "x"
    with pytest.raises(dataclasses.FrozenInstanceError):
        rec.verified = False
    assert rec.to_dict()["metadata"] == {"k": "v"}


@pytest.mark.parametrize(
    ("field_name", "bad"),
    [
        ("owner_address", EVM),
        ("owner_address", True),
        ("owner_address", "not base58 0OIl"),
        ("asset_id", EVM),
        ("asset_id", False),
        ("asset_standard", "erc-721"),
        ("network", "base-mainnet"),
        ("verified", 1),
        ("verified", "yes"),
        ("provenance_sha256", "A" * 64),
        ("provenance_sha256", "abc"),
        ("slot_or_block", True),
        ("slot_or_block", -1),
        ("slot_or_block", 1.5),
        ("receipt_id", ""),
        ("metadata", ["not", "mapping"]),
        ("metadata", {1: "x"}),
        ("metadata", {"k": ["nested"]}),
    ],
)
def test_receipt_rejects_invalid_fields(field_name: str, bad: Any) -> None:
    with pytest.raises(LedgerError):
        dataclasses.replace(receipt(), **{field_name: bad})


def test_receipt_rejects_secret_in_metadata() -> None:
    with pytest.raises(LedgerError):
        dataclasses.replace(receipt(), metadata={"note": "my seed phrase is hidden"})


def test_intent_defaults_to_dry_run_and_refuses_live() -> None:
    intent = ReceiptIntent("mint_receipt", "solana-mainnet", OWNER, "metaplex-core", URI, SHA)
    assert intent.dry_run is True
    with pytest.raises(LedgerError):
        dataclasses.replace(intent, dry_run=False)
    with pytest.raises(LedgerError):
        dataclasses.replace(intent, dry_run=1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        intent.dry_run = False


@pytest.mark.parametrize(
    ("field_name", "bad"),
    [
        ("action", "transfer"),
        ("network", "ethereum"),
        ("recipient", EVM),
        ("recipient", True),
        ("asset_standard", "spl-token"),
        ("metadata_uri", "http://example.org/meta.json"),
        ("metadata_uri", "javascript:alert(1)"),
        ("metadata_uri", "file:///etc/passwd"),
        ("metadata_uri", "https://user:pw@example.org/m.json"),
        ("metadata_uri", "https://exa mple.org/m.json"),
        ("provenance_sha256", "zz"),
    ],
)
def test_intent_rejects_invalid_fields(field_name: str, bad: Any) -> None:
    intent = ReceiptIntent("mint_receipt", "solana-mainnet", OWNER, "metaplex-core", URI, SHA)
    with pytest.raises(LedgerError):
        dataclasses.replace(intent, **{field_name: bad})


@pytest.mark.parametrize("uri", [URI, "ipfs://bafyexample", "http://127.0.0.1:3847/m.json",
                                 "http://localhost/m.json", "http://[::1]/m.json"])
def test_intent_accepts_safe_metadata_uris(uri: str) -> None:
    assert ReceiptIntent(
        "mint_receipt", "offline-fixture", OWNER, "offline-fixture", uri, SHA
    ).metadata_uri == uri


# ---------------------------------------------------------------------------
# Protocol + OfflineFixtureLedger
# ---------------------------------------------------------------------------


def test_both_ledgers_satisfy_protocol() -> None:
    assert isinstance(OfflineFixtureLedger(), OwnershipLedger)
    assert isinstance(SolanaLedgerAdapter(), OwnershipLedger)


def test_offline_ledger_verifies_lists_and_is_deterministic() -> None:
    records = [receipt(ASSET_C), receipt(ASSET_A), receipt(ASSET_B, OTHER),
               receipt(ASSET_B, verified=False)]
    ledger = OfflineFixtureLedger(records)
    again = OfflineFixtureLedger(list(reversed(records)))
    assert ledger.verify_ownership(OWNER, ASSET_A).verified is True
    assert ledger.verify_ownership(OWNER, ASSET_B).verified is False
    listed = ledger.list_owner_assets(OWNER)
    assert [r.asset_id for r in listed] == sorted([ASSET_A, ASSET_C])
    assert listed == again.list_owner_assets(OWNER)
    assert [r.asset_id for r in ledger.list_owner_assets(OTHER)] == [ASSET_B]


def test_offline_ledger_unknown_asset_returns_deterministic_unverified() -> None:
    ledger = OfflineFixtureLedger([receipt()])
    first = ledger.verify_ownership(OTHER, ASSET_A)
    second = OfflineFixtureLedger([receipt()]).verify_ownership(OTHER, ASSET_A)
    assert first.verified is False
    assert first == second
    assert first.network == "offline-fixture"


def test_offline_ledger_rejects_bad_records_duplicates_and_addresses() -> None:
    with pytest.raises(LedgerError):
        OfflineFixtureLedger([{"not": "a receipt"}])
    with pytest.raises(LedgerError):
        OfflineFixtureLedger([receipt(), receipt()])
    ledger = OfflineFixtureLedger()
    for bad in (EVM, True, None, 5):
        with pytest.raises(LedgerError):
            ledger.verify_ownership(bad, ASSET_A)
        with pytest.raises(LedgerError):
            ledger.list_owner_assets(bad)
        with pytest.raises(LedgerError):
            ledger.verify_ownership(OWNER, bad)


def test_mint_intents_are_dry_run_and_validate_inputs() -> None:
    for ledger, network in ((OfflineFixtureLedger(), "offline-fixture"),
                            (SolanaLedgerAdapter(), "solana-mainnet")):
        intent = ledger.build_mint_receipt_intent(
            OWNER, asset_id=ASSET_A, provenance_sha256=SHA, metadata_uri=URI
        )
        assert intent.dry_run is True
        assert intent.network == network
        assert intent.action == "mint_receipt"
        with pytest.raises(LedgerError):
            ledger.build_mint_receipt_intent(
                EVM, asset_id=ASSET_A, provenance_sha256=SHA, metadata_uri=URI
            )
        with pytest.raises(LedgerError):
            ledger.build_mint_receipt_intent(
                OWNER, asset_id=EVM, provenance_sha256=SHA, metadata_uri=URI
            )
        with pytest.raises(LedgerError):
            ledger.build_mint_receipt_intent(
                OWNER, asset_id=ASSET_A, provenance_sha256="bad", metadata_uri=URI
            )


# ---------------------------------------------------------------------------
# SolanaLedgerAdapter: request builders
# ---------------------------------------------------------------------------


def test_build_get_assets_by_owner_request() -> None:
    adapter = SolanaLedgerAdapter()
    req = adapter.build_metaplex_core_rpc_request(OWNER)
    assert req == {
        "jsonrpc": "2.0", "id": 1, "method": "getAssetsByOwner",
        "params": {"ownerAddress": OWNER, "page": 1, "limit": 1000},
    }
    scoped = adapter.build_metaplex_core_rpc_request(OWNER, collection_address=OTHER)
    assert scoped["params"]["collection"] == OTHER
    json.dumps(scoped)


@pytest.mark.parametrize("bad", [EVM, True, "", "xyz", 5])
def test_request_builders_reject_bad_addresses(bad: Any) -> None:
    adapter = SolanaLedgerAdapter()
    with pytest.raises(LedgerError):
        adapter.build_metaplex_core_rpc_request(bad)
    with pytest.raises(LedgerError):
        adapter.build_metaplex_core_rpc_request(OWNER, collection_address=bad)
    with pytest.raises(LedgerError):
        adapter.build_account_info_request(bad)


def test_build_account_info_request() -> None:
    req = SolanaLedgerAdapter().build_account_info_request(ASSET_A)
    assert req["method"] == "getAccountInfo"
    assert req["params"][0] == ASSET_A
    assert req["jsonrpc"] == "2.0"


# ---------------------------------------------------------------------------
# SolanaLedgerAdapter: response parsing
# ---------------------------------------------------------------------------


def test_parse_core_and_compressed_assets() -> None:
    adapter = SolanaLedgerAdapter()
    response = das(item(ASSET_B), item(ASSET_A, compressed=True, interface="V1_NFT"))
    parsed = adapter.parse_metaplex_core_response(response, expected_owner=OWNER)
    assert [r.asset_id for r in parsed] == sorted([ASSET_A, ASSET_B])
    by_id = {r.asset_id: r for r in parsed}
    assert by_id[ASSET_A].asset_standard == "bubblegum-cnft"
    assert by_id[ASSET_B].asset_standard == "metaplex-core"
    assert all(r.verified and r.slot_or_block == 250 for r in parsed)
    assert all(r.network == "solana-mainnet" for r in parsed)
    assert parsed == adapter.parse_metaplex_core_response(
        json.dumps(response), expected_owner=OWNER
    )


def test_parse_single_asset_result_and_expected_asset_filter() -> None:
    adapter = SolanaLedgerAdapter()
    single = {"jsonrpc": "2.0", "result": {**item(), "slot": 9}}
    parsed = adapter.parse_metaplex_core_response(single, expected_owner=OWNER)
    assert len(parsed) == 1 and parsed[0].slot_or_block == 9
    filtered = adapter.parse_metaplex_core_response(
        das(item(ASSET_A), item(ASSET_B)), expected_owner=OWNER, expected_asset_id=ASSET_B
    )
    assert [r.asset_id for r in filtered] == [ASSET_B]
    with pytest.raises(LedgerError):
        adapter.parse_metaplex_core_response(
            das(item(ASSET_A)), expected_owner=OWNER, expected_asset_id=ASSET_C
        )


@pytest.mark.parametrize(
    "response",
    [
        "{not json",
        "[1, 2]",
        None,
        42,
        {"id": 1, "result": {"items": []}},
        {"jsonrpc": "2.0", "error": {"code": -32601, "message": "method not found"}},
        {"jsonrpc": "2.0", "result": None},
        {"jsonrpc": "2.0", "result": {"items": "nope"}},
        {"jsonrpc": "2.0", "result": {"context": {"slot": 1}}},
        {"jsonrpc": "2.0", "result": {"context": {"slot": 1}, "items": ["x"]}},
    ],
)
def test_parse_fails_closed_on_rpc_errors_and_malformed_json(response: Any) -> None:
    with pytest.raises(LedgerError):
        SolanaLedgerAdapter().parse_metaplex_core_response(response, expected_owner=OWNER)


@pytest.mark.parametrize(
    "bad_item",
    [
        item(owner=OTHER),
        item(owner=EVM),
        item(burnt=True),
        item(compressed=1),
        item(compressed="false"),
        item(interface="V1_NFT"),
        item(interface="FungibleToken"),
        {**item(), "ownership": None},
        {**item(), "id": EVM},
        {**item(), "compression": []},
        {**item(), "content": {"json_uri": "http://evil.example/a.json"}},
        {**item(), "content": {"json_uri": 5}},
    ],
)
def test_parse_fails_closed_on_bad_items(bad_item: dict[str, Any]) -> None:
    with pytest.raises(LedgerError):
        SolanaLedgerAdapter().parse_metaplex_core_response(das(bad_item), expected_owner=OWNER)


@pytest.mark.parametrize("slot", [True, False, -1, "250", None, 2.5])
def test_parse_rejects_bool_or_invalid_slot(slot: Any) -> None:
    with pytest.raises(LedgerError):
        SolanaLedgerAdapter().parse_metaplex_core_response(
            das(item(), slot=slot), expected_owner=OWNER
        )


def test_parse_rejects_missing_slot_duplicates_and_bad_expected_owner() -> None:
    adapter = SolanaLedgerAdapter()
    no_slot = {"jsonrpc": "2.0", "result": {"items": [item()]}}
    with pytest.raises(LedgerError):
        adapter.parse_metaplex_core_response(no_slot, expected_owner=OWNER)
    with pytest.raises(LedgerError):
        adapter.parse_metaplex_core_response(das(item(), item()), expected_owner=OWNER)
    for bad in (EVM, True):
        with pytest.raises(LedgerError):
            adapter.parse_metaplex_core_response(das(item()), expected_owner=bad)


def test_parse_does_not_mutate_input_and_empty_list_is_empty() -> None:
    response = das(item())
    snapshot = copy.deepcopy(response)
    SolanaLedgerAdapter().parse_metaplex_core_response(response, expected_owner=OWNER)
    assert response == snapshot
    assert SolanaLedgerAdapter().parse_metaplex_core_response(das(), expected_owner=OWNER) == ()


def test_adapter_protocol_lookups_use_loaded_responses() -> None:
    adapter = SolanaLedgerAdapter()
    assert adapter.verify_ownership(OWNER, ASSET_A).verified is False
    adapter.load_response(das(item(ASSET_A), item(ASSET_B)), expected_owner=OWNER)
    adapter.load_response(das(item(ASSET_C, OTHER)), expected_owner=OTHER)
    assert adapter.verify_ownership(OWNER, ASSET_A).verified is True
    assert adapter.verify_ownership(OWNER, ASSET_C).verified is False
    assert [r.asset_id for r in adapter.list_owner_assets(OWNER)] == sorted([ASSET_A, ASSET_B])
    assert [r.asset_id for r in adapter.list_owner_assets(OTHER)] == [ASSET_C]


# ---------------------------------------------------------------------------
# Blinks metadata
# ---------------------------------------------------------------------------


def test_blink_metadata_disabled_by_default() -> None:
    adapter = SolanaLedgerAdapter()
    meta = adapter.build_blink_action_metadata(
        "Example Studio", "Claim a demo receipt",
        action_url="https://example.org/api/action", icon_url="https://example.org/icon.png",
    )
    assert meta["disabled"] is True
    assert meta["type"] == "action"
    assert meta["links"]["actions"][0]["href"] == "https://example.org/api/action"
    enabled = adapter.build_blink_action_metadata(
        "Example Studio", "Claim", action_url="http://127.0.0.1:3847/a",
        icon_url="http://localhost:3847/i.png", enabled=True,
    )
    assert enabled["disabled"] is False


@pytest.mark.parametrize(
    "bad_url",
    ["http://example.org/a", "ftp://example.org/a", "javascript:alert(1)", "/relative",
     "https://user:pw@example.org/a", "https://"],
)
def test_blink_metadata_rejects_unsafe_urls(bad_url: str) -> None:
    adapter = SolanaLedgerAdapter()
    with pytest.raises(LedgerError):
        adapter.build_blink_action_metadata("T", "D", action_url=bad_url, icon_url=URI)
    with pytest.raises(LedgerError):
        adapter.build_blink_action_metadata("T", "D", action_url=URI, icon_url=bad_url)


def test_blink_metadata_rejects_secrets_and_non_bool_enabled() -> None:
    adapter = SolanaLedgerAdapter()
    with pytest.raises(LedgerError):
        adapter.build_blink_action_metadata(
            "api key sk-abcd1234 leaked", "D", action_url=URI, icon_url=URI
        )
    with pytest.raises(LedgerError):
        adapter.build_blink_action_metadata(
            "T", "D", action_url=URI, icon_url=URI, enabled="yes"
        )
    with pytest.raises(LedgerError):
        adapter.build_blink_action_metadata("", "D", action_url=URI, icon_url=URI)


# ---------------------------------------------------------------------------
# SponsorPolicy
# ---------------------------------------------------------------------------


def test_policy_defaults_are_disabled_and_capped() -> None:
    policy = SponsorPolicy()
    assert policy.enabled is False
    assert (policy.mamori_approved, policy.kotoha_approved, policy.leo_approved) == (
        False, False, False
    )
    assert policy.max_fee_lamports_per_tx == 10_000
    assert policy.max_tx_per_user_per_day == 5
    assert policy.max_daily_budget_lamports == 5_000_000
    assert policy.to_dict()["enabled"] is False
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.enabled = True


def test_policy_enabled_requires_all_three_approvals() -> None:
    for flags in [(True, True, False), (True, False, True), (False, True, True),
                  (False, False, False), (True, False, False)]:
        with pytest.raises(SponsorGuardError):
            SponsorPolicy(enabled=True, mamori_approved=flags[0], kotoha_approved=flags[1],
                          leo_approved=flags[2])
    ok = SponsorPolicy(
        enabled=True, mamori_approved=True, kotoha_approved=True, leo_approved=True
    )
    assert ok.enabled is True


@pytest.mark.parametrize(
    "name", ["max_fee_lamports_per_tx", "max_tx_per_user_per_day", "max_daily_budget_lamports"]
)
@pytest.mark.parametrize("bad", [True, False, 0, -1, 1.5, "5", None])
def test_policy_rejects_bool_and_non_positive_limits(name: str, bad: Any) -> None:
    with pytest.raises(SponsorGuardError):
        SponsorPolicy(**{name: bad})


@pytest.mark.parametrize(
    "name", ["enabled", "mamori_approved", "kotoha_approved", "leo_approved"]
)
@pytest.mark.parametrize("bad", [1, 0, "true", None])
def test_policy_rejects_non_bool_flags(name: str, bad: Any) -> None:
    with pytest.raises(SponsorGuardError):
        SponsorPolicy(**{name: bad})


# ---------------------------------------------------------------------------
# SponsorGuard
# ---------------------------------------------------------------------------


def enabled_policy(**overrides: Any) -> SponsorPolicy:
    base: dict[str, Any] = {
        "enabled": True, "mamori_approved": True, "kotoha_approved": True, "leo_approved": True
    }
    base.update(overrides)
    return SponsorPolicy(**base)


def test_guard_defaults_to_disabled_and_records_nothing() -> None:
    guard = SponsorGuard()
    decision = guard.evaluate_request("user-1", estimated_fee_lamports=5000, day_utc="2026-12-21")
    assert decision.allowed is False
    assert "disabled" in decision.reason
    assert guard.snapshot() == {"user_counts": {}, "daily_spent_lamports": {}}
    assert guard.policy.enabled is False
    with pytest.raises(SponsorGuardError):
        SponsorGuard("not a policy")


def test_guard_allows_within_caps_and_tracks_deterministically() -> None:
    guard = SponsorGuard(enabled_policy())
    first = guard.evaluate_request("u1", estimated_fee_lamports=5000, day_utc="2026-12-21")
    second = guard.evaluate_request("u1", estimated_fee_lamports=5000, day_utc="2026-12-21")
    assert first.allowed and second.allowed
    assert (second.user_tx_count, second.daily_spent_lamports) == (2, 10_000)
    assert guard.snapshot() == {
        "user_counts": {"2026-12-21|u1": 2}, "daily_spent_lamports": {"2026-12-21": 10_000}
    }


def test_guard_enforces_fee_ceiling() -> None:
    guard = SponsorGuard(enabled_policy())
    assert guard.evaluate_request(
        "u1", estimated_fee_lamports=10_000, day_utc="2026-12-21"
    ).allowed
    denied = guard.evaluate_request("u1", estimated_fee_lamports=10_001, day_utc="2026-12-21")
    assert denied.allowed is False and "ceiling" in denied.reason
    assert guard.snapshot()["daily_spent_lamports"] == {"2026-12-21": 10_000}


def test_guard_enforces_per_user_daily_cap_and_resets_next_day() -> None:
    guard = SponsorGuard(enabled_policy())
    for _ in range(5):
        assert guard.evaluate_request("u1", estimated_fee_lamports=1, day_utc="2026-12-21").allowed
    denied = guard.evaluate_request("u1", estimated_fee_lamports=1, day_utc="2026-12-21")
    assert denied.allowed is False and "per-user" in denied.reason
    assert guard.evaluate_request("u2", estimated_fee_lamports=1, day_utc="2026-12-21").allowed
    assert guard.evaluate_request("u1", estimated_fee_lamports=1, day_utc="2026-12-22").allowed


def test_guard_enforces_global_daily_budget() -> None:
    guard = SponsorGuard(enabled_policy(max_daily_budget_lamports=15_000))
    assert guard.evaluate_request("a", estimated_fee_lamports=10_000, day_utc="2026-12-21").allowed
    denied = guard.evaluate_request("b", estimated_fee_lamports=6000, day_utc="2026-12-21")
    assert denied.allowed is False and "budget" in denied.reason
    assert guard.evaluate_request("b", estimated_fee_lamports=5000, day_utc="2026-12-21").allowed


@pytest.mark.parametrize(
    ("user", "fee", "day"),
    [
        ("", 1, "2026-12-21"),
        (None, 1, "2026-12-21"),
        ("x" * 129, 1, "2026-12-21"),
        ("u1", True, "2026-12-21"),
        ("u1", 0, "2026-12-21"),
        ("u1", -5, "2026-12-21"),
        ("u1", 1.5, "2026-12-21"),
        ("u1", 1, "2026-12-21T00:00:00Z"),
        ("u1", 1, "2026-02-30"),
        ("u1", 1, "20261221"),
        ("u1", 1, None),
    ],
)
def test_guard_rejects_invalid_requests(user: Any, fee: Any, day: Any) -> None:
    guard = SponsorGuard(enabled_policy())
    with pytest.raises(SponsorGuardError):
        guard.evaluate_request(user, estimated_fee_lamports=fee, day_utc=day)


def test_guard_rejects_backwards_day_and_secret_user_id() -> None:
    guard = SponsorGuard(enabled_policy())
    guard.evaluate_request("u1", estimated_fee_lamports=1, day_utc="2026-12-21")
    with pytest.raises(SponsorGuardError):
        guard.evaluate_request("u1", estimated_fee_lamports=1, day_utc="2026-12-20")
    with pytest.raises(SponsorGuardError):
        guard.evaluate_request("seed phrase holder", estimated_fee_lamports=1,
                               day_utc="2026-12-21")


def test_guard_is_deterministic_across_instances() -> None:
    def run() -> list[bool]:
        guard = SponsorGuard(enabled_policy(max_tx_per_user_per_day=2))
        return [
            guard.evaluate_request(u, estimated_fee_lamports=f, day_utc="2026-12-21").allowed
            for u, f in (("a", 100), ("a", 100), ("a", 100), ("b", 20_000), ("b", 100))
        ]

    assert run() == run() == [True, True, False, False, True]


# ---------------------------------------------------------------------------
# Static hygiene: stdlib-only, no network, no suppressions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["ledger_adapter.py", "sponsor_guard.py"])
def test_modules_are_stdlib_only_and_have_no_network_imports(name: str) -> None:
    tree = ast.parse((PKG / name).read_text(encoding="utf-8"))
    allowed_local = {"fan_agent_mvp"}
    banned = {"socket", "urllib.request", "http", "http.client", "ssl", "asyncio",
              "subprocess", "requests", "aiohttp"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert alias.name not in banned and top not in banned
                assert top in sys.stdlib_module_names or top in allowed_local
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert node.module not in banned and top not in banned
            assert top in sys.stdlib_module_names or top in allowed_local


def test_no_network_calls_made_during_ledger_and_sponsor_ops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network must not be called")

    monkeypatch.setattr(socket, "create_connection", boom)
    adapter = SolanaLedgerAdapter()
    assert adapter.parse_metaplex_core_response(das(item()), expected_owner=OWNER)[0].verified
    guard = SponsorGuard(enabled_policy())
    assert guard.evaluate_request("alice", estimated_fee_lamports=100, day_utc="2026-12-21").allowed


def test_modules_have_no_lint_or_type_suppressions() -> None:
    for mod in (ledger_adapter, sponsor_guard):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert ("# " + "noqa") not in src
        assert ("# type: " + "ignore") not in src
        assert ("# " + "pragma") not in src


@pytest.mark.parametrize("bad_interface", [[], {}, 123, None])
def test_regression_hostile_das_interface_raises_ledger_error(bad_interface: Any) -> None:
    adapter = SolanaLedgerAdapter()
    with pytest.raises(LedgerError):
        adapter.parse_metaplex_core_response(
            das(item(interface=bad_interface)), expected_owner=OWNER
        )


@pytest.mark.parametrize("bad_burnt", [True, "true", 1, "false", 0, [], {}])
def test_regression_burnt_requires_strict_false_or_absent(bad_burnt: Any) -> None:
    adapter = SolanaLedgerAdapter()
    payload = das(item(burnt=bad_burnt))
    if bad_burnt is True:
        try:
            records = adapter.parse_metaplex_core_response(payload, expected_owner=OWNER)
        except LedgerError:
            pass
        else:
            assert records == () or all(not r.verified for r in records)
    else:
        with pytest.raises(LedgerError):
            adapter.parse_metaplex_core_response(payload, expected_owner=OWNER)


def test_regression_sponsor_guard_case_whitespace_nfkc_and_thread_safety() -> None:
    guard = SponsorGuard(enabled_policy(max_tx_per_user_per_day=2))
    d1 = guard.evaluate_request("alice", estimated_fee_lamports=1000, day_utc="2026-12-21")
    d2 = guard.evaluate_request("\uff41lice", estimated_fee_lamports=1000, day_utc="2026-12-21")
    d3 = guard.evaluate_request(" ALICE ", estimated_fee_lamports=1000, day_utc="2026-12-21")
    assert d1.allowed is True
    assert d2.allowed is True
    assert d2.user_id == "alice"
    assert d2.user_tx_count == 2
    assert d3.allowed is False

    # Concurrent threads share one lock-protected counter without exceeding cap.
    concurrent_guard = SponsorGuard(enabled_policy(max_tx_per_user_per_day=5))
    results: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        dec = concurrent_guard.evaluate_request(
            "bob", estimated_fee_lamports=100, day_utc="2026-12-21"
        )
        with lock:
            results.append(dec.allowed)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert results.count(True) == 5
    assert results.count(False) == 7

@pytest.mark.parametrize(
    "bad_url",
    [
        "https://api.mainnet-beta.solana.com:99999",
        "https://[::1",
        "https://api.mainnet-beta.solana.com\\evil",
        "https://@api.mainnet-beta.solana.com",
        "https://api.mainnet-beta.solana.com/\u202erpc",
    ],
)
def test_solana_ledger_adapter_rejects_unsafe_rpc_urls(bad_url: str) -> None:
    adapter = SolanaLedgerAdapter()
    with pytest.raises(LedgerError):
        adapter.build_blink_action_metadata(
            title="Test",
            icon_url=bad_url,
            description="Test description",
            action_url="https://example.com/action",
        )


# --- EL-33 Slice 1 polish: empty port in ledger URLs ---------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com:",
        "https://example.com:/meta.json",
        "https://[::1]:",
        "http://127.0.0.1:/meta.json",
        "ipfs://bafyexample:",
    ],
)
def test_solana_ledger_adapter_rejects_empty_port(bad_url: str) -> None:
    adapter = SolanaLedgerAdapter()
    with pytest.raises(LedgerError, match="empty port"):
        adapter.build_blink_action_metadata(
            title="Test",
            icon_url=bad_url,
            description="Test description",
            action_url="https://example.com/action",
        )


def test_ledger_url_still_accepts_explicit_port() -> None:
    adapter = SolanaLedgerAdapter()
    result = adapter.build_blink_action_metadata(
        title="Test",
        icon_url="https://example.com:8443/icon.png",
        description="Test description",
        action_url="https://example.com/action",
    )
    assert result["icon"] == "https://example.com:8443/icon.png"
