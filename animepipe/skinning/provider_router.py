"""Deterministic $0-safe SkinProvider capability router (animepipe v1.5).

`select_skin_provider(request)` picks which Skinning backend should handle one
shot, based only on the request's capabilities (route kind, control pass need,
duration, frame size) and a fixed provider table:

* `puppet` shots use the built-in deterministic 2D puppet renderer
  (`puppet_2d`, mode `local_deterministic`).
* `blueprint` shots default to the primary video SkinProvider `kling`, then
  `grok_imagine`, in `manual_handoff` mode (the $0 default). When no provider
  is named, Kling is skipped if the shared omitted-provider rule selects
  `grok_imagine` (Grok-only `control_mode`, or duration under 3 s).
* `hero_frame` shots keep `grok_imagine` first, then `kling`, in
  `manual_handoff` mode.
* `local_stub` (mode `local_stub`) is the final deterministic fallback.

Hard $0 ceiling (matching `registry.get_skin_provider`): the router never
selects live or paid execution. `allow_paid=True` on a request raises
`PermissionError`. Every decision has `estimated_cost_usd == 0.0` and a mode
in `manual_handoff`, `local_stub` or `local_deterministic`.

Pure standard library; deterministic; no filesystem or network access.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from animepipe.provider_defaults import GROK_PROVIDER, KLING_MIN_DURATION_S, KLING_PROVIDER
from animepipe.skinning.ingest import default_provider_for_omitted
from animepipe.skinning.registry import (
    SHOT_CONTRACT_MAX_DURATION_S,
    get_provider_capabilities,
    list_skin_providers,
)

__all__ = [
    "DEFAULT_MODE",
    "LOCAL_PROVIDERS",
    "MAX_DIMENSION_PX",
    "MAX_DURATION_S",
    "ROUTE_KINDS",
    "ROUTING_MODES",
    "RoutingDecision",
    "RoutingRequest",
    "list_routable_providers",
    "select_skin_provider",
]

ROUTE_KINDS: tuple[str, ...] = ("puppet", "blueprint", "hero_frame")
ROUTING_MODES: tuple[str, ...] = ("manual_handoff", "local_stub", "local_deterministic")
DEFAULT_MODE = "manual_handoff"
MAX_DURATION_S = SHOT_CONTRACT_MAX_DURATION_S
MAX_DIMENSION_PX = 8192

# Built-in $0 local executors (not SkinProvider registry entries).
PUPPET_PROVIDER = "puppet_2d"
STUB_PROVIDER = "local_stub"
LOCAL_PROVIDERS: tuple[str, ...] = (PUPPET_PROVIDER, STUB_PROVIDER)
_LOCAL_MODES = {PUPPET_PROVIDER: "local_deterministic", STUB_PROVIDER: "local_stub"}

# Fixed preference order per route kind; the local stub is always last.
_PREFERENCE: dict[str, tuple[str, ...]] = {
    "puppet": (PUPPET_PROVIDER, GROK_PROVIDER, KLING_PROVIDER, "seedance", "runway", STUB_PROVIDER),
    "blueprint": (KLING_PROVIDER, GROK_PROVIDER, "seedance", "runway", PUPPET_PROVIDER, STUB_PROVIDER),
    "hero_frame": (GROK_PROVIDER, KLING_PROVIDER, "runway", "seedance", PUPPET_PROVIDER, STUB_PROVIDER),
}
# Route kinds each built-in local executor can serve natively.
_LOCAL_ROUTE_KINDS = {PUPPET_PROVIDER: ("puppet",), STUB_PROVIDER: ROUTE_KINDS}
# Registered providers with a manual control pass (pinned frames / reference images).
_CONTROL_PASS_MODES = frozenset(
    {"pinned_keyframes", "start_end_frame", "first_last_frame", "reference_guided", "motion_control"}
)

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be a bool, got {value!r}")
    return value


def _require_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite, got {value!r}")
    return number


def _require_dimension(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer number of pixels, got {value!r}")
    if not 0 < value <= MAX_DIMENSION_PX:
        raise ValueError(f"{label} must be within (0, {MAX_DIMENSION_PX}], got {value!r}")
    return value


def _validate_provider_name(name: Any, label: str) -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError(f"{label} must be a lowercase provider id, got {name!r}")
    return name


@dataclass(frozen=True)
class RoutingRequest:
    """What one shot needs from a Skinning backend."""

    route_kind: str
    needs_control_pass: bool
    duration_s: float
    width: int
    height: int
    allow_paid: bool = False
    preferred_provider: str | None = None
    require_local: bool = True
    control_mode: str | None = None

    def __post_init__(self) -> None:
        if self.route_kind not in ROUTE_KINDS:
            raise ValueError(
                f"unknown route_kind {self.route_kind!r}; supported: {', '.join(ROUTE_KINDS)}"
            )
        _require_bool(self.needs_control_pass, "needs_control_pass")
        duration = _require_number(self.duration_s, "duration_s")
        if not 0 < duration <= MAX_DURATION_S:
            raise ValueError(f"duration_s must be within (0, {MAX_DURATION_S}], got {self.duration_s!r}")
        object.__setattr__(self, "duration_s", duration)
        _require_dimension(self.width, "width")
        _require_dimension(self.height, "height")
        _require_bool(self.allow_paid, "allow_paid")
        _require_bool(self.require_local, "require_local")
        if self.preferred_provider is not None:
            _validate_provider_name(self.preferred_provider, "preferred_provider")
        if self.control_mode is not None and (
            not isinstance(self.control_mode, str) or not self.control_mode.strip()
        ):
            raise ValueError(f"control_mode must be a non-empty string, got {self.control_mode!r}")


@dataclass(frozen=True)
class RoutingDecision:
    """The deterministic $0 routing outcome for one request."""

    provider_id: str
    mode: str
    estimated_cost_usd: float
    reasons: tuple[str, ...]
    fallback_chain: tuple[str, ...]

    def __post_init__(self) -> None:
        _validate_provider_name(self.provider_id, "provider_id")
        if self.mode not in ROUTING_MODES:
            raise ValueError(f"unknown routing mode {self.mode!r}; supported: {', '.join(ROUTING_MODES)}")
        cost = _require_number(self.estimated_cost_usd, "estimated_cost_usd")
        if cost != 0.0:
            raise ValueError("estimated_cost_usd must be 0.0 (free-only $0 default)")
        object.__setattr__(self, "estimated_cost_usd", 0.0)
        reasons = tuple(self.reasons)
        if not all(isinstance(r, str) for r in reasons):
            raise ValueError("reasons must be a sequence of strings")
        object.__setattr__(self, "reasons", reasons)
        chain = tuple(self.fallback_chain)
        for name in chain:
            _validate_provider_name(name, "fallback_chain entry")
        if self.provider_id in chain or len(set(chain)) != len(chain):
            raise ValueError("fallback_chain must be unique and must not repeat provider_id")
        object.__setattr__(self, "fallback_chain", chain)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready dict with lists for the tuple fields."""
        return {
            "provider_id": self.provider_id,
            "mode": self.mode,
            "estimated_cost_usd": self.estimated_cost_usd,
            "reasons": list(self.reasons),
            "fallback_chain": list(self.fallback_chain),
        }


def list_routable_providers() -> list[str]:
    """Return every provider id the router knows, in sorted order."""
    return sorted(set(list_skin_providers()) | set(LOCAL_PROVIDERS))


def _mode_for(provider_id: str) -> str:
    return _LOCAL_MODES.get(provider_id, DEFAULT_MODE)


def _supports_control_pass(provider_id: str) -> bool:
    if provider_id in LOCAL_PROVIDERS:
        return False
    caps = get_provider_capabilities(provider_id)
    return any(mode in _CONTROL_PASS_MODES for mode in caps.supported_control_modes)


def _normalize_available(available_providers: Any) -> tuple[str, ...]:
    known = list_routable_providers()
    if available_providers is None:
        return tuple(known)
    if isinstance(available_providers, (str, bytes)):
        raise ValueError("available_providers must be a sequence of provider ids, not a string")
    try:
        names = list(available_providers)
    except TypeError as exc:
        raise ValueError("available_providers must be a sequence of provider ids") from exc
    for name in names:
        _validate_provider_name(name, "available_providers entry")
        if name not in known:
            raise ValueError(f"unknown provider {name!r}; routable providers: {', '.join(known)}")
    return tuple(sorted(set(names)))


def _ineligible_reason(provider_id: str, request: RoutingRequest) -> str | None:
    if provider_id in LOCAL_PROVIDERS:
        if request.route_kind not in _LOCAL_ROUTE_KINDS[provider_id]:
            return f"{provider_id} does not serve route_kind {request.route_kind!r}"
        if request.needs_control_pass and not _supports_control_pass(provider_id):
            return f"{provider_id} does not provide a control pass"
        if request.control_mode is not None:
            return f"{provider_id} does not support control_mode {request.control_mode!r}"
        return None
    caps = get_provider_capabilities(provider_id)
    if not caps.default_free_tier:
        return f"{provider_id} has no free tier (free-only $0 default)"
    if request.duration_s > caps.max_duration_sec:
        return (
            f"{provider_id} max duration is {caps.max_duration_sec} s, "
            f"request needs {request.duration_s} s"
        )
    if request.needs_control_pass and not _supports_control_pass(provider_id):
        return f"{provider_id} does not support a control pass"
    if (
        request.control_mode is not None
        and request.control_mode not in caps.supported_control_modes
    ):
        return (
            f"{provider_id} does not support control_mode {request.control_mode!r}"
        )
    if (
        provider_id == KLING_PROVIDER
        and request.duration_s < KLING_MIN_DURATION_S
        and request.preferred_provider != KLING_PROVIDER
    ):
        return (
            f"{provider_id} minimum duration is {KLING_MIN_DURATION_S:g} s, "
            f"request needs {request.duration_s} s"
        )
    if (
        provider_id == KLING_PROVIDER
        and request.preferred_provider is None
        and request.route_kind == "blueprint"
    ):
        omitted = default_provider_for_omitted(
            {"control_mode": request.control_mode} if request.control_mode else {},
            request.control_mode,
            request.duration_s,
        )
        if omitted != KLING_PROVIDER:
            return (
                f"{provider_id} is skipped by the omitted-provider rule "
                f"for duration {request.duration_s} s"
            )
    # manual_handoff compiles the handoff spec locally and never calls a network,
    # so it satisfies require_local; only live/paid execution would not, and that
    # is never selectable here.
    return None


def select_skin_provider(
    request: RoutingRequest,
    *,
    available_providers: Any = None,
) -> RoutingDecision:
    """Pick the best $0-safe provider for `request`.

    `available_providers` limits the candidates (default: every routable
    provider). Raises `ValueError` for invalid input or when no candidate is
    eligible, and `PermissionError` when `request.allow_paid` is true.
    """
    if not isinstance(request, RoutingRequest):
        raise ValueError("request must be a RoutingRequest instance")
    if request.allow_paid:
        raise PermissionError(
            "paid Skinning routing is blocked: allow_paid is true, but the provider router "
            "is free-only (allow_paid=False, $0 default); use manual_handoff or a local provider"
        )
    available = _normalize_available(available_providers)
    if request.preferred_provider is not None and request.preferred_provider not in list_routable_providers():
        known = ", ".join(list_routable_providers())
        raise ValueError(f"unknown preferred_provider {request.preferred_provider!r}; routable: {known}")

    reasons: list[str] = []
    eligible: list[str] = []
    for provider_id in _PREFERENCE[request.route_kind]:
        if provider_id not in available:
            continue
        reason = _ineligible_reason(provider_id, request)
        if reason is None:
            eligible.append(provider_id)
        else:
            reasons.append(f"skipped {reason}")
    if not eligible:
        detail = "; ".join(reasons) if reasons else "no candidate providers are available"
        if request.control_mode is not None:
            owners = [
                name
                for name in list_skin_providers()
                if request.control_mode in get_provider_capabilities(name).supported_control_modes
            ]
            if owners == [KLING_PROVIDER] and request.duration_s < KLING_MIN_DURATION_S:
                raise ValueError(
                    f"no provider supports control_mode {request.control_mode!r} at duration "
                    f"{request.duration_s} s: control_mode {request.control_mode!r} requires Kling, "
                    f"and Kling's minimum is {KLING_MIN_DURATION_S:g} s; "
                    f"Grok Imagine does not support the mode"
                )
        raise ValueError(f"no $0-safe provider can serve this request: {detail}")

    chosen = eligible[0]
    preferred = request.preferred_provider
    if preferred is not None:
        if preferred in eligible:
            chosen = preferred
            reasons.insert(0, f"preferred_provider {preferred!r} is eligible and was selected")
        else:
            why = "is not available" if preferred not in available else "is not eligible"
            reasons.insert(0, f"preferred_provider {preferred!r} {why}; fell back to {chosen!r}")
    mode = _mode_for(chosen)
    reasons.insert(
        0,
        f"selected {chosen!r} in {mode!r} mode for route_kind {request.route_kind!r} ($0, no network)",
    )
    fallback = tuple(p for p in eligible if p != chosen)
    return RoutingDecision(
        provider_id=chosen,
        mode=mode,
        estimated_cost_usd=0.0,
        reasons=tuple(reasons),
        fallback_chain=fallback,
    )
