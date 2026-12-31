"""Frozen interface for mouth-set backends (Wave 0 contract, CONTRACTS.md section 7).

The shared layer (renderer.py) owns selection, retry-once, license-gated
fallback and pack writing. A backend only reports capabilities and renders raw
RGBA PNGs, one per shape, into ``request.work_dir``. Backends never fall back to
Midjourney or any AI editor and never mix within one character-angle set.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

BACKEND_NAMES = ("blender_headless", "cc4_rlpy")


@dataclass(frozen=True)
class BackendCapabilities:
    """Capability check result; every failed check is listed in ``reasons``."""

    backend: str
    capable: bool
    software_version: str | None = None
    license_ok: bool = False
    unattended: bool = False
    reasons: tuple[str, ...] = ()
    checks: dict = field(default_factory=dict)


@dataclass(frozen=True)
class MouthSetRequest:
    """One character and one angle; mirrors mouth_job.schema.json fields."""

    job_id: str
    character_id: str
    character_ref: Path
    character_sha256: str
    angle: str  # "front" | "three_quarter" | "profile"
    shapes: tuple[str, ...]
    resolution: tuple[int, int]
    work_dir: Path
    license_record: dict
    mapping_file: Path | None = None
    camera: dict = field(default_factory=dict)
    lighting: dict = field(default_factory=dict)
    pose: dict = field(default_factory=dict)
    look: dict = field(default_factory=dict)
    mic_variant: bool = False


@dataclass(frozen=True)
class MouthSetResult:
    """Raw renders from one backend; ``files`` maps shape -> PNG path."""

    backend: str
    files: dict[str, Path]
    software_version: str | None
    receipt: dict = field(default_factory=dict)


@runtime_checkable
class MouthSetBackend(Protocol):
    """Implemented by blender_headless and cc4_rlpy."""

    name: str

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities: ...

    def render(self, request: MouthSetRequest) -> MouthSetResult: ...
