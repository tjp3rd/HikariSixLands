"""LipSyncTrack reader/writer, sample clock and phoneme mapping (W1-A)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from animepipe.lipsync.pronunciation import ARPABET
from animepipe.lipsync.track import (
    ARPABET_TO_RHUBARB,
    SHAPES,
    LipSyncTrackError,
    build_lipsync_track,
    frame_to_sample,
    load_lipsync_track,
    parse_lipsync_track,
    phoneme_to_rhubarb,
    resample_count,
    sample_to_frame,
    seconds_to_sample,
    write_lipsync_track,
)
from animepipe.puppet_2d.lip_sync import RHUBARB_VISEMES

SHA = "a" * 64
VISEMES = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "animepipe"
        / "performance"
        / "data"
        / "visemes_and_sync.json"
    ).read_text(encoding="utf-8")
)["rhubarb_visemes"]


def doc(**changes):
    base = {
        "schema_version": 1,
        "track_id": "track_a",
        "speaker_id": "placeholder_singer_a",
        "mode": "sing",
        "sample_rate_hz": 48000,
        "audio_sha256": SHA,
        "audio_sample_count": 48000,
        "aligner_id": "timing_sheet",
        "language": "en",
        "events": [
            {"start_sample": 0, "end_sample": 1000, "rhubarb_shape": "X", "rest": True},
            {"start_sample": 1000, "end_sample": 5000, "rhubarb_shape": "D"},
            {"start_sample": 6000, "end_sample": 48000, "rhubarb_shape": "B"},
        ],
    }
    base.update(changes)
    return base


def test_round_trip_is_byte_identical(tmp_path):
    track = parse_lipsync_track(doc())
    first = tmp_path / "a.json"
    second = tmp_path / "b.json"
    h1 = write_lipsync_track(track, first)
    h2 = write_lipsync_track(load_lipsync_track(first), second)
    assert h1 == h2
    assert first.read_bytes() == second.read_bytes()
    assert load_lipsync_track(first) == track


def test_build_matches_parse():
    fields = doc()
    fields.pop("schema_version")
    fields.pop("sample_rate_hz")
    assert build_lipsync_track(**fields).to_dict() == parse_lipsync_track(doc()).to_dict()


def test_dialogue_track_needs_no_sidecar():
    track = parse_lipsync_track(doc(mode="dialogue"))
    assert track.mode == "dialogue"


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": 2},
        {"schema_version": 1.0},
        {"sample_rate_hz": 44100},
        {"mode": "speech"},
        {"track_id": "bad id"},
        {"speaker_id": "placeholder_singer_a\n"},
        {"audio_sha256": "A" * 64},
        {"extra": 1},
        {"events": [{"start_sample": 0, "end_sample": 5, "rhubarb_shape": "Z"}]},
        {"events": [{"start_sample": 0, "end_sample": 5, "rhubarb_shape": "A", "start_s": 0}]},
    ],
)
def test_schema_violations_rejected(changes):
    with pytest.raises(LipSyncTrackError):
        parse_lipsync_track(doc(**changes))


@pytest.mark.parametrize(
    "events",
    [
        [{"start_sample": 10, "end_sample": 10, "rhubarb_shape": "A"}],
        [{"start_sample": 10, "end_sample": 5, "rhubarb_shape": "A"}],
        [
            {"start_sample": 0, "end_sample": 100, "rhubarb_shape": "A"},
            {"start_sample": 50, "end_sample": 150, "rhubarb_shape": "B"},
        ],
        [
            {"start_sample": 200, "end_sample": 300, "rhubarb_shape": "A"},
            {"start_sample": 0, "end_sample": 100, "rhubarb_shape": "B"},
        ],
        [{"start_sample": 0, "end_sample": 48001, "rhubarb_shape": "A"}],
    ],
)
def test_semantic_violations_rejected(events):
    with pytest.raises(LipSyncTrackError):
        parse_lipsync_track(doc(events=events))


def test_touching_events_are_allowed():
    events = [
        {"start_sample": 0, "end_sample": 100, "rhubarb_shape": "A"},
        {"start_sample": 100, "end_sample": 200, "rhubarb_shape": "B"},
    ]
    assert len(parse_lipsync_track(doc(events=events)).events) == 2


def test_measured_audio_length_is_enforced():
    data = doc()
    del data["audio_sample_count"]
    parse_lipsync_track(data, audio_sample_count=48000)
    with pytest.raises(LipSyncTrackError, match="past the end"):
        parse_lipsync_track(data, audio_sample_count=47000)
    with pytest.raises(LipSyncTrackError, match="does not match"):
        parse_lipsync_track(doc(), audio_sample_count=47000)


def test_reader_refuses_symlink(tmp_path):
    real = tmp_path / "t.json"
    write_lipsync_track(parse_lipsync_track(doc()), real)
    link = tmp_path / "l.json"
    link.symlink_to(real)
    with pytest.raises(LipSyncTrackError):
        load_lipsync_track(link)


def test_seconds_to_sample_is_exact():
    assert seconds_to_sample(0) == 0
    assert seconds_to_sample(0.1) == 4800
    assert seconds_to_sample(1.5) == 72000
    assert seconds_to_sample(2.5) == 120000
    for bad in (-0.1, float("nan"), float("inf"), True, "1"):
        with pytest.raises(LipSyncTrackError):
            seconds_to_sample(bad)


def test_frame_helpers_round_trip_at_24fps():
    assert sample_to_frame(2000, 24) == 1
    assert sample_to_frame(1000, 24) == 0  # tie to even
    assert sample_to_frame(3000, 24) == 2  # tie to even
    assert frame_to_sample(24, 24) == 48000
    assert frame_to_sample(1, 24) == 2000
    with pytest.raises(LipSyncTrackError):
        sample_to_frame(0, 0)


def test_resample_count():
    assert resample_count(44100, 44100) == 48000
    assert resample_count(48000, 48000) == 48000


def test_shape_vocabulary_matches_existing_reader():
    assert tuple(SHAPES) == tuple(RHUBARB_VISEMES)


def test_every_arpabet_phoneme_maps_to_a_shape():
    for phone in ARPABET:
        assert phoneme_to_rhubarb(phone) in SHAPES
    assert set(ARPABET) <= set(ARPABET_TO_RHUBARB)


def test_mapping_follows_viseme_examples():
    expected = {
        "P": "A", "B": "A", "M": "A", "K": "B", "S": "B", "T": "B",
        "EE": "B", "EH": "C", "AE": "C", "AA": "D", "AO": "E", "ER": "E",
        "UW": "F", "OW": "F", "W": "F", "F": "G", "V": "G", "L": "H",
        "SIL": "X", "PAUSE": "X",
    }
    for shape, info in VISEMES.items():
        for example in info["example_phonemes"]:
            assert expected[example] == shape
            assert phoneme_to_rhubarb(example) == shape


def test_stress_digits_and_case_are_ignored():
    assert phoneme_to_rhubarb("AA1") == "D"
    assert phoneme_to_rhubarb(" iy0 ") == "B"


def test_unknown_phoneme_rejected():
    for bad in ("qq", "", None, 3):
        with pytest.raises(LipSyncTrackError):
            phoneme_to_rhubarb(bad)
