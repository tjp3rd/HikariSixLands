"""Frozen interface every timing adapter implements (Wave 0 contract, CONTRACTS.md section 7).

An adapter never decides policy: the timing core picks an adapter, checks the
component registry, and falls back to the default (synthetic timing sheet or
Rhubarb file) when an adapter reports ``available=False``. Times are absolute
sample indices at 48000 Hz, half-open ``[start_sample, end_sample)``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

SAMPLE_RATE_HZ = 48000


@dataclass(frozen=True)
class AdapterStatus:
    """Result of an availability check; ``reason`` is required when unavailable."""

    available: bool
    reason: str = ""
    tool_version: str | None = None


@dataclass(frozen=True)
class TimingRequest:
    """Inputs for one speaker's track; ``language`` is pinned to ``en``."""

    audio_path: Path
    audio_sha256: str
    speaker_id: str
    mode: str  # "sing" | "dialogue"
    text: str
    work_dir: Path
    language: str = "en"
    segments_path: Path | None = None
    overrides_path: Path | None = None
    source_path: Path | None = None  # timing sheet / Rhubarb file for file adapters


@dataclass(frozen=True)
class TimingResult:
    """Adapter output; ``events`` are LipSyncTrack event dicts in sample order."""

    aligner_id: str
    aligner_version: str | None
    events: tuple[dict, ...]
    receipt: dict = field(default_factory=dict)


@runtime_checkable
class TimingAdapter(Protocol):
    """Implemented by timing_sheet, rhubarb_file, hubertfa and mfa adapters."""

    aligner_id: str
    registry_component_id: str | None  # None for built-in file adapters

    def status(self) -> AdapterStatus: ...

    def align(self, request: TimingRequest) -> TimingResult: ...
