"""Rhubarb file adapter: pre-made Rhubarb Lip Sync JSON or TSV to track events.

Reuses ``animepipe.puppet_2d.lip_sync.load_rhubarb_cues``, which reads files
produced ahead of time; no ``rhubarb`` binary is required or invoked. Cue times
in seconds are converted once to absolute 48 kHz samples. A final TSV cue has
no end time, so it ends at the end of the audio. Overlapping cues are rejected
rather than resolved, because a LipSyncTrack must be non-overlapping.
This is a built-in file adapter, so ``registry_component_id`` is None.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from animepipe.lipsync import _json_io as j
from animepipe.lipsync.adapters.base import (
    AdapterStatus,
    TimingRequest,
    TimingResult,
)
from animepipe.lipsync.adapters._wav import (
    audio_length_48k,
    check_request,
    read_audio,
    read_source_json,
)
from animepipe.lipsync.track import (
    LipSyncTrackError,
    check_event_sequence,
    seconds_to_sample,
    sha256_file,
)
from animepipe.puppet_2d.lip_sync import MouthCue, load_rhubarb_cues







ALIGNER_ID = "rhubarb_file"


def cues_to_events(
    cues: list[MouthCue], audio_sample_count: int, source: str = "Rhubarb file"
) -> tuple[dict[str, Any], ...]:
    """Convert Rhubarb cues (seconds) to ordered, non-overlapping events."""
    events: list[dict[str, Any]] = []
    for idx, cue in enumerate(cues):
        start = seconds_to_sample(cue.start_s)
        if math.isinf(cue.end_s):
            end = audio_sample_count
        else:
            end = seconds_to_sample(cue.end_s)
        if end <= start:
            if end == start and not math.isinf(cue.end_s):
                # A cue shorter than half a sample cannot be represented.
                raise LipSyncTrackError(
                    f"{source}: cue {idx} ({cue.start_s}-{cue.end_s} s) is shorter than one sample"
                )
            raise LipSyncTrackError(
                f"{source}: cue {idx} ends at sample {end}, not after its start {start}"
            )
        event: dict[str, Any] = {
            "start_sample": start,
            "end_sample": end,
            "rhubarb_shape": cue.viseme,
        }
        if cue.viseme == "X":
            event["rest"] = True
        events.append(event)
    check_event_sequence(events, audio_sample_count)
    return tuple(events)


def _read_cues(path: Path) -> list[MouthCue]:
    try:
        if path.is_symlink() or not path.is_file():
            raise LipSyncTrackError(f"{path.name}: expected a regular Rhubarb file")
        if path.stat().st_size > j.DEFAULT_MAX_BYTES:
            raise LipSyncTrackError(
                f"{path.name}: file exceeds the {j.DEFAULT_MAX_BYTES}-byte limit"
            )
        return load_rhubarb_cues(path)
    except LipSyncTrackError:
        raise
    except OSError as exc:
        raise LipSyncTrackError(
            f"{path.name}: cannot read Rhubarb file: {exc.strerror or exc}"
        ) from exc
    except ValueError as exc:
        raise LipSyncTrackError(str(exc)) from exc


class RhubarbFileAdapter:
    """Built-in adapter reading a pre-made Rhubarb JSON or TSV file."""

    aligner_id = ALIGNER_ID
    registry_component_id = None

    def status(self) -> AdapterStatus:
        return AdapterStatus(True)

    def align(self, request: TimingRequest) -> TimingResult:
        request = check_request(request)
        assert request.source_path is not None  # checked by check_request
        source = Path(request.source_path)
        digest, length = audio_length_48k(request)
        cues = _read_cues(source)
        events = cues_to_events(cues, length, source.name)
        return TimingResult(
            aligner_id=self.aligner_id,
            aligner_version=None,
            events=events,
            receipt={
                "source_sha256": sha256_file(source),
                "audio_sha256": digest,
                "audio_sample_count": length,
            },
        )


__all__ = ["ALIGNER_ID", "RhubarbFileAdapter", "cues_to_events"]
