"""solana_collectible: offline Devnet proof verification and read-only Devnet RPC helpers.

Data shapes live in the models module; verification, guards, and the injectable
transport live in the client module. Standard library only. Strictly read-only:
no signing, no transactions, no minting, and mainnet endpoints are refused.
"""

from animepipe.connectors.solana_collectible.client import (
    AutoMintBlockedError,
    MainnetBlockedError,
    ProofValidationError,
    SolanaCollectibleConnector,
    SolanaConnectorError,
    load_proof_bundle,
    parse_proof_bundle,
    verify_proof_bundle,
)
from animepipe.connectors.solana_collectible.models import (
    CollectibleProof,
    CollectionVerification,
    DevnetProofBundle,
    FundingRecord,
    MintRecord,
    SolanaConnectorConfig,
)

__all__ = [
    "AutoMintBlockedError",
    "CollectibleProof",
    "CollectionVerification",
    "DevnetProofBundle",
    "FundingRecord",
    "MainnetBlockedError",
    "MintRecord",
    "ProofValidationError",
    "SolanaCollectibleConnector",
    "SolanaConnectorConfig",
    "SolanaConnectorError",
    "load_proof_bundle",
    "parse_proof_bundle",
    "verify_proof_bundle",
]
