"""Disabled-by-default, capped fee-sponsorship guard stub for fan-core.

Pure standard library and fully offline. This module only decides whether a
sponsorship request would be allowed under a capped policy; it never sends
transactions, never opens network connections and never handles keys.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass, fields
from datetime import date
from typing import Any

from fan_agent_mvp.schemas import SchemaError, assert_no_secrets

__all__ = ["SponsorDecision", "SponsorGuard", "SponsorGuardError", "SponsorPolicy"]

_APPROVALS = ("mamori_approved", "kotoha_approved", "leo_approved")
_LIMITS = ("max_fee_lamports_per_tx", "max_tx_per_user_per_day", "max_daily_budget_lamports")
_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MAX_USER_ID = 128


class SponsorGuardError(ValueError):
    """Raised when sponsorship policy or request input is invalid."""


def _bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise SponsorGuardError(f"{name} must be a boolean")
    return value


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SponsorGuardError(f"{name} must be an integer")
    if value <= 0:
        raise SponsorGuardError(f"{name} must be a positive integer")
    return value


def _user_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_USER_ID:
        raise SponsorGuardError(
            f"user_id must be a non-empty string of at most {_MAX_USER_ID} chars"
        )
    try:
        assert_no_secrets(value, "user_id")
    except SchemaError as exc:
        raise SponsorGuardError(str(exc)) from exc
    canonical = unicodedata.normalize("NFKC", value).strip().casefold()
    if not canonical or len(canonical) > _MAX_USER_ID:
        raise SponsorGuardError(
            f"user_id must be a non-empty string of at most {_MAX_USER_ID} chars"
        )
    return canonical


def _day(value: Any) -> str:
    if not isinstance(value, str) or not _DAY_RE.fullmatch(value):
        raise SponsorGuardError("day_utc must be a YYYY-MM-DD string")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise SponsorGuardError("day_utc must be a valid calendar date") from exc
    return value


@dataclass(frozen=True)
class SponsorPolicy:
    """Capped sponsorship policy; disabled unless Mamori, Kotoha and LEO approve."""

    enabled: bool = False
    mamori_approved: bool = False
    kotoha_approved: bool = False
    leo_approved: bool = False
    max_fee_lamports_per_tx: int = 10_000
    max_tx_per_user_per_day: int = 5
    max_daily_budget_lamports: int = 5_000_000

    def __post_init__(self) -> None:
        _bool(self.enabled, "enabled")
        for name in _APPROVALS:
            _bool(getattr(self, name), name)
        for name in _LIMITS:
            _positive_int(getattr(self, name), name)
        if self.enabled and not all(getattr(self, name) for name in _APPROVALS):
            raise SponsorGuardError("enabled=True requires Mamori, Kotoha and LEO approvals")

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True)
class SponsorDecision:
    """Outcome of one sponsorship evaluation (a decision only, never a transfer)."""

    allowed: bool
    reason: str
    user_id: str
    day_utc: str
    fee_lamports: int
    user_tx_count: int
    daily_spent_lamports: int


class SponsorGuard:
    """Stateful in-memory evaluator with deterministic per-day tracking."""

    def __init__(self, policy: SponsorPolicy | None = None) -> None:
        if policy is None:
            policy = SponsorPolicy()
        if not isinstance(policy, SponsorPolicy):
            raise SponsorGuardError("policy must be a SponsorPolicy")
        self._policy = policy
        self._user_counts: dict[tuple[str, str], int] = {}
        self._daily_spent: dict[str, int] = {}
        self._last_day: str | None = None
        self._lock = threading.Lock()

    @property
    def policy(self) -> SponsorPolicy:
        return self._policy

    def snapshot(self) -> dict[str, Any]:
        """Return deterministic usage counters (sorted keys)."""
        with self._lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict[str, Any]:
        return {
            "user_counts": {
                f"{day}|{user}": count for (day, user), count in sorted(self._user_counts.items())
            },
            "daily_spent_lamports": dict(sorted(self._daily_spent.items())),
        }

    def evaluate_request(
        self, user_id: str, *, estimated_fee_lamports: int, day_utc: str
    ) -> SponsorDecision:
        """Decide whether to sponsor one transaction; only allowed requests are recorded."""
        user = _user_id(user_id)
        fee = _positive_int(estimated_fee_lamports, "estimated_fee_lamports")
        day = _day(day_utc)
        with self._lock:
            return self._evaluate_locked(user, fee, day)

    def _evaluate_locked(self, user: str, fee: int, day: str) -> SponsorDecision:
        if self._last_day is not None and day < self._last_day:
            raise SponsorGuardError("day_utc must not go backwards")
        count = self._user_counts.get((day, user), 0)
        spent = self._daily_spent.get(day, 0)
        policy = self._policy
        reason = ""
        if not policy.enabled:
            reason = "sponsorship is disabled"
        elif fee > policy.max_fee_lamports_per_tx:
            reason = "estimated fee exceeds per-transaction ceiling"
        elif count >= policy.max_tx_per_user_per_day:
            reason = "per-user daily sponsorship cap reached"
        elif spent + fee > policy.max_daily_budget_lamports:
            reason = "daily sponsorship budget exceeded"
        if reason:
            return SponsorDecision(False, reason, user, day, fee, count, spent)
        self._last_day = day
        self._user_counts[(day, user)] = count + 1
        self._daily_spent[day] = spent + fee
        return SponsorDecision(
            True, "sponsorship approved within caps", user, day, fee, count + 1, spent + fee
        )
