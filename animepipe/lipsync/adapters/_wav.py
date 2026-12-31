"""Shared offline PCM WAV and TimingRequest helpers for file-based adapters."""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Any

from animepipe.lipsync import _json_io as j
from animepipe.lipsync.adapters.base import SAMPLE_RATE_HZ, TimingRequest
from animepipe.lipsync.track import LipSyncTrackError, resample_count, sha256_file

_VALID_SAMPLE_WIDTHS = (1, 2, 3, 4)
_READ_CHUNK_FRAMES = 65536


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
    """Return (sha256, sample_rate_hz, frames) of a non-truncated PCM WAV file."""
    source = Path(path)
    digest = sha256_file(source)
    try:
        with wave.open(str(source), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.getnframes()
            channels = handle.getnchannels()
            sampwidth = handle.getsampwidth()
            if rate < 1:
                raise LipSyncTrackError(
                    f"{source.name}: invalid WAV sample rate {rate}"
                )
            if channels < 1:
                raise LipSyncTrackError(
                    f"{source.name}: invalid WAV channel count {channels}"
                )
            if sampwidth not in _VALID_SAMPLE_WIDTHS:
                raise LipSyncTrackError(
                    f"{source.name}: unsupported WAV sample width {sampwidth}"
                )
            frame_bytes = channels * sampwidth
            remaining = frames
            actual_bytes = 0
            while remaining > 0:
                to_read = min(remaining, _READ_CHUNK_FRAMES)
                chunk = handle.readframes(to_read)
                if not chunk:
                    break
                actual_bytes += len(chunk)
                remaining -= to_read
            expected_bytes = frames * frame_bytes
            if actual_bytes != expected_bytes:
                raise LipSyncTrackError(
                    f"{source.name}: WAV audio is truncated "
                    f"(expected {expected_bytes} PCM bytes, read {actual_bytes})"
                )
            return digest, rate, frames
    except LipSyncTrackError:
        raise
    except (wave.Error, EOFError, OSError) as exc:
        raise LipSyncTrackError(f"{source.name}: cannot read WAV audio: {exc}") from exc


def audio_length_48k_path(path: str | Path) -> tuple[str, int]:
    """Return (sha256, length at 48 kHz) of a PCM WAV file."""
    source = Path(path)
    digest, rate, frames = read_audio(source)
    if frames < 1:
        raise LipSyncTrackError(f"{source.name}: audio is empty")
    length = frames if rate == SAMPLE_RATE_HZ else resample_count(frames, rate)
    return digest, length


def audio_length_48k(request: TimingRequest) -> tuple[str, int]:
    """Verify the request's audio hash and return (sha256, length at 48 kHz)."""
    digest, length = audio_length_48k_path(request.audio_path)
    if digest != request.audio_sha256:
        raise LipSyncTrackError(
            f"{Path(request.audio_path).name}: audio sha256 {digest} does not match "
            f"the request's audio_sha256 {request.audio_sha256}"
        )
    return digest, length


def read_source_json(path: str | Path) -> Any:
    try:
        return j.read_json(path)
    except j.LipsyncDataError as exc:
        raise LipSyncTrackError(str(exc)) from exc
