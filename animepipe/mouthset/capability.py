"""License-class capability rules for the two mouth-set backends.

The backend's own ``capabilities()`` reports software, asset and rig checks.
The shared layer adds the license-class rule on top, so a backend cannot be
selected when the character's license forbids it:

- ``blender_headless`` is NOT capable when any store item is ``iContent`` or
  its tier is ``unknown``, when the license record or its item list is missing
  or empty, or when an item has no recognised tier (an unknown tier blocks
  blender_headless). Allowed tiers: ``Standard``, ``Enterprise``, ``own_made``.
- ``cc4_rlpy`` allows ``iContent`` and unknown tiers, because rendering happens
  inside CC4; the tiers are recorded.

A backend that reports ``license_ok=False`` stays not capable.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from animepipe.mouthset.backend_base import BACKEND_NAMES, BackendCapabilities

LICENSE_TIERS: tuple[str, ...] = ("iContent", "Standard", "Enterprise", "own_made", "unknown")
BLENDER_ALLOWED_TIERS: frozenset[str] = frozenset({"Standard", "Enterprise", "own_made"})
BLENDER_BLOCKING_TIERS: frozenset[str] = frozenset({"iContent", "unknown"})


@dataclass(frozen=True)
class LicenseVerdict:
    """License-class result for one backend."""

    backend: str
    license_ok: bool
    tiers: tuple[tuple[str, str], ...]
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "license_ok": self.license_ok,
            "tiers": [{"item_id": i, "tier": t} for i, t in self.tiers],
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class CapabilityReport:
    """Combined capability result: backend checks plus the license-class rule."""

    backend: str
    capable: bool
    license_ok: bool
    backend_capable: bool
    software_version: str | None
    unattended: bool
    reasons: tuple[str, ...]
    license: LicenseVerdict
    checks: dict = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        checks = dict(self.checks) if isinstance(self.checks, Mapping) else {}
        return {
            "backend": self.backend,
            "capable": self.capable,
            "license_ok": self.license_ok,
            "backend_capable": self.backend_capable,
            "software_version": self.software_version,
            "unattended": self.unattended,
            "reasons": list(self.reasons),
            "license": self.license.to_dict(),
            "checks": {str(k): checks[k] for k in sorted(checks, key=str)},
        }


def _check_backend(backend: str) -> None:
    if backend not in BACKEND_NAMES:
        raise ValueError(
            f"unknown backend {backend!r}; expected one of {', '.join(BACKEND_NAMES)}"
        )


def recorded_tiers(license_record: Any) -> tuple[tuple[str, str], ...]:
    """Return ((item_id, tier), ...) sorted by item id; bad entries get tier ``unknown``."""
    if not isinstance(license_record, Mapping):
        return ()
    items = license_record.get("items")
    if not isinstance(items, (list, tuple)):
        return ()
    out: list[tuple[str, str]] = []
    for index, item in enumerate(items):
        if isinstance(item, Mapping):
            item_id = item.get("item_id")
            tier = item.get("tier")
            label = item_id if isinstance(item_id, str) and item_id else f"item_{index}"
            tier_label = tier if isinstance(tier, str) and tier in LICENSE_TIERS else "unknown"
        else:
            label, tier_label = f"item_{index}", "unknown"
        out.append((label, tier_label))
    return tuple(sorted(out))


def license_verdict(backend: str, license_record: Any) -> LicenseVerdict:
    """Apply the license-class rule for ``backend``."""
    _check_backend(backend)
    tiers = recorded_tiers(license_record)
    if backend == "cc4_rlpy":
        return LicenseVerdict(backend=backend, license_ok=True, tiers=tiers)
    reasons: list[str] = []
    if not isinstance(license_record, Mapping) or not license_record:
        reasons.append("license record missing; tier unknown blocks blender_headless")
    elif not isinstance(license_record.get("items"), (list, tuple)) or not license_record.get(
        "items"
    ):
        reasons.append(
            "license record lists no store items; tier unknown blocks blender_headless"
        )
    for item_id, tier in tiers:
        if tier in BLENDER_BLOCKING_TIERS:
            reasons.append(f"item {item_id}: tier {tier} blocks blender_headless")
        elif tier not in BLENDER_ALLOWED_TIERS:
            reasons.append(
                f"item {item_id}: tier {tier} is not exportable; blocks blender_headless"
            )
    return LicenseVerdict(
        backend=backend, license_ok=not reasons, tiers=tiers, reasons=tuple(reasons)
    )


def evaluate_capability(backend: str, reported: Any, license_record: Any) -> CapabilityReport:
    """Combine a backend's ``BackendCapabilities`` with the license-class rule.

    A malformed or mismatched report counts as not capable.
    """
    _check_backend(backend)
    verdict = license_verdict(backend, license_record)
    reasons: list[str] = []
    if not isinstance(reported, BackendCapabilities):
        backend_capable = False
        reported_license_ok = False
        software_version = None
        unattended = False
        checks: dict = {}
        reasons.append(f"{backend}: capability check returned no BackendCapabilities")
    else:
        backend_capable = reported.capable is True
        reported_license_ok = reported.license_ok is True
        software_version = (
            reported.software_version if isinstance(reported.software_version, str) else None
        )
        unattended = reported.unattended is True
        checks = dict(reported.checks) if isinstance(reported.checks, Mapping) else {}
        if reported.backend != backend:
            backend_capable = False
            reasons.append(f"{backend}: capability report names backend {reported.backend!r}")
        if not backend_capable:
            listed = [r for r in reported.reasons if isinstance(r, str) and r]
            reasons.extend(f"{backend}: {r}" for r in listed)
            if not listed:
                reasons.append(f"{backend}: backend reports not capable")
        if not reported_license_ok:
            reasons.append(f"{backend}: backend reports license_ok false")
    reasons.extend(verdict.reasons)
    license_ok = verdict.license_ok and reported_license_ok
    return CapabilityReport(
        backend=backend,
        capable=backend_capable and license_ok,
        license_ok=license_ok,
        backend_capable=backend_capable,
        software_version=software_version,
        unattended=unattended,
        reasons=tuple(reasons),
        license=verdict,
        checks=checks,
    )
