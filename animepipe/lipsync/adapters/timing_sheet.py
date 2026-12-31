"""Timing-sheet adapter: reads the synthetic timing sheet format.

The format is the one written by ``tests/fixtures/make_synthetic_song.py`` and
documented in ``tests/fixtures/synthetic_song/README.md``: ``mouth_cues`` covers
the whole song with absolute integer ``start_sample`` and exclusive
``end_sample`` at 48000 Hz, each cue naming its ``rhubarb_shape`` and, for a
syllable, its ``syllable_id``; ``syllables`` lists each syllable with ``held``.
This is a built-in file adapter, so ``registry_component_id`` is None.
"""

from __future__ import annotations

import wave

from pathlib import Path
from typing import Any

from animepipe.lipsync import _json_io as j
from animepipe.lipsync.adapters.base import (
    AdapterStatus,
    TimingRequest,
    TimingResult,
)
from animepipe.lipsync.track import (
    SAMPLE_RATE_HZ,
    resample_count,
    SAMPLE_RATE_HZ,
    LipSyncTrackError,
    check_event_sequence,
    normalize_shape,
    sha256_file,
)




def check_request(request: Any) -> TimingRequest:
    if not isinstance(request, TimingRequest):
        raise LipSyncTrackError("request: expected a TimingRequest")
    if request.language != "en":
        raise LipSyncTrackError(
            f"language: lip sync timing is pinned to 'en', got {request.language!r}"
        )
    if request.mode not in ("sing", "dialogue"):
        raise LipSyncTrackError(
            f"mode: expected 'sing' or 'dialogue', got {request.mode!r}"
        )
    if request.source_path is None:
        raise LipSyncTrackError("source_path: a timing source file is required")
    return request


def read_audio(path: str | Path) -> tuple[str, int, int]:
    """Return (sha256, sample_rate_hz, frames) of a PCM WAV file."""
    source = Path(path)
    digest = sha256_file(source)
    try:
        with wave.open(str(source), "rb") as handle:
            return digest, handle.getframerate(), handle.getnframes()
    except (wave.Error, EOFError) as exc:
        raise LipSyncTrackError(f"{source.name}: cannot read WAV audio: {exc}") from exc


def audio_length_48k(request: TimingRequest) -> tuple[str, int]:
    """Verify the request's audio hash and return (sha256, length at 48 kHz)."""
    digest, rate, frames = read_audio(request.audio_path)
    if digest != request.audio_sha256:
        raise LipSyncTrackError(
            f"{Path(request.audio_path).name}: audio sha256 {digest} does not match "
            f"the request's audio_sha256 {request.audio_sha256}"
        )
    if frames < 1:
        raise LipSyncTrackError(f"{Path(request.audio_path).name}: audio is empty")
    length = frames if rate == SAMPLE_RATE_HZ else resample_count(frames, rate)
    return digest, length


def read_source_json(path: str | Path) -> Any:
    try:
        return j.read_json(path)
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc


ALIGNER_ID = "timing_sheet"

_REQUIRED = (
    "schema_version",
    "sample_rate_hz",
    "total_samples",
    "interval",
    "speaker_id",
    "syllables",
    "mouth_cues",
)
_OPTIONAL = ("song_id", "fps")
_CUE_REQUIRED = ("start_sample", "end_sample", "rhubarb_shape")
_SYL_REQUIRED = ("syllable_id", "start_sample", "end_sample", "rhubarb_shape")
_SYL_OPTIONAL = ("held", "line_id", "line_index", "section_id", "speaker_id", "text")


def _int(value: Any, where: str, minimum: int = 0) -> int:
    try:
        return j.integer(value, where, minimum=minimum)
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc


def parse_timing_sheet(data: Any, source: str = "timing sheet") -> dict[str, Any]:
    """Validate a timing sheet and return its cues as LipSyncTrack events."""
    try:
        doc = j.obj(data, source, _REQUIRED, _OPTIONAL)
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc
    if doc["schema_version"] not in ("1.0", 1) or isinstance(doc["schema_version"], bool):
        raise LipSyncTrackError(
            f"{source}.schema_version: expected '1.0', got {doc['schema_version']!r}"
        )
    rate = _int(doc["sample_rate_hz"], f"{source}.sample_rate_hz", 1)
    if rate != SAMPLE_RATE_HZ:
        raise LipSyncTrackError(
            f"{source}.sample_rate_hz: expected {SAMPLE_RATE_HZ}, got {rate}"
        )
    if doc["interval"] != "half_open":
        raise LipSyncTrackError(
            f"{source}.interval: expected 'half_open', got {doc['interval']!r}"
        )
    total = _int(doc["total_samples"], f"{source}.total_samples", 1)
    speaker = doc["speaker_id"]
    if not isinstance(speaker, str) or not speaker:
        raise LipSyncTrackError(f"{source}.speaker_id: expected a non-empty string")

    held: dict[str, bool] = {}
    syllables = doc["syllables"]
    if not isinstance(syllables, list):
        raise LipSyncTrackError(f"{source}.syllables: expected an array")
    for idx, raw in enumerate(syllables):
        where = f"{source}.syllables[{idx}]"
        try:
            item = j.obj(raw, where, _SYL_REQUIRED, _SYL_OPTIONAL)
        except j.LipsyncDataError as exc:
            raise LipSyncTrackError(str(exc)) from exc
        sid = item["syllable_id"]
        if not isinstance(sid, str) or not sid:
            raise LipSyncTrackError(f"{where}.syllable_id: expected a non-empty string")
        if sid in held:
            raise LipSyncTrackError(f"{where}: duplicate syllable_id {sid!r}")
        flag = item.get("held", False)
        if not isinstance(flag, bool):
            raise LipSyncTrackError(f"{where}.held: expected a boolean")
        held[sid] = flag

    cues = doc["mouth_cues"]
    if not isinstance(cues, list):
        raise LipSyncTrackError(f"{source}.mouth_cues: expected an array")
    events: list[dict[str, Any]] = []
    for idx, raw in enumerate(cues):
        where = f"{source}.mouth_cues[{idx}]"
        try:
            item = j.obj(raw, where, _CUE_REQUIRED, ("syllable_id",))
        except j.LipsyncDataError as exc:
            raise LipSyncTrackError(str(exc)) from exc
        start = _int(item["start_sample"], f"{where}.start_sample")
        end = _int(item["end_sample"], f"{where}.end_sample", 1)
        if end <= start:
            raise LipSyncTrackError(
                f"{where}: end_sample {end} must be greater than start_sample {start}"
            )
        shape = item["rhubarb_shape"]
        if not isinstance(shape, str) or shape != shape.strip().upper():
            raise LipSyncTrackError(f"{where}.rhubarb_shape: expected A-H or X, got {shape!r}")
        shape = normalize_shape(shape, f"{where}.rhubarb_shape")
        event: dict[str, Any] = {
            "start_sample": start,
            "end_sample": end,
            "rhubarb_shape": shape,
        }
        sid = item.get("syllable_id")
        if sid is not None:
            if not isinstance(sid, str) or sid not in held:
                raise LipSyncTrackError(
                    f"{where}.syllable_id: {sid!r} is not listed in syllables"
                )
            if held[sid]:
                event["held_vowel"] = True
        if shape == "X" and sid is None:
            event["rest"] = True
        events.append(event)
    check_event_sequence(events, total)
    return {"speaker_id": speaker, "total_samples": total, "events": tuple(events)}


class TimingSheetAdapter:
    """Built-in adapter reading a synthetic timing sheet."""

    aligner_id = ALIGNER_ID
    registry_component_id = None

    def status(self) -> AdapterStatus:
        return AdapterStatus(True)

    def align(self, request: TimingRequest) -> TimingResult:
        request = check_request(request)
        assert request.source_path is not None  # checked by check_request
        source = Path(request.source_path)
        digest, length = audio_length_48k(request)
        sheet = parse_timing_sheet(read_source_json(source), source.name)
        if sheet["speaker_id"] != request.speaker_id:
            raise LipSyncTrackError(
                f"{source.name}: timing sheet is for speaker {sheet['speaker_id']!r}, "
                f"not {request.speaker_id!r}"
            )
        if sheet["total_samples"] != length:
            raise LipSyncTrackError(
                f"{source.name}: timing sheet total_samples {sheet['total_samples']} "
                f"does not match the audio length {length} samples at 48000 Hz"
            )
        return TimingResult(
            aligner_id=self.aligner_id,
            aligner_version=None,
            events=sheet["events"],
            receipt={
                "source_sha256": sha256_file(source),
                "audio_sha256": digest,
                "audio_sample_count": length,
            },
        )


__all__ = ["ALIGNER_ID", "TimingSheetAdapter", "parse_timing_sheet"]
