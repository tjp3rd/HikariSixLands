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
from animepipe.lipsync.coverage_gate import CoverageError, check_coverage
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
from animepipe.lipsync.segments import map_segments
from animepipe.lipsync.slice_check import check_slice
from animepipe.lipsync.song_sidecar import (
    build_song_sidecar,
    load_song_sidecar,
    serialize_song_sidecar,
)
from animepipe.lipsync.stem_check import (
    SliceCheckError,
    SongSidecarError,
    StemCheckError,
    check_stems,
)
from animepipe.lipsync.timing import TimingRun, run_timing
from animepipe.lipsync.track import (
    LipSyncTrack,
    LipSyncTrackError,
    load_lipsync_track,
    phoneme_to_rhubarb,
    write_lipsync_track,
)

__all__ = [
    "Component",
    "ComponentRegistry",
    "ComponentRegistryError",
    "ComponentUnavailableError",
    "CoverageError",
    "LipSyncTrack",
    "LipSyncTrackError",
    "LipsyncDataError",
    "LyricSegment",
    "LyricSegments",
    "PronunciationOverride",
    "PronunciationOverrides",
    "SliceCheckError",
    "SongSidecarError",
    "StemCheckError",
    "TimingRun",
    "build_song_sidecar",
    "check_coverage",
    "check_slice",
    "check_stems",
    "load_component_registry",
    "load_lipsync_track",
    "load_lyric_segments",
    "load_pronunciation_overrides",
    "load_song_sidecar",
    "map_segments",
    "parse_component_registry",
    "parse_lyric_segments",
    "parse_pronunciation_overrides",
    "phoneme_to_rhubarb",
    "render_aligner_label",
    "run_timing",
    "serialize_song_sidecar",
    "write_lipsync_track",
]
