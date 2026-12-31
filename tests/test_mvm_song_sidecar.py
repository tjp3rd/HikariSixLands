"""Song sidecar builder and stem checks."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import wave
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from animepipe.contract.validation_gate import load_schema
from animepipe.lipsync.pronunciation import LyricSegment, LyricSegments
from animepipe.lipsync.song_sidecar import (
    build_song_sidecar,
    load_song_sidecar,
    parse_lyric_sheet,
    serialize_song_sidecar,
    synthetic_beats,
)
from animepipe.lipsync.stem_check import (
    SongSidecarError,
    StemCheckError,
    check_stems,
    inspect_wav,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/synthetic_song"


def write_wav(
    path: Path,
    count: int = 96000,
    *,
    rate: int = 48000,
    channels: int = 1,
    value: int = 0,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(value.to_bytes(2, "little", signed=True) * count * channels)
    return path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def write_track(
    path: Path,
    master: Path,
    speaker: str = "placeholder_singer_a",
    **changes: Any,
) -> Path:
    data = {
        "schema_version": 1,
        "track_id": f"track_{speaker}",
        "speaker_id": speaker,
        "mode": "sing",
        "sample_rate_hz": 48000,
        "audio_sha256": sha(master),
        "aligner_id": "timing_sheet",
        "events": [
            {"start_sample": 0, "end_sample": 12000, "rhubarb_shape": "A"},
            {"start_sample": 12000, "end_sample": 24000, "rhubarb_shape": "D"},
            {"start_sample": 48000, "end_sample": 60000, "rhubarb_shape": "X"},
        ],
    }
    data.update(changes)
    return write_json(path, data)


@pytest.fixture
def song(tmp_path: Path) -> dict[str, Any]:
    master = write_wav(tmp_path / "audio" / "master.wav")
    stem = write_wav(tmp_path / "audio" / "vocal.wav", value=100)
    lyrics = tmp_path / "lyrics.txt"
    lyrics.write_text(
        "[Verse]\nla mo bi\n\n[Chorus]\noo te\n\n[Chorus]\nmm la\n",
        encoding="utf-8",
    )
    sections = write_json(
        tmp_path / "sections.json",
        {
            "schema_version": "1.0",
            "song_id": "song_placeholder",
            "sample_rate_hz": 48000,
            "total_samples": 96000,
            "interval": "half_open",
            "sections": [
                {
                    "section_id": "s1",
                    "tag": "[Verse]",
                    "start_sample": 0,
                    "end_sample": 48000,
                },
                {
                    "section_id": "s2",
                    "tag": "[Chorus]",
                    "start_sample": 48000,
                    "end_sample": 72000,
                },
                {
                    "section_id": "s3",
                    "tag": "[Chorus]",
                    "start_sample": 72000,
                    "end_sample": 96000,
                },
            ],
        },
    )
    track_a = write_track(tmp_path / "a.json", master)
    track_b = write_track(
        tmp_path / "b.json", master, "placeholder_singer_b", mode="dialogue"
    )
    sheet = write_json(
        tmp_path / "beatsheet.json",
        {
            "beat_sheet_id": "sheet_placeholder",
            "beats": [{"beat_id": "b1", "shot_id": "shot1", "section_id": "s1"}],
        },
    )
    return {
        "root": tmp_path,
        "master": master,
        "stem": stem,
        "lyrics": lyrics,
        "sections": sections,
        "a": track_a,
        "b": track_b,
        "sheet": sheet,
    }


def build(song: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"license_ref": "synthetic_test", "base_dir": song["root"]}
    args.update(kwargs)
    return build_song_sidecar(song["master"], **args)


def full(song: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "stems": [
            {
                "stem_id": "vocal",
                "kind": "vocal",
                "path": song["stem"],
                "speaker_id": "placeholder_singer_a",
                "license_ref": "synthetic_test",
            }
        ],
        "lyrics": song["lyrics"],
        "sections": song["sections"],
        "lipsync_tracks": [song["b"], song["a"]],
        "beat_sheet": song["sheet"],
        "bpm": 120,
    }
    args.update(kwargs)
    return build(song, **args)


def assert_valid(doc: dict[str, Any]) -> None:
    Draft202012Validator(load_schema("song_sidecar")).validate(doc)
    assert type(doc["schema_version"]) is int and doc["schema_version"] == 1


def test_minimal_sidecar(song):
    doc = build_song_sidecar(song["master"], license_ref="synthetic_test")
    assert_valid(doc)
    assert doc == {
        "schema_version": 1,
        "sidecar_id": "master",
        "master_audio": {
            "path": "master.wav",
            "sha256": sha(song["master"]),
            "sample_rate_hz": 48000,
            "sample_count": 96000,
            "channels": 1,
            "license_ref": "synthetic_test",
        },
    }


def test_full_sidecar_stores_file_hashes_and_relative_paths(song, monkeypatch):
    before = sorted(p.relative_to(song["root"]) for p in song["root"].rglob("*"))
    doc = full(song, lufs_target=-14, true_peak_target_dbtp=-1.5)
    assert_valid(doc)
    assert doc["master_audio"]["path"] == "audio/master.wav"
    assert [t["speaker_id"] for t in doc["lipsync_tracks"]] == [
        "placeholder_singer_a",
        "placeholder_singer_b",
    ]
    assert doc["lipsync_tracks"][0] == {
        "speaker_id": "placeholder_singer_a",
        "track_id": "track_placeholder_singer_a",
        "mode": "sing",
        "path": "a.json",
        "sha256": sha(song["a"]),
    }
    assert doc["lipsync_tracks"][1]["sha256"] == sha(song["b"])
    assert doc["lipsync_tracks"][1]["mode"] == "dialogue"
    assert doc["beat_sheet"] == {
        "path": "beatsheet.json",
        "sha256": sha(song["sheet"]),
        "beat_sheet_id": "sheet_placeholder",
    }
    assert doc["stems"][0]["sha256"] == sha(song["stem"])
    assert doc["stems"][0]["offset_samples"] == 0
    assert doc["stems"][0]["sample_rate_hz"] == 48000
    assert [s["label"] for s in doc["sections"]] == ["Verse", "Chorus", "Chorus"]
    assert all("tag" not in s for s in doc["sections"])
    assert str(song["root"]) not in serialize_song_sidecar(doc)
    after = sorted(p.relative_to(song["root"]) for p in song["root"].rglob("*"))
    assert before == after

    other = song["root"] / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    with pytest.raises(SongSidecarError, match="parent traversal"):
        full(song, base_dir=other)
    saved = song["root"] / "sidecar.json"
    saved.write_text(serialize_song_sidecar(doc), encoding="utf-8")
    assert load_song_sidecar(saved) == doc


def test_output_is_deterministic_and_sorted(song):
    stems = [
        {"stem_id": "z_music", "kind": "music", "path": song["stem"]},
        {"stem_id": "a_vocal", "kind": "vocal", "path": song["stem"]},
    ]
    original = copy.deepcopy(stems)
    one = full(song, stems=stems)
    two = full(song, stems=list(reversed(stems)), lipsync_tracks=[song["a"], song["b"]])
    assert serialize_song_sidecar(one) == serialize_song_sidecar(two)
    assert stems == original

    def check(value):
        if isinstance(value, dict):
            assert list(value) == sorted(value)
            for child in value.values():
                check(child)
        elif isinstance(value, list):
            for child in value:
                check(child)

    check(one)
    text = serialize_song_sidecar(one)
    assert text.endswith("\n")
    assert (
        text
        == json.dumps(json.loads(text), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n"
    )


def test_hash_tracks_exact_file_bytes(song):
    first = full(song)
    song["a"].write_bytes(song["a"].read_bytes() + b"\n")
    song["sheet"].write_bytes(song["sheet"].read_bytes() + b" ")
    second = full(song)
    assert first["lipsync_tracks"][0]["sha256"] != second["lipsync_tracks"][0]["sha256"]
    assert first["beat_sheet"]["sha256"] != second["beat_sheet"]["sha256"]
    assert second["lipsync_tracks"][0]["sha256"] == sha(song["a"])


def test_synthetic_fixture_song(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "_mvm_sidecar_synthetic_song", ROOT / "tests/fixtures/make_synthetic_song.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = tmp_path / "generated"
    module.generate(output)
    sections = json.loads((FIXTURES / "sections.json").read_text(encoding="utf-8"))
    timing = json.loads((FIXTURES / "timing_sheet.json").read_text(encoding="utf-8"))
    master = output / "master.wav"
    track = write_track(
        output / "track.json", master, audio_sample_count=sections["total_samples"]
    )

    grouped: dict[str, list[dict[str, Any]]] = {}
    for syllable in timing["syllables"]:
        grouped.setdefault(syllable["line_id"], []).append(syllable)
    lines = [
        {
            "line_id": line_id,
            "speaker_id": items[0]["speaker_id"],
            "start_sample": items[0]["start_sample"],
            "end_sample": items[-1]["end_sample"],
        }
        for line_id, items in grouped.items()
    ]
    common = dict(
        license_ref="synthetic_test",
        stems=[
            {
                "stem_id": "vocal",
                "kind": "vocal",
                "path": output / "vocal_stem.wav",
                "speaker_id": "placeholder_singer_a",
            }
        ],
        lyrics=FIXTURES / "lyrics.txt",
        sections=FIXTURES / "sections.json",
        lipsync_tracks=[track],
        lines=lines,
        require_full_length_stems=True,
    )
    supplied = build_song_sidecar(master, beats=sections["beat_samples"], **common)
    synthetic = build_song_sidecar(master, bpm=sections["bpm"], **common)
    fallback = build_song_sidecar(master, **common)
    assert_valid(supplied)
    assert supplied == synthetic == fallback
    assert supplied["sidecar_id"] == "synthetic_song_a"
    assert [s["section_id"] for s in supplied["sections"]] == [
        s["section_id"] for s in sections["sections"]
    ]
    assert [s.get("speaker_ids") for s in supplied["sections"]] == [
        None,
        ["placeholder_singer_a"],
        None,
        ["placeholder_singer_a"],
        None,
    ]
    assert [line["text"] for line in supplied["lines"]] == [
        "la mo bi oo",
        "mm la bb te pp fi ll",
        "oo",
        "la bi mo mm te pp fi bb",
        "mo la bi ll oo",
    ]
    assert len(supplied["beats"]) == 48
    assert len(supplied["bars"]) == 12
    assert supplied["bars"][1] == {"bar_index": 1, "start_sample": 96000}


@pytest.mark.parametrize("license_ref", [None, "", "   ", 3])
def test_master_requires_license(song, license_ref):
    with pytest.raises(SongSidecarError, match="license_ref"):
        build_song_sidecar(song["master"], license_ref=license_ref)


@pytest.mark.parametrize("rate", [44100, 16000, 96000])
def test_master_and_stems_must_be_48000(song, rate):
    other = write_wav(song["root"] / "other.wav", 1000, rate=rate)
    with pytest.raises(SongSidecarError, match=f"{rate} Hz, expected 48000 Hz"):
        build_song_sidecar(other, license_ref="synthetic_test")
    with pytest.raises(StemCheckError, match=f"{rate} Hz, expected 48000 Hz"):
        build(song, stems=[{"stem_id": "bad", "kind": "music", "path": other}])


def test_stereo_counts_samples_per_channel(song):
    stereo = write_wav(song["root"] / "stereo.wav", 1234, channels=2)
    doc = build_song_sidecar(stereo, license_ref="synthetic_test")
    assert doc["master_audio"]["sample_count"] == 1234
    assert doc["master_audio"]["channels"] == 2


def test_bad_audio_files(song):
    root = song["root"]
    empty = write_wav(root / "empty.wav", 0)
    multichannel = write_wav(root / "multi.wav", 10, channels=3)
    truncated = root / "truncated.wav"
    truncated.write_bytes(song["master"].read_bytes()[:-3])
    garbage = root / "garbage.wav"
    garbage.write_bytes(b"not a wav")
    mp3 = root / "audio.mp3"
    mp3.write_bytes(b"not a wav")
    for path, message in (
        (empty, "no samples"),
        (multichannel, "channels"),
        (truncated, "truncated"),
        (garbage, "cannot read WAV"),
        (mp3, r"\.wav"),
        (root / "missing.wav", "cannot read"),
        (str(root / "bad\x00.wav"), "NUL"),
    ):
        with pytest.raises(SongSidecarError, match=message):
            build_song_sidecar(path, license_ref="synthetic_test")


def test_special_files_are_rejected(song):
    link = song["root"] / "link.json"
    link.symlink_to(song["a"])
    with pytest.raises(SongSidecarError, match="regular file"):
        build(song, lipsync_tracks=[link])
    wav_link = song["root"] / "link.wav"
    wav_link.symlink_to(song["master"])
    with pytest.raises(SongSidecarError, match="regular file"):
        inspect_wav(wav_link)
    if hasattr(os, "mkfifo"):
        fifo = song["root"] / "fifo.json"
        os.mkfifo(fifo)
        with pytest.raises(SongSidecarError, match="regular file"):
            build(song, beat_sheet=fifo)


@pytest.mark.parametrize(
    ("offset", "count"),
    [(0, 96000), (1000, 2000), (95000, 1000), (-128, 96128), (-128, 1000), (-10, 11)],
)
def test_consistent_signed_stem_offsets(song, offset, count):
    path = write_wav(song["root"] / "partial.wav", count)
    doc = build(
        song,
        stems=[
            {
                "stem_id": "partial",
                "kind": "dialogue",
                "path": path,
                "offset_samples": offset,
            }
        ],
    )
    assert_valid(doc)
    assert doc["stems"][0]["offset_samples"] == offset
    assert doc["stems"][0]["sample_count"] == count


@pytest.mark.parametrize(
    ("offset", "count", "extra", "message"),
    [
        (0, 96001, {}, "beyond master length"),
        (1, 96000, {}, "beyond master length"),
        (95000, 1001, {}, "beyond master length"),
        (-128, 96129, {}, "beyond master length"),
        (96000, 10, {}, "beyond master length"),
        (-10, 10, {}, "does not overlap"),
        (-100, 10, {}, "does not overlap"),
        (0, 96000, {"sample_count": 95999}, "length mismatch"),
        (0, 96000, {"sample_rate_hz": 44100}, "sample rate mismatch"),
        (0, 96000, {"sha256": "0" * 64}, "hash mismatch"),
        (-5, 100, {"expected_offset_samples": 5}, "offset mismatch"),
        (0.5, 100, {}, "integer"),
        (True, 100, {}, "integer"),
    ],
)
def test_stem_mismatch_stops(song, offset, count, extra, message):
    path = write_wav(song["root"] / "partial.wav", count)
    stem = {
        "stem_id": "broken",
        "kind": "music",
        "path": path,
        "offset_samples": offset,
        **extra,
    }
    with pytest.raises(StemCheckError, match=message) as exc:
        build(song, stems=[stem])
    assert "broken" in str(exc.value)


def test_full_length_stems_and_duplicate_stems(song):
    short = write_wav(song["root"] / "short.wav", 95999)
    stem = {"stem_id": "short", "kind": "music", "path": short}
    with pytest.raises(StemCheckError, match="full-length"):
        build(song, stems=[stem], require_full_length_stems=True)
    preroll = write_wav(song["root"] / "preroll.wav", 96128)
    result = check_stems(
        song["master"],
        [{"stem_id": "pre", "kind": "music", "path": preroll, "offset_samples": -128}],
        require_full_length=True,
    )
    assert result[0]["sample_count"] == 96128
    with pytest.raises(StemCheckError, match="duplicate stem_id"):
        build(song, stems=[stem, dict(stem)])


def test_supplied_and_synthetic_beats(song):
    doc = build(song, beats=[100, 24100, 48100, 72100], beats_per_bar=3)
    assert doc["beats"] == [
        {"start_sample": 100, "bar_index": 0, "beat_in_bar": 1, "downbeat": True},
        {"start_sample": 24100, "bar_index": 0, "beat_in_bar": 2, "downbeat": False},
        {"start_sample": 48100, "bar_index": 0, "beat_in_bar": 3, "downbeat": False},
        {"start_sample": 72100, "bar_index": 1, "beat_in_bar": 1, "downbeat": True},
    ]
    assert doc["bars"] == [
        {"bar_index": 0, "start_sample": 100},
        {"bar_index": 1, "start_sample": 72100},
    ]
    explicit = [
        {"start_sample": 0, "bar_index": 0, "beat_in_bar": 4, "downbeat": False},
        {"start_sample": 12000, "bar_index": 1, "beat_in_bar": 1},
    ]
    doc = build(song, beats=explicit)
    assert doc["beats"] == explicit
    assert doc["bars"] == [{"bar_index": 1, "start_sample": 12000}]

    doc = build(song, bpm=90, beat_start_sample=1000)
    assert [b["start_sample"] for b in doc["beats"]] == [1000, 33000, 65000]
    assert synthetic_beats(120, 48000) == [0, 24000]
    fractional = synthetic_beats(137.5, 96000)
    assert fractional[1] == round(48000 * 60 / 137.5)
    assert build(song, beats=[])["beats"] == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"beats": [0, 0]},
        {"beats": [10, 5]},
        {"beats": [-1]},
        {"beats": [96000]},
        {"beats": [1.5]},
        {"beats": [True]},
        {"beats": [{"start_sample": 0, "beat_in_bar": 2, "downbeat": True}]},
        {"beats": [0], "bpm": 120},
        {"bpm": 0},
        {"bpm": -1},
        {"bpm": float("nan")},
        {"bpm": float("inf")},
        {"bpm": True},
        {"bpm": 10**9},
        {"bpm": 120, "beats_per_bar": 0},
        {"beats": [0], "beat_start_sample": 1},
    ],
)
def test_invalid_beats(song, kwargs):
    with pytest.raises(SongSidecarError):
        build(song, **kwargs)


@pytest.mark.parametrize(
    ("lyrics", "message"),
    [
        ("la mo\n[Verse]", "before the first"),
        ("[Verse\nla", "malformed"),
        ("[Verse]]\nla", "malformed"),
        ("", "no section tags"),
        ("[Verse]\nla", "1 section tags"),
        ("[Intro]\n[Chorus]\n[Chorus]", "does not match section tag"),
    ],
)
def test_invalid_lyrics(song, lyrics, message):
    with pytest.raises(SongSidecarError, match=message):
        build(song, lyrics=lyrics, sections=song["sections"])


def test_lyric_parsing_and_missing_sections(song):
    blocks = parse_lyric_sheet("[Verse]\r\nla mo\r\n\r\n[Verse]\r\n")
    assert [(b.tag, b.lines) for b in blocks] == [
        ("[Verse]", ("la mo",)),
        ("[Verse]", ()),
    ]
    with pytest.raises(SongSidecarError, match="requires a sections"):
        build(song, lyrics=song["lyrics"])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"sample_rate_hz": 44100}, "sample_rate_hz"),
        ({"total_samples": 1}, "total_samples"),
        ({"interval": "closed"}, "interval"),
        ({"unknown": 1}, "unknown field"),
    ],
)
def test_invalid_sections_metadata(song, change, message):
    data = json.loads(song["sections"].read_text())
    data.update(change)
    with pytest.raises(SongSidecarError, match=message):
        build(song, sections=data)


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({1: {"start_sample": 47999}}, "non-overlapping"),
        ({2: {"end_sample": 96001}}, "beyond master"),
        ({0: {"end_sample": 0}}, "schema"),
        ({0: {"start_sample": 1, "end_sample": 1}}, "greater than"),
        ({1: {"section_id": "s1"}}, "duplicate section_id"),
        ({0: {"start_sample": 0.0}}, "expected an integer"),
    ],
)
def test_invalid_section_ranges(song, updates, message):
    data = json.loads(song["sections"].read_text())["sections"]
    for i, change in updates.items():
        data[i].update(change)
    with pytest.raises(SongSidecarError, match=message):
        build(song, sections=data)


def _lines():
    return [
        {"speaker_id": "placeholder_singer_a", "start_sample": 100, "end_sample": 1000},
        {
            "speaker_id": "placeholder_singer_b",
            "start_sample": 48000,
            "end_sample": 50000,
        },
        {
            "speaker_id": "placeholder_singer_a",
            "start_sample": 72000,
            "end_sample": 96000,
        },
    ]


def test_timed_lines_and_cues_map_to_sections(song):
    cues = [{"cue_id": "c1", "kind": "lighting", "start_sample": 48000}]
    doc = full(song, lines=_lines(), cues=cues)
    assert_valid(doc)
    assert [(l["line_id"], l["section_id"], l["text"]) for l in doc["lines"]] == [
        ("line_001", "s1", "la mo bi"),
        ("line_002", "s2", "oo te"),
        ("line_003", "s3", "mm la"),
    ]
    assert doc["cues"][0]["section_id"] == "s2"
    assert doc["sections"][1]["speaker_ids"] == ["placeholder_singer_b"]

    segments = LyricSegments(
        total_samples=96000,
        segments=tuple(
            LyricSegment(
                segment_id=f"seg{i}",
                speaker_id=line["speaker_id"],
                start_sample=line["start_sample"],
                end_sample=line["end_sample"],
                text=text,
            )
            for i, (line, text) in enumerate(
                zip(_lines(), ["la mo bi", "oo te", "mm la"])
            )
        ),
    )
    assert full(song, lines=segments)["lines"][0]["line_id"] == "seg0"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"text": "different"}, "does not match lyric sheet"),
        ({"section_id": "s2"}, "section_id"),
        ({"end_sample": 48001}, "section_id"),
        ({"start_sample": -1, "section_id": "s1"}, "schema"),
    ],
)
def test_invalid_lines(song, change, message):
    lines = _lines()
    lines[0].update(change)
    with pytest.raises(SongSidecarError, match=message):
        full(song, lines=lines)


def test_line_count_and_declared_speakers(song):
    with pytest.raises(SongSidecarError, match="timed lines"):
        full(song, lines=_lines()[:2])
    sections = json.loads(song["sections"].read_text())
    sections["sections"][0]["speaker_ids"] = ["placeholder_singer_b"]
    with pytest.raises(SongSidecarError, match="not listed"):
        full(song, sections=sections, lines=_lines())
    with pytest.raises(SongSidecarError, match="unknown section_id"):
        full(
            song,
            cues=[
                {
                    "cue_id": "c1",
                    "kind": "fx",
                    "start_sample": 0,
                    "section_id": "missing",
                }
            ],
        )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"audio_sha256": "0" * 64}, "audio hash mismatch"),
        ({"audio_sample_count": 10}, "audio_sample_count"),
        ({"sample_rate_hz": 44100}, "schema"),
        ({"schema_version": 1.0}, "expected an integer"),
        (
            {
                "events": [
                    {"start_sample": 0, "end_sample": 96001, "rhubarb_shape": "A"}
                ]
            },
            "beyond master",
        ),
        (
            {
                "events": [
                    {"start_sample": 0, "end_sample": 10, "rhubarb_shape": "A"},
                    {"start_sample": 9, "end_sample": 20, "rhubarb_shape": "B"},
                ]
            },
            "non-overlapping",
        ),
        (
            {"events": [{"start_sample": 0, "end_sample": 10, "rhubarb_shape": "Z"}]},
            "schema",
        ),
    ],
)
def test_invalid_tracks(song, changes, message):
    path = write_track(song["root"] / "bad.json", song["master"], **changes)
    with pytest.raises(SongSidecarError, match=message):
        build(song, lipsync_tracks=[path])


def test_duplicate_tracks_and_invalid_beat_sheet(song):
    with pytest.raises(SongSidecarError, match="duplicate speaker_id"):
        build(song, lipsync_tracks=[song["a"], song["a"]])
    duplicate = song["root"] / "duplicate.json"
    duplicate.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
    with pytest.raises(SongSidecarError, match="duplicate JSON key"):
        build(song, lipsync_tracks=[duplicate])
    sheet = json.loads(song["sheet"].read_text())
    sheet["beats"][0]["section_id"] = "missing"
    write_json(song["sheet"], sheet)
    with pytest.raises(SongSidecarError, match="unknown section_id"):
        full(song)
    write_json(song["sheet"], {"beat_sheet_id": "empty", "beats": []})
    with pytest.raises(SongSidecarError, match="schema:beat_sheet"):
        full(song)


@pytest.mark.parametrize("value", [-70, 0])
def test_loudness_boundaries(song, value):
    assert build(song, lufs_target=value)["lufs_target"] == value


@pytest.mark.parametrize("value", [-70.1, 0.1, float("nan")])
def test_invalid_loudness(song, value):
    with pytest.raises(SongSidecarError):
        build(song, lufs_target=value)
