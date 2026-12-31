"""SkinProvider registry and capability introspection (animepipe v1.1).

Lookup table that maps canonical provider names (`grok_imagine`, `kling`) to their
`SkinProvider` classes, plus a `register_skin_provider(...)` hook so further
providers (for example `seedance`) can be added without editing this module.

* `get_skin_provider(name, *, allow_paid=False, execution_mode="manual_handoff", **kwargs)`
  builds a provider instance. `manual_handoff` is the `$0` default.
* Hard `$0` guard: requesting `execution_mode="api_live"` (or `paid=True`) while
  `allow_paid` is false raises `PermissionError`, matching the adapters' own
  `api_live` budget gate. A provider whose capabilities declare
  `default_free_tier=False` is also blocked unless `allow_paid=True`.
* Unknown names raise `ValueError` listing the registered providers.

Pure standard library; deterministic; no filesystem or network access.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from animepipe.skinning.kling_provider import KlingProvider
from animepipe.skinning.kling_provider import SUPPORTED_CONTROL_MODES as KLING_CONTROL_MODES
from animepipe.skinning.runway_provider import (
    MAX_DURATION_S as RUNWAY_MAX_DURATION_S,
    SUPPORTED_CONTROL_MODES as RUNWAY_CONTROL_MODES,
    RunwayProvider,
)
from animepipe.skinning.seedance_provider import (
    MAX_DURATION_S as SEEDANCE_MAX_DURATION_S,
    SUPPORTED_CONTROL_MODES as SEEDANCE_CONTROL_MODES,
    SeedanceProvider,
)
from animepipe.skinning.provider import (
    DEFAULT_EXECUTION_MODE,
    EXECUTION_MODES,
    MAX_CLIP_SECONDS,
    GrokImagineProvider,
    ProviderCapabilities,
)

# ShotContract `duration_s` schema maximum; used when an adapter declares no own cap.
SHOT_CONTRACT_MAX_DURATION_S = 15.0

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

__all__ = [
    "ProviderCapabilities",
    "SHOT_CONTRACT_MAX_DURATION_S",
    "get_provider_capabilities",
    "get_skin_provider",
    "list_skin_providers",
    "register_skin_provider",
    "unregister_skin_provider",
]


@dataclass(frozen=True)
class _Entry:
    factory: Callable[..., Any]
    capabilities: ProviderCapabilities
    builtin: bool


_REGISTRY: dict[str, _Entry] = {}


def _validate_name(name: Any) -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError(
            f"invalid SkinProvider name {name!r}: use lowercase letters, digits and underscores"
        )
    return name


def register_skin_provider(
    name: str,
    factory: Callable[..., Any],
    capabilities: ProviderCapabilities,
    *,
    replace: bool = False,
) -> None:
    """Register a SkinProvider factory under `name`.

    `factory` is called as `factory(**kwargs)` by `get_skin_provider`. Registering an
    existing name raises `ValueError` unless `replace=True`.
    """
    _validate_name(name)
    if not callable(factory):
        raise ValueError(f"factory for SkinProvider {name!r} must be callable")
    if not isinstance(capabilities, ProviderCapabilities):
        raise ValueError("capabilities must be a ProviderCapabilities instance")
    if capabilities.name != name:
        raise ValueError(
            f"capabilities.name {capabilities.name!r} does not match registered name {name!r}"
        )
    if name in _REGISTRY and not replace:
        raise ValueError(f"SkinProvider {name!r} is already registered")
    _REGISTRY[name] = _Entry(factory=factory, capabilities=capabilities, builtin=False)


def unregister_skin_provider(name: str) -> None:
    """Remove a non-builtin registration; raise ValueError for unknown or builtin names."""
    entry = _lookup(name)
    if entry.builtin:
        raise ValueError(f"builtin SkinProvider {name!r} cannot be unregistered")
    del _REGISTRY[name]


def _lookup(name: Any) -> _Entry:
    if not isinstance(name, str) or name not in _REGISTRY:
        known = ", ".join(sorted(_REGISTRY))
        raise ValueError(f"unknown SkinProvider {name!r}; registered providers: {known}")
    return _REGISTRY[name]


def list_skin_providers() -> list[str]:
    """Return the registered provider names in sorted order."""
    return sorted(_REGISTRY)


def get_provider_capabilities(name: str) -> ProviderCapabilities:
    """Return the frozen capabilities of `name`; raise ValueError if unknown."""
    return _lookup(name).capabilities


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be a bool, got {value!r}")
    return value


def get_skin_provider(
    name: str,
    *,
    allow_paid: bool = False,
    execution_mode: str = DEFAULT_EXECUTION_MODE,
    paid: bool = False,
    **kwargs: Any,
) -> Any:
    """Build the SkinProvider registered as `name`.

    Raises `ValueError` for an unknown name or invalid arguments, and
    `PermissionError` when `api_live` or paid execution is requested while
    `allow_paid` is false (hard `$0` default). `kwargs` are passed to the
    provider constructor (for example `path_base` for `KlingProvider`).
    """
    _require_bool(allow_paid, "allow_paid")
    _require_bool(paid, "paid")
    entry = _lookup(name)
    caps = entry.capabilities
    if execution_mode not in EXECUTION_MODES:
        raise ValueError(
            f"unknown execution_mode {execution_mode!r}; supported: {', '.join(EXECUTION_MODES)}"
        )
    if execution_mode == "api_live" and not caps.supports_api_live:
        raise ValueError(f"SkinProvider {name!r} does not support api_live execution")
    if not allow_paid:
        if execution_mode == "api_live":
            raise PermissionError(
                f"api_live Skinning via {name!r} is blocked: allow_paid is false "
                "(free-only $0 default); use manual_handoff"
            )
        if paid:
            raise PermissionError(
                f"paid Skinning via {name!r} is blocked: allow_paid is false (free-only $0 default)"
            )
        if not caps.default_free_tier:
            raise PermissionError(
                f"SkinProvider {name!r} has no free tier (default_free_tier is false) and "
                "allow_paid is false (free-only $0 default)"
            )
    return entry.factory(**kwargs)


def _register_builtin(name: str, factory: Callable[..., Any], capabilities: ProviderCapabilities) -> None:
    _REGISTRY[name] = _Entry(factory=factory, capabilities=capabilities, builtin=True)


_register_builtin(
    "grok_imagine",
    GrokImagineProvider,
    ProviderCapabilities(
        name="grok_imagine",
        supported_control_modes=GrokImagineProvider.supported_control_modes,
        max_duration_sec=MAX_CLIP_SECONDS,
        supports_api_live=True,
        default_free_tier=True,
        notes="Low-cost image and video testing SkinProvider; default manual_handoff ($0); api_live is opt-in and budget-gated.",
    ),
)
_register_builtin(
    "kling",
    KlingProvider,
    ProviderCapabilities(
        name="kling",
        supported_control_modes=KLING_CONTROL_MODES,
        max_duration_sec=45.0,
        supports_api_live=True,
        default_free_tier=True,
        notes=(
            "Default video SkinProvider; default manual_handoff ($0); api_live is opt-in and "
            "budget-gated; Kling 4.0 Native Omni (3-30s) and Kling 4.5 Preview (3-45s)."
        ),
        supported_models=("kling-4.0", "kling-4.5-preview", "kling-3.0", "kling-2.6"),
        max_reference_images=15,
        max_keyframes=10,
        supported_continuity_modes=("continuous_single_take", "hard_cut_multi_shot"),
    ),
)
_register_builtin(
    "seedance",
    SeedanceProvider,
    ProviderCapabilities(
        name="seedance",
        supported_control_modes=SEEDANCE_CONTROL_MODES,
        max_duration_sec=SEEDANCE_MAX_DURATION_S,
        supports_api_live=True,
        default_free_tier=True,
        notes=(
            "Seedance SkinProvider; default manual_handoff ($0); api_live is opt-in and "
            "budget-gated; free tier up to 10 s at 480p-768p."
        ),
    ),
)
_register_builtin(
    "runway",
    RunwayProvider,
    ProviderCapabilities(
        name="runway",
        supported_control_modes=RUNWAY_CONTROL_MODES,
        max_duration_sec=RUNWAY_MAX_DURATION_S,
        supports_api_live=False,
        default_free_tier=True,
        notes=(
            "Runway SkinProvider; default manual_handoff ($0); no live transport and "
            "api_live is blocked."
        ),
    ),
)
