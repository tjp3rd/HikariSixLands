"""Checks for the deterministic synthetic song fixtures."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import struct
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests/fixtures/make_synthetic_song.py"
COMMITTED = ROOT / "tests/fixtures/synthetic_song"
GOLDEN = ROOT / "tests/mvm_golden/synthetic_song.json"

_spec = importlib.util.spec_from_file_location("_mvm_synthetic_song", SCRIPT)
assert _spec is not None and _spec.loader is not None
song = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(song)


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        assert wf.getframerate() == 48000
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getnframes() == 24 * 48000
        return np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2")


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("synthetic_song")
    song.generate(out)
    return out


def test_committed_text_matches_generator(generated: Path) -> None:
    committed = {p.relative_to(COMMITTED).as_posix() for p in COMMITTED.rglob("*") if p.is_file()}
    assert committed == {"README.md", "lyrics.txt", "timing_sheet.json", "sections.json"}
    for name in sorted(committed - {"README.md"}):
        assert (COMMITTED / name).read_bytes() == (generated / name).read_bytes(), name


def test_recorded_hashes_and_manifest(generated: Path) -> None:
    actual = {
        p.relative_to(generated).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(generated.rglob("*")) if p.is_file()
    }
    assert actual == _load(GOLDEN)["sha256"]
    manifest = _load(generated / "manifest.json")
    assert manifest["sha256"] == {k: v for k, v in actual.items() if k != "manifest.json"}
    assert manifest["master"]["offset_samples"] == manifest["vocal_stem"]["offset_samples"] == 0
    assert manifest["master"]["total_samples"] == manifest["vocal_stem"]["total_samples"]


def test_separate_processes_produce_identical_bytes(generated: Path, tmp_path: Path) -> None:
    out = tmp_path / "second"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="12345")
    proc = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--output-dir", str(out)],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=True,
    )
    first_files = sorted(p.relative_to(generated).as_posix() for p in generated.rglob("*") if p.is_file())
    second_files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert first_files == second_files
    for name in first_files:
        assert (generated / name).read_bytes() == (out / name).read_bytes(), name
    assert json.loads(proc.stdout) == _load(GOLDEN)["sha256"]


def test_audio_matches_syllable_timing_and_has_no_metadata(generated: Path) -> None:
    master = _wav(generated / "master.wav")
    vocal = _wav(generated / "vocal_stem.wav")
    timing = _load(generated / "timing_sheet.json")
    voiced = np.zeros(len(vocal), dtype=bool)
    for syl in timing["syllables"]:
        start, end = syl["start_sample"], syl["end_sample"]
        assert np.any(vocal[start:end]), syl["syllable_id"]
        assert vocal[start] == 0 and vocal[end - 1] == 0
        voiced[start:end] = True
    assert not np.any(vocal[~voiced])

    expected_vocal = song._pcm(song._vocal(timing))
    expected_backing = song._pcm(song._backing())
    assert np.array_equal(vocal, expected_vocal)
    assert np.array_equal(
        master.astype(np.int32),
        expected_vocal.astype(np.int32) + expected_backing.astype(np.int32),
    )
    assert np.any(master[: 2 * 48000])
    assert np.max(np.abs(master.astype(np.int32))) < 32767

    for name in ("master.wav", "vocal_stem.wav"):
        data = (generated / name).read_bytes()
        assert data[:4] == b"RIFF" and data[8:16] == b"WAVEfmt "
        assert data[36:40] == b"data"
        assert len(data) == 44 + 24 * 48000 * 2
        assert struct.unpack("<I", data[4:8])[0] == len(data) - 8


def test_lyrics_timing_and_sections_are_consistent(generated: Path) -> None:
    timing = _load(generated / "timing_sheet.json")
    sections_doc = _load(generated / "sections.json")
    sections = sections_doc["sections"]
    total = 24 * 48000
    assert [s["label"] for s in sections] == ["intro", "verse", "instrumental", "chorus", "outro"]
    assert sections[0]["start_sample"] == 0 and sections[-1]["end_sample"] == total
    for left, right in zip(sections, sections[1:]):
        assert left["end_sample"] == right["start_sample"]

    taxonomy = _load(ROOT / "animepipe/performance/data/visemes_and_sync.json")["rhubarb_visemes"]
    syllables = timing["syllables"]
    by_section = {s["section_id"]: s for s in sections}
    previous_end = 0
    for syl in syllables:
        start, end = syl["start_sample"], syl["end_sample"]
        assert type(start) is int and type(end) is int
        assert previous_end <= start < end <= total
        section = by_section[syl["section_id"]]
        assert section["start_sample"] <= start < end <= section["end_sample"]
        assert start % 2000 == 0 and end % 2000 == 0
        assert syl["speaker_id"] == "placeholder_singer_a"
        assert syl["rhubarb_shape"] in taxonomy
        if syl["text"] in ("mm", "bb", "pp"):
            assert syl["rhubarb_shape"] == "A"
        previous_end = end

    cues = timing["mouth_cues"]
    assert cues[0]["start_sample"] == 0 and cues[-1]["end_sample"] == total
    for left, right in zip(cues, cues[1:]):
        assert left["end_sample"] == right["start_sample"]
    assert {c["rhubarb_shape"] for c in cues} == set(taxonomy) == set("ABCDEFGHX")
    spoken = [c for c in cues if c["syllable_id"] is not None]
    assert [
        (c["syllable_id"], c["start_sample"], c["end_sample"], c["rhubarb_shape"]) for c in spoken
    ] == [
        (s["syllable_id"], s["start_sample"], s["end_sample"], s["rhubarb_shape"]) for s in syllables
    ]
    assert all(c["rhubarb_shape"] == "X" for c in cues if c["syllable_id"] is None)

    parsed: dict[str, list[str]] = {}
    current = None
    for line in (generated / "lyrics.txt").read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line
            parsed[current] = []
        else:
            assert current is not None
            parsed[current].extend(line.split())
    assert list(parsed) == [s["tag"] for s in sections]
    for section in sections:
        assert parsed[section["tag"]] == [
            s["text"] for s in syllables if s["section_id"] == section["section_id"]
        ]
    assert {"la", "mo", "bi", "oo", "mm", "bb", "pp"} <= {s["text"] for s in syllables}
    assert any(s["held"] for s in syllables)
    assert any(s["end_sample"] - s["start_sample"] == 6000 for s in syllables)
    assert not any(s["section_id"] in ("section_intro", "section_rest", "section_outro") for s in syllables)


def test_flat_placeholder_frames_have_no_metadata(generated: Path) -> None:
    manifest = _load(generated / "manifest.json")
    frames = manifest["frames"]
    assert len(frames) == 6
    colors = set()
    for frame in frames:
        assert frame["speaker_id"] == "placeholder_singer_a"
        assert frame["camera_id"] == "cam_front"
        path = generated / frame["path"]
        data = path.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        offset = 8
        chunks = []
        while offset < len(data):
            size = struct.unpack(">I", data[offset:offset + 4])[0]
            chunks.append(data[offset + 4:offset + 8])
            offset += 12 + size
        assert offset == len(data)
        assert chunks == [b"IHDR", b"IDAT", b"IEND"]
        with Image.open(path) as im:
            assert im.format == "PNG" and im.mode == "RGB"
            assert im.size == (320, 180)
            assert im.info == {}
            colors_in_image = im.getcolors(maxcolors=2)
            assert colors_in_image == [(320 * 180, tuple(frame["rgb"]))]
        colors.add(tuple(frame["rgb"]))
        box = frame["mouth_box"]
        x, y, w, h = box["x"], box["y"], box["width"], box["height"]
        assert 0 <= x < x + w <= 320 and 0 <= y < y + h <= 180
    assert len(colors) == len(frames)
    assert [f["path"] for f in frames if f["mouth_occluded"]] == [
        "frames/placeholder_singer_a/cam_front/occluded.png"
    ]


def test_generator_refuses_to_overwrite_existing_output(tmp_path: Path) -> None:
    existing = tmp_path / "existing.txt"
    existing.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        song.generate(tmp_path)
    assert existing.read_text(encoding="utf-8") == "keep"
    assert list(tmp_path.iterdir()) == [existing]
