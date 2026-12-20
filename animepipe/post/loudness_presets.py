"""post/loudness_presets: deterministic broadcast & social loudness target presets ($0, offline).

Pure standard library. Holds locked loudness delivery targets and evaluates measured
loudness numbers against them. No audio is read or processed here, no files are
written, no subprocesses run, and there are no network imports.

Each ``LoudnessPreset`` records:
  - ``target_lufs``: integrated programme loudness target (LUFS).
  - ``tolerance_lu``: allowed absolute distance from ``target_lufs``.
  - ``true_peak_max_dbtp``: maximum allowed true peak (dBTP).
  - ``lra_target_lu`` / ``lra_max_lu``: advisory loudness-range target and ceiling.
  - ``sample_rate_hz``: delivery sample rate for the preset.
  - ``notes``: short plain-English description of the delivery context.

``check_loudness_compliance`` compares measured values to a preset:
  - integrated loudness passes when ``abs(integrated_lufs - target_lufs) <= tolerance_lu``.
  - true peak passes when ``true_peak_dbtp <= true_peak_max_dbtp``.
  - loudness range (optional) passes when ``lra_lu <= lra_max_lu``.
  - ``gain_adjustment_db`` is the exact static gain ``target_lufs - integrated_lufs``
    that moves the measured programme loudness onto the target (positive = louder).
Comparisons allow a tiny floating-point epsilon so exact boundary values pass.
All numeric inputs must be finite real numbers; NaN and +/-Inf are rejected.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

__all__ = [
    "LOUDNESS_PRESETS",
    "PRESET_IDS",
    "LoudnessCompliance",
    "LoudnessPreset",
    "LoudnessPresetError",
    "check_loudness_compliance",
    "get_loudness_preset",
    "list_loudness_presets",
]

_BOUNDARY_EPS = 1e-9
_SEPARATORS_RE = re.compile(r"[\s\-]+")
_REPEAT_UNDERSCORE_RE = re.compile(r"_+")


class LoudnessPresetError(ValueError):
    """Raised for unknown preset names or invalid loudness measurements."""


@dataclass(frozen=True)
class LoudnessPreset:
    """One locked loudness delivery target."""

    preset_id: str
    label: str
    target_lufs: float
    tolerance_lu: float
    true_peak_max_dbtp: float
    lra_target_lu: float
    lra_max_lu: float
    sample_rate_hz: int
    notes: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable copy of the preset."""
        return {
            "preset_id": self.preset_id,
            "label": self.label,
            "target_lufs": self.target_lufs,
            "tolerance_lu": self.tolerance_lu,
            "true_peak_max_dbtp": self.true_peak_max_dbtp,
            "lra_target_lu": self.lra_target_lu,
            "lra_max_lu": self.lra_max_lu,
            "sample_rate_hz": self.sample_rate_hz,
            "notes": self.notes,
        }


_PRESET_LIST: tuple[LoudnessPreset, ...] = (
    LoudnessPreset(
        preset_id="youtube",
        label="YouTube",
        target_lufs=-14.0,
        tolerance_lu=1.0,
        true_peak_max_dbtp=-1.0,
        lra_target_lu=8.0,
        lra_max_lu=20.0,
        sample_rate_hz=48000,
        notes="Online video platform normalisation level for long-form uploads.",
    ),
    LoudnessPreset(
        preset_id="broadcast_ebu_r128",
        label="Broadcast EBU R128",
        target_lufs=-23.0,
        tolerance_lu=0.5,
        true_peak_max_dbtp=-1.0,
        lra_target_lu=7.0,
        lra_max_lu=20.0,
        sample_rate_hz=48000,
        notes="European broadcast delivery per EBU R128 programme loudness.",
    ),
    LoudnessPreset(
        preset_id="broadcast_atsc_a85",
        label="Broadcast ATSC A/85",
        target_lufs=-24.0,
        tolerance_lu=2.0,
        true_peak_max_dbtp=-2.0,
        lra_target_lu=7.0,
        lra_max_lu=20.0,
        sample_rate_hz=48000,
        notes="North American broadcast delivery per ATSC A/85 anchor loudness.",
    ),
    LoudnessPreset(
        preset_id="streaming_cinema",
        label="Streaming Cinema",
        target_lufs=-27.0,
        tolerance_lu=2.0,
        true_peak_max_dbtp=-2.0,
        lra_target_lu=10.0,
        lra_max_lu=20.0,
        sample_rate_hz=48000,
        notes="Dialogue-anchored streaming film delivery with wide dynamic range.",
    ),
    LoudnessPreset(
        preset_id="social_short",
        label="Social Short-Form",
        target_lufs=-14.0,
        tolerance_lu=1.0,
        true_peak_max_dbtp=-1.0,
        lra_target_lu=6.0,
        lra_max_lu=15.0,
        sample_rate_hz=48000,
        notes="Vertical short-form social clips played on phones and laptops.",
    ),
    LoudnessPreset(
        preset_id="podcast_dialogue",
        label="Podcast Dialogue",
        target_lufs=-16.0,
        tolerance_lu=1.0,
        true_peak_max_dbtp=-1.0,
        lra_target_lu=5.0,
        lra_max_lu=10.0,
        sample_rate_hz=48000,
        notes="Spoken-word podcast and dialogue-led audio.",
    ),
    LoudnessPreset(
        preset_id="web_preview",
        label="Web Preview",
        target_lufs=-16.0,
        tolerance_lu=1.0,
        true_peak_max_dbtp=-1.0,
        lra_target_lu=7.0,
        lra_max_lu=20.0,
        sample_rate_hz=48000,
        notes="Internal review and dailies preview mixes (matches the audio mix default).",
    ),
)

LOUDNESS_PRESETS: Mapping[str, LoudnessPreset] = MappingProxyType(
    {p.preset_id: p for p in _PRESET_LIST}
)
PRESET_IDS: tuple[str, ...] = tuple(p.preset_id for p in _PRESET_LIST)


# --------------------------------------------------------------------------- helpers


def _normalize_name(name: str) -> str:
    text = _SEPARATORS_RE.sub("_", name.strip().lower())
    return _REPEAT_UNDERSCORE_RE.sub("_", text)


def _finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LoudnessPresetError(f"{label} must be a real number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise LoudnessPresetError(f"{label} must be finite, got {value!r}")
    return out


def _resolve(preset_or_name: object) -> LoudnessPreset:
    if isinstance(preset_or_name, LoudnessPreset):
        return preset_or_name
    if not isinstance(preset_or_name, str):
        raise LoudnessPresetError(
            f"preset must be a name or LoudnessPreset, got {preset_or_name!r}"
        )
    key = _normalize_name(preset_or_name)
    try:
        return LOUDNESS_PRESETS[key]
    except KeyError:
        raise LoudnessPresetError(
            f"unknown loudness preset {preset_or_name!r}; expected one of {list(PRESET_IDS)}"
        ) from None


# --------------------------------------------------------------------------- public API


def list_loudness_presets() -> tuple[str, ...]:
    """Return the canonical preset ids in a stable order."""
    return PRESET_IDS


def get_loudness_preset(name: str | LoudnessPreset) -> LoudnessPreset:
    """Resolve a preset by name (case-insensitive; spaces/hyphens act as underscores).

    A ``LoudnessPreset`` instance is returned unchanged. Unknown names raise
    ``LoudnessPresetError`` (a ``ValueError`` subclass).
    """
    return _resolve(name)


@dataclass(frozen=True)
class LoudnessCompliance:
    """Result of checking measured loudness values against one preset."""

    passed: bool
    preset_id: str
    gain_adjustment_db: float
    violations: tuple[str, ...]
    integrated_lufs: float
    true_peak_dbtp: float
    lra_lu: float | None
    target_lufs: float
    tolerance_lu: float
    true_peak_max_dbtp: float
    lra_max_lu: float

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable copy of the result."""
        return {
            "passed": self.passed,
            "preset_id": self.preset_id,
            "gain_adjustment_db": self.gain_adjustment_db,
            "violations": list(self.violations),
            "integrated_lufs": self.integrated_lufs,
            "true_peak_dbtp": self.true_peak_dbtp,
            "lra_lu": self.lra_lu,
            "target_lufs": self.target_lufs,
            "tolerance_lu": self.tolerance_lu,
            "true_peak_max_dbtp": self.true_peak_max_dbtp,
            "lra_max_lu": self.lra_max_lu,
        }


def check_loudness_compliance(
    preset_or_name: str | LoudnessPreset,
    *,
    integrated_lufs: float,
    true_peak_dbtp: float,
    lra_lu: float | None = None,
) -> LoudnessCompliance:
    """Evaluate measured loudness numbers against a preset deterministically.

    ``lra_lu`` is optional; when ``None`` the loudness range is not checked.
    Raises ``LoudnessPresetError`` for unknown presets, non-numeric values, NaN/Inf,
    or a negative loudness range.
    """
    preset = _resolve(preset_or_name)
    integrated = _finite(integrated_lufs, "integrated_lufs")
    true_peak = _finite(true_peak_dbtp, "true_peak_dbtp")
    lra: float | None = None
    if lra_lu is not None:
        lra = _finite(lra_lu, "lra_lu")
        if lra < 0.0:
            raise LoudnessPresetError(f"lra_lu must be >= 0, got {lra_lu!r}")

    violations: list[str] = []
    deviation = integrated - preset.target_lufs
    if abs(deviation) > preset.tolerance_lu + _BOUNDARY_EPS:
        direction = "above" if deviation > 0 else "below"
        violations.append(
            f"integrated_lufs {integrated:g} is {abs(deviation):g} LU {direction} target "
            f"{preset.target_lufs:g} (tolerance {preset.tolerance_lu:g} LU)"
        )
    if true_peak > preset.true_peak_max_dbtp + _BOUNDARY_EPS:
        violations.append(
            f"true_peak_dbtp {true_peak:g} exceeds maximum {preset.true_peak_max_dbtp:g} dBTP"
        )
    if lra is not None and lra > preset.lra_max_lu + _BOUNDARY_EPS:
        violations.append(f"lra_lu {lra:g} exceeds maximum {preset.lra_max_lu:g} LU")

    gain = preset.target_lufs - integrated
    if gain == 0.0:
        gain = 0.0  # normalise -0.0

    return LoudnessCompliance(
        passed=not violations,
        preset_id=preset.preset_id,
        gain_adjustment_db=round(gain, 6),
        violations=tuple(violations),
        integrated_lufs=integrated,
        true_peak_dbtp=true_peak,
        lra_lu=lra,
        target_lufs=preset.target_lufs,
        tolerance_lu=preset.tolerance_lu,
        true_peak_max_dbtp=preset.true_peak_max_dbtp,
        lra_max_lu=preset.lra_max_lu,
    )
