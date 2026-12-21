"""Beta Solana tipping helpers for the 30Tics Fan Agent Lean MVP Demo Kiosk.

Pure standard library, fully offline. This module never makes network calls,
never signs anything and never handles private keys or seed phrases.
"""

from __future__ import annotations

import hashlib
import math
import re
from decimal import Decimal
from typing import Any
from urllib.parse import quote, urlencode

from fan_agent_mvp.schemas import BetaTippingConfig, SchemaError, assert_no_secrets

__all__ = [
    "BASE58_RE",
    "BETA_DISCLAIMER",
    "QR_PLACEHOLDER_LABEL",
    "SOLANA_MAINNET",
    "SUPPORTED_ASSETS",
    "USDC_MAINNET_MINT",
    "ReadOnlyRpcVerifier",
    "TippingError",
    "build_kiosk_tipping_payload",
    "build_solana_pay_uri",
    "is_tipping_publicly_visible",
    "render_deterministic_qr_svg",
    "validate_solana_public_address",
]

USDC_MAINNET_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
BASE58_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
BETA_DISCLAIMER = (
    "BETA — Optional support only. Zero promises of NFTs, tokens, or governance. "
    "Solana mainnet only (never bridged Base SOL)."
)
QR_PLACEHOLDER_LABEL = "BETA SOLANA PAY QR PLACEHOLDER — USE PLAIN ADDRESS FALLBACK IF UNSCANNED"
SOLANA_MAINNET = "solana-mainnet"
SUPPORTED_ASSETS = ("SOL", "USDC")

_APPROVAL_GATES: tuple[tuple[str, str], ...] = (
    ("mamori_approved", "Mamori rights approval missing"),
    ("kotoha_approved", "Kotoha financial approval missing"),
    ("leo_approved", "LEO approval missing"),
    ("public_hosting_approved", "LEO public-hosting approval missing"),
)
_EVM_RE = re.compile(r"^0[xX]")
_SIGNATURE_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{64,88}$")
_MAX_AMOUNT = 10_000
_SYSTEM_PROGRAM = "system"


class TippingError(ValueError):
    """Raised when tipping input is invalid or unsafe."""


def _check_secrets(text: str, field_name: str) -> None:
    try:
        assert_no_secrets(text, field_name)
    except SchemaError as exc:
        raise TippingError(str(exc)) from exc


def _looks_like_seed_phrase(text: str) -> bool:
    words = [w for w in re.split(r"[\s,]+", text.strip()) if w]
    return len(words) >= 12 and all(w.isalpha() for w in words)


def validate_solana_public_address(address: str) -> str:
    """Return ``address`` if it is a Solana mainnet base58 public address."""
    if not isinstance(address, str):
        raise TippingError("public_recipient_address must be a string")
    _check_secrets(address, "public_recipient_address")
    if _looks_like_seed_phrase(address):
        raise TippingError(
            "public_recipient_address looks like a seed phrase; seed phrases are not allowed"
        )
    if _EVM_RE.match(address.strip()):
        raise TippingError(
            "Solana mainnet address required; Base/EVM 0x addresses are not accepted"
        )
    if not BASE58_RE.fullmatch(address):
        raise TippingError(
            "public_recipient_address must be a base58 Solana public address (32-44 chars)"
        )
    return address


def _validate_named_address(value: str, field_name: str) -> str:
    try:
        return validate_solana_public_address(value)
    except TippingError as exc:
        message = str(exc)
        if "public_recipient_address" in message:
            message = message.replace("public_recipient_address", field_name)
        else:
            message = f"{field_name}: {message}"
        raise TippingError(message) from exc


def _format_amount(amount: float) -> str:
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        raise TippingError("amount must be a number")
    if not math.isfinite(amount):
        raise TippingError("amount must be finite")
    if not (0 < amount <= _MAX_AMOUNT):
        raise TippingError("amount must satisfy 0 < amount <= 10000")
    return format(Decimal(repr(amount)).normalize(), "f")


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def is_tipping_publicly_visible(config: BetaTippingConfig) -> tuple[bool, list[str]]:
    """Return ``(True, [])`` only when every public-visibility gate is satisfied."""
    if not isinstance(config, BetaTippingConfig):
        raise TippingError("config must be a BetaTippingConfig")
    reasons: list[str] = []
    if config.enabled is not True:
        reasons.append("tipping is disabled (enabled=False)")
    if config.network != SOLANA_MAINNET:
        reasons.append("network must be solana-mainnet")
    if not config.public_recipient_address:
        reasons.append("public_recipient_address is missing")
    else:
        try:
            validate_solana_public_address(config.public_recipient_address)
        except TippingError as exc:
            reasons.append(f"public_recipient_address is invalid: {exc}")
    for field_name, reason in _APPROVAL_GATES:
        if getattr(config, field_name) is not True:
            reasons.append(reason)
    return (not reasons, reasons)


def build_solana_pay_uri(
    recipient: str,
    *,
    amount: float | None = None,
    spl_token: str | None = None,
    reference: str | None = None,
    label: str = "30Tics Beta Support",
    message: str = "Optional BETA tip — no NFTs or tokens",
) -> str:
    """Build an RFC-compliant ``solana:<recipient>?...`` Solana Pay transfer URI."""
    recipient = validate_solana_public_address(recipient)
    params: list[tuple[str, str]] = []
    if amount is not None:
        params.append(("amount", _format_amount(amount)))
    if spl_token is not None:
        params.append(("spl-token", _validate_named_address(spl_token, "spl_token")))
    if reference is not None:
        params.append(("reference", _validate_named_address(reference, "reference")))
    for name, value in (("label", label), ("message", message)):
        if not isinstance(value, str):
            raise TippingError(f"{name} must be a string")
        _check_secrets(value, name)
        if value:
            params.append((name, value))
    query = urlencode(params, quote_via=quote)
    return f"solana:{recipient}?{query}" if query else f"solana:{recipient}"


_GRID = 25
_CELL = 8
_QUIET = 2


def _is_finder_zone(row: int, col: int) -> bool:
    n = _GRID
    return (row < 8 and col < 8) or (row < 8 and col >= n - 8) or (row >= n - 8 and col < 8)


def _finder_dark(row: int, col: int) -> bool:
    n = _GRID
    r = row if row < 8 else row - (n - 7)
    c = col if col < 8 else col - (n - 7)
    if r >= 7 or c >= 7 or r < 0 or c < 0:
        return False
    return max(abs(r - 3), abs(c - 3)) != 2


def _data_bits(uri: str) -> list[int]:
    bits: list[int] = []
    counter = 0
    seed = hashlib.sha256(uri.encode("utf-8")).digest()
    while len(bits) < _GRID * _GRID:
        block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        for byte in block:
            bits.extend((byte >> shift) & 1 for shift in range(7, -1, -1))
        counter += 1
    return bits


def render_deterministic_qr_svg(uri: str) -> str:
    """Render a deterministic 25x25 finder-patterned placeholder SVG for ``uri``.

    This is NOT a standards-compliant QR code; it is a deterministic visual
    placeholder, clearly labeled, and must always be shown next to the plain
    address fallback.
    """
    if not isinstance(uri, str) or not uri:
        raise TippingError("uri must be a non-empty string")
    _check_secrets(uri, "uri")
    if not uri.startswith("solana:"):
        raise TippingError("uri must be a solana: Solana Pay URI")
    bits = _data_bits(uri)
    size = (_GRID + 2 * _QUIET) * _CELL
    text_height = 44
    rects: list[str] = []
    for row in range(_GRID):
        for col in range(_GRID):
            if _is_finder_zone(row, col):
                dark = _finder_dark(row, col)
            elif row == 6 or col == 6:
                dark = (row + col) % 2 == 0
            else:
                dark = bits[row * _GRID + col] == 1
            if dark:
                x = (col + _QUIET) * _CELL
                y = (row + _QUIET) * _CELL
                rects.append(f'<rect x="{x}" y="{y}" width="{_CELL}" height="{_CELL}"/>')
    escaped = _xml_escape(uri)
    label = _xml_escape(QR_PLACEHOLDER_LABEL)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" '
        f'height="{size + text_height}" viewBox="0 0 {size} {size + text_height}" '
        'role="img" aria-labelledby="qr-title qr-desc" shape-rendering="crispEdges">'
        f'<title id="qr-title">{label}</title>'
        f'<desc id="qr-desc">{label}. Solana Pay URI: {escaped}</desc>'
        f'<rect width="{size}" height="{size}" fill="#ffffff"/>'
        f'<g fill="#000000">{"".join(rects)}</g>'
        f'<text x="{size // 2}" y="{size + 18}" text-anchor="middle" '
        f'font-family="sans-serif" font-size="9" fill="#000000">{label}</text>'
        f'<text x="{size // 2}" y="{size + 34}" text-anchor="middle" '
        f'font-family="monospace" font-size="7" fill="#000000">{escaped}</text>'
        "</svg>"
    )


class ReadOnlyRpcVerifier:
    """Read-only Solana RPC helper: builds request payloads and parses responses.

    It never performs network I/O and never signs or holds keys.
    """

    def build_find_reference_payload(self, reference_pubkey: str) -> dict[str, Any]:
        reference = _validate_named_address(reference_pubkey, "reference_pubkey")
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getSignaturesForAddress",
            "params": [reference, {"limit": 25, "commitment": "finalized"}],
        }

    def build_validate_transfer_payload(self, signature: str) -> dict[str, Any]:
        if not isinstance(signature, str) or not _SIGNATURE_RE.fullmatch(signature):
            raise TippingError("signature must be a base58 Solana transaction signature")
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getTransaction",
            "params": [
                signature,
                {
                    "encoding": "jsonParsed",
                    "commitment": "finalized",
                    "maxSupportedTransactionVersion": 0,
                },
            ],
        }

    def verify_parsed_transfer(
        self,
        tx_response: dict[str, Any],
        *,
        expected_recipient: str,
        min_lamports: int = 1,
    ) -> tuple[bool, str]:
        """Offline deterministic check that ``expected_recipient`` received enough lamports."""
        recipient = _validate_named_address(expected_recipient, "expected_recipient")
        if isinstance(min_lamports, bool) or not isinstance(min_lamports, int) or min_lamports < 1:
            raise TippingError("min_lamports must be a positive integer")
        if not isinstance(tx_response, dict):
            return (False, "transaction response is missing or malformed")
        if tx_response.get("error") is not None:
            return (False, "RPC returned an error")
        result = tx_response.get("result", tx_response)
        if not isinstance(result, dict):
            return (False, "transaction not found")
        meta = result.get("meta")
        if not isinstance(meta, dict):
            return (False, "transaction meta is missing")
        if "err" not in meta:
            return (False, "transaction meta.err is missing")
        if meta["err"] is not None:
            return (False, "transaction failed on-chain")

        received = 0
        saw_other_transfer = False
        for ix in _iter_instructions(result, meta):
            parsed = ix.get("parsed")
            if not isinstance(parsed, dict) or ix.get("program") != _SYSTEM_PROGRAM:
                continue
            if parsed.get("type") not in ("transfer", "transferWithSeed", "createAccount"):
                continue
            info = parsed.get("info")
            if not isinstance(info, dict):
                continue
            lamports = info.get("lamports")
            if isinstance(lamports, bool) or not isinstance(lamports, int) or lamports <= 0:
                continue
            destination = info.get("destination", info.get("newAccount"))
            if destination == recipient:
                received += lamports
            else:
                saw_other_transfer = True

        if received == 0:
            delta = _balance_delta(result, meta, recipient)
            if delta is None:
                if saw_other_transfer:
                    return (False, "transfer went to a different recipient")
                return (False, "expected recipient not found in transaction")
            received = delta

        if received <= 0:
            if saw_other_transfer:
                return (False, "transfer went to a different recipient")
            return (False, "no lamports received by expected recipient")
        if received < min_lamports:
            return (False, f"received {received} lamports, below minimum {min_lamports}")
        return (True, f"verified {received} lamports received by expected recipient")


def _iter_instructions(result: dict[str, Any], meta: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    tx = result.get("transaction")
    if isinstance(tx, dict):
        message = tx.get("message")
        if isinstance(message, dict) and isinstance(message.get("instructions"), list):
            out.extend(ix for ix in message["instructions"] if isinstance(ix, dict))
    inner = meta.get("innerInstructions")
    if isinstance(inner, list):
        for group in inner:
            if isinstance(group, dict) and isinstance(group.get("instructions"), list):
                out.extend(ix for ix in group["instructions"] if isinstance(ix, dict))
    return out


def _account_key(entry: Any) -> Any:
    return entry.get("pubkey") if isinstance(entry, dict) else entry


def _balance_delta(result: dict[str, Any], meta: dict[str, Any], recipient: str) -> int | None:
    tx = result.get("transaction")
    if not isinstance(tx, dict) or not isinstance(tx.get("message"), dict):
        return None
    keys = tx["message"].get("accountKeys")
    pre, post = meta.get("preBalances"), meta.get("postBalances")
    if not isinstance(keys, list) or not isinstance(pre, list) or not isinstance(post, list):
        return None
    for index, entry in enumerate(keys):
        if _account_key(entry) == recipient and index < len(pre) and index < len(post):
            if (
                isinstance(pre[index], int)
                and not isinstance(pre[index], bool)
                and isinstance(post[index], int)
                and not isinstance(post[index], bool)
            ):
                return post[index] - pre[index]
            return None
    return None


def build_kiosk_tipping_payload(
    config: BetaTippingConfig,
    *,
    asset: str = "SOL",
    amount: float | None = None,
) -> dict[str, Any]:
    """Build the kiosk tipping payload; hidden configs never expose wallet/URI."""
    visible, reasons = is_tipping_publicly_visible(config)
    if not visible:
        return {"visible": False, "status": "hidden", "reasons": reasons}
    if not isinstance(asset, str) or asset.upper() not in SUPPORTED_ASSETS:
        raise TippingError("asset must be SOL or USDC")
    asset_name = asset.upper()
    recipient = validate_solana_public_address(config.public_recipient_address)
    spl_token = USDC_MAINNET_MINT if asset_name == "USDC" else None
    uri = build_solana_pay_uri(recipient, amount=amount, spl_token=spl_token)
    return {
        "visible": True,
        "status": "beta",
        "network": SOLANA_MAINNET,
        "asset": asset_name,
        "disclaimer": BETA_DISCLAIMER,
        "recipient": recipient,
        "sns_name": config.sns_name,
        "solana_pay_uri": uri,
        "qr_svg": render_deterministic_qr_svg(uri),
        "plain_address_fallback": recipient,
    }
