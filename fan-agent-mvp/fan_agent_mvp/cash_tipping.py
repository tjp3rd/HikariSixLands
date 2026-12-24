"""Fail-closed, hidden-by-default receive-only X Money / cash-format tip adapter.

Pure standard library, fully offline, zero live network calls.

Verified X Money finding (2026-12-24): X Pay requires a server-side secret key
for CheckoutSession and X Money P2P works in-app by handle. There is no
documented static, keyless, public receive-only web URI/QR scheme. Accordingly,
this adapter NEVER invents an unverified URL scheme and stays fail-closed
(HTTP 403) unless explicitly enabled, approved by Mamori + Kotoha + LEO, and
supplied with a verified https:// hosted checkout URL.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlsplit

from fan_agent_mvp.schemas import SchemaError, assert_no_secrets

__all__ = [
    "CASH_TIP_DISCLAIMER",
    "CASH_TIP_HIDDEN_PAYLOAD",
    "CashTipApprovals",
    "CashTipConfig",
    "CashTipDisabledError",
    "CashTipError",
    "build_cash_tip_widget_data",
    "is_cash_tip_enabled",
]

CASH_TIP_DISCLAIMER = (
    "Voluntary, receive-only cash-format tip surface. No static keyless X Money "
    "URI scheme is invented; only an operator-verified https:// checkout URL is "
    "shown when Mamori, Kotoha, and LEO have all approved."
)

CASH_TIP_HIDDEN_PAYLOAD: dict[str, Any] = {
    "visible": False,
    "enabled": False,
    "status": "hidden",
    "status_code": 403,
    "error": "Cash tipping is disabled",
    "reason": "Requires enabled=True, Mamori + Kotoha + LEO approvals, and a verified https:// URL",
}

_MAX_URL_LEN = 2048
_MAX_LABEL_LEN = 80
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s")
_XMSK_SECRET_RE = re.compile(r"xmsk_", re.IGNORECASE)
_PCT_UNDERSCORE_RE = re.compile(r"%5f", re.IGNORECASE)


def _has_unsafe_unicode(text: str) -> bool:
    """True for control, format (zero-width/bidi), surrogate or private-use chars."""
    return any(unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Co", "Cn"} for ch in text)


class CashTipError(ValueError):
    """Base error for cash tipping validation."""


class CashTipDisabledError(CashTipError):
    """Fail-closed 403 error raised whenever cash tipping is disabled or unapproved."""

    http_status: int = 403
    status_code: int = 403

    def __init__(
        self,
        message: str = "Cash tipping is disabled",
        *,
        reasons: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = 403
        self.status_code = 403
        self.reasons: tuple[str, ...] = tuple(reasons or ())


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise CashTipError(f"{name} must be a boolean")
    return value


def _validate_label(value: Any) -> str:
    if not isinstance(value, str):
        raise CashTipError("provider_label must be a string")
    text = value.strip()
    if not text or len(text) > _MAX_LABEL_LEN:
        raise CashTipError(f"provider_label must be 1..{_MAX_LABEL_LEN} chars")
    if _CONTROL_RE.search(text) or _has_unsafe_unicode(text):
        raise CashTipError("provider_label must not contain control characters")
    if _XMSK_SECRET_RE.search(text):
        raise CashTipError("provider_label must not contain secret keys")
    try:
        assert_no_secrets(text, field_name="provider_label")
    except SchemaError as exc:
        raise CashTipError(str(exc)) from exc
    return text


def _validate_https_checkout_url(value: Any) -> str:
    if not isinstance(value, str):
        raise CashTipError("verified_checkout_url must be a string")
    url = value.strip()
    if not url or len(url) > _MAX_URL_LEN:
        raise CashTipError("verified_checkout_url must be a non-empty https:// URL")
    if _CONTROL_RE.search(url) or _WHITESPACE_RE.search(url) or _has_unsafe_unicode(url):
        raise CashTipError(
            "verified_checkout_url must not contain control, zero-width, bidi chars or whitespace"
        )
    if "\\" in url:
        raise CashTipError("verified_checkout_url must not contain backslashes")
    decoded = unquote(url)
    if (
        _XMSK_SECRET_RE.search(url)
        or _XMSK_SECRET_RE.search(decoded)
        or _PCT_UNDERSCORE_RE.search(url)
    ):
        raise CashTipError("verified_checkout_url must not contain secret keys")
    try:
        assert_no_secrets(url, field_name="verified_checkout_url")
    except SchemaError as exc:
        raise CashTipError(str(exc)) from exc
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise CashTipError("verified_checkout_url is not a valid URL") from exc
    if port is not None and not 1 <= port <= 65535:
        raise CashTipError("verified_checkout_url port is out of range")
    if "\\" in parsed.netloc:
        raise CashTipError("verified_checkout_url must not contain backslashes")
    if parsed.scheme != "https":
        raise CashTipError("verified_checkout_url must use the https:// scheme only")
    if not parsed.hostname or parsed.username or parsed.password:
        raise CashTipError("verified_checkout_url must have a valid hostname and no credentials")
    if ".." in parsed.path.split("/"):
        raise CashTipError("verified_checkout_url must not contain path traversal segments")
    return url


@dataclass(frozen=True)
class CashTipApprovals:
    """Strict 3-party boolean approvals required for cash-format tipping."""

    mamori_approved: bool = False
    kotoha_approved: bool = False
    leo_approved: bool = False

    def __post_init__(self) -> None:
        _require_bool(self.mamori_approved, "mamori_approved")
        _require_bool(self.kotoha_approved, "kotoha_approved")
        _require_bool(self.leo_approved, "leo_approved")

    def all_approved(self) -> bool:
        return (
            self.mamori_approved is True
            and self.kotoha_approved is True
            and self.leo_approved is True
        )

    def missing_approvals(self) -> list[str]:
        missing: list[str] = []
        if self.mamori_approved is not True:
            missing.append("mamori_approved")
        if self.kotoha_approved is not True:
            missing.append("kotoha_approved")
        if self.leo_approved is not True:
            missing.append("leo_approved")
        return missing

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> CashTipApprovals:
        if not isinstance(data, Mapping):
            raise CashTipError("approvals must be a mapping")
        return cls(
            mamori_approved=data.get("mamori_approved", False),
            kotoha_approved=data.get("kotoha_approved", False),
            leo_approved=data.get("leo_approved", False),
        )


@dataclass(frozen=True)
class CashTipConfig:
    """Hidden-by-default receive-only X Money / cash-format tipping configuration."""

    enabled: bool = False
    provider_label: str = "X Money / Cash Tip"
    verified_checkout_url: str | None = None
    approvals: CashTipApprovals = field(default_factory=CashTipApprovals)

    def __post_init__(self) -> None:
        _require_bool(self.enabled, "enabled")
        _validate_label(self.provider_label)
        if not isinstance(self.approvals, CashTipApprovals):
            raise CashTipError("approvals must be a CashTipApprovals instance")
        if self.verified_checkout_url is not None:
            object.__setattr__(
                self,
                "verified_checkout_url",
                _validate_https_checkout_url(self.verified_checkout_url),
            )


def is_cash_tip_enabled(
    config: CashTipConfig | None,
    approvals: CashTipApprovals | None = None,
) -> tuple[bool, list[str]]:
    """Return (enabled_and_approved, reasons) without inventing any URL scheme."""
    if config is None:
        return False, ["cash tipping config is not set (hidden by default)"]
    if not isinstance(config, CashTipConfig):
        return False, ["invalid cash tipping config"]
    effective_approvals = config.approvals if approvals is None else approvals
    if not isinstance(effective_approvals, CashTipApprovals):
        return False, ["invalid cash tipping approvals"]

    reasons: list[str] = []
    if config.enabled is not True:
        reasons.append("cash tipping is disabled (enabled=False)")
    for key in effective_approvals.missing_approvals():
        reasons.append(f"missing required approval: {key}")
    if config.verified_checkout_url is None:
        reasons.append("missing operator-supplied verified https:// checkout URL")
    else:
        try:
            _validate_https_checkout_url(config.verified_checkout_url)
        except CashTipError:
            reasons.append("verified_checkout_url failed https:// validation")
    return len(reasons) == 0, reasons


def build_cash_tip_widget_data(
    config: CashTipConfig | None,
    approvals: CashTipApprovals | None = None,
) -> dict[str, Any]:
    """Build sanitized receive-only cash-tip widget data or fail closed with HTTP 403."""
    if config is not None and not isinstance(config, CashTipConfig):
        raise CashTipDisabledError("Cash tipping is disabled")
    if approvals is not None and not isinstance(approvals, CashTipApprovals):
        raise CashTipDisabledError("Cash tipping is disabled")

    allowed, reasons = is_cash_tip_enabled(config, approvals)
    if not allowed or config is None or config.verified_checkout_url is None:
        raise CashTipDisabledError("Cash tipping is disabled", reasons=reasons)

    checkout_url = _validate_https_checkout_url(config.verified_checkout_url)
    return {
        "visible": True,
        "enabled": True,
        "status": "approved_receive_only",
        "mode": "receive_only",
        "provider_label": config.provider_label.strip(),
        "checkout_url": checkout_url,
        "static_uri_scheme_supported": False,
        "disclaimer": CASH_TIP_DISCLAIMER,
        "auto_post": False,
        "allow_paid": False,
    }
