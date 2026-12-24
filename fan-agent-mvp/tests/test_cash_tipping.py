"""Tests for the fail-closed, hidden-by-default X Money / cash-format tip adapter."""

from __future__ import annotations

from typing import Any, cast

import pytest

from fan_agent_mvp.cash_tipping import (
    CASH_TIP_HIDDEN_PAYLOAD,
    CashTipApprovals,
    CashTipConfig,
    CashTipDisabledError,
    CashTipError,
    build_cash_tip_widget_data,
    is_cash_tip_enabled,
)

VALID_CHECKOUT_URL = "https://example.com/checkout/example-studio-tip"


def _all_approved() -> CashTipApprovals:
    return CashTipApprovals(
        mamori_approved=True,
        kotoha_approved=True,
        leo_approved=True,
    )


def test_default_config_is_hidden_and_fails_closed_403() -> None:
    cfg = CashTipConfig()
    assert cfg.enabled is False
    assert cfg.verified_checkout_url is None
    assert cfg.approvals.all_approved() is False

    enabled, reasons = is_cash_tip_enabled(cfg)
    assert enabled is False
    assert len(reasons) >= 4

    with pytest.raises(CashTipDisabledError) as exc_info:
        build_cash_tip_widget_data(cfg)
    assert exc_info.value.http_status == 403
    assert exc_info.value.status_code == 403
    assert CASH_TIP_HIDDEN_PAYLOAD["status_code"] == 403
    assert CASH_TIP_HIDDEN_PAYLOAD["visible"] is False


def test_none_config_fails_closed_403() -> None:
    with pytest.raises(CashTipDisabledError) as exc_info:
        build_cash_tip_widget_data(None)
    assert exc_info.value.http_status == 403


@pytest.mark.parametrize("missing", ["mamori_approved", "kotoha_approved", "leo_approved"])
def test_missing_any_of_three_approvals_fails_closed_403(missing: str) -> None:
    flags = {"mamori_approved": True, "kotoha_approved": True, "leo_approved": True}
    flags[missing] = False
    cfg = CashTipConfig(
        enabled=True,
        verified_checkout_url=VALID_CHECKOUT_URL,
        approvals=CashTipApprovals(**flags),
    )
    with pytest.raises(CashTipDisabledError) as exc_info:
        build_cash_tip_widget_data(cfg)
    assert exc_info.value.http_status == 403


def test_missing_verified_url_fails_closed_403_and_never_invents_uri_scheme() -> None:
    cfg = CashTipConfig(enabled=True, verified_checkout_url=None, approvals=_all_approved())
    with pytest.raises(CashTipDisabledError) as exc_info:
        build_cash_tip_widget_data(cfg)
    assert exc_info.value.http_status == 403


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/pay",
        "javascript:alert(1)",
        "data:text/html,<script>",
        "xmoney://pay/example",
        "xpay://checkout/123",
        "https://example.com/pay with space",
        "https://example.com/pay\nnewline",
        "https://user:pass@example.com/pay",
        "https://example.com/../secret",
        "https://",
        "",
        "https://example.com/pay?k=" + "xmsk_" + "SecretKey12345678",
    ],
)
def test_rejects_unverified_or_unsafe_checkout_urls(bad_url: str) -> None:
    with pytest.raises(CashTipError):
        CashTipConfig(
            enabled=True,
            verified_checkout_url=bad_url,
            approvals=_all_approved(),
        )


@pytest.mark.parametrize("bad_bool", [1, 0, "true", None])
def test_strict_bool_enforcement_on_enabled_and_approvals(bad_bool: Any) -> None:
    with pytest.raises(CashTipError, match="boolean"):
        CashTipConfig(enabled=cast(bool, bad_bool))
    with pytest.raises(CashTipError, match="boolean"):
        CashTipApprovals(leo_approved=cast(bool, bad_bool))


def test_build_cash_tip_widget_data_succeeds_only_when_enabled_approved_and_verified() -> None:
    cfg = CashTipConfig(
        enabled=True,
        provider_label="X Money Hosted Checkout",
        verified_checkout_url=VALID_CHECKOUT_URL,
        approvals=_all_approved(),
    )
    data = build_cash_tip_widget_data(cfg)
    assert data["visible"] is True
    assert data["enabled"] is True
    assert data["mode"] == "receive_only"
    assert data["checkout_url"] == VALID_CHECKOUT_URL
    assert data["static_uri_scheme_supported"] is False
    assert data["auto_post"] is False
    assert data["allow_paid"] is False


def test_separate_approvals_override_parameter_works_fail_closed() -> None:
    cfg = CashTipConfig(enabled=True, verified_checkout_url=VALID_CHECKOUT_URL)
    with pytest.raises(CashTipDisabledError):
        build_cash_tip_widget_data(cfg)
    data = build_cash_tip_widget_data(cfg, _all_approved())
    assert data["visible"] is True
