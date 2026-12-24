"""Chain-agnostic ownership/provenance receipt ledgers for fan-core.

Pure standard library and strictly $0 read-only: builds request payloads and
parses responses offline. Never opens network connections, never signs
anything and never handles private keys.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

from fan_agent_mvp.schemas import SchemaError, assert_no_secrets
from fan_agent_mvp.solana_tipping import (
    SOLANA_MAINNET,
    TippingError,
    validate_solana_public_address,
)

__all__ = [
    "ASSET_STANDARDS", "OFFLINE_NETWORK", "LedgerError", "OfflineFixtureLedger",
    "OwnershipLedger", "OwnershipReceipt", "ReceiptIntent", "SolanaLedgerAdapter",
]

OFFLINE_NETWORK = "offline-fixture"
ASSET_STANDARDS = ("metaplex-core", "bubblegum-cnft", "offline-fixture")
_NETWORKS = (SOLANA_MAINNET, OFFLINE_NETWORK)
_CORE_INTERFACES = frozenset({"MplCoreAsset", "MplCoreCollection"})
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_SCALAR = (str, int, float, bool, type(None))


class LedgerError(ValueError):
    """Raised when ledger input or an RPC response is invalid or unverifiable."""


def _fail(condition: bool, message: str) -> None:
    if not condition:
        raise LedgerError(message)


def _text(value: Any, name: str, limit: int = 280) -> str:
    _fail(isinstance(value, str) and bool(value.strip()), f"{name} must be a non-empty string")
    _fail(len(value) <= limit, f"{name} must be at most {limit} characters")
    try:
        assert_no_secrets(value, name)
    except SchemaError as exc:
        raise LedgerError(str(exc)) from exc
    return value


def _address(value: Any, name: str) -> str:
    try:
        return validate_solana_public_address(value)
    except TippingError as exc:
        raise LedgerError(str(exc).replace("public_recipient_address", name)) from exc


def _sha256(value: Any, name: str) -> str:
    ok = isinstance(value, str) and _SHA256_RE.fullmatch(value) is not None
    _fail(ok, f"{name} must be a lowercase hex SHA-256 digest")
    return value


def _int(value: Any, name: str) -> int:
    ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    _fail(ok, f"{name} must be a non-negative integer")
    return value


def _bool(value: Any, name: str) -> bool:
    _fail(isinstance(value, bool), f"{name} must be a boolean")
    return value


def _choice(value: Any, name: str, allowed: tuple[str, ...]) -> None:
    _fail(value in allowed, f"{name} must be one of {allowed}")


def _loopback(host: str) -> bool:
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _url(value: Any, name: str, *, metadata: bool = False) -> str:
    """Accept https URLs, loopback http URLs and (for metadata only) ipfs:// URIs."""
    url = _text(value, name, 2048)
    _fail(
        not any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 or unicodedata.category(c) in {"Cc", "Cf"}
            for c in url
        ),
        f"{name} has whitespace, control, or invisible chars",
    )
    _fail("\\" not in url, f"{name} must not contain backslashes")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise LedgerError(f"{name} is not a valid URL") from exc
    _fail(not parts.netloc.endswith(":"), f"{name} has an empty port")
    _fail(port is None or 1 <= port <= 65535, f"{name} port is out of range")
    _fail(
        parts.username is None and parts.password is None and "@" not in parts.netloc,
        f"{name} must not contain credentials",
    )
    host = parts.hostname or ""
    ok = (
        (metadata and parts.scheme == "ipfs" and bool(parts.netloc))
        or (parts.scheme == "https" and bool(host))
        or (parts.scheme == "http" and _loopback(host))
    )
    _fail(ok, f"{name} must be an https or loopback URL")
    return url


def _metadata(value: Any) -> Mapping[str, Any]:
    _fail(isinstance(value, Mapping), "metadata must be a mapping")
    for key, item in value.items():
        _fail(isinstance(key, str) and isinstance(item, _SCALAR), "metadata must be str -> scalar")
        _text(key, "metadata")
        if isinstance(item, str) and item:
            _text(item, "metadata", 2048)
    return MappingProxyType(dict(value))


@dataclass(frozen=True)
class OwnershipReceipt:
    """A verified or unverified ownership/provenance receipt (read-only record)."""

    receipt_id: str
    owner_address: str
    asset_id: str
    asset_standard: str
    network: str
    verified: bool
    provenance_sha256: str
    slot_or_block: int
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _text(self.receipt_id, "receipt_id", 128)
        _address(self.owner_address, "owner_address")
        _address(self.asset_id, "asset_id")
        _choice(self.asset_standard, "asset_standard", ASSET_STANDARDS)
        _choice(self.network, "network", _NETWORKS)
        _bool(self.verified, "verified")
        _sha256(self.provenance_sha256, "provenance_sha256")
        _int(self.slot_or_block, "slot_or_block")
        object.__setattr__(self, "metadata", _metadata(self.metadata))

    def to_dict(self) -> dict[str, Any]:
        data = {name: getattr(self, name) for name in self.__dataclass_fields__}
        return {**data, "metadata": dict(self.metadata)}


@dataclass(frozen=True)
class ReceiptIntent:
    """An unsigned, dry-run-only intent to record a receipt; never broadcast."""

    action: str
    network: str
    recipient: str
    asset_standard: str
    metadata_uri: str
    provenance_sha256: str
    dry_run: bool = True

    def __post_init__(self) -> None:
        _choice(self.action, "action", ("mint_receipt",))
        _choice(self.network, "network", _NETWORKS)
        _address(self.recipient, "recipient")
        _choice(self.asset_standard, "asset_standard", ASSET_STANDARDS)
        _url(self.metadata_uri, "metadata_uri", metadata=True)
        _sha256(self.provenance_sha256, "provenance_sha256")
        _fail(_bool(self.dry_run, "dry_run"), "dry_run must be True; this ledger is read-only")


@runtime_checkable
class OwnershipLedger(Protocol):
    """Chain-agnostic, read-only ownership ledger interface."""

    def verify_ownership(self, owner_address: str, asset_id: str) -> OwnershipReceipt: ...

    def list_owner_assets(self, owner_address: str) -> tuple[OwnershipReceipt, ...]: ...

    def build_mint_receipt_intent(
        self, recipient: str, *, asset_id: str, provenance_sha256: str, metadata_uri: str
    ) -> ReceiptIntent: ...


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


class _BaseLedger:
    """Shared deterministic lookup and dry-run intent logic."""

    network = OFFLINE_NETWORK
    standard = "offline-fixture"

    def __init__(self, receipts: Iterable[OwnershipReceipt] = ()) -> None:
        items = tuple(receipts)
        _fail(all(isinstance(r, OwnershipReceipt) for r in items), "receipts must be receipts")
        keys = [(r.owner_address, r.asset_id) for r in items]
        _fail(len(set(keys)) == len(keys), "duplicate (owner_address, asset_id) record")
        self._receipts = items

    def verify_ownership(self, owner_address: str, asset_id: str) -> OwnershipReceipt:
        owner, asset = _address(owner_address, "owner_address"), _address(asset_id, "asset_id")
        for receipt in self._receipts:
            if receipt.owner_address == owner and receipt.asset_id == asset:
                return receipt
        digest = _digest("unverified", owner, asset)
        return OwnershipReceipt(
            digest[:32], owner, asset, self.standard, self.network, False, digest, 0,
            {"reason": "no matching record"},
        )

    def list_owner_assets(self, owner_address: str) -> tuple[OwnershipReceipt, ...]:
        owner = _address(owner_address, "owner_address")
        found = [r for r in self._receipts if r.owner_address == owner and r.verified]
        return tuple(sorted(found, key=lambda r: (r.asset_id, r.receipt_id)))

    def build_mint_receipt_intent(
        self, recipient: str, *, asset_id: str, provenance_sha256: str, metadata_uri: str
    ) -> ReceiptIntent:
        _address(asset_id, "asset_id")
        return ReceiptIntent(
            "mint_receipt", self.network, recipient, self.standard, metadata_uri,
            provenance_sha256, True,
        )


class OfflineFixtureLedger(_BaseLedger):
    """Deterministic in-memory ledger for $0 CI and off-chain simulators."""


def _load_result(response: Any) -> dict[str, Any]:
    if isinstance(response, (str, bytes)):
        try:
            response = json.loads(response)
        except (ValueError, UnicodeDecodeError) as exc:
            raise LedgerError("RPC response is not valid JSON") from exc
    _fail(isinstance(response, dict), "RPC response must be a JSON object")
    _fail(response.get("jsonrpc") == "2.0", "RPC response must be JSON-RPC 2.0")
    _fail(response.get("error") is None, "RPC returned an error")
    _fail(isinstance(response.get("result"), dict), "RPC response result is missing or malformed")
    return response["result"]


def _sub(item: dict[str, Any], key: str) -> dict[str, Any]:
    value = item.get(key, {})
    _fail(isinstance(value, dict), f"asset {key} is malformed")
    return value


def _parse_item(item: Any, result: dict[str, Any], owner: str) -> OwnershipReceipt:
    _fail(isinstance(item, dict), "asset entry must be an object")
    burnt = item.get("burnt", False)
    _fail(isinstance(burnt, bool), "asset burnt flag must be a boolean")
    _fail(burnt is False, "asset is burnt")
    asset_id = _address(item.get("id"), "asset id")
    ownership = item.get("ownership")
    _fail(isinstance(ownership, dict), "asset ownership is missing or malformed")
    actual_owner = _address(ownership.get("owner"), "asset owner")
    _fail(actual_owner == owner, "asset owner does not match expected_owner")
    compressed = _bool(_sub(item, "compression").get("compressed", False), "compression.compressed")
    interface = item.get("interface")
    if compressed:
        standard = "bubblegum-cnft"
    elif isinstance(interface, str) and interface in _CORE_INTERFACES:
        standard = "metaplex-core"
    else:
        raise LedgerError("asset is neither Metaplex Core nor a compressed NFT")
    uri = _sub(item, "content").get("json_uri", "")
    _fail(isinstance(uri, str), "asset json_uri must be a string")
    if uri:
        _url(uri, "json_uri", metadata=True)
    context = result.get("context")
    slot = context["slot"] if isinstance(context, dict) and "slot" in context else item.get("slot")
    return OwnershipReceipt(
        _digest(SOLANA_MAINNET, asset_id, actual_owner)[:32], actual_owner, asset_id, standard,
        SOLANA_MAINNET, True, _digest(asset_id, uri), _int(slot, "slot"),
        {"interface": str(interface), "json_uri": uri, "compressed": compressed},
    )


class SolanaLedgerAdapter(_BaseLedger):
    """Read-only Solana adapter over caller-supplied DAS responses (no network I/O)."""

    network = SOLANA_MAINNET
    standard = "metaplex-core"

    def build_metaplex_core_rpc_request(
        self, owner_address: str, *, collection_address: str | None = None
    ) -> dict[str, Any]:
        """Build a DAS getAssetsByOwner JSON-RPC 2.0 request payload."""
        params: dict[str, Any] = {
            "ownerAddress": _address(owner_address, "owner_address"), "page": 1, "limit": 1000,
        }
        if collection_address is not None:
            params["collection"] = _address(collection_address, "collection_address")
        return {"jsonrpc": "2.0", "id": 1, "method": "getAssetsByOwner", "params": params}

    def build_account_info_request(self, asset_id: str) -> dict[str, Any]:
        """Build a getAccountInfo JSON-RPC 2.0 request payload."""
        params = [_address(asset_id, "asset_id"), {"encoding": "base64", "commitment": "finalized"}]
        return {"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo", "params": params}

    def parse_metaplex_core_response(
        self, rpc_response: Any, *, expected_owner: str, expected_asset_id: str | None = None
    ) -> tuple[OwnershipReceipt, ...]:
        """Parse a DAS response into receipts; fails closed on any inconsistency."""
        owner = _address(expected_owner, "expected_owner")
        result = _load_result(rpc_response)
        if "items" in result:
            items = result["items"]
            _fail(isinstance(items, list), "RPC result items must be a list")
        else:
            _fail("id" in result, "RPC result has no asset items")
            items = [result]
        receipts = [_parse_item(item, result, owner) for item in items]
        _fail(len({r.asset_id for r in receipts}) == len(receipts), "duplicate asset ids")
        if expected_asset_id is not None:
            wanted = _address(expected_asset_id, "expected_asset_id")
            receipts = [r for r in receipts if r.asset_id == wanted]
            _fail(bool(receipts), "expected_asset_id not found for expected_owner")
        return tuple(sorted(receipts, key=lambda r: r.asset_id))

    def load_response(
        self, rpc_response: Any, *, expected_owner: str, expected_asset_id: str | None = None
    ) -> tuple[OwnershipReceipt, ...]:
        """Parse and store receipts so the protocol lookups can use them."""
        parsed = self.parse_metaplex_core_response(
            rpc_response, expected_owner=expected_owner, expected_asset_id=expected_asset_id
        )
        merged = {(r.owner_address, r.asset_id): r for r in (*self._receipts, *parsed)}
        self._receipts = tuple(merged.values())
        return parsed

    def build_blink_action_metadata(
        self, title: str, description: str, *, action_url: str, icon_url: str, enabled: bool = False
    ) -> dict[str, Any]:
        """Build Solana Actions/Blinks GET metadata; disabled unless explicitly enabled."""
        label = _text(title, "title")
        return {
            "type": "action",
            "icon": _url(icon_url, "icon_url"),
            "title": label,
            "description": _text(description, "description", 1000),
            "label": label,
            "disabled": not _bool(enabled, "enabled"),
            "links": {"actions": [{"label": label, "href": _url(action_url, "action_url")}]},
        }
