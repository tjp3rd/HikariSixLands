"""Lyric segments mapped onto the absolute 48 kHz master-sample clock.

Segment files use the locked pronunciation.py format: ``sample_rate_hz`` 48000
and absolute master samples covering ``[start_sample, end_sample)``. When the
segments were timed against a stem or clip that starts at a signed
``offset_samples`` on the master (positive = later), every boundary is shifted
by that offset here. Pronunciations come from the dictionary-coverage gate, so
overrides are applied with the same precedence.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from animepipe.lipsync import _json_io as j
from animepipe.lipsync.coverage_gate import resolve_words
from animepipe.lipsync.pronunciation import (
    Dictionary,
    LyricSegments,
    PronunciationOverrides,
    load_lyric_segments,
)
from animepipe.lipsync.track import SAMPLE_RATE_HZ, LipSyncTrackError


@dataclass(frozen=True)
class MappedWord:
    word_index: int
    word: str
    phonemes: tuple[str, ...]
    shapes: tuple[str, ...]
    source: str


@dataclass(frozen=True)
class MappedSegment:
    segment_id: str
    speaker_id: str
    start_sample: int
    end_sample: int
    text: str
    words: tuple[MappedWord, ...]
    section_id: str | None = None

    def absolute_sample(self, offset_samples: int) -> int:
        """Map an offset within this segment (0..duration) to a master sample."""
        if type(offset_samples) is not int or offset_samples < 0:
            raise LipSyncTrackError(
                f"{self.segment_id}: offset_samples must be an integer >= 0"
            )
        if offset_samples > self.end_sample - self.start_sample:
            raise LipSyncTrackError(
                f"{self.segment_id}: offset {offset_samples} exceeds the segment duration"
            )
        return self.start_sample + offset_samples

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "segment_id": self.segment_id,
            "speaker_id": self.speaker_id,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "text": self.text,
            "words": [
                {
                    "word_index": w.word_index,
                    "word": w.word,
                    "phonemes": list(w.phonemes),
                    "shapes": list(w.shapes),
                    "source": w.source,
                }
                for w in self.words
            ],
        }
        if self.section_id is not None:
            result["section_id"] = self.section_id
        return result


def map_segments(
    segments: LyricSegments | str | Path,
    overrides: PronunciationOverrides | None = None,
    base_dictionary: Dictionary | None = None,
    *,
    offset_samples: int = 0,
    speaker_id: str | None = None,
    audio_sample_count: int | None = None,
) -> tuple[MappedSegment, ...]:
    """Return segments on the master clock with pronunciations resolved.

    Runs the dictionary-coverage gate first, so a missing word stops the run.
    """
    try:
        if not isinstance(segments, LyricSegments):
            segments = load_lyric_segments(segments)
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc
    if segments.sample_rate_hz != SAMPLE_RATE_HZ:
        raise LipSyncTrackError(
            f"segments.sample_rate_hz: expected {SAMPLE_RATE_HZ}, got {segments.sample_rate_hz}"
        )
    if type(offset_samples) is not int:
        raise LipSyncTrackError(
            f"offset_samples: expected an integer, got {offset_samples!r}"
        )
    words = resolve_words(
        segments, overrides, base_dictionary, speaker_id=speaker_id
    )
    by_segment: dict[str, list[MappedWord]] = {}
    for item in words:
        by_segment.setdefault(item.segment_id, []).append(
            MappedWord(item.word_index, item.word, item.phonemes, item.shapes, item.source)
        )
    mapped: list[MappedSegment] = []
    if audio_sample_count is not None:
        limit = audio_sample_count
    elif offset_samples > 0:
        # Shifting a clip forward onto an unspecified master timeline extends the
        # valid upper bound by the positive offset rather than capping at the
        # clip's own unshifted length. Callers with a master audio file should
        # pass audio_sample_count explicitly (as timing.run_timing does).
        limit = segments.total_samples + offset_samples
    else:
        limit = segments.total_samples
    for segment in segments.segments:
        if speaker_id is not None and segment.speaker_id != speaker_id:
            continue
        start = segment.start_sample + offset_samples
        end = segment.end_sample + offset_samples
        if start < 0:
            raise LipSyncTrackError(
                f"segment {segment.segment_id!r}: start maps to {start}, before master sample 0"
            )
        if end > limit:
            raise LipSyncTrackError(
                f"segment {segment.segment_id!r}: end maps to {end}, past the audio end {limit}"
            )
        mapped.append(
            MappedSegment(
                segment.segment_id,
                segment.speaker_id,
                start,
                end,
                segment.text,
                tuple(by_segment.get(segment.segment_id, [])),
                segment.section_id,
            )
        )
    return tuple(mapped)


__all__ = ["MappedSegment", "MappedWord", "map_segments"]
