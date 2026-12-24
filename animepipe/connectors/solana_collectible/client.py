"""Offline Devnet proof verification and read-only Devnet RPC helpers.

Safety model (fail closed):

- Offline by default. The connector never opens a socket on its own: RPC
  helpers require an injected transport (a mock in tests) and otherwise raise
  ``SolanaConnectorError``.
- Mainnet is refused: any endpoint that is not an allowed Devnet host (or a
  loopback mock) raises ``MainnetBlockedError`` before any transport call, and
  a bundle whose network or explorer links point at mainnet is rejected.
- Writes are refused: only an allowlist of read-only JSON-RPC methods can be
  sent. Transaction submission, signing, airdrops and anything mint-related
  raise ``AutoMintBlockedError``.
- ``allow_paid``, ``auto_post`` and ``auto_mint`` must be strictly ``False``.
- Untrusted input is bounded: circular containers, NaN/Infinity, oversized
  files, symlinks and hardlinked bundle files are refused.

Standard library only.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
import re
import stat
import unicodedata
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from animepipe.connectors.solana_collectible.models import (
    COLLECTIBLE_STANDARD,
    METAPLEX_CORE_PROGRAM_ID,
    READ_ONLY_RPC_METHODS,
    CollectibleProof,
    CollectionVerification,
    DevnetProofBundle,
    FundingRecord,
    MintRecord,
    SolanaConnectorConfig,
)

__all__ = [
    "AutoMintBlockedError",
    "MainnetBlockedError",
    "ProofValidationError",
    "SolanaCollectibleConnector",
    "SolanaConnectorError",
    "Transport",
    "assert_devnet_endpoint",
    "load_proof_bundle",
    "parse_proof_bundle",
    "validate_https_url",
    "verify_proof_bundle",
]

#: A transport sends one JSON-RPC request dict to an endpoint and returns the decoded response dict.
Transport = Callable[[str, dict[str, Any], float], dict[str, Any]]

_BASE58_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]+$")
_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_DEVNET_HOSTS = frozenset({"api.devnet.solana.com"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_WRITE_METHOD_MARKERS = (
    "send", "sign", "mint", "airdrop", "create", "transfer", "burn", "update", "request",
)

MAX_BUNDLE_BYTES = 1_048_576
MAX_JSON_DEPTH = 32
MAX_URL_LEN = 2048
MAX_TEXT_LEN = 512


class SolanaConnectorError(ValueError):
    """Base error for the Solana collectible connector."""

    code = "solana_connector_error"


class MainnetBlockedError(SolanaConnectorError):
    """Raised when a mainnet (or otherwise non-Devnet) endpoint or cluster is requested."""

    code = "mainnet_blocked"


class AutoMintBlockedError(SolanaConnectorError):
    """Raised when a write, signing, airdrop, or mint operation is requested."""

    code = "auto_mint_blocked"


class ProofValidationError(SolanaConnectorError):
    """Raised when a proof bundle is malformed and cannot be parsed."""

    code = "proof_validation_error"


# --------------------------------------------------------------------------- guards


def _strict_false(value: Any, label: str) -> None:
    if not isinstance(value, bool):
        raise SolanaConnectorError(f"{label} must be a strict boolean")
    if value:
        if label == "auto_mint":
            raise AutoMintBlockedError("auto_mint=True is refused: the connector is read-only")
        raise SolanaConnectorError(f"{label}=True is refused: the connector is $0 and read-only")


def _check_text_chars(
    text: str, label: str, error: type[SolanaConnectorError] = SolanaConnectorError
) -> None:
    for char in text:
        category = unicodedata.category(char)
        if category in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp") or char == "\\":
            raise error(f"{label} contains a disallowed character")


def _split_url(url: str, label: str, error: type[SolanaConnectorError]) -> Any:
    if len(url) > MAX_URL_LEN:
        raise error(f"{label} is too long")
    _check_text_chars(url, label, error)
    if any(char.isspace() for char in url):
        raise error(f"{label} contains whitespace")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise error(f"{label} is not a valid URL") from exc
    if port is not None and not 0 < port < 65536:
        raise error(f"{label} has an invalid port")
    if parts.netloc.endswith(":"):
        # An empty port ("host:") leaves urlsplit(...).port as None, so check the netloc itself.
        raise error(f"{label} has an empty port")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise error(f"{label} must not contain credentials")
    if not parts.hostname:
        raise error(f"{label} has no host")
    if parts.fragment or "#" in url:
        raise error(f"{label} must not contain a fragment")
    raw_path = parts.path
    if "//" in raw_path or any(seg in (".", "..") for seg in raw_path.split("/")) or "%" in raw_path:
        raise error(f"{label} has an unsafe path")
    return parts


def validate_https_url(url: Any, label: str = "url") -> str:
    """Return ``url`` if it is a strict https URL without credentials or unsafe characters."""
    if not isinstance(url, str) or not url:
        raise ProofValidationError(f"{label} must be a non-empty string")
    parts = _split_url(url, label, ProofValidationError)
    if parts.scheme != "https":
        raise ProofValidationError(f"{label} must use https://")
    return url


def assert_devnet_endpoint(endpoint: Any) -> str:
    """Return the endpoint if it is an allowed Devnet (or loopback mock) URL, else raise."""
    if not isinstance(endpoint, str) or not endpoint:
        raise SolanaConnectorError("rpc endpoint must be a non-empty string")
    parts = _split_url(endpoint, "rpc endpoint", MainnetBlockedError)
    host = parts.hostname.lower()
    if "mainnet" in parts.query.lower() or "mainnet" in host:
        raise MainnetBlockedError(f"mainnet endpoints are blocked: {endpoint!r}")
    if host in _LOOPBACK_HOSTS and parts.scheme in ("http", "https"):
        return endpoint
    if parts.query or "?" in endpoint:
        raise MainnetBlockedError("Devnet rpc endpoint must not carry query parameters")
    if parts.path not in ("", "/"):
        raise MainnetBlockedError("Devnet rpc endpoint path must be empty")
    if parts.scheme != "https" or host not in _DEVNET_HOSTS:
        raise MainnetBlockedError(f"only Solana Devnet endpoints are allowed (got host {host!r})")
    return endpoint


def _is_write_method(method: str) -> bool:
    if method in READ_ONLY_RPC_METHODS:
        return False  # built-in read methods such as getSignatureStatuses are never writes
    lowered = method.lower()
    return any(marker in lowered for marker in _WRITE_METHOD_MARKERS)


def _assert_read_only_method(method: Any, allowed: tuple[str, ...]) -> str:
    """Allow only methods in the built-in read-only allowlist and in the config subset."""
    if not isinstance(method, str) or not method:
        raise SolanaConnectorError("rpc method must be a non-empty string")
    if _is_write_method(method):
        raise AutoMintBlockedError(f"write/sign/mint RPC method is blocked: {method!r}")
    if method not in READ_ONLY_RPC_METHODS:
        raise SolanaConnectorError(f"RPC method is not in the read-only allowlist: {method!r}")
    if method not in allowed:
        raise SolanaConnectorError(f"RPC method is disabled by config read_only_methods: {method!r}")
    return method


def _validate_read_only_methods(value: Any) -> tuple[str, ...]:
    """Require config read_only_methods to be a tuple that is a subset of the built-in allowlist."""
    if type(value) is not tuple:
        raise SolanaConnectorError("read_only_methods must be a tuple of method names")
    for method in value:
        if not isinstance(method, str) or not method:
            raise SolanaConnectorError("read_only_methods entries must be non-empty strings")
        if _is_write_method(method):
            raise AutoMintBlockedError(
                f"read_only_methods must not include write/sign/mint methods: {method!r}"
            )
        if method not in READ_ONLY_RPC_METHODS:
            raise SolanaConnectorError(
                f"read_only_methods must be a subset of the built-in read-only allowlist: {method!r}"
            )
    return value


def _guard_json(value: Any, where: str, seen: set[int] | None = None, depth: int = 0) -> None:
    """Reject circular containers, excessive depth, NaN/Infinity, and non-JSON types."""
    if seen is None:
        seen = set()
    if depth > MAX_JSON_DEPTH:
        raise ProofValidationError(f"{where} is nested too deeply")
    if value is None or isinstance(value, (bool, int, str)):
        if isinstance(value, str) and len(value) > MAX_BUNDLE_BYTES:
            raise ProofValidationError(f"{where} string is too large")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ProofValidationError(f"{where} contains NaN or Infinity")
        return
    if isinstance(value, (Mapping, list, tuple)):
        marker = id(value)
        if marker in seen:
            raise ProofValidationError(f"{where} contains a circular or shared container")
        seen.add(marker)
        if isinstance(value, Mapping):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ProofValidationError(f"{where} has a non-string key")
                _guard_json(item, f"{where}.{key}", seen, depth + 1)
        else:
            for i, item in enumerate(value):
                _guard_json(item, f"{where}[{i}]", seen, depth + 1)
        seen.discard(marker)
        return
    raise ProofValidationError(f"{where} contains a non-JSON value")


# --------------------------------------------------------------------------- content safety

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
_LOCAL_PATH_MARKERS: tuple[str, ...] = ("/" + "workspace/", "/" + "home/" + "box/")
_WINDOWS_DRIVE_RE = re.compile(r"(?<![a-z0-9])[a-z]:[\\/]")
_PEM_RE = re.compile(r"-----\s*BEGIN[A-Z0-9 ]*PRIVATE KEY", re.IGNORECASE)
_SECRET_KEY_PARTS: tuple[str, ...] = (
    "privatekey", "secretkey", "privkey", "keypair", "seedphrase", "mnemonic", "signingkey", "secret",
)
_SECRET_KEY_EXACT: frozenset[str] = frozenset({"seed", "seeds", "priv"})


def _strip_format_chars(text: str) -> str:
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _norm_key(key: str) -> str:
    folded = unicodedata.normalize("NFKC", _strip_format_chars(key)).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


def _contains_private_term(text: str) -> bool:
    folded = unicodedata.normalize("NFKC", _strip_format_chars(text)).casefold()
    for low in (folded, "".join(ch for ch in folded if ch.isalnum())):
        n = len(low)
        for i in range(n):
            for j in range(i + 3, min(n, i + _PRIVATE_TERM_MAX_WINDOW) + 1):
                if hashlib.sha256(low[i:j].encode("utf-8")).hexdigest() in _PRIVATE_TERM_HASHES:
                    return True
    return False


def _assert_safe_bundle_text(text: str, where: str) -> None:
    if _PEM_RE.search(text):
        raise ProofValidationError(f"{where} must not contain secret key material")
    visible = _strip_format_chars(text)
    lowered = unicodedata.normalize("NFKC", visible).casefold().replace("\\", "/")
    collapsed = "/".join(part for part in lowered.split("/") if part not in ("", ".", ".."))
    if any(marker.strip("/") in collapsed for marker in _LOCAL_PATH_MARKERS):
        raise ProofValidationError(f"{where} must not contain local box paths")
    if _WINDOWS_DRIVE_RE.search(lowered):
        raise ProofValidationError(f"{where} must not contain local box paths")
    if _contains_private_term(text):
        raise ProofValidationError(f"{where} must not contain private lore terms")


def _scan_bundle_content(value: Any, where: str = "bundle", key: str | None = None) -> None:
    """Reject secret-named keys, local paths, and private lore across all bundle keys and text."""
    if key is not None:
        norm = _norm_key(key)
        if norm in _SECRET_KEY_EXACT or any(part in norm for part in _SECRET_KEY_PARTS):
            raise ProofValidationError(f"{where} uses a secret-named key, which is refused")
        _assert_safe_bundle_text(key, f"{where} (key)")
    if isinstance(value, str):
        _assert_safe_bundle_text(value, where)
    elif isinstance(value, Mapping):
        for k, item in value.items():
            _scan_bundle_content(item, f"{where}.{k}", k)
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            _scan_bundle_content(item, f"{where}[{i}]")


def _scan_parsed_bundle(bundle: DevnetProofBundle) -> None:
    fields: list[tuple[str, Any]] = [
        ("network", bundle.network),
        ("rpc_endpoint", bundle.rpc_endpoint),
        ("standard", bundle.standard),
        ("core_program_id", bundle.core_program_id),
        ("wallet_public_key", bundle.wallet_public_key),
        ("verified_at_utc", bundle.verified_at_utc),
    ]
    if bundle.funding is not None:
        fields += [(f"funding.{k}", v) for k, v in dataclasses.asdict(bundle.funding).items()]
    for i, record in enumerate(bundle.collectibles):
        fields += [(f"collectibles[{i}].{k}", v) for k, v in dataclasses.asdict(record).items()]
    for where, value in fields:
        _scan_bundle_content(value, f"bundle.{where}")


# --------------------------------------------------------------------------- base58


def _b58_decoded_len(value: str) -> int | None:
    if not value or not _BASE58_RE.match(value):
        return None
    number = 0
    for char in value:
        number = number * 58 + _BASE58_ALPHABET.index(char)
    body = (number.bit_length() + 7) // 8
    leading = len(value) - len(value.lstrip("1"))
    return leading + body


def _is_pubkey(value: Any) -> bool:
    return isinstance(value, str) and 32 <= len(value) <= 44 and _b58_decoded_len(value) == 32


def _is_signature(value: Any) -> bool:
    return isinstance(value, str) and 64 <= len(value) <= 90 and _b58_decoded_len(value) == 64


# --------------------------------------------------------------------------- parsing


def _require_mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ProofValidationError(f"{where} must be a JSON object")
    return value


def _require_str(data: Mapping[str, Any], key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ProofValidationError(f"{where}.{key} must be a non-empty string")
    if len(value) > MAX_TEXT_LEN and key not in ("method",):
        raise ProofValidationError(f"{where}.{key} is too long")
    return value


def _parse_mint_record(raw: Any, position: int) -> MintRecord:
    where = f"collectibles[{position}]"
    data = _require_mapping(raw, where)
    index = data.get("index")
    slot = data.get("slot")
    if type(index) is not int:
        raise ProofValidationError(f"{where}.index must be an integer")
    if type(slot) is not int or slot < 0:
        raise ProofValidationError(f"{where}.slot must be a non-negative integer")
    if "err" not in data:
        raise ProofValidationError(f"{where}.err is required (null when successful)")
    return MintRecord(
        index=index,
        name=_require_str(data, "name", where),
        metadata_uri=_require_str(data, "metadata_uri", where),
        asset_address=_require_str(data, "mint_or_asset_address", where),
        signature=_require_str(data, "signature", where),
        explorer_url=_require_str(data, "explorer_url", where),
        asset_explorer_url=_require_str(data, "asset_explorer_url", where),
        slot=slot,
        confirmation_status=_require_str(data, "confirmation_status", where),
        err=data.get("err"),
        instruction=_require_str(data, "instruction", where),
    )


def _parse_funding(raw: Any) -> FundingRecord | None:
    if raw is None:
        return None
    data = _require_mapping(raw, "funding")
    amount = data.get("amount_sol")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
        raise ProofValidationError("funding.amount_sol must be a non-negative number")
    try:
        amount_sol = float(amount)
    except OverflowError as exc:
        raise ProofValidationError("funding.amount_sol is too large to be a finite number") from exc
    if not math.isfinite(amount_sol):
        raise ProofValidationError("funding.amount_sol must be finite")
    return FundingRecord(
        method=_require_str(data, "method", "funding"),
        amount_sol=amount_sol,
        signature=_require_str(data, "signature", "funding"),
        explorer_url=_require_str(data, "explorer_url", "funding"),
    )


def parse_proof_bundle(data: Any) -> DevnetProofBundle:
    """Parse a decoded proof-bundle mapping into immutable domain types."""
    _guard_json(data, "bundle")
    _scan_bundle_content(data)
    root = _require_mapping(data, "bundle")
    collectibles = root.get("collectibles")
    if not isinstance(collectibles, list) or not collectibles:
        raise ProofValidationError("bundle.collectibles must be a non-empty list")
    verified_at = root.get("verified_at_utc")
    if verified_at is not None and not isinstance(verified_at, str):
        raise ProofValidationError("bundle.verified_at_utc must be a string when present")
    return DevnetProofBundle(
        network=_require_str(root, "network", "bundle"),
        rpc_endpoint=_require_str(root, "rpc_endpoint", "bundle"),
        standard=_require_str(root, "standard", "bundle"),
        core_program_id=_require_str(root, "core_program_id", "bundle"),
        wallet_public_key=_require_str(root, "wallet_public_key", "bundle"),
        funding=_parse_funding(root.get("funding")),
        verified_at_utc=verified_at,
        collectibles=tuple(_parse_mint_record(c, i) for i, c in enumerate(collectibles)),
    )


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProofValidationError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_constant(name: str) -> Any:
    raise ProofValidationError(f"non-finite JSON constant is refused: {name}")


def _reject_symlinked_parents(file_path: Path) -> None:
    """Refuse a bundle reached through a symlinked parent directory (no host paths in errors).

    Components are walked the way the kernel resolves them (a ``..`` after a symlinked
    directory would otherwise hide that symlink from a lexically normalized path), and
    every directory component is checked with ``lstat`` before it is descended into.
    """
    try:
        raw = os.fspath(file_path)
        if isinstance(raw, bytes):
            raw = os.fsdecode(raw)
        if not os.path.isabs(raw):
            raw = os.path.join(os.getcwd(), raw)
    except (OSError, ValueError, TypeError) as exc:
        raise ProofValidationError("cannot read proof bundle") from exc
    parts = raw.split(os.sep)[:-1]  # directory components only; the file itself is lstat'ed by the caller
    stack: list[str] = []
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            if stack:
                stack.pop()
            continue
        stack.append(part)
        current = os.sep + os.sep.join(stack)
        try:
            mode = os.lstat(current).st_mode
        except OSError as exc:
            raise ProofValidationError(f"cannot read proof bundle: {exc.strerror}") from exc
        if stat.S_ISLNK(mode):
            raise ProofValidationError("proof bundle path must not traverse a symlinked directory")


def load_proof_bundle(path: str | os.PathLike[str]) -> DevnetProofBundle:
    """Load and parse a proof bundle JSON file from disk (read-only).

    Symlinks, symlinked parent directories, and hardlinked files (``st_nlink > 1``) are refused.
    """
    try:
        file_path = Path(path)
        info = file_path.lstat()
    except OSError as exc:
        raise ProofValidationError(f"cannot read proof bundle: {exc.strerror}") from exc
    except ValueError as exc:  # embedded NUL, lone surrogates (UnicodeEncodeError), bad path types
        raise ProofValidationError("proof bundle path is not a valid filesystem path") from exc
    _reject_symlinked_parents(file_path)
    if stat.S_ISLNK(info.st_mode):
        raise ProofValidationError("proof bundle path must not be a symlink")
    if not stat.S_ISREG(info.st_mode):
        raise ProofValidationError("proof bundle path must be a regular file")
    if info.st_nlink > 1:
        raise ProofValidationError("proof bundle path must not be a hardlink")
    if info.st_size > MAX_BUNDLE_BYTES:
        raise ProofValidationError("proof bundle file is too large")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(file_path, flags)
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if opened.st_nlink > 1 or not stat.S_ISREG(opened.st_mode):
                raise ProofValidationError("proof bundle path changed while opening")
            raw = handle.read(MAX_BUNDLE_BYTES + 1)
    except OSError as exc:
        raise ProofValidationError(f"cannot read proof bundle: {exc.strerror}") from exc
    if len(raw) > MAX_BUNDLE_BYTES:
        raise ProofValidationError("proof bundle file is too large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProofValidationError("proof bundle is not valid UTF-8") from exc
    try:
        data = json.loads(
            text, object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_constant
        )
    except ValueError as exc:
        if isinstance(exc, ProofValidationError):
            raise
        raise ProofValidationError("proof bundle is not valid JSON") from exc
    except RecursionError as exc:
        raise ProofValidationError("proof bundle is nested too deeply") from exc
    return parse_proof_bundle(data)


# --------------------------------------------------------------------------- verification


def _explorer_issue(url: str, kind: str, expected: str) -> str | None:
    try:
        validate_https_url(url, f"{kind} explorer url")
    except ProofValidationError as exc:
        return str(exc)
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != "explorer.solana.com":
        return f"{kind} explorer url must be on explorer.solana.com"
    if parts.port is not None:
        return f"{kind} explorer url must not specify a port"
    if parts.query != "cluster=devnet":
        if "mainnet" in parts.query.lower():
            return f"{kind} explorer url points at mainnet"
        return f"{kind} explorer url must use exactly ?cluster=devnet"
    want = "tx" if kind == "transaction" else "address"
    if parts.path != f"/{want}/{expected}":
        return f"{kind} explorer url does not match the recorded {want} identifier"
    return None


def _verify_record(record: MintRecord) -> CollectibleProof:
    issues: list[str] = []
    if not _is_pubkey(record.asset_address):
        issues.append("asset address is not a valid 32-byte base58 public key")
    if not _is_signature(record.signature):
        issues.append("signature is not a valid 64-byte base58 signature")
    if record.confirmation_status != "finalized":
        issues.append(f"confirmation_status is {record.confirmation_status!r}, expected 'finalized'")
    if record.err is not None:
        issues.append("transaction recorded an error")
    if not record.instruction.startswith("CreateV2"):
        issues.append("instruction is not a Metaplex Core CreateV2")
    try:
        validate_https_url(record.metadata_uri, "metadata_uri")
    except ProofValidationError as exc:
        issues.append(str(exc))
    for url, kind, expected in (
        (record.explorer_url, "transaction", record.signature),
        (record.asset_explorer_url, "asset", record.asset_address),
    ):
        problem = _explorer_issue(url, kind, expected)
        if problem:
            issues.append(problem)
    for label, text in (("name", record.name), ("instruction", record.instruction)):
        try:
            _check_text_chars(text, label)
        except SolanaConnectorError as exc:
            issues.append(str(exc))
    return CollectibleProof(
        index=record.index,
        name=record.name,
        asset_address=record.asset_address,
        signature=record.signature,
        slot=record.slot,
        confirmation_status=record.confirmation_status,
        explorer_url=record.explorer_url,
        asset_explorer_url=record.asset_explorer_url,
        verified=not issues,
        issues=tuple(issues),
    )


def verify_proof_bundle(
    bundle: DevnetProofBundle | Mapping[str, Any],
    *,
    expected_count: int | None = None,
) -> CollectionVerification:
    """Verify a Devnet proof bundle offline and return a normalized result.

    Malformed input raises ``ProofValidationError``; a mainnet network or RPC
    endpoint raises ``MainnetBlockedError``; semantic problems (bad links,
    duplicates, unfinalized records) are reported as issues with ``ok=False``.
    """
    parsed = bundle if isinstance(bundle, DevnetProofBundle) else parse_proof_bundle(bundle)
    if isinstance(bundle, DevnetProofBundle):
        _scan_parsed_bundle(bundle)
    issues: list[str] = []
    if parsed.network != "solana-devnet":
        if "mainnet" in parsed.network.lower():
            raise MainnetBlockedError(f"mainnet proof bundles are blocked: {parsed.network!r}")
        issues.append(f"network is {parsed.network!r}, expected 'solana-devnet'")
    try:
        assert_devnet_endpoint(parsed.rpc_endpoint)
    except MainnetBlockedError as exc:
        raise MainnetBlockedError(f"bundle rpc_endpoint refused: {exc}") from exc
    if parsed.standard != COLLECTIBLE_STANDARD:
        issues.append(f"standard is {parsed.standard!r}, expected {COLLECTIBLE_STANDARD!r}")
    if parsed.core_program_id != METAPLEX_CORE_PROGRAM_ID:
        issues.append("core_program_id is not the Metaplex Core program id")
    if not _is_pubkey(parsed.wallet_public_key):
        issues.append("wallet_public_key is not a valid 32-byte base58 public key")
    if parsed.funding is not None:
        if not _is_signature(parsed.funding.signature):
            issues.append("funding signature is not a valid 64-byte base58 signature")
        problem = _explorer_issue(parsed.funding.explorer_url, "transaction", parsed.funding.signature)
        if problem:
            issues.append(f"funding: {problem}")

    proofs = tuple(_verify_record(r) for r in parsed.collectibles)
    indices = [p.index for p in proofs]
    if indices != list(range(1, len(indices) + 1)):
        issues.append("collectible indices must be 1..N in order")
    for label, values in (
        ("asset addresses", [p.asset_address for p in proofs]),
        ("signatures", [p.signature for p in proofs]),
    ):
        if len(set(values)) != len(values):
            issues.append(f"duplicate {label} in bundle")
    slots = [p.slot for p in proofs]
    if slots != sorted(slots):
        issues.append("collectible slots are not in non-decreasing order")
    if expected_count is not None:
        if type(expected_count) is not int or expected_count < 0:
            raise SolanaConnectorError("expected_count must be a non-negative integer")
        if len(proofs) != expected_count:
            issues.append(f"expected {expected_count} collectibles, found {len(proofs)}")

    verified_count = sum(1 for p in proofs if p.verified)
    ok = not issues and verified_count == len(proofs)
    return CollectionVerification(
        ok=ok,
        network=parsed.network,
        standard=parsed.standard,
        collectible_count=len(proofs),
        verified_count=verified_count,
        proofs=proofs,
        issues=tuple(issues),
    )


# --------------------------------------------------------------------------- client


class SolanaCollectibleConnector:
    """Read-only Devnet connector with an injectable transport.

    With no transport, every RPC helper fails closed with
    ``SolanaConnectorError`` ("offline"): the connector never opens a socket on
    its own. Tests and hosts inject a mock transport.
    """

    def __init__(
        self,
        config: SolanaConnectorConfig | None = None,
        transport: Transport | None = None,
        *,
        allow_paid: bool = False,
        auto_post: bool = False,
        auto_mint: bool = False,
    ) -> None:
        _strict_false(allow_paid, "allow_paid")
        _strict_false(auto_post, "auto_post")
        _strict_false(auto_mint, "auto_mint")
        self.config = config if config is not None else SolanaConnectorConfig()
        if not isinstance(self.config, SolanaConnectorConfig):
            raise SolanaConnectorError("config must be a SolanaConnectorConfig")
        _strict_false(self.config.allow_paid, "allow_paid")
        _strict_false(self.config.auto_post, "auto_post")
        _strict_false(self.config.auto_mint, "auto_mint")
        _validate_read_only_methods(self.config.read_only_methods)
        if self.config.network != "devnet":
            raise MainnetBlockedError(f"only the devnet network is allowed: {self.config.network!r}")
        assert_devnet_endpoint(self.config.rpc_endpoint)
        timeout = self.config.timeout_seconds
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise SolanaConnectorError("timeout_seconds must be a number")
        try:
            finite = math.isfinite(timeout)
        except OverflowError as exc:
            raise SolanaConnectorError("timeout_seconds is too large") from exc
        if not finite or timeout <= 0:
            raise SolanaConnectorError("timeout_seconds must be positive and finite")
        if transport is not None and not callable(transport):
            raise SolanaConnectorError("transport must be callable")
        self._transport = transport

    def verify_bundle_file(
        self, path: str | os.PathLike[str], *, expected_count: int | None = None
    ) -> CollectionVerification:
        return verify_proof_bundle(load_proof_bundle(path), expected_count=expected_count)

    def rpc(self, method: str, params: list[Any] | None = None) -> Any:
        """Send one read-only JSON-RPC request through the injected transport."""
        _assert_read_only_method(method, tuple(self.config.read_only_methods))
        endpoint = assert_devnet_endpoint(self.config.rpc_endpoint)
        if params is not None and not isinstance(params, list):
            raise SolanaConnectorError("rpc params must be a list")
        if self._transport is None:
            raise SolanaConnectorError(
                "connector is offline: no transport injected; live RPC calls are disabled"
            )
        request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params or [])}
        try:
            timeout_seconds = float(self.config.timeout_seconds)
        except OverflowError as exc:
            raise SolanaConnectorError("timeout_seconds is too large") from exc
        response = self._transport(endpoint, request, timeout_seconds)
        if not isinstance(response, Mapping):
            raise SolanaConnectorError("rpc transport returned a non-object response")
        if response.get("error") is not None:
            error = response["error"]
            message = error.get("message") if isinstance(error, Mapping) else str(error)
            raise SolanaConnectorError(f"rpc error for {method}: {message}")
        if "result" not in response:
            raise SolanaConnectorError(f"rpc response for {method} has no result")
        return response["result"]

    def get_signature_status(self, signature: str) -> dict[str, Any] | None:
        if not _is_signature(signature):
            raise ProofValidationError("signature is not a valid 64-byte base58 signature")
        result = self.rpc("getSignatureStatuses", [[signature], {"searchTransactionHistory": True}])
        value = result.get("value") if isinstance(result, Mapping) else None
        if not isinstance(value, list) or len(value) != 1:
            raise SolanaConnectorError("unexpected getSignatureStatuses result shape")
        status = value[0]
        if status is not None and not isinstance(status, dict):
            raise SolanaConnectorError("unexpected signature status entry")
        return status

    def get_account_info(self, address: str) -> dict[str, Any] | None:
        if not _is_pubkey(address):
            raise ProofValidationError("address is not a valid 32-byte base58 public key")
        result = self.rpc("getAccountInfo", [address, {"encoding": "base64", "commitment": "finalized"}])
        if not isinstance(result, Mapping) or "value" not in result:
            raise SolanaConnectorError("unexpected getAccountInfo result shape")
        value = result["value"]
        if value is not None and not isinstance(value, dict):
            raise SolanaConnectorError("unexpected account info value")
        return value

    def check_proof_on_chain(self, proof: CollectibleProof) -> dict[str, Any]:
        """Cross-check one recorded proof against read-only RPC results (mock in tests)."""
        status = self.get_signature_status(proof.signature)
        account = self.get_account_info(proof.asset_address)
        issues: list[str] = []
        if status is None:
            issues.append("signature not found")
        else:
            if status.get("confirmationStatus") != "finalized":
                issues.append("signature is not finalized")
            if status.get("err") is not None:
                issues.append("signature has an error")
            rpc_slot = status.get("slot")
            if type(rpc_slot) is not int:
                issues.append("rpc slot is missing or not an integer")
            elif rpc_slot != proof.slot:
                issues.append("slot differs from recorded proof")
        if account is None:
            issues.append("asset account not found")
        elif account.get("owner") != METAPLEX_CORE_PROGRAM_ID:
            issues.append("asset account is not owned by the Metaplex Core program")
        return {
            "index": proof.index,
            "asset_address": proof.asset_address,
            "signature": proof.signature,
            "ok": not issues,
            "issues": issues,
            "allow_paid": False,
            "auto_mint": False,
        }

    # Explicit refusals so callers get a deterministic typed error.
    def mint(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AutoMintBlockedError("minting is not supported: the connector is read-only")

    def send_transaction(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AutoMintBlockedError("transaction submission is not supported: the connector is read-only")

    def sign(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AutoMintBlockedError("signing is not supported: the connector holds no keys")
