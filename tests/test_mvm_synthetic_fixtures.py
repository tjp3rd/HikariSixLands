"""Checks for the deterministic synthetic song fixtures."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import struct
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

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


_capture_spec = importlib.util.spec_from_file_location(
    "_mvm_synthetic_capture", ROOT / "tests/mvm_golden/capture.py"
)
assert _capture_spec is not None and _capture_spec.loader is not None
capture = importlib.util.module_from_spec(_capture_spec)
_capture_spec.loader.exec_module(capture)

# Independent expectations for the committed 24-second fixture.
EXPECTED_FRAME_COLORS = {
    "frames/placeholder_singer_a/cam_front/section_intro.png": (40, 60, 90),
    "frames/placeholder_singer_a/cam_front/section_verse.png": (50, 110, 100),
    "frames/placeholder_singer_a/cam_front/section_rest.png": (90, 80, 60),
    "frames/placeholder_singer_a/cam_front/section_chorus.png": (130, 70, 100),
    "frames/placeholder_singer_a/cam_front/section_outro.png": (60, 60, 120),
    "frames/placeholder_singer_a/cam_front/occluded.png": (100, 100, 100),
}


def _decoded_song_file(path: Path) -> str:
    """Compare generated fixtures by decoded content, independent of PNG compression."""
    if path.suffix == ".wav":
        samples = _wav(path)
        return capture.digest(capture.canonical({
            "sample_rate": 48000, "sample_count": len(samples),
            "pcm_sha256": hashlib.sha256(samples.tobytes()).hexdigest(),
        }))
    if path.suffix == ".png":
        with Image.open(path) as im:
            return capture.digest(capture.canonical({
                "size": list(im.size), "mode": im.mode,
                "pixel_sha256": hashlib.sha256(im.convert("RGB").tobytes()).hexdigest(),
            }))
    if path.name == "manifest.json":
        doc = _load(path)
        actual = {
            p.relative_to(path.parent).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.parent.rglob("*")) if p.is_file() and p != path
        }
        assert doc["sha256"] == actual, "manifest hashes do not match generated files"
        doc["sha256"] = {
            name: _decoded_song_file(path.parent / name) for name in sorted(actual)
        }
        return capture.digest(capture.canonical(doc))
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    _check_song_zlib(_load(GOLDEN))
    out = tmp_path_factory.mktemp("synthetic_song")
    song.generate(out)
    return out


def test_committed_text_matches_generator(generated: Path) -> None:
    committed = {p.relative_to(COMMITTED).as_posix() for p in COMMITTED.rglob("*") if p.is_file()}
    assert committed == {"README.md", "lyrics.txt", "timing_sheet.json", "sections.json"}
    for name in sorted(committed - {"README.md"}):
        assert (COMMITTED / name).read_bytes() == (generated / name).read_bytes(), name


def _check_song_zlib(golden: dict) -> None:
    recorded_tools = golden.get("baseline_tools")
    assert isinstance(recorded_tools, dict) and set(recorded_tools) == {"zlib"}, (
        "synthetic song baseline must record its zlib version"
    )
    import zlib

    if recorded_tools["zlib"] != zlib.ZLIB_RUNTIME_VERSION:
        pytest.fail(
            f"golden baseline captured with zlib {recorded_tools['zlib']}, "
            f"this machine has {zlib.ZLIB_RUNTIME_VERSION}; "
            "regenerate goldens or use the recorded zlib version",
            pytrace=False,
        )


def test_recorded_hashes_and_manifest(generated: Path) -> None:
    golden = _load(GOLDEN)
    _check_song_zlib(golden)
    actual = {
        p.relative_to(generated).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(generated.rglob("*")) if p.is_file()
    }
    assert actual == golden["sha256"]
    decoded = {
        p.relative_to(generated).as_posix(): _decoded_song_file(p)
        for p in sorted(generated.rglob("*")) if p.is_file()
    }
    assert decoded == golden["decoded_sha256"]
    manifest = _load(generated / "manifest.json")
    assert manifest["sha256"] == {k: v for k, v in actual.items() if k != "manifest.json"}
    assert set(manifest["sha256"]) == {
        "lyrics.txt", "timing_sheet.json", "sections.json",
        "master.wav", "vocal_stem.wav", *EXPECTED_FRAME_COLORS,
    }
    for key, name in (("master", "master.wav"), ("vocal_stem", "vocal_stem.wav")):
        audio = manifest[key]
        assert audio["path"] == name
        assert audio["offset_samples"] == 0
        assert audio["total_samples"] == 1_152_000
        assert audio["sample_rate_hz"] == 48_000
        assert audio["channels"] == 1
        assert audio["sample_width_bytes"] == 2
        assert audio["encoding"] == "pcm_s16le"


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


def _zero_padded_correlation_frequency(samples: np.ndarray, rate: int = 48000) -> float:
    spectrum = np.abs(np.fft.rfft(samples.astype(np.float64) * np.hanning(len(samples))))
    return float(np.fft.rfftfreq(len(samples), d=1.0 / rate)[int(np.argmax(spectrum))])


def test_audio_matches_syllable_timing_and_has_no_metadata(generated: Path) -> None:
    master = _wav(generated / "master.wav")
    vocal = _wav(generated / "vocal_stem.wav")
    timing = _load(COMMITTED / "timing_sheet.json")
    rate = 48000
    syllables = timing["syllables"]
    assert len(syllables) == 25
    assert sum(s["end_sample"] - s["start_sample"] for s in syllables) == 588_000

    # Walk the committed timing sheet and check every gap, including both ends.
    silence_spans = []
    cursor = 0
    for index, syl in enumerate(syllables):
        start, end = syl["start_sample"], syl["end_sample"]
        assert cursor <= start < end <= 24 * rate
        if cursor < start:
            silence_spans.append((cursor, start))
        segment = vocal[start:end]
        assert vocal[start] == 0 and vocal[end - 1] == 0
        rms = float(np.sqrt(np.mean(segment.astype(np.float64) ** 2)))
        assert 500 < rms < 12000, syl["syllable_id"]
        expected_pitch = (220.0, 247.0, 262.0, 294.0, 330.0)[index % 5]
        assert abs(_zero_padded_correlation_frequency(segment) - expected_pitch) <= 8.0, (
            syl["syllable_id"]
        )
        cursor = end
    if cursor < len(vocal):
        silence_spans.append((cursor, len(vocal)))

    assert silence_spans[0] == (0, 120_000)
    assert silence_spans[-1] == (936_000, 1_152_000)
    assert (456_000, 576_000) in silence_spans
    assert [
        (cue["start_sample"], cue["end_sample"])
        for cue in timing["mouth_cues"] if cue["syllable_id"] is None
    ] == silence_spans
    for start, end in silence_spans:
        assert not np.any(vocal[start:end]), (start, end)

    # Subtraction recovers the backing track. Its sustained chord tone occurs only
    # at the documented frequencies, and each two-second bar fades to silence.
    backing = master.astype(np.int32) - vocal.astype(np.int32)
    chords = (
        (110, 138, 165), (98, 123, 147), (87, 110, 131), (98, 123, 147),
    )
    for bar in range(12):
        start = bar * 2 * rate
        assert backing[start] == 0
        assert abs(int(backing[start + 2 * rate - 1])) <= 1
        # The drum pulse has decayed well before the middle of each bar begins
        # its second half; analyze between the second and third beats.
        window = backing[start + int(1.30 * rate):start + int(1.48 * rate)]
        assert np.max(np.abs(window)) > 500
        spectrum = np.abs(np.fft.rfft(window * np.hanning(len(window)), n=48000))
        chord = chords[bar % 4]
        chord_energy = sum(float(np.max(spectrum[f - 12:f + 13]) ** 2) for f in chord)
        other = 1000
        assert chord_energy > 100 * max(float(spectrum[other] ** 2), 1.0)
        for frequency in chord:
            assert np.max(spectrum[frequency - 12:frequency + 13]) > 10000

    # Every beat starts with a drum pulse; master peak and RMS stay within bounds.
    for beat in range(48):
        start = beat * 24000
        pulse = backing[start + 96:start + 1200]
        assert np.max(np.abs(pulse)) > 3000, beat
    assert 1000 < float(np.sqrt(np.mean(master.astype(np.float64) ** 2))) < 10000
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


def _fixture_text_privacy_problems(root: Path, relative: str) -> list[str]:
    """Scan fixture text with the repository's shared private-term detector."""
    privacy = capture.load_module(
        "_mvm_fixture_public_privacy", ROOT / "tests/test_public_source_privacy.py"
    )
    path = root / relative
    problems = list(privacy._scan_file(path, privacy.PRIVATE_TERM_HASHES))
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        # Decode JSON escapes as well, so escaped text cannot hide a private term.
        decoded = json.loads(text)

        def strings(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    yield str(key)
                    yield from strings(child)
            elif isinstance(value, list):
                for child in value:
                    yield from strings(child)
            elif isinstance(value, str):
                yield value

        from private_term_hashes import contains_private_term

        for value in strings(decoded):
            if contains_private_term(value) or any(
                privacy._digest(candidate) in privacy.PRIVATE_TERM_HASHES
                for _, candidate in privacy._text_candidates(value)
            ):
                problems.append(f"{relative}: private term in decoded JSON")
    lowered = (relative + "\n" + text).lower()
    for term in sorted(privacy.GENERIC_RETIRED | privacy.GENERIC_HOST_PREFIXES):
        if term in lowered:
            problems.append(f"{relative}: retired term or host path")
    return problems


ALLOWED_FIXTURE_KEYS = {
    "beat_samples", "beats_per_bar", "bpm", "camera_id", "channels", "encoding",
    "end_sample", "fps", "frames", "height", "held", "interval", "label",
    "license_ref", "line_id", "line_index", "lyrics", "master", "mouth_box",
    "mouth_box_format", "mouth_cues", "mouth_occluded", "offset_samples", "path",
    "rgb", "rhubarb_shape", "sample_rate_hz", "sample_width_bytes", "schema_version",
    "section_id", "sections", "seed", "sha256", "song_id", "speaker_id",
    "start_sample", "syllable_id", "syllables", "tag", "text", "timing_sheet",
    "total_samples", "vocal_stem", "width", "x", "y",
}
ALLOWED_FIXTURE_STRINGS = {
    "1.0", "half_open", "synthetic_song_a", "placeholder_singer_a", "cam_front",
    "section_intro", "section_verse", "section_rest", "section_chorus", "section_outro",
    "intro", "verse", "instrumental", "chorus", "outro",
    "[Intro]", "[Verse]", "[Instrumental]", "[Chorus]", "[Outro]",
    "line_01", "line_02", "line_03", "line_04", "line_05",
    "mm", "bb", "pp", "bi", "te", "la", "mo", "oo", "fi", "ll",
    *"ABCDEFGHX",
    "pcm_s16le", "synthetic_test", "master.wav", "vocal_stem.wav",
    "lyrics.txt", "timing_sheet.json", "sections.json",
    "pixel coordinates from the top-left corner",
    *EXPECTED_FRAME_COLORS,
}


def _non_synthetic_content(path: Path) -> list[str]:
    """Only invented syllables, placeholder identifiers and fixed technical values are allowed."""
    text = path.read_text(encoding="utf-8")
    problems: list[str] = []
    if path.name == "lyrics.txt":
        tags = {v for v in ALLOWED_FIXTURE_STRINGS if v.startswith("[")}
        syllables = {"mm", "bb", "pp", "bi", "te", "la", "mo", "oo", "fi", "ll"}
        for number, line in enumerate(text.splitlines(), start=1):
            if line and line not in tags and not set(line.split()) <= syllables:
                problems.append(f"{path.name}:{number}: non-synthetic lyric text")
        return problems
    doc = json.loads(text)

    def walk(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                if key != "sha256" and child_key not in ALLOWED_FIXTURE_KEYS:
                    problems.append(f"{path.name}: unexpected field {child_key!r}")
                elif key == "sha256" and child_key not in {
                    "lyrics.txt", "timing_sheet.json", "sections.json",
                    "master.wav", "vocal_stem.wav", *EXPECTED_FRAME_COLORS,
                }:
                    problems.append(f"{path.name}: unexpected hashed file {child_key!r}")
                walk(child, "sha256_value" if key == "sha256" else child_key)
        elif isinstance(value, list):
            for child in value:
                walk(child, key)
        elif isinstance(value, str):
            if key == "sha256_value":
                if not re.fullmatch(r"[0-9a-f]{64}", value):
                    problems.append(f"{path.name}: invalid hash value")
            elif key == "syllable_id":
                if not re.fullmatch(r"syl_[0-9]{3}", value):
                    problems.append(f"{path.name}: non-placeholder syllable id")
            elif value not in ALLOWED_FIXTURE_STRINGS:
                problems.append(f"{path.name}: non-synthetic value in {key!r}")

    walk(doc)
    return problems


COMMITTED_README_SHA256 = "ebd8f70d5fa5e29bdc6bc332197e677789b3e9ed99a5970bfe90d811de7ace6c"


def test_fixture_text_is_synthetic_and_contains_no_private_terms(generated: Path) -> None:
    privacy = capture.load_module(
        "_mvm_fixture_public_privacy", ROOT / "tests/test_public_source_privacy.py"
    )
    expected_readme = COMMITTED / "README.md"
    readme_sha256 = hashlib.sha256(expected_readme.read_bytes()).hexdigest()
    assert readme_sha256 == COMMITTED_README_SHA256, "review changes to the synthetic fixture README"
    problems = []
    for root in (COMMITTED, generated):
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if path.suffix in (".json", ".txt", ".md"):
                problems.extend(_fixture_text_privacy_problems(root, rel))
                if rel != "README.md":
                    problems.extend(_non_synthetic_content(path))
            else:
                assert root == generated and path.suffix in (".wav", ".png"), rel
                assert rel in {"master.wav", "vocal_stem.wav", *EXPECTED_FRAME_COLORS}
            if privacy.contains_private_term(rel):
                problems.append(f"{rel}: private term in file name")
    assert problems == []


def test_fixture_text_privacy_guard_rejects_added_text(tmp_path: Path) -> None:
    # Reuse the public detector's documented synthetic secret, without storing private names.
    privacy = capture.load_module(
        "_mvm_fixture_public_privacy", ROOT / "tests/test_public_source_privacy.py"
    )
    path = tmp_path / "lyrics.txt"
    path.write_text("[Verse]\nla mo\n", encoding="utf-8")
    assert _fixture_text_privacy_problems(tmp_path, "lyrics.txt") == []
    assert _non_synthetic_content(path) == []

    path.write_text("[Verse]\nla unexpectedname\n", encoding="utf-8")
    assert _non_synthetic_content(path)

    doc = tmp_path / "timing_sheet.json"
    doc.write_text(json.dumps({"speaker_id": "unexpected_person"}), encoding="utf-8")
    assert _non_synthetic_content(doc)
    doc.write_text(json.dumps({"unexpected_field": 1}), encoding="utf-8")
    assert _non_synthetic_content(doc)

    host = sorted(privacy.GENERIC_HOST_PREFIXES)[0]
    path.write_text(host, encoding="utf-8")
    assert _fixture_text_privacy_problems(tmp_path, "lyrics.txt")

    # The synthetic secret is checked with the shared scanner using its synthetic hash.
    path.write_text("prefixSyntheticSecretSuffix\n", encoding="utf-8")
    assert privacy._scan_file(path, frozenset({privacy.SYNTHETIC_HASH}))


def test_song_baseline_reports_zlib_mismatch(generated: Path, monkeypatch) -> None:
    import zlib

    monkeypatch.setattr(zlib, "ZLIB_RUNTIME_VERSION", "0.0-different")
    with pytest.raises(pytest.fail.Exception, match="golden baseline captured with zlib"):
        test_recorded_hashes_and_manifest(generated)
