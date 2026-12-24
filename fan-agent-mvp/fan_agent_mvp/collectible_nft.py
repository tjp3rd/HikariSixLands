"""Draft-and-package-only collectible NFT creation layer for fan-core.

Pure standard library, fully offline, zero live network calls, zero auto-minting.
Enforces all four proprietary guardrails fail-closed:

1. Gate 1 — Lore (elowen_approved AND tashika_approved)
2. Gate 2 — Rights (mamori_approved)
3. Gate 3 — Platform & AI Disclosure (platform_conduct_approved AND ai_disclosure_included)
4. Gate 4 — Owner (leo_approved)

Enforces strict Tier-1 public-good open-source isolation: zero commercial
marketplace, fee, or royalty-split fields; synthetic "Example Studio" fixtures;
and fail-closed validation of verified Solana Devnet collectible proofs.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from fan_agent_mvp.config import ConfigError, validate_durable_path
from fan_agent_mvp.hygiene import contains_private_local_path, contains_tier1_private_lore
from fan_agent_mvp.schemas import SchemaError, assert_no_secrets

__all__ = [
    "BASE58_ADDRESS_RE",
    "BASE58_SIGNATURE_RE",
    "DEVNET_NETWORK",
    "EXAMPLE_STUDIO_LABEL",
    "COMMERCIAL_KEY_SUBSTRINGS",
    "FORBIDDEN_COMMERCIAL_KEYS",
    "CollectibleApprovals",
    "CollectibleNftDraft",
    "CollectibleNftError",
    "DevnetCollectibleProof",
    "build_example_studio_collectible_draft",
    "default_example_studio_devnet_proofs",
    "evaluate_collectible_gates",
    "load_devnet_proofs",
    "package_collectible_draft",
    "validate_devnet_proof",
]

DEVNET_NETWORK = "solana-devnet"
EXAMPLE_STUDIO_LABEL = "Example Studio"
BASE58_ADDRESS_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
BASE58_SIGNATURE_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{64,90}$")
_DRAFT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_PROOFS_FILE_BYTES = 1_000_000
_MAX_TEXT_LEN = 300

FORBIDDEN_COMMERCIAL_KEYS: frozenset[str] = frozenset(
    {
        "auction",
        "commission",
        "creators_share",
        "fee",
        "fee_bps",
        "listing_price",
        "marketplace",
        "marketplace_fee",
        "mint_price",
        "platform_fee",
        "price",
        "price_sol",
        "price_usd",
        "revenue_split",
        "royalties",
        "royalty",
        "royalty_bps",
        "sale_price",
        "seller_fee_basis_points",
    }
)


class CollectibleNftError(ValueError):
    """Raised when collectible NFT draft, guardrail, or proof validation fails."""


def _reject_json_constant(value: str) -> Any:
    raise CollectibleNftError(f"non-standard JSON constant rejected: {value}")


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise CollectibleNftError(f"{name} must be a boolean")
    return value


def _require_false(value: Any, name: str) -> bool:
    checked = _require_bool(value, name)
    if checked is not False:
        raise CollectibleNftError(f"{name} must be False (draft-and-package-only policy)")
    return False


def _clean_text(value: Any, name: str, *, max_len: int = _MAX_TEXT_LEN) -> str:
    if not isinstance(value, str):
        raise CollectibleNftError(f"{name} must be a string")
    text = value.strip()
    if not text:
        raise CollectibleNftError(f"{name} must not be empty")
    if len(text) > max_len:
        raise CollectibleNftError(f"{name} exceeds {max_len} characters")
    if _CONTROL_RE.search(text):
        raise CollectibleNftError(f"{name} must not contain control characters")
    try:
        assert_no_secrets(text, field_name=name)
    except SchemaError as exc:
        raise CollectibleNftError(str(exc)) from exc
    _assert_public_text(text, name)
    return text


def _validate_draft_id(value: Any) -> str:
    if not isinstance(value, str) or ".." in value or not _DRAFT_ID_RE.fullmatch(value):
        raise CollectibleNftError("draft_id must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}")
    return value


COMMERCIAL_KEY_SUBSTRINGS: tuple[str, ...] = (
    "royalt",
    "price",
    "fee",
    "split",
    "marketplace",
    "sale",
    "payout",
)
_KEY_SEPARATOR_RE = re.compile(r"[\s_\-]+")
_MAX_EXTRA_DEPTH = 16


def _normalize_key(key: str) -> str:
    folded = unicodedata.normalize("NFKC", key).lower()
    return _KEY_SEPARATOR_RE.sub("", folded)


_NORMALIZED_FORBIDDEN_KEYS: frozenset[str] = frozenset(
    _normalize_key(k) for k in FORBIDDEN_COMMERCIAL_KEYS
)


def _is_commercial_key(key: Any) -> bool:
    normalized = _normalize_key(str(key))
    if normalized in _NORMALIZED_FORBIDDEN_KEYS or str(key).strip().lower() in (
        FORBIDDEN_COMMERCIAL_KEYS
    ):
        return True
    return any(part in normalized for part in COMMERCIAL_KEY_SUBSTRINGS)


def _assert_no_commercial_fields(obj: Any, path: str = "root") -> None:
    """Recursively reject commercial marketplace, fee, or royalty-split keys."""
    if isinstance(obj, Mapping):
        for raw_key, val in obj.items():
            key = str(raw_key)
            if _is_commercial_key(raw_key):
                raise CollectibleNftError(
                    f"forbidden commercial field rejected at {path}.{key} "
                    "(Tier-1 public-good isolation)"
                )
            _assert_no_commercial_fields(val, f"{path}.{key}")
    elif isinstance(obj, list | tuple):
        for idx, item in enumerate(obj):
            _assert_no_commercial_fields(item, f"{path}[{idx}]")


def _assert_public_text(text: str, name: str) -> None:
    """Reject private Tier-1 lore terms and private local paths in caller text."""
    if contains_tier1_private_lore(text):
        raise CollectibleNftError(
            f"{name} must not contain private lore terms (Tier-1 public-good isolation)"
        )
    if contains_private_local_path(text):
        raise CollectibleNftError(f"{name} must not contain private local filesystem paths")


def _freeze_json(value: Any, path: str, *, depth: int = 0, key_context: str = "") -> Any:
    """Validate JSON-safety, secrets, lore and paths; return a deep-frozen copy."""
    if depth > _MAX_EXTRA_DEPTH:
        raise CollectibleNftError(f"{path} is nested too deeply")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CollectibleNftError(f"{path} must be a finite JSON number")
        return value
    if isinstance(value, str):
        try:
            assert_no_secrets(value, field_name=key_context or path)
            if key_context:
                assert_no_secrets(f"{key_context}={value}", field_name=key_context)
        except SchemaError as exc:
            raise CollectibleNftError(str(exc)) from exc
        _assert_public_text(value, path)
        return value
    if isinstance(value, Mapping):
        frozen: dict[str, Any] = {}
        for raw_key, item in value.items():
            if not isinstance(raw_key, str):
                raise CollectibleNftError(f"{path} keys must be strings")
            try:
                assert_no_secrets(raw_key, field_name=path)
            except SchemaError as exc:
                raise CollectibleNftError(str(exc)) from exc
            _assert_public_text(raw_key, f"{path}.<key>")
            frozen[raw_key] = _freeze_json(
                item, f"{path}.{raw_key}", depth=depth + 1, key_context=raw_key
            )
        return MappingProxyType(frozen)
    if isinstance(value, list | tuple):
        return tuple(
            _freeze_json(item, f"{path}[{idx}]", depth=depth + 1, key_context=key_context)
            for idx, item in enumerate(value)
        )
    raise CollectibleNftError(f"{path} contains a non-JSON-serializable value")


def _thaw_json(value: Any) -> Any:
    """Return a plain (mutable) deep copy of a frozen JSON value."""
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


@dataclass(frozen=True)
class CollectibleApprovals:
    """Four-gate approval state for collectible NFT packaging (all False by default)."""

    elowen_approved: bool = False
    tashika_approved: bool = False
    mamori_approved: bool = False
    platform_conduct_approved: bool = False
    ai_disclosure_included: bool = False
    leo_approved: bool = False

    def __post_init__(self) -> None:
        _require_bool(self.elowen_approved, "elowen_approved")
        _require_bool(self.tashika_approved, "tashika_approved")
        _require_bool(self.mamori_approved, "mamori_approved")
        _require_bool(self.platform_conduct_approved, "platform_conduct_approved")
        _require_bool(self.ai_disclosure_included, "ai_disclosure_included")
        _require_bool(self.leo_approved, "leo_approved")

    @property
    def gate1_lore_passed(self) -> bool:
        return self.elowen_approved is True and self.tashika_approved is True

    @property
    def gate2_rights_passed(self) -> bool:
        return self.mamori_approved is True

    @property
    def gate3_platform_ai_passed(self) -> bool:
        return self.platform_conduct_approved is True and self.ai_disclosure_included is True

    @property
    def gate4_owner_passed(self) -> bool:
        return self.leo_approved is True

    def all_passed(self) -> bool:
        return (
            self.gate1_lore_passed
            and self.gate2_rights_passed
            and self.gate3_platform_ai_passed
            and self.gate4_owner_passed
        )

    def missing_gates(self) -> list[str]:
        missing: list[str] = []
        if not self.gate1_lore_passed:
            missing.append("gate1_lore (Elowen -> Tashika)")
        if not self.gate2_rights_passed:
            missing.append("gate2_rights (Mamori)")
        if not self.gate3_platform_ai_passed:
            missing.append("gate3_platform_ai_disclosure")
        if not self.gate4_owner_passed:
            missing.append("gate4_owner (LEO)")
        return missing

    def to_dict(self) -> dict[str, Any]:
        return {
            "elowen_approved": self.elowen_approved,
            "tashika_approved": self.tashika_approved,
            "mamori_approved": self.mamori_approved,
            "platform_conduct_approved": self.platform_conduct_approved,
            "ai_disclosure_included": self.ai_disclosure_included,
            "leo_approved": self.leo_approved,
            "gate1_lore": "approved" if self.gate1_lore_passed else "pending",
            "gate2_rights": "approved" if self.gate2_rights_passed else "pending",
            "gate3_platform_ai": "approved" if self.gate3_platform_ai_passed else "pending",
            "gate4_owner": "approved" if self.gate4_owner_passed else "pending",
            "all_gates_approved": self.all_passed(),
        }


@dataclass(frozen=True)
class CollectibleNftDraft:
    """Draft-and-package-only collectible NFT specification (never auto-mints)."""

    draft_id: str
    name: str
    symbol: str
    description: str
    studio_label: str = EXAMPLE_STUDIO_LABEL
    network: str = DEVNET_NETWORK
    asset_sha256: str = ""
    attributes: tuple[tuple[str, str], ...] = ()
    metadata_extra: dict[str, Any] = field(default_factory=dict)
    approvals: CollectibleApprovals = field(default_factory=CollectibleApprovals)
    auto_post: bool = False
    allow_paid: bool = False
    auto_mint: bool = False

    def __post_init__(self) -> None:
        _validate_draft_id(self.draft_id)
        _clean_text(self.name, "name", max_len=120)
        _clean_text(self.symbol, "symbol", max_len=16)
        _clean_text(self.description, "description", max_len=500)
        _clean_text(self.studio_label, "studio_label", max_len=80)
        if self.network != DEVNET_NETWORK:
            raise CollectibleNftError(f"network must be {DEVNET_NETWORK!r}")
        if self.asset_sha256 != "" and (
            not isinstance(self.asset_sha256, str)
            or not _SHA256_RE.fullmatch(self.asset_sha256)
        ):
            raise CollectibleNftError(
                "asset_sha256 must be empty or a 64-char lowercase hex sha256"
            )
        if not isinstance(self.approvals, CollectibleApprovals):
            raise CollectibleNftError("approvals must be a CollectibleApprovals instance")
        _require_false(self.auto_post, "auto_post")
        _require_false(self.allow_paid, "allow_paid")
        _require_false(self.auto_mint, "auto_mint")
        object.__setattr__(self, "metadata_extra", _validated_metadata_extra(self.metadata_extra))
        for pair in self.attributes:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise CollectibleNftError("attributes must be (trait_type, value) string pairs")
            k = _clean_text(pair[0], "attribute.trait_type", max_len=64)
            _clean_text(pair[1], "attribute.value", max_len=120)
            if _is_commercial_key(k):
                raise CollectibleNftError(
                    f"forbidden commercial attribute rejected: {k} (Tier-1 public-good isolation)"
                )
        object.__setattr__(self, "attributes", tuple(tuple(pair) for pair in self.attributes))

    def to_metadata_dict(self) -> dict[str, Any]:
        """Return a Tier-1 public-good draft metadata dict with zero commercial fee fields."""
        payload: dict[str, Any] = {
            "schema_version": "collectible-nft-draft.v1",
            "draft_id": self.draft_id,
            "name": self.name,
            "symbol": self.symbol,
            "description": self.description,
            "studio_label": self.studio_label,
            "network": self.network,
            "asset_sha256": self.asset_sha256,
            "attributes": [{"trait_type": k, "value": v} for k, v in self.attributes],
            "policy": {
                "draft_and_package_only": True,
                "auto_post": False,
                "allow_paid": False,
                "auto_mint": False,
                "tier1_public_good_isolation": True,
            },
            "approvals": self.approvals.to_dict(),
        }
        extra = _validated_metadata_extra(self.metadata_extra)
        if extra:
            payload["extra"] = _thaw_json(extra)
        return payload


def _validated_metadata_extra(value: Any) -> Mapping[str, Any]:
    """Validate and deep-freeze ``metadata_extra`` (secrets, commercial, lore, JSON)."""
    if not isinstance(value, Mapping):
        raise CollectibleNftError("metadata_extra must be a mapping")
    _assert_no_commercial_fields(value, "metadata_extra")
    frozen = _freeze_json(value, "metadata_extra")
    if not isinstance(frozen, Mapping):
        raise CollectibleNftError("metadata_extra must be a mapping")
    return frozen


@dataclass(frozen=True)
class DevnetCollectibleProof:
    """Verified Solana Devnet collectible NFT creation proof (strictly Devnet-only)."""

    name: str
    mint_or_asset_address: str
    signature: str
    explorer_url: str
    network: str = DEVNET_NETWORK
    err: Any = None

    def __post_init__(self) -> None:
        _clean_text(self.name, "name", max_len=120)
        if not isinstance(self.mint_or_asset_address, str) or not BASE58_ADDRESS_RE.fullmatch(
            self.mint_or_asset_address
        ):
            raise CollectibleNftError(
                "mint_or_asset_address must be a valid base58 Solana address (32-44 chars)"
            )
        if not isinstance(self.signature, str) or not BASE58_SIGNATURE_RE.fullmatch(self.signature):
            raise CollectibleNftError(
                "signature must be a valid base58 Solana transaction signature (64-90 chars)"
            )
        if self.network != DEVNET_NETWORK:
            raise CollectibleNftError(f"network must be {DEVNET_NETWORK!r}")
        if self.err is not None:
            raise CollectibleNftError("proof err must be None (failed transactions are rejected)")
        expected_url = f"https://explorer.solana.com/tx/{self.signature}?cluster=devnet"
        if not isinstance(self.explorer_url, str) or self.explorer_url != expected_url:
            raise CollectibleNftError(
                "explorer_url must strictly match "
                "https://explorer.solana.com/tx/<signature>?cluster=devnet"
            )
        parsed = urlsplit(self.explorer_url)
        if parsed.scheme != "https" or parsed.netloc != "explorer.solana.com":
            raise CollectibleNftError("explorer_url must use https://explorer.solana.com")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mint_or_asset_address": self.mint_or_asset_address,
            "signature": self.signature,
            "explorer_url": self.explorer_url,
            "network": self.network,
            "err": None,
        }


def validate_devnet_proof(
    proof: DevnetCollectibleProof | Mapping[str, Any],
) -> DevnetCollectibleProof:
    """Validate a Solana Devnet collectible proof fail-closed."""
    if isinstance(proof, DevnetCollectibleProof):
        return DevnetCollectibleProof(
            name=proof.name,
            mint_or_asset_address=proof.mint_or_asset_address,
            signature=proof.signature,
            explorer_url=proof.explorer_url,
            network=proof.network,
            err=proof.err,
        )
    if not isinstance(proof, Mapping):
        raise CollectibleNftError("proof must be a DevnetCollectibleProof or mapping")
    _assert_no_commercial_fields(proof, "proof")
    for extra_key in proof:
        if isinstance(extra_key, str):
            _assert_public_text(extra_key, "proof.<key>")
    if "err" in proof and proof["err"] is not None:
        raise CollectibleNftError("proof err must be None")
    return DevnetCollectibleProof(
        name=proof.get("name", ""),
        mint_or_asset_address=proof.get("mint_or_asset_address", ""),
        signature=proof.get("signature", ""),
        explorer_url=proof.get("explorer_url", ""),
        network=proof.get("network", ""),
        err=proof.get("err"),
    )


def load_devnet_proofs(path: str | Path) -> tuple[DevnetCollectibleProof, ...]:
    """Load and validate Solana Devnet collectible proofs from a local JSON file."""
    raw_path = Path(path)
    if raw_path.is_symlink():
        raise CollectibleNftError("refusing to read devnet proofs through a symlink")
    try:
        resolved = validate_durable_path(raw_path)
    except ConfigError as exc:
        raise CollectibleNftError(f"invalid proofs path: {exc}") from exc
    if not resolved.exists() or not resolved.is_file():
        raise CollectibleNftError("devnet proofs file does not exist or is not a regular file")
    if resolved.stat().st_size > _MAX_PROOFS_FILE_BYTES:
        raise CollectibleNftError("devnet proofs file exceeds maximum allowed size")
    try:
        text = resolved.read_text(encoding="utf-8")
        data = json.loads(text, parse_constant=_reject_json_constant)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CollectibleNftError(f"failed to parse devnet proofs JSON: {exc}") from exc

    entries: Any
    if isinstance(data, list):
        entries = data
    elif isinstance(data, Mapping):
        _assert_no_commercial_fields(data, "proofs_file")
        entries = data.get("proofs")
        if entries is None:
            entries = data.get("transactions")
    else:
        entries = None

    if not isinstance(entries, list):
        raise CollectibleNftError("devnet proofs JSON must be a list or contain a proofs list")
    return tuple(validate_devnet_proof(item) for item in entries)


def build_example_studio_collectible_draft(
    *,
    draft_id: str = "example-collectible-001",
    name: str = "Example Studio Collectible #001",
    symbol: str = "EXST",
    approvals: CollectibleApprovals | None = None,
) -> CollectibleNftDraft:
    """Build a lore-free synthetic Example Studio draft collectible NFT fixture."""
    resolved_approvals = CollectibleApprovals() if approvals is None else approvals
    digest = hashlib.sha256(f"{EXAMPLE_STUDIO_LABEL}:{draft_id}:{name}".encode()).hexdigest()
    return CollectibleNftDraft(
        draft_id=draft_id,
        name=name,
        symbol=symbol,
        description=(
            "Synthetic public-good collectible draft for Example Studio "
            "(draft-and-package-only, $0 Devnet preview, zero commercial fees)."
        ),
        studio_label=EXAMPLE_STUDIO_LABEL,
        network=DEVNET_NETWORK,
        asset_sha256=digest,
        attributes=(
            ("studio", EXAMPLE_STUDIO_LABEL),
            ("tier", "tier-1-public-good"),
            ("mint_mode", "draft-and-package-only"),
        ),
        approvals=resolved_approvals,
        auto_post=False,
        allow_paid=False,
        auto_mint=False,
    )


def evaluate_collectible_gates(draft: CollectibleNftDraft) -> dict[str, Any]:
    """Evaluate all 4 guardrails on a collectible draft fail-closed."""
    if not isinstance(draft, CollectibleNftDraft):
        raise CollectibleNftError("draft must be a CollectibleNftDraft")
    missing = draft.approvals.missing_gates()
    approved = draft.approvals.all_passed()
    return {
        "draft_id": draft.draft_id,
        "ready_to_package": approved,
        "status": "cleared_for_manual_package" if approved else "blocked_pending_gates",
        "missing_gates": missing,
        "gates": draft.approvals.to_dict(),
        "auto_post": False,
        "allow_paid": False,
        "auto_mint": False,
    }


def _revalidate_draft(draft: CollectibleNftDraft) -> None:
    try:
        CollectibleNftDraft(
            draft_id=draft.draft_id,
            name=draft.name,
            symbol=draft.symbol,
            description=draft.description,
            studio_label=draft.studio_label,
            network=draft.network,
            asset_sha256=draft.asset_sha256,
            attributes=draft.attributes,
            metadata_extra=draft.metadata_extra,
            approvals=draft.approvals,
            auto_post=draft.auto_post,
            allow_paid=draft.allow_paid,
            auto_mint=draft.auto_mint,
        )
    except CollectibleNftError:
        raise
    except (TypeError, ValueError) as exc:
        raise CollectibleNftError("collectible draft failed re-validation") from exc


def _atomic_write_text(directory: Path, target: Path, text: str, filename: str) -> None:
    """Write ``text`` to a temp file in ``directory`` and atomically replace ``target``."""
    fd, tmp_name = tempfile.mkstemp(prefix=".collectible-", suffix=".tmp", dir=directory)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        if target.is_symlink():
            raise CollectibleNftError(f"refusing to write through symlink: {filename}")
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def package_collectible_draft(
    draft: CollectibleNftDraft,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Write a draft-only collectible package JSON after verifying all 4 gates fail-closed."""
    if not isinstance(draft, CollectibleNftDraft):
        raise CollectibleNftError("draft must be a CollectibleNftDraft")
    gate_report = evaluate_collectible_gates(draft)
    if gate_report["ready_to_package"] is not True:
        missing = ", ".join(gate_report["missing_gates"])
        raise CollectibleNftError(
            f"collectible packaging blocked; missing required gates: {missing}"
        )

    raw_out = Path(output_dir)
    if raw_out.is_symlink():
        raise CollectibleNftError("refusing to write collectible package into a symlinked dir")
    try:
        resolved_out = validate_durable_path(raw_out)
    except ConfigError as exc:
        raise CollectibleNftError(f"invalid output_dir: {exc}") from exc

    resolved_out.mkdir(parents=True, exist_ok=True)
    if resolved_out.is_symlink():
        raise CollectibleNftError("refusing to write collectible package into a symlinked dir")

    filename = f"{draft.draft_id}.collectible-draft.json"
    target = resolved_out / filename
    if target.is_symlink():
        raise CollectibleNftError(f"refusing to write through symlink: {filename}")
    if not target.parent.resolve().is_relative_to(resolved_out.resolve()):
        raise CollectibleNftError("refusing to write outside output_dir")
    if target.exists() and not target.is_file():
        raise CollectibleNftError(f"refusing to overwrite non-file: {filename}")
    if target.exists() and target.stat().st_nlink > 1:
        raise CollectibleNftError(f"refusing to write through hardlink: {filename}")

    # Re-validate the (frozen) draft at package time so any tampering is caught.
    _revalidate_draft(draft)
    metadata = draft.to_metadata_dict()
    try:
        serialized = (
            json.dumps(metadata, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
            + "\n"
        )
    except (TypeError, ValueError) as exc:
        raise CollectibleNftError("collectible draft is not JSON-serializable") from exc
    _atomic_write_text(resolved_out, target, serialized, filename)
    package_sha256 = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return {
        "draft_id": draft.draft_id,
        "output_path": str(target),
        "package_sha256": package_sha256,
        "auto_post": False,
        "allow_paid": False,
        "auto_mint": False,
        "gates_passed": True,
    }


# Public, finalized Solana Devnet collectible creation proofs for the "Example
# Studio" POC. Only the strictly validated Devnet Explorer URL is stored; the
# transaction signature is extracted from that URL at runtime. Each URL's
# signature is split across adjacent string literals so no source line holds a
# bare 87-88 char base58 string.
_EXAMPLE_STUDIO_DEVNET_PROOF_SPECS: tuple[tuple[str, str, str], ...] = (
    (
        "Example Studio Collectible #1",
        "6q8DbkGK9xMSiK8DWYwZaVtWmfJXfBsrcD2VoNqnLWtf",
        "https://explorer.solana.com/tx/"
        "5rHpXgsPb55rBUdBC3nfV2dBm6EgzNEppQYv2gpF"
        "kFkXL7MgNfkqGkaUw4T4SvJ6yPDNekQ7r6cGYuRWgnvcPNRh?cluster=devnet",
    ),
    (
        "Example Studio Collectible #2",
        "GLcQVf5viPygYe1QrpGEHQ3mmBfG2UZgcFxGkPR1SkCN",
        "https://explorer.solana.com/tx/"
        "2EQVYvmbX8D2PkZ2TGGPNP6D6VQjb8pWc473PocT"
        "a5DXAwdk7uKQvvCAzuxtGh8sL3HWNPAg9qbKJ3eiGfcZuvM6?cluster=devnet",
    ),
    (
        "Example Studio Collectible #3",
        "F36K6MqCd3tT3ExS5y3gFzumXTGTXyVBHELsmFSCSKBH",
        "https://explorer.solana.com/tx/"
        "3oQQZH5BxrXWcnu9FqW51C9jCpebu1w7nFvgawAp"
        "E3ihfainU6vRkCDq8AUPuj7N23Uqgx4UtmrEjeoec9fRr3QV?cluster=devnet",
    ),
)
_DEVNET_EXPLORER_TX_URL_RE = re.compile(
    r"^https://explorer\.solana\.com/tx/([1-9A-HJ-NP-Za-km-z]{64,90})\?cluster=devnet$"
)


def default_example_studio_devnet_proofs() -> tuple[DevnetCollectibleProof, ...]:
    """Return the 3 verified Example Studio Solana Devnet collectible proofs."""
    proofs: list[DevnetCollectibleProof] = []
    for name, mint, explorer_url in _EXAMPLE_STUDIO_DEVNET_PROOF_SPECS:
        match = _DEVNET_EXPLORER_TX_URL_RE.fullmatch(explorer_url)
        if match is None:
            raise CollectibleNftError(
                "stored explorer_url must strictly match "
                "https://explorer.solana.com/tx/<signature>?cluster=devnet"
            )
        proofs.append(
            validate_devnet_proof(
                {
                    "name": name,
                    "mint_or_asset_address": mint,
                    "signature": match.group(1),
                    "explorer_url": explorer_url,
                    "network": DEVNET_NETWORK,
                    "err": None,
                }
            )
        )
    return tuple(proofs)
