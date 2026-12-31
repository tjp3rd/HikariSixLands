"""Offline data contracts for lip sync components, lyric segments and pronunciations."""

from animepipe.lipsync._json_io import LipsyncDataError
from animepipe.lipsync.component_registry import (
    Component,
    ComponentRegistry,
    ComponentRegistryError,
    ComponentUnavailableError,
    load_component_registry,
    parse_component_registry,
)
from animepipe.lipsync.pronunciation import (
    LyricSegment,
    LyricSegments,
    PronunciationOverride,
    PronunciationOverrides,
    load_lyric_segments,
    load_pronunciation_overrides,
    parse_lyric_segments,
    parse_pronunciation_overrides,
    render_aligner_label,
)

__all__ = [
    "Component",
    "ComponentRegistry",
    "ComponentRegistryError",
    "ComponentUnavailableError",
    "LipsyncDataError",
    "LyricSegment",
    "LyricSegments",
    "PronunciationOverride",
    "PronunciationOverrides",
    "load_component_registry",
    "load_lyric_segments",
    "load_pronunciation_overrides",
    "parse_component_registry",
    "parse_lyric_segments",
    "parse_pronunciation_overrides",
    "render_aligner_label",
]
