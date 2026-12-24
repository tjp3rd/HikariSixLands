"""Draft-and-package-only collectible NFT creation layer.

Builds deterministic, JSON-serializable Metaplex Core style collectible draft packages
from a local asset file. The layer is strictly offline and draft-only:

- auto_post, allow_paid, and auto_mint are always False; requesting True (or any non-bool
  value) for any of them fails closed with CollectibleNftError;
- no network, wallet, or signing library is imported, no key material is read, and no
  transaction is built or submitted;
- a package is ready for a manual mint handoff only when all four guardrail gates are
  explicitly approved: Gate 1 lore (two-stage lore review, both stages strictly True),
  Gate 2 rights (rights and clearance ledger check), Gate 3 platform and AI disclosure
  (platform conduct plus AI-assisted disclosure), and Gate 4 owner (explicit owner
  sign-off). Any missing, pending, false, non-bool, or rejected input keeps the gate
  unapproved;
- public-good isolation: commercial marketplace, fee, royalty-split, and listing fields
  are rejected anywhere in the inputs.

Standard library only, offline, and deterministic.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from animepipe.ops.gc import FORBIDDEN_DURABLE_DIRS

SCHEMA_VERSION = "1.0.0"
PACKAGE_KIND = "collectible_nft_draft"
COLLECTIBLE_STANDARD = "metaplex-core"
APPROVED = "approved"
PENDING = "pending"
REJECTED = "rejected"

MAX_NAME_LEN = 32
MAX_SYMBOL_LEN = 10
MAX_DESCRIPTION_LEN = 500
MAX_ATTRIBUTES = 32
MAX_URL_LEN = 200
MAX_ASSET_BYTES = 64 * 1024 * 1024
MAX_JSON_DEPTH = 64

GATE_NAMES: tuple[str, ...] = ("gate1_lore", "gate2_rights", "gate3_platform_ai", "gate4_owner")
GATE1_FLAGS: tuple[str, ...] = ("lore_review_stage1_approved", "lore_review_stage2_approved")
GATE2_FLAGS: tuple[str, ...] = ("rights_approved",)
GATE3_FLAGS: tuple[str, ...] = ("platform_conduct_approved", "ai_disclosure_included")
GATE4_FLAGS: tuple[str, ...] = ("owner_approved",)
CLEARANCE_FLAGS: tuple[str, ...] = GATE1_FLAGS + GATE2_FLAGS + GATE3_FLAGS + GATE4_FLAGS
_GATE_FLAGS: dict[str, tuple[str, ...]] = {
    "gate1_lore": GATE1_FLAGS,
    "gate2_rights": GATE2_FLAGS,
    "gate3_platform_ai": GATE3_FLAGS,
    "gate4_owner": GATE4_FLAGS,
}

FORBIDDEN_COMMERCIAL_KEYS: frozenset[str] = frozenset({
    "marketplace", "marketplace_fee", "marketplace_fee_bps", "listing", "listing_price",
    "list_price", "price", "price_sol", "sale_price", "commercial_split", "royalty_split",
    "revenue_split", "fee_split", "seller_fee_basis_points", "royalty_bps", "royalties",
    "auction", "buy_now",
})
_ZERO_ALLOWED_KEYS: frozenset[str] = frozenset({"sellerfeebasispoints"})
COMMERCIAL_KEY_SUBSTRINGS: tuple[str, ...] = (
    "royalt", "price", "fee", "split", "marketplace", "sale", "payout", "listing", "auction", "buynow",
)
_NORMALIZED_COMMERCIAL_KEYS: frozenset[str] = frozenset()

# Secret-material detectors applied to every caller-supplied key and string value.
_BASE58_SECRET_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{87,88}")
_HEX_KEY_RE = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{64}|[0-9A-Fa-f]{128})(?![0-9A-Fa-f])")
_PEM_RE = re.compile(r"-----\s*BEGIN[A-Z0-9 ]*PRIVATE KEY", re.IGNORECASE)
_TOKEN_SECRET_RE = re.compile(r"xmsk[_-]", re.IGNORECASE)
_KEY_CONTEXT_PARTS: tuple[str, ...] = (
    "privatekey", "secretkey", "privkey", "keypair", "seedphrase", "mnemonic", "signingkey", "secret",
)
_KEY_CONTEXT_EXACT: frozenset[str] = frozenset({"seed", "seeds", "key", "keys", "priv"})

# Local box paths must never be embedded in exported draft text.
_LOCAL_PATH_MARKERS: tuple[str, ...] = ("/" + "workspace/", "/" + "home/" + "box/")
# Windows drive paths (C:\\Users or D:/secret) are local paths too.
_WINDOWS_DRIVE_RE = re.compile(r"(?<![a-z0-9])[a-z]:[\\\\/]")


def _strip_format_chars(text: str) -> str:
    """Drop invisible Unicode format (Cf) characters so they cannot hide path markers."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")

# Private-lore terms are stored ONLY as SHA-256 digests of their lowercase form.
_PRIVATE_TERM_HASHES: frozenset[str] = frozenset({
    "d5e70eb9b007396d7c29bc1244a57b6c8c2fbe8959986d59cc3af33278c699fd",
    "720e8c5da0dafa670f09d4be23ec8484491a6a7763103079a4d2e98500dfef84",
    "292a7cdef3731a2f1b15ff81035ecd995eabe4d8e6a8d88eaa96bc4bb613249a",
    "9f94fe8ec99e848fe7349d72257f8226a771de3655aaff0e18e075bdc367d1b6",
    "837f63a468c9eebe9c439a7233d795f6b8f7b0f0f9afcda43900b45f8349503d",
    "d55b828a8770c69e1980fbeba9c74677fe96a6df5e8c51cb1a8eb1f494f634f3",
    "337fdd5f2e6755baba8f77889f6628823fa8ed7e78365ed7fd81b646fd5fd7c0",
    "cd48778622e132e80108f63cb552570306f292c9ddaccc43bc72b872adf37cf6",
    "bf5b1a77289a1fcacf2eb34c8c1ae7a0b6243b7c58437d175ff8ca1921e1021a",
    "57f62077f2be1597bc218171dfd22f1ae5cef287735b393a6615d670d8c8376a",
})
_PRIVATE_TERM_MAX_WINDOW = 32

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

__all__ = [
    "CollectibleNftError",
    "FourGateClearance",
    "GuardrailStatus",
    "build_example_studio_collectible_draft",
    "compute_asset_sha256",
    "evaluate_guardrails",
    "export_collectible_package",
    "serialize_collectible_package",
    "write_collectible_package",
]


class CollectibleNftError(ValueError):
    """Raised when a collectible draft request violates a fail-closed rule."""


def _strict_flag(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise CollectibleNftError(f"{label} must be a strict boolean")
    return value


def _enforce_draft_only(auto_post: Any, allow_paid: Any, auto_mint: Any) -> None:
    for label, value in (("auto_post", auto_post), ("allow_paid", allow_paid), ("auto_mint", auto_mint)):
        if _strict_flag(value, label):
            raise CollectibleNftError(f"{label}=True is refused: collectible packages are draft-only")


def _norm_key(key: str) -> str:
    """Normalize a key: NFKC, casefold, drop separators and non-alphanumerics (so camelCase folds too)."""
    folded = unicodedata.normalize("NFKC", key).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


_NORMALIZED_COMMERCIAL_KEYS = frozenset(_norm_key(k) for k in FORBIDDEN_COMMERCIAL_KEYS)


def _is_commercial_key(norm: str) -> bool:
    return norm in _NORMALIZED_COMMERCIAL_KEYS or any(part in norm for part in COMMERCIAL_KEY_SUBSTRINGS)


def _reject_commercial_fields(value: Any, where: str = "input") -> None:
    """Reject commercial marketplace/fee/royalty/price/split fields anywhere, including attribute trait names."""
    if isinstance(value, dict):
        trait = value.get("trait_type")
        if isinstance(trait, str) and _is_commercial_key(_norm_key(trait)):
            raise CollectibleNftError(f"commercial attribute trait is not allowed in {where}")
        for key, item in value.items():
            if not isinstance(key, str):
                raise CollectibleNftError(f"{where} keys must be strings")
            norm = _norm_key(key)
            if _is_commercial_key(norm):
                zero_ok = norm in _ZERO_ALLOWED_KEYS and type(item) is int and item == 0
                if not zero_ok:
                    raise CollectibleNftError(f"commercial field {key!r} is not allowed in {where}")
            _reject_commercial_fields(item, where)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_commercial_fields(item, where)


def _key_has_secret_context(key: str | None) -> bool:
    if key is None:
        return False
    norm = _norm_key(key)
    return norm in _KEY_CONTEXT_EXACT or any(part in norm for part in _KEY_CONTEXT_PARTS)


def _contains_private_term(text: str) -> bool:
    folded = unicodedata.normalize("NFKC", text).casefold()
    candidates = (folded, "".join(ch for ch in folded if ch.isalnum()))
    for low in candidates:
        n = len(low)
        for i in range(n):
            for j in range(i + 3, min(n, i + _PRIVATE_TERM_MAX_WINDOW) + 1):
                if hashlib.sha256(low[i:j].encode("utf-8")).hexdigest() in _PRIVATE_TERM_HASHES:
                    return True
    return False


def _assert_safe_text(text: str, where: str, key_context: str | None = None) -> None:
    """Fail closed on secret material, local box paths, and private-lore terms in caller text."""
    if _BASE58_SECRET_RE.search(text) or _PEM_RE.search(text) or _TOKEN_SECRET_RE.search(text):
        raise CollectibleNftError(f"{where} must not contain secret key material")
    if _key_has_secret_context(key_context) and _HEX_KEY_RE.search(text):
        raise CollectibleNftError(f"{where} must not contain secret key material")
    if _key_has_secret_context(text) and _HEX_KEY_RE.search(text) and "=" in text:
        raise CollectibleNftError(f"{where} must not contain secret key material")
    visible = _strip_format_chars(text)
    lowered = unicodedata.normalize("NFKC", visible).casefold().replace("\\", "/")
    collapsed = "/".join(part for part in lowered.split("/") if part not in ("", ".", ".."))
    if any(marker.strip("/") in collapsed for marker in _LOCAL_PATH_MARKERS):
        raise CollectibleNftError(f"{where} must not contain local box paths")
    if _WINDOWS_DRIVE_RE.search(lowered):
        raise CollectibleNftError(f"{where} must not contain local box paths")
    if _contains_private_term(text):
        raise CollectibleNftError(f"{where} must not contain private lore terms")


def _scan_caller_content(value: Any, where: str, key_context: str | None = None) -> None:
    """Recursively scan keys and string values (JSON-safe structures only)."""
    if isinstance(value, str):
        _assert_safe_text(value, where, key_context)
        if key_context is not None:
            _assert_safe_text(key_context, where)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                _assert_safe_text(key, where, key)
            _scan_caller_content(item, where, key if isinstance(key, str) else None)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _scan_caller_content(item, where, key_context)
        return
    if key_context is not None and type(value) is int:
        _assert_safe_text(key_context, where)


def _enter_container(value: Any, where: str, seen: set[int], depth: int) -> None:
    if depth > MAX_JSON_DEPTH:
        raise CollectibleNftError(f"{where} is too deeply nested")
    if id(value) in seen:
        raise CollectibleNftError(f"{where} contains a circular reference")
    seen.add(id(value))


def _freeze_json(value: Any, where: str, seen: set[int] | None = None, depth: int = 0) -> Any:
    """Return a deep, immutable copy of a JSON-safe value; reject anything non-JSON-safe."""
    if seen is None:
        seen = set()
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise CollectibleNftError(f"{where} must not contain NaN or Infinity")
        return value
    if isinstance(value, Mapping):
        _enter_container(value, where, seen, depth)
        try:
            frozen: dict[str, Any] = {}
            for key, item in value.items():
                if type(key) is not str:
                    raise CollectibleNftError(f"{where} keys must be strings")
                frozen[key] = _freeze_json(item, where, seen, depth + 1)
            return MappingProxyType(frozen)
        finally:
            seen.discard(id(value))
    if isinstance(value, (list, tuple)):
        _enter_container(value, where, seen, depth)
        try:
            return tuple(_freeze_json(item, where, seen, depth + 1) for item in value)
        finally:
            seen.discard(id(value))
    raise CollectibleNftError(f"{where} contains a non-JSON value")


def _thaw_json(value: Any, where: str = "value", seen: set[int] | None = None, depth: int = 0) -> Any:
    """Return a plain deep copy (dicts/lists), rejecting circular or overly deep containers."""
    if seen is None:
        seen = set()
    if isinstance(value, Mapping) or isinstance(value, (list, tuple)):
        _enter_container(value, where, seen, depth)
        try:
            if isinstance(value, Mapping):
                return {key: _thaw_json(item, where, seen, depth + 1) for key, item in value.items()}
            return [_thaw_json(item, where, seen, depth + 1) for item in value]
        finally:
            seen.discard(id(value))
    return value


def _guard_structure(value: Any, where: str, seen: set[int] | None = None, depth: int = 0) -> None:
    """Reject circular or overly deep dict/list/tuple structures before recursive scans."""
    if seen is None:
        seen = set()
    if isinstance(value, (Mapping, list, tuple)):
        _enter_container(value, where, seen, depth)
        try:
            items = value.values() if isinstance(value, Mapping) else value
            for item in items:
                _guard_structure(item, where, seen, depth + 1)
        finally:
            seen.discard(id(value))


def _validate_metadata_extra(value: Any) -> Any:
    """Deep-freeze and fully validate caller metadata_extra; returns an immutable copy or None."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise CollectibleNftError("metadata_extra must be a mapping")
    try:
        snapshot = _thaw_json(value, "metadata_extra")
        frozen = _freeze_json(snapshot, "metadata_extra")
        plain = _thaw_json(frozen, "metadata_extra")
    except RecursionError as exc:
        raise CollectibleNftError("metadata_extra is too deeply nested") from exc
    _check_json_safe(plain, "metadata_extra")
    _reject_commercial_fields(plain, "metadata_extra")
    _scan_caller_content(plain, "metadata_extra")
    try:
        json.dumps(plain, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CollectibleNftError("metadata_extra is not JSON-serializable") from exc
    return frozen


def _check_json_safe(value: Any, where: str) -> None:
    if value is None or type(value) in (bool, int, str):
        if isinstance(value, str):
            _check_text_chars(value, where)
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise CollectibleNftError(f"{where} must not contain NaN or Infinity")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CollectibleNftError(f"{where} keys must be strings")
            _check_json_safe(item, where)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _check_json_safe(item, where)
        return
    raise CollectibleNftError(f"{where} contains a non-JSON value")


def _check_text_chars(text: str, label: str) -> None:
    for ch in text:
        if unicodedata.category(ch) in ("Cc", "Cs") and ch not in ("\n",):
            raise CollectibleNftError(f"{label} contains control characters")


def _clean_text(value: Any, label: str, max_len: int) -> str:
    if not isinstance(value, str):
        raise CollectibleNftError(f"{label} must be a string")
    text = value.strip()
    if not text:
        raise CollectibleNftError(f"{label} must be a non-empty string")
    if len(text) > max_len:
        raise CollectibleNftError(f"{label} must be at most {max_len} characters")
    _check_text_chars(text, label)
    return text


def _optional_id(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _ID_RE.match(value) or ".." in value:
        raise CollectibleNftError(f"{label} must be a safe identifier")
    return value


def _validate_external_url(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CollectibleNftError("external_url must be a string")
    url = value.strip()
    if not url or len(url) > MAX_URL_LEN or any(ch.isspace() for ch in url):
        raise CollectibleNftError("external_url must be a non-empty https URL without whitespace")
    _check_text_chars(url, "external_url")
    if any(unicodedata.category(ch) in ("Cf", "Co", "Cn") for ch in url):
        raise CollectibleNftError("external_url must not contain invisible or bidirectional characters")
    if not url.startswith("https://"):
        raise CollectibleNftError("external_url must use https://")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port
    except ValueError as exc:
        raise CollectibleNftError("external_url is not a valid URL") from exc
    if parts.scheme != "https" or not host or "@" in parts.netloc or "\\" in url:
        raise CollectibleNftError("external_url must be an https URL with a host and no credentials")
    return url


def _validate_attributes(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise CollectibleNftError("attributes must be a list")
    if len(value) > MAX_ATTRIBUTES:
        raise CollectibleNftError(f"attributes must contain at most {MAX_ATTRIBUTES} entries")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(value):
        if not isinstance(item, dict) or set(item) != {"trait_type", "value"}:
            raise CollectibleNftError(f"attributes[{idx}] must have exactly trait_type and value")
        trait = _clean_text(item["trait_type"], f"attributes[{idx}].trait_type", 64)
        raw = item["value"]
        if isinstance(raw, str):
            val: Any = _clean_text(raw, f"attributes[{idx}].value", 128)
        elif type(raw) is int or type(raw) is bool:
            val = raw
        elif type(raw) is float:
            if not math.isfinite(raw):
                raise CollectibleNftError(f"attributes[{idx}].value must not be NaN or Infinity")
            val = raw
        else:
            raise CollectibleNftError(f"attributes[{idx}].value must be a string, number, or boolean")
        out.append({"trait_type": trait, "value": val})
    return out


def _as_path(value: Any, label: str) -> Path:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip():
        raise CollectibleNftError(f"{label} must be a non-empty path")
    if "\x00" in value:
        raise CollectibleNftError(f"{label} must not contain NUL")
    return Path(value)


def _refuse_symlinks(path: Path, label: str) -> None:
    current = Path(os.path.abspath(path))
    for candidate in (current, *current.parents):
        if candidate.is_symlink():
            raise CollectibleNftError(f"{label} must not pass through a symlink")


def compute_asset_sha256(
    asset_path: str | os.PathLike[str], asset_root: str | os.PathLike[str] | None = None
) -> tuple[str, int]:
    """Return (sha256 hex, size) of a regular asset file, refusing symlinks and traversal."""
    path = _as_path(asset_path, "asset_path")
    if ".." in path.parts:
        raise CollectibleNftError("asset_path must not contain '..'")
    if asset_root is not None:
        root = _as_path(asset_root, "asset_root")
        if ".." in root.parts:
            raise CollectibleNftError("asset_root must not contain '..'")
        _refuse_symlinks(root, "asset_root")
        if not path.is_absolute():
            path = root / path
        root_abs = Path(os.path.abspath(root))
        if not Path(os.path.abspath(path)).is_relative_to(root_abs):
            raise CollectibleNftError("asset_path is outside asset_root")
    _refuse_symlinks(path, "asset_path")
    if not path.exists():
        raise CollectibleNftError("asset file not found")
    if not path.is_file():
        raise CollectibleNftError("asset_path is not a regular file")
    size = path.stat().st_size
    if size > MAX_ASSET_BYTES:
        raise CollectibleNftError("asset file is too large")
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest(), size


def _flag_state(value: Any) -> str:
    if value is True:
        return APPROVED
    if value is False:
        return REJECTED
    return PENDING


def _status_from_flags(flags: dict[str, Any], names: tuple[str, ...]) -> str:
    states = [_flag_state(flags.get(name)) for name in names]
    if all(state == APPROVED for state in states):
        return APPROVED
    if REJECTED in states:
        return REJECTED
    return PENDING


@dataclass(frozen=True)
class FourGateClearance:
    """Explicit four-gate clearance inputs. Every flag defaults to unapproved (None)."""

    lore_review_stage1_approved: Any = None
    lore_review_stage2_approved: Any = None
    rights_approved: Any = None
    platform_conduct_approved: Any = None
    ai_disclosure_included: Any = None
    owner_approved: Any = None
    gate1_lore: Any = None
    gate2_rights: Any = None
    gate3_platform_ai: Any = None
    gate4_owner: Any = None

    @classmethod
    def from_mapping(cls, data: Any) -> "FourGateClearance":
        if data is None:
            return cls()
        if isinstance(data, FourGateClearance):
            return data
        if not isinstance(data, dict):
            raise CollectibleNftError("clearance must be a mapping or FourGateClearance")
        allowed = set(CLEARANCE_FLAGS) | set(GATE_NAMES)
        unknown = sorted(str(k) for k in data if k not in allowed)
        if unknown:
            raise CollectibleNftError(f"unknown clearance keys: {unknown}")
        return cls(**{k: data[k] for k in data})

    def _flags(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in CLEARANCE_FLAGS}

    def summary(self) -> dict[str, Any]:
        flags = self._flags()
        gates: dict[str, str] = {}
        for gate in GATE_NAMES:
            status = _status_from_flags(flags, _GATE_FLAGS[gate])
            declared = getattr(self, gate)
            if declared is not None:
                if not isinstance(declared, str) or declared not in (APPROVED, PENDING, REJECTED):
                    status = PENDING if status != REJECTED else REJECTED
                elif declared != APPROVED:
                    status = declared if declared == REJECTED or status != REJECTED else REJECTED
            gates[gate] = status
        ready = all(gates[g] == APPROVED for g in GATE_NAMES)
        return {
            "gates": gates,
            "flags": {name: (flags[name] if type(flags[name]) is bool else None) for name in CLEARANCE_FLAGS},
            "ready_for_mint_handoff": ready,
        }

    @property
    def ready_for_mint_handoff(self) -> bool:
        return bool(self.summary()["ready_for_mint_handoff"])


GuardrailStatus = FourGateClearance


def evaluate_guardrails(clearance: Any = None) -> dict[str, Any]:
    """Return the fail-closed guardrail clearance summary for a clearance input."""
    return FourGateClearance.from_mapping(clearance).summary()


def export_collectible_package(
    *,
    asset_path: str | os.PathLike[str],
    name: str,
    symbol: str,
    description: str,
    asset_root: str | os.PathLike[str] | None = None,
    attributes: Any = None,
    external_url: str | None = None,
    shot_contract_id: str | None = None,
    keeper_id: str | None = None,
    clearance: Any = None,
    require_all_gates: bool = False,
    auto_post: bool = False,
    allow_paid: bool = False,
    auto_mint: bool = False,
    extra: Any = None,
    metadata_extra: Any = None,
) -> dict[str, Any]:
    """Build a deterministic draft-only collectible package from a local asset file."""
    _enforce_draft_only(auto_post, allow_paid, auto_mint)
    if _strict_flag(require_all_gates, "require_all_gates") is False:
        require_gates = False
    else:
        require_gates = True
    if extra is not None:
        if not isinstance(extra, dict):
            raise CollectibleNftError("extra must be a mapping")
        _reject_commercial_fields(extra, "extra")
        _check_json_safe(extra, "extra")
        raise CollectibleNftError("extra fields are not supported in collectible packages")
    try:
        _guard_structure(attributes, "attributes")
        _reject_commercial_fields(attributes, "attributes")
    except RecursionError as exc:
        raise CollectibleNftError("attributes is too deeply nested or circular") from exc
    frozen_extra = _validate_metadata_extra(metadata_extra)

    meta_name = _clean_text(name, "name", MAX_NAME_LEN)
    meta_symbol = _clean_text(symbol, "symbol", MAX_SYMBOL_LEN)
    meta_description = _clean_text(description, "description", MAX_DESCRIPTION_LEN)
    attrs = _validate_attributes(attributes)
    url = _validate_external_url(external_url)
    shot_id = _optional_id(shot_contract_id, "shot_contract_id")
    keep_id = _optional_id(keeper_id, "keeper_id")
    guardrails = evaluate_guardrails(clearance)
    if require_gates and not guardrails["ready_for_mint_handoff"]:
        blocked = [g for g in GATE_NAMES if guardrails["gates"][g] != APPROVED]
        raise CollectibleNftError(f"collectible is not cleared for mint handoff; unapproved gates: {blocked}")

    for label, text in (
        ("name", meta_name), ("symbol", meta_symbol), ("description", meta_description),
        ("external_url", url), ("shot_contract_id", shot_id), ("keeper_id", keep_id),
    ):
        if text is not None:
            _assert_safe_text(text, label)
    _scan_caller_content(attrs, "attributes")
    _check_attribute_key_context(attrs)

    digest, size = compute_asset_sha256(asset_path, asset_root)
    asset_name = _as_path(asset_path, "asset_path").name
    _assert_safe_text(asset_name, "asset file name")
    provenance: dict[str, Any] = {
        "asset_name": asset_name,
        "asset_sha256": digest,
        "asset_size_bytes": size,
        "hash_source": "disk",
    }
    if shot_id is not None:
        provenance["shot_contract_id"] = shot_id
    if keep_id is not None:
        provenance["keeper_id"] = keep_id

    package = {
        "schema_version": SCHEMA_VERSION,
        "kind": PACKAGE_KIND,
        "standard": COLLECTIBLE_STANDARD,
        "draft_only": True,
        "auto_post": False,
        "allow_paid": False,
        "auto_mint": False,
        "ready_for_mint_handoff": guardrails["ready_for_mint_handoff"],
        "metadata": {
            "name": meta_name,
            "symbol": meta_symbol,
            "description": meta_description,
            "image_sha256": digest,
            "attributes": attrs,
            "external_url": url,
        },
        "provenance": provenance,
        "guardrails": guardrails,
    }
    if frozen_extra is not None:
        # Re-validate the frozen snapshot at package time, then emit a plain deep copy.
        thawed = _thaw_json(_validate_metadata_extra(frozen_extra))
        package["metadata"]["extra"] = thawed
    _check_json_safe(package, "package")
    _scan_package_content(package)
    return package


def _check_attribute_key_context(attrs: list[dict[str, Any]]) -> None:
    for idx, item in enumerate(attrs):
        trait = item.get("trait_type")
        val = item.get("value")
        if isinstance(trait, str) and _key_has_secret_context(trait):
            if isinstance(val, str) and _HEX_KEY_RE.search(val):
                raise CollectibleNftError(f"attributes[{idx}] must not contain secret key material")


def _scan_package_content(package: dict[str, Any]) -> None:
    """Re-scan caller-controlled package text at serialize/write time (catches post-build mutation)."""
    metadata = package.get("metadata")
    if isinstance(metadata, dict):
        for field in ("name", "symbol", "description", "external_url"):
            if isinstance(metadata.get(field), str):
                _assert_safe_text(metadata[field], f"package metadata.{field}")
                if field == "external_url":
                    _validate_external_url(metadata[field])
        if "attributes" in metadata:
            attrs = metadata["attributes"]
            _scan_caller_content(attrs, "package metadata.attributes")
            if isinstance(attrs, list) and all(isinstance(a, dict) for a in attrs):
                _check_attribute_key_context(attrs)
                _reject_commercial_fields(attrs, "package metadata.attributes")
        if "extra" in metadata:
            extra = metadata["extra"]
            if not isinstance(extra, dict):
                raise CollectibleNftError("package metadata.extra must be a mapping")
            _validate_metadata_extra(extra)
    provenance = package.get("provenance")
    if isinstance(provenance, dict):
        for field in ("asset_name", "shot_contract_id", "keeper_id"):
            if isinstance(provenance.get(field), str):
                _assert_safe_text(provenance[field], f"package provenance.{field}")


def build_example_studio_collectible_draft(
    asset_path: str | os.PathLike[str],
    asset_root: str | os.PathLike[str] | None = None,
    clearance: Any = None,
) -> dict[str, Any]:
    """Build the synthetic, lore-free "Example Studio" demo collectible draft."""
    return export_collectible_package(
        asset_path=asset_path,
        asset_root=asset_root,
        name="Example Studio Collectible 001",
        symbol="EXST",
        description="Synthetic placeholder collectible draft published by Example Studio.",
        attributes=[
            {"trait_type": "Studio", "value": "Example Studio"},
            {"trait_type": "Series", "value": "Example Series"},
            {"trait_type": "Edition", "value": 1},
        ],
        external_url="https://example.com/collectibles/example-001",
        clearance=clearance,
    )


def _validate_package(package: Any) -> dict[str, Any]:
    if not isinstance(package, dict):
        raise CollectibleNftError("package must be a mapping")
    try:
        _guard_structure(package, "package")
        _reject_commercial_fields(package, "package")
        _check_json_safe(package, "package")
    except RecursionError as exc:
        raise CollectibleNftError("package is too deeply nested") from exc
    for key, expected in (
        ("schema_version", SCHEMA_VERSION), ("kind", PACKAGE_KIND), ("draft_only", True),
        ("auto_post", False), ("allow_paid", False), ("auto_mint", False),
    ):
        if package.get(key) != expected or type(package.get(key)) is not type(expected):
            raise CollectibleNftError(f"package {key} must be {expected!r}")
    ready = package.get("ready_for_mint_handoff")
    if type(ready) is not bool:
        raise CollectibleNftError("package ready_for_mint_handoff must be a strict boolean")
    guardrails = package.get("guardrails")
    if not isinstance(guardrails, dict) or not isinstance(guardrails.get("gates"), dict):
        raise CollectibleNftError("package guardrails summary is missing")
    _validate_guardrails_summary(guardrails, ready)
    metadata = package.get("metadata")
    provenance = package.get("provenance")
    if not isinstance(metadata, dict) or not isinstance(provenance, dict):
        raise CollectibleNftError("package metadata and provenance are required")
    sha = provenance.get("asset_sha256")
    if not isinstance(sha, str) or not _SHA256_RE.match(sha) or metadata.get("image_sha256") != sha:
        raise CollectibleNftError("package image_sha256 must match provenance asset_sha256")
    _scan_package_content(package)
    return package


_GUARDRAIL_KEYS: frozenset[str] = frozenset({"gates", "flags", "ready_for_mint_handoff"})
_GATE_STATUSES: frozenset[str] = frozenset({APPROVED, PENDING, REJECTED})
# A stored gate may be stricter than its flags imply (a declared gate downgrade at build time),
# but it may never be more approved than the flags allow.
_STATUS_RANK: dict[str, int] = {REJECTED: 0, PENDING: 1, APPROVED: 2}


def _validate_guardrails_summary(guardrails: dict[str, Any], ready: bool) -> None:
    """Recompute every gate from the stored flags so approval status cannot be forged."""
    if set(guardrails) != _GUARDRAIL_KEYS:
        raise CollectibleNftError("package guardrails must have exactly gates, flags, and ready_for_mint_handoff")
    flags = guardrails["flags"]
    if not isinstance(flags, dict):
        raise CollectibleNftError("package guardrails.flags must be a mapping")
    if set(flags) != set(CLEARANCE_FLAGS) or len(flags) != len(CLEARANCE_FLAGS):
        raise CollectibleNftError("package guardrails.flags must contain exactly the clearance flags")
    for name in CLEARANCE_FLAGS:
        if flags[name] is not None and type(flags[name]) is not bool:
            raise CollectibleNftError(f"package guardrails.flags.{name} must be a strict boolean or None")
    gates = guardrails["gates"]
    if set(gates) != set(GATE_NAMES) or len(gates) != len(GATE_NAMES):
        raise CollectibleNftError("package guardrails.gates must contain exactly the four gates")
    for gate in GATE_NAMES:
        stored = gates[gate]
        if type(stored) is not str or stored not in _GATE_STATUSES:
            raise CollectibleNftError(f"package guardrails.gates.{gate} has an invalid status")
        implied = _status_from_flags(flags, _GATE_FLAGS[gate])
        if _STATUS_RANK[stored] > _STATUS_RANK[implied]:
            raise CollectibleNftError(f"package guardrails.gates.{gate} is more approved than its flags allow")
    all_ok = all(gates[g] == APPROVED for g in GATE_NAMES)
    if ready is not all_ok or guardrails["ready_for_mint_handoff"] is not all_ok:
        raise CollectibleNftError("package readiness does not match its guardrail gates")


def serialize_collectible_package(package: Any) -> str:
    """Validate and serialize a collectible package deterministically (sorted keys, no NaN)."""
    checked = _validate_package(package)
    try:
        return json.dumps(checked, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    except (TypeError, ValueError) as exc:
        raise CollectibleNftError("package is not JSON-serializable") from exc


def write_collectible_package(package: Any, output_path: str | os.PathLike[str]) -> Path:
    """Write a validated package as deterministic JSON to a durable, non-symlink path."""
    text = serialize_collectible_package(package)
    path = _as_path(output_path, "output_path")
    if ".." in path.parts:
        raise CollectibleNftError("output_path must not contain '..'")
    for part in Path(os.path.abspath(path)).parts:
        if part in FORBIDDEN_DURABLE_DIRS:
            raise CollectibleNftError(f"output_path contains forbidden directory name {part!r}")
    _refuse_symlinks(path, "output_path")
    _refuse_hardlink(path, "output_path")
    if path.exists() and not path.is_file():
        raise CollectibleNftError("output_path exists and is not a regular file")
    parent = path.parent
    _refuse_symlinks(parent, "output_path parent")
    parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
        tmp = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _refuse_symlinks(path, "output_path")
        _refuse_hardlink(path, "output_path")
        os.replace(tmp, path)
        tmp = None
    except OSError as exc:
        raise CollectibleNftError("could not write collectible package") from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
    return path


def _refuse_hardlink(path: Path, label: str) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CollectibleNftError(f"could not inspect {label}") from exc
    if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        raise CollectibleNftError(f"{label} must not be a hardlink (link count > 1)")
