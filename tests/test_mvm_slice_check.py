"""Slice verification for song sidecars."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import wave
from pathlib import Path
from typing import Any

import pytest

from animepipe.lipsync.slice_check import check_slice
from animepipe.lipsync.song_sidecar import build_song_sidecar, serialize_song_sidecar
from animepipe.lipsync.stem_check import SliceCheckError


def _wav(path: Path, count: int, value: int = 0) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(48000)
        wav.writeframes(value.to_bytes(2, "little", signed=True) * count)


def _json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def bundle(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "song"
    root.mkdir()
    master = root / "master.wav"
    _wav(master, 4800)
    _wav(root / "vocal.wav", 2000, 10)
    _wav(root / "music.wav", 4900, 20)
    events = [
        {"start_sample": 0, "end_sample": 1000, "rhubarb_shape": "A"},
        {"start_sample": 1000, "end_sample": 2000, "rhubarb_shape": "D"},
        {"start_sample": 2400, "end_sample": 4800, "rhubarb_shape": "X"},
    ]
    tracks = []
    for speaker in ("placeholder_singer_a", "placeholder_singer_b"):
        path = root / f"{speaker}.json"
        _json(
            path,
            {
                "schema_version": 1,
                "track_id": f"track_{speaker}",
                "speaker_id": speaker,
                "mode": "sing",
                "sample_rate_hz": 48000,
                "audio_sha256": _sha(master),
                "audio_sample_count": 4800,
                "aligner_id": "timing_sheet",
                "events": events,
            },
        )
        tracks.append(path)
    _json(
        root / "sheet.json",
        {
            "beat_sheet_id": "sheet_placeholder",
            "beats": [{"beat_id": "b1", "shot_id": "s1"}],
        },
    )
    lyrics = "[Verse]\nla mo\n[Chorus]\nbi te\n"
    doc = build_song_sidecar(
        master,
        license_ref="synthetic_test",
        sidecar_id="song_placeholder",
        stems=[
            {
                "stem_id": "vocal",
                "kind": "vocal",
                "path": root / "vocal.wav",
                "offset_samples": 2400,
            },
            {
                "stem_id": "music",
                "kind": "music",
                "path": root / "music.wav",
                "offset_samples": -100,
            },
        ],
        lyrics=lyrics,
        sections=[
            {
                "section_id": "s1",
                "tag": "[Verse]",
                "start_sample": 0,
                "end_sample": 2400,
            },
            {
                "section_id": "s2",
                "tag": "[Chorus]",
                "start_sample": 2400,
                "end_sample": 4800,
            },
        ],
        lipsync_tracks=tracks,
        beat_sheet=root / "sheet.json",
        beats=[0, 1200, 2400, 3600],
        beats_per_bar=2,
        lines=[
            {
                "speaker_id": "placeholder_singer_a",
                "start_sample": 0,
                "end_sample": 2000,
            },
            {
                "speaker_id": "placeholder_singer_b",
                "start_sample": 2400,
                "end_sample": 4800,
            },
        ],
        cues=[
            {"cue_id": "c1", "kind": "camera", "start_sample": 1000},
            {"cue_id": "c2", "kind": "fx", "start_sample": 2000, "end_sample": 3000},
        ],
    )
    return {"root": root, "doc": doc}


def run(bundle, start=1000, end=2400, **kwargs):
    return check_slice(bundle["doc"], start, end, base_dir=bundle["root"], **kwargs)


def test_slice_returns_half_open_overlapping_data(bundle):
    original = copy.deepcopy(bundle["doc"])
    result = run(bundle)
    assert result["start_sample"] == 1000
    assert result["end_sample"] == 2400
    assert result["sample_count"] == 1400
    assert [s["section_id"] for s in result["sections"]] == ["s1"]
    assert [b["start_sample"] for b in result["beats"]] == [1200]
    assert [l["text"] for l in result["lines"]] == ["la mo"]
    assert [c["cue_id"] for c in result["cues"]] == ["c1", "c2"]
    assert [s["stem_id"] for s in result["stems"]] == ["music"]
    for track in result["lipsync_tracks"]:
        assert track["events"] == [
            {"start_sample": 1000, "end_sample": 2000, "rhubarb_shape": "D"}
        ]
    assert result["beat_sheet"] == bundle["doc"]["beat_sheet"]
    assert bundle["doc"] == original
    assert result == run(bundle)

    crossing = run(bundle, 500, 2500)
    assert [
        (e["start_sample"], e["end_sample"])
        for e in crossing["lipsync_tracks"][0]["events"]
    ] == [
        (0, 1000),
        (1000, 2000),
        (2400, 4800),
    ]
    assert [s["stem_id"] for s in crossing["stems"]] == ["music", "vocal"]


@pytest.mark.parametrize(("start", "end"), [(0, 4800), (0, 1), (4799, 4800)])
def test_slice_boundaries_inside_master(bundle, start, end):
    assert run(bundle, start, end)["sample_count"] == end - start


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (-1, 10),
        (0, 4801),
        (4800, 4801),
        (10, 10),
        (20, 10),
        (0.0, 10),
        (0, 1.5),
        (False, 10),
        (0, None),
    ],
)
def test_out_of_range_or_invalid_slices_stop(bundle, start, end):
    with pytest.raises(SliceCheckError):
        run(bundle, start, end)


@pytest.mark.parametrize(
    ("filename", "message"),
    [
        ("master.wav", "master_audio: hash mismatch"),
        ("vocal.wav", "stem 'vocal': hash mismatch"),
        ("music.wav", "stem 'music': hash mismatch"),
        (
            "placeholder_singer_a.json",
            "lipsync_track 'placeholder_singer_a': hash mismatch",
        ),
        (
            "placeholder_singer_b.json",
            "lipsync_track 'placeholder_singer_b': hash mismatch",
        ),
        ("sheet.json", "beat_sheet: hash mismatch"),
    ],
)
def test_changed_files_are_hash_mismatches(bundle, filename, message):
    path = bundle["root"] / filename
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(SliceCheckError, match=message):
        run(bundle)


@pytest.mark.parametrize(
    "filename", ["master.wav", "vocal.wav", "placeholder_singer_a.json", "sheet.json"]
)
def test_missing_files_stop(bundle, filename):
    (bundle["root"] / filename).unlink()
    with pytest.raises(SliceCheckError, match="cannot read"):
        run(bundle)


def _rewrite_track(bundle, change):
    path = bundle["root"] / "placeholder_singer_a.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    _json(path, data)
    bundle["doc"]["lipsync_tracks"][0]["sha256"] = _sha(path)


@pytest.mark.parametrize(
    ("events", "message"),
    [
        (
            [{"start_sample": 3000, "end_sample": 4801, "rhubarb_shape": "A"}],
            "beyond master",
        ),
        (
            [{"start_sample": 10, "end_sample": 10, "rhubarb_shape": "A"}],
            "greater than",
        ),
        (
            [
                {"start_sample": 0, "end_sample": 1500, "rhubarb_shape": "A"},
                {"start_sample": 1400, "end_sample": 2000, "rhubarb_shape": "B"},
            ],
            "non-overlapping",
        ),
        (
            [
                {"start_sample": 2400, "end_sample": 3000, "rhubarb_shape": "A"},
                {"start_sample": 0, "end_sample": 1000, "rhubarb_shape": "B"},
            ],
            "non-overlapping",
        ),
        (
            [{"start_sample": 0, "end_sample": 1000, "rhubarb_shape": "Z"}],
            "rhubarb_shape",
        ),
        (
            [{"start_sample": 4800, "end_sample": 4900, "rhubarb_shape": "A"}],
            "outside master",
        ),
    ],
)
def test_invalid_track_events_stop(bundle, events, message):
    _rewrite_track(bundle, lambda data: data.update(events=events))
    with pytest.raises(SliceCheckError, match=message):
        run(bundle)


def test_track_metadata_mismatches(bundle):
    _rewrite_track(bundle, lambda data: data.update(audio_sha256="0" * 64))
    with pytest.raises(SliceCheckError, match="audio hash mismatch"):
        run(bundle)


def test_track_speaker_mismatch(bundle):
    _rewrite_track(bundle, lambda data: data.update(speaker_id="placeholder_singer_c"))
    with pytest.raises(SliceCheckError, match="speaker_id mismatch"):
        run(bundle)


def test_speaker_selection_and_external_hashes(bundle):
    a = bundle["doc"]["lipsync_tracks"][0]["sha256"]
    result = run(
        bundle,
        speaker_ids=["placeholder_singer_a"],
        expected_track_hashes={"placeholder_singer_a": a},
    )
    assert [t["speaker_id"] for t in result["lipsync_tracks"]] == [
        "placeholder_singer_a"
    ]
    with pytest.raises(SliceCheckError, match="hash mismatch"):
        run(bundle, expected_track_hashes={"placeholder_singer_a": "0" * 64})
    with pytest.raises(SliceCheckError, match="no LipSyncTrack"):
        run(bundle, speaker_ids=["placeholder_singer_c"])
    with pytest.raises(SliceCheckError, match="no LipSyncTrack"):
        run(bundle, expected_track_hashes={"placeholder_singer_c": a})


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda d: d["master_audio"].update(sample_count=4799),
            "sample_count mismatch",
        ),
        (lambda d: d["master_audio"].update(channels=2), "channels mismatch"),
        (lambda d: d["stems"][1].update(sample_count=1999), "length mismatch"),
        (lambda d: d["stems"][1].update(offset_samples=3000), "beyond master"),
        (lambda d: d["sections"][1].update(end_sample=4801), "beyond master"),
        (lambda d: d["beats"][0].update(start_sample=4800), "outside master"),
        (
            lambda d: d["beat_sheet"].update(beat_sheet_id="other"),
            "beat_sheet_id mismatch",
        ),
        (lambda d: d["beat_sheet"].pop("path"), "path is missing"),
        (
            lambda d: d["master_audio"].update(
                path="https://example.invalid/master.wav"
            ),
            "local portable",
        ),
        (lambda d: d.update(schema_version=1.0), "expected an integer"),
    ],
)
def test_inconsistent_sidecar_stops(bundle, mutate, message):
    # Stems are sorted by id: music, vocal.
    assert [s["stem_id"] for s in bundle["doc"]["stems"]] == ["music", "vocal"]
    mutate(bundle["doc"])
    with pytest.raises(SliceCheckError, match=message):
        run(bundle)


def test_saved_sidecar_is_portable(bundle, tmp_path, monkeypatch):
    root = bundle["root"]
    (root / "sidecar.json").write_text(
        serialize_song_sidecar(bundle["doc"]), encoding="utf-8"
    )
    expected = run(bundle)
    moved = tmp_path / "moved"
    shutil.move(str(root), str(moved))
    monkeypatch.chdir(tmp_path)
    assert check_slice(moved / "sidecar.json", 1000, 2400) == expected
    with pytest.raises(SliceCheckError, match="base_dir"):
        check_slice(bundle["doc"], 0, 10)


def test_minimal_sidecar_uses_actual_master_length(bundle):
    root = bundle["root"]
    doc = {
        "schema_version": 1,
        "sidecar_id": "minimal",
        "master_audio": {
            "path": "master.wav",
            "sha256": _sha(root / "master.wav"),
            "sample_rate_hz": 48000,
            "license_ref": "synthetic_test",
        },
    }
    assert check_slice(doc, 0, 4800, base_dir=root)["lipsync_tracks"] == []
    with pytest.raises(SliceCheckError, match="out of range"):
        check_slice(doc, 0, 4801, base_dir=root)


def test_story_clip_hash_is_checked(bundle):
    clip = bundle["root"] / "clip.bin"
    clip.write_bytes(b"synthetic clip")
    bundle["doc"]["story_clips"] = [
        {"clip_id": "clip1", "path": "clip.bin", "sha256": _sha(clip)}
    ]
    run(bundle)
    clip.write_bytes(b"changed clip")
    with pytest.raises(SliceCheckError, match="story_clip 'clip1': hash mismatch"):
        run(bundle)
