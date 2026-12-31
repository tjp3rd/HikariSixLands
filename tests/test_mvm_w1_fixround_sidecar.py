"""Regression tests for W1-G fix round Commit 3 (stem_check and song_sidecar)."""

from __future__ import annotations

import json
import os
import struct
import wave
from pathlib import Path

import pytest

from animepipe.lipsync import song_sidecar, stem_check
from animepipe.lipsync.song_sidecar import SongSidecarError, load_song_sidecar


def _minimal_sidecar(**overrides) -> dict:
    doc = {
        "schema_version": 1,
        "sidecar_id": "song_placeholder_01",
        "master_audio": {
            "path": "master.wav",
            "sha256": "a" * 64,
            "sample_rate_hz": 48000,
            "channels": 2,
            "license_ref": "CC0-1.0",
        },
    }
    doc.update(overrides)
    return doc


def _write_wav(path: Path, *, frames: int = 100, channels: int = 2, sampwidth: int = 2) -> Path:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(sampwidth)
        handle.setframerate(48000)
        handle.writeframes(b"\x00" * (frames * channels * sampwidth))
    return path


def test_resolve_path_rejects_absolute_dotdot_and_symlinked_subdir(tmp_path: Path):
    base = tmp_path / "song"
    base.mkdir()
    with pytest.raises(SongSidecarError, match="absolute paths"):
        stem_check.resolve_path("/etc/passwd", base)
    with pytest.raises(SongSidecarError, match="parent traversal"):
        stem_check.resolve_path("../secret.wav", base)
    if os.name == "posix":
        outside = tmp_path / "outside"
        outside.mkdir()
        (base / "stems").symlink_to(outside)
        with pytest.raises(SongSidecarError, match="symbolic link"):
            stem_check.resolve_path("stems/vocals.wav", base)


def test_inspect_wav_rejects_partial_trailing_frame_invalid_width_and_oversize(tmp_path: Path, monkeypatch):
    wav = _write_wav(tmp_path / "partial.wav", frames=10, channels=2, sampwidth=2)
    raw = bytearray(wav.read_bytes())
    idx = raw.index(b"data")
    old_data_size = struct.unpack_from("<I", raw, idx + 4)[0]
    struct.pack_into("<I", raw, idx + 4, old_data_size + 2)
    raw.extend(b"\x00\x00")
    struct.pack_into("<I", raw, 4, len(raw) - 8)
    wav.write_bytes(bytes(raw))
    with pytest.raises(SongSidecarError, match="partial trailing sample frame"):
        stem_check.inspect_wav(wav)

    good = _write_wav(tmp_path / "good.wav", frames=100, channels=1, sampwidth=2)
    monkeypatch.setattr(stem_check, "MAX_WAV_BYTES", 64)
    with pytest.raises(SongSidecarError, match="limit"):
        stem_check.inspect_wav(good)

    monkeypatch.setattr(stem_check, "MAX_WAV_BYTES", 1024 * 1024)
    bad_w = _write_wav(tmp_path / "bad_width.wav", frames=10, channels=1, sampwidth=2)
    raw_w = bytearray(bad_w.read_bytes())
    struct.pack_into("<H", raw_w, 34, 40)
    bad_w.write_bytes(bytes(raw_w))
    with pytest.raises(SongSidecarError, match="sample width"):
        stem_check.inspect_wav(bad_w)


def test_load_song_sidecar_validates_semantically_without_sample_count(tmp_path: Path):
    bad_lic = _minimal_sidecar()
    bad_lic["master_audio"]["license_ref"] = "   "
    p1 = tmp_path / "bad_lic.json"
    p1.write_text(json.dumps(bad_lic), encoding="utf-8")
    with pytest.raises(SongSidecarError, match="license_ref"):
        load_song_sidecar(p1)

    bad_beats = _minimal_sidecar(
        beats=[{"start_sample": 0, "bar_index": 0, "beat_in_bar": 2, "downbeat": True}]
    )
    p2 = tmp_path / "bad_beats.json"
    p2.write_text(json.dumps(bad_beats), encoding="utf-8")
    with pytest.raises(SongSidecarError, match="contradict"):
        load_song_sidecar(p2)

    bad_speaker = _minimal_sidecar(
        sections=[{
            "section_id": "sec_1",
            "start_sample": 0,
            "end_sample": 48000,
            "speaker_ids": ["lead_a"],
        }],
        lines=[{
            "line_id": "line_001",
            "section_id": "sec_1",
            "speaker_id": "lead_b",
            "start_sample": 0,
            "end_sample": 24000,
            "text": "hello",
        }],
    )
    p3 = tmp_path / "bad_speaker.json"
    p3.write_text(json.dumps(bad_speaker), encoding="utf-8")
    with pytest.raises(SongSidecarError, match="not listed in section"):
        load_song_sidecar(p3)


def test_section_for_raises_typed_song_sidecar_error():
    with pytest.raises(SongSidecarError, match="start_sample"):
        song_sidecar._section_for([{"section_id": "s1", "start_sample": "bad", "end_sample": 100}], 0, 10)
