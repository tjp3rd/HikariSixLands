"""Immutable domain data shapes for the Solana collectible connector.

These types describe *already recorded* Devnet collectible proofs and the
connector's own read-only configuration. Nothing here holds key material,
signs, or submits transactions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Network = Literal["devnet"]

DEVNET_RPC_ENDPOINT = "https://api.devnet.solana.com"
METAPLEX_CORE_PROGRAM_ID = "CoREENxT6tW1HoK8ypY1SxRMZTcVPm7R94rH4PZNhX7d"
COLLECTIBLE_STANDARD = "metaplex-core"

#: The only JSON-RPC methods this connector may ever dispatch (read-only).
READ_ONLY_RPC_METHODS: tuple[str, ...] = (
    "getAccountInfo",
    "getBalance",
    "getSignatureStatuses",
    "getSignaturesForAddress",
    "getSlot",
    "getTransaction",
)


@dataclass(frozen=True, slots=True)
class MintRecord:
    """One recorded collectible creation (a Metaplex Core asset on Devnet)."""

    index: int
    name: str
    metadata_uri: str
    asset_address: str
    signature: str
    explorer_url: str
    asset_explorer_url: str
    slot: int
    confirmation_status: str
    err: Any
    instruction: str


@dataclass(frozen=True, slots=True)
class FundingRecord:
    """The recorded Devnet faucet funding that paid for the proof run (Devnet SOL only)."""

    method: str
    amount_sol: float
    signature: str
    explorer_url: str


@dataclass(frozen=True, slots=True)
class DevnetProofBundle:
    """A parsed Devnet proof bundle, e.g. a devnet-proofs.json document."""

    network: str
    rpc_endpoint: str
    standard: str
    core_program_id: str
    wallet_public_key: str
    funding: FundingRecord | None
    verified_at_utc: str | None
    collectibles: tuple[MintRecord, ...]


@dataclass(frozen=True, slots=True)
class CollectibleProof:
    """A normalized, individually checked collectible proof."""

    index: int
    name: str
    asset_address: str
    signature: str
    slot: int
    confirmation_status: str
    explorer_url: str
    asset_explorer_url: str
    verified: bool
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CollectionVerification:
    """Result of verifying a whole Devnet proof bundle offline."""

    ok: bool
    network: str
    standard: str
    collectible_count: int
    verified_count: int
    proofs: tuple[CollectibleProof, ...]
    issues: tuple[str, ...] = ()
    allow_paid: bool = False
    auto_post: bool = False
    auto_mint: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable, deterministic view of the verification."""
        return {
            "ok": self.ok,
            "network": self.network,
            "standard": self.standard,
            "collectible_count": self.collectible_count,
            "verified_count": self.verified_count,
            "proofs": [
                {
                    "index": p.index,
                    "name": p.name,
                    "asset_address": p.asset_address,
                    "signature": p.signature,
                    "slot": p.slot,
                    "confirmation_status": p.confirmation_status,
                    "explorer_url": p.explorer_url,
                    "asset_explorer_url": p.asset_explorer_url,
                    "verified": p.verified,
                    "issues": list(p.issues),
                }
                for p in self.proofs
            ],
            "issues": list(self.issues),
            "allow_paid": self.allow_paid,
            "auto_post": self.auto_post,
            "auto_mint": self.auto_mint,
        }


@dataclass(frozen=True, slots=True)
class SolanaConnectorConfig:
    """Read-only connector configuration. Devnet only; spend and mint flags are locked off."""

    network: Network = "devnet"
    rpc_endpoint: str = DEVNET_RPC_ENDPOINT
    timeout_seconds: float = 10.0
    allow_paid: bool = False
    auto_post: bool = False
    auto_mint: bool = False
    read_only_methods: tuple[str, ...] = field(default=READ_ONLY_RPC_METHODS)
