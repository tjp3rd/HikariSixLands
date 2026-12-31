"""Generate deterministic, non-canon synthetic song fixtures.

Everything is procedural: drum-like pulses, tones, seeded noise, invented
syllables and flat-color frames. Run from the repository root:

    /path/to/venv/bin/python -B tests/fixtures/make_synthetic_song.py --output-dir /tmp/synthetic_song

Only the text copies in tests/fixtures/synthetic_song/ are committed. Media is
generated into the output directory on demand.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import struct
import wave
import zlib
from pathlib import Path
from typing import Any

import numpy as np

SAMPLE_RATE = 48000
FPS = 24
BPM = 120
DURATION_S = 24
TOTAL_SAMPLES = SAMPLE_RATE * DURATION_S
SEED = 2026
SPEAKER = "placeholder_singer_a"
CAMERA = "cam_front"
WIDTH, HEIGHT = 320, 180
TEXT_FIXTURE_DIR = Path(__file__).resolve().parent / "synthetic_song"

# invented syllable -> (dominant Rhubarb shape, first harmonic weights, noise weight)
# A = closed M/B/P; the remaining shapes follow animepipe/performance/data/visemes_and_sync.json.
SYLLABLES: dict[str, tuple[str, tuple[float, ...], float]] = {
    "mm": ("A", (0.30, 0.10), 0.00),
    "bb": ("A", (0.25, 0.05), 0.00),
    "pp": ("A", (0.20, 0.00), 0.15),
    "bi": ("B", (0.45, 0.20, 0.10, 0.15), 0.00),
    "te": ("C", (0.50, 0.30, 0.10), 0.05),
    "la": ("D", (0.55, 0.35, 0.15, 0.05), 0.00),
    "mo": ("E", (0.55, 0.25, 0.05), 0.00),
    "oo": ("F", (0.60, 0.10), 0.00),
    "fi": ("G", (0.05,), 0.45),
    "ll": ("H", (0.45, 0.30, 0.20), 0.00),
}

# (section id, label, start second, end second, flat RGB color)
SECTIONS: tuple[tuple[str, str, int, int, tuple[int, int, int]], ...] = (
    ("section_intro", "intro", 0, 2, (40, 60, 90)),
    ("section_verse", "verse", 2, 10, (50, 110, 100)),
    ("section_rest", "instrumental", 10, 12, (90, 80, 60)),
    ("section_chorus", "chorus", 12, 20, (130, 70, 100)),
    ("section_outro", "outro", 20, 24, (60, 60, 120)),
)

# (section id, line id, [(syllable, start milliseconds, duration milliseconds), ...])
LINES: tuple[tuple[str, str, list[tuple[str, int, int]]], ...] = (
    ("section_verse", "line_01", [
        ("la", 2500, 375), ("mo", 3000, 375), ("bi", 3500, 375), ("oo", 4000, 1500),
    ]),
    ("section_verse", "line_02", [
        ("mm", 6000, 250), ("la", 6250, 375), ("bb", 6750, 250), ("te", 7000, 375),
        ("pp", 7500, 250), ("fi", 8000, 375), ("ll", 8500, 1000),
    ]),
    ("section_chorus", "line_03", [
        ("oo", 12000, 2000),
    ]),
    ("section_chorus", "line_04", [
        ("la", 14250, 125), ("bi", 14375, 125), ("mo", 14500, 125), ("mm", 14625, 125),
        ("te", 14750, 125), ("pp", 14875, 125), ("fi", 15000, 125), ("bb", 15125, 125),
    ]),
    ("section_chorus", "line_05", [
        ("mo", 15500, 500), ("la", 16000, 1000), ("bi", 17250, 250), ("ll", 17500, 500),
        ("oo", 18000, 1500),
    ]),
)


def ms_to_sample(ms: int) -> int:
    if ms < 0 or (ms * SAMPLE_RATE) % 1000:
        raise ValueError(f"milliseconds do not map to an integral sample: {ms}")
    return ms * SAMPLE_RATE // 1000


def json_bytes(doc: Any) -> bytes:
    return (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rng(stream: int) -> np.random.Generator:
    return np.random.Generator(np.random.PCG64([SEED, stream]))


def _noise(rng: np.random.Generator, n: int) -> np.ndarray:
    # Integer-valued noise avoids depending on floating-point random generators.
    return rng.integers(-32768, 32768, size=n, dtype=np.int32).astype(np.float64) / 32768.0


def build_timing() -> tuple[dict[str, Any], dict[str, Any]]:
    syllables: list[dict[str, Any]] = []
    sections = []
    for sid, label, start, end, _ in SECTIONS:
        sections.append({
            "section_id": sid,
            "label": label,
            "tag": f"[{label.capitalize()}]",
            "start_sample": start * SAMPLE_RATE,
            "end_sample": end * SAMPLE_RATE,
        })
    by_section = {s["section_id"]: s for s in sections}
    for sid, line_id, items in LINES:
        for index, (text, start_ms, duration_ms) in enumerate(items):
            shape = SYLLABLES[text][0]
            start = ms_to_sample(start_ms)
            end = ms_to_sample(start_ms + duration_ms)
            section = by_section[sid]
            if not section["start_sample"] <= start < end <= section["end_sample"]:
                raise ValueError(f"syllable outside {sid}: {text}")
            syllables.append({
                "syllable_id": f"syl_{len(syllables) + 1:03d}",
                "section_id": sid,
                "line_id": line_id,
                "line_index": index,
                "speaker_id": SPEAKER,
                "text": text,
                "start_sample": start,
                "end_sample": end,
                "rhubarb_shape": shape,
                "held": duration_ms >= 1000,
            })

    cues: list[dict[str, Any]] = []
    cursor = 0
    for syl in syllables:
        if syl["start_sample"] < cursor:
            raise ValueError("overlapping or unordered syllables")
        if syl["start_sample"] > cursor:
            cues.append({
                "start_sample": cursor, "end_sample": syl["start_sample"],
                "rhubarb_shape": "X", "syllable_id": None,
            })
        cues.append({
            "start_sample": syl["start_sample"], "end_sample": syl["end_sample"],
            "rhubarb_shape": syl["rhubarb_shape"], "syllable_id": syl["syllable_id"],
        })
        cursor = syl["end_sample"]
    if cursor < TOTAL_SAMPLES:
        cues.append({
            "start_sample": cursor, "end_sample": TOTAL_SAMPLES,
            "rhubarb_shape": "X", "syllable_id": None,
        })

    common = {
        "schema_version": "1.0",
        "song_id": "synthetic_song_a",
        "sample_rate_hz": SAMPLE_RATE,
        "total_samples": TOTAL_SAMPLES,
        "interval": "half_open",
    }
    timing = {
        **common,
        "fps": FPS,
        "speaker_id": SPEAKER,
        "syllables": syllables,
        "mouth_cues": cues,
    }
    beat_samples = SAMPLE_RATE * 60 // BPM
    section_doc = {
        **common,
        "bpm": BPM,
        "beats_per_bar": 4,
        "beat_samples": list(range(0, TOTAL_SAMPLES, beat_samples)),
        "sections": sections,
    }
    return timing, section_doc


def build_lyrics(timing: dict[str, Any], section_doc: dict[str, Any]) -> str:
    blocks = []
    for section in section_doc["sections"]:
        lines = [section["tag"]]
        line_ids: list[str] = []
        for syl in timing["syllables"]:
            if syl["section_id"] == section["section_id"] and syl["line_id"] not in line_ids:
                line_ids.append(syl["line_id"])
        for line_id in line_ids:
            lines.append(" ".join(
                s["text"] for s in timing["syllables"] if s["line_id"] == line_id
            ))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def _vocal(timing: dict[str, Any]) -> np.ndarray:
    out = np.zeros(TOTAL_SAMPLES, dtype=np.float64)
    rng = _rng(1)
    pitches = (220.0, 247.0, 262.0, 294.0, 330.0)
    for i, syl in enumerate(timing["syllables"]):
        shape, harmonics, noise_weight = SYLLABLES[syl["text"]]
        start, end = syl["start_sample"], syl["end_sample"]
        n = end - start
        t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
        attack = min(480, n // 4)
        release = min(960, n // 4)
        env = np.ones(n, dtype=np.float64)
        env[:attack] = np.linspace(0.0, 1.0, attack, endpoint=False)
        env[n - release:] = np.linspace(1.0, 0.0, release, endpoint=True)
        pitch = pitches[i % len(pitches)]
        tone = np.zeros(n, dtype=np.float64)
        for h, weight in enumerate(harmonics, start=1):
            tone += weight * np.sin(2.0 * np.pi * pitch * h * t)
        burst = tone * 0.35 + noise_weight * 0.35 * _noise(rng, n)
        if shape == "A":
            burst *= 0.5
        out[start:end] = burst * env
    return out


def _backing() -> np.ndarray:
    t = np.arange(TOTAL_SAMPLES, dtype=np.float64) / SAMPLE_RATE
    out = np.zeros(TOTAL_SAMPLES, dtype=np.float64)
    # Tone bed: one chord per bar, with short fades at chord boundaries.
    chords = ((110.0, 138.0, 165.0), (98.0, 123.0, 147.0), (87.0, 110.0, 131.0), (98.0, 123.0, 147.0))
    bar = SAMPLE_RATE * 2
    fade = 1200
    for b, start in enumerate(range(0, TOTAL_SAMPLES, bar)):
        local = t[:bar]
        env = np.ones(bar, dtype=np.float64)
        env[:fade] = np.linspace(0.0, 1.0, fade, endpoint=False)
        env[-fade:] = np.linspace(1.0, 0.0, fade, endpoint=True)
        for freq in chords[b % len(chords)]:
            out[start:start + bar] += 0.05 * env * np.sin(2.0 * np.pi * freq * local)

    rng = _rng(2)
    beat = SAMPLE_RATE * 60 // BPM
    for i, start in enumerate(range(0, TOTAL_SAMPLES, beat)):
        n = min(7200, TOTAL_SAMPLES - start)
        local = t[:n]
        # Drum-like pulse with a falling pitch; explicit phase integral.
        phase = 2.0 * np.pi * (55.0 * local + 90.0 * 0.03 * (1.0 - np.exp(-local / 0.03)))
        pulse = 0.22 * np.sin(phase) * np.exp(-local / 0.045)
        if i % 2 == 1:
            pulse += 0.10 * _noise(rng, n) * np.exp(-local / 0.025)
        pulse[:96] *= np.linspace(0.0, 1.0, 96, endpoint=False)
        pulse[-480:] *= np.linspace(1.0, 0.0, 480, endpoint=True)
        out[start:start + n] += pulse
    return out


def _pcm(signal: np.ndarray) -> np.ndarray:
    scaled = np.rint(signal * 32767.0)
    if not np.all(np.isfinite(scaled)) or np.any(np.abs(scaled) > 32767):
        raise ValueError("synthetic audio would clip")
    return scaled.astype("<i2")


def wav_bytes(pcm: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.astype("<i2", copy=False).tobytes())
    return buf.getvalue()


def png_bytes(rgb: tuple[int, int, int]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    row = b"\x00" + bytes(rgb) * WIDTH
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(row * HEIGHT, level=9))
        + chunk(b"IEND", b"")
    )


def build_text() -> dict[str, bytes]:
    timing, sections = build_timing()
    return {
        "lyrics.txt": build_lyrics(timing, sections).encode("utf-8"),
        "timing_sheet.json": json_bytes(timing),
        "sections.json": json_bytes(sections),
    }


def build_files() -> dict[str, bytes]:
    files = build_text()
    timing, sections = build_timing()
    vocal_pcm = _pcm(_vocal(timing))
    backing_pcm = _pcm(_backing())
    mixed = vocal_pcm.astype(np.int32) + backing_pcm.astype(np.int32)
    if np.any(mixed > 32767) or np.any(mixed < -32768):
        raise ValueError("synthetic master would clip")
    master_pcm = mixed.astype("<i2")

    files["master.wav"] = wav_bytes(master_pcm)
    files["vocal_stem.wav"] = wav_bytes(vocal_pcm)

    frames = []
    for section, (_, _, _, _, color) in zip(sections["sections"], SECTIONS, strict=True):
        rel = f"frames/{SPEAKER}/{CAMERA}/{section['section_id']}.png"
        files[rel] = png_bytes(color)
        frames.append({
            "path": rel,
            "speaker_id": SPEAKER,
            "camera_id": CAMERA,
            "section_id": section["section_id"],
            "start_sample": section["start_sample"],
            "end_sample": section["end_sample"],
            "width": WIDTH,
            "height": HEIGHT,
            "rgb": list(color),
            "mouth_box": {"x": 140, "y": 100, "width": 40, "height": 24},
            "mouth_occluded": False,
        })
    occluded = f"frames/{SPEAKER}/{CAMERA}/occluded.png"
    files[occluded] = png_bytes((100, 100, 100))
    frames.append({
        "path": occluded,
        "speaker_id": SPEAKER,
        "camera_id": CAMERA,
        "section_id": None,
        "start_sample": None,
        "end_sample": None,
        "width": WIDTH,
        "height": HEIGHT,
        "rgb": [100, 100, 100],
        "mouth_box": {"x": 140, "y": 100, "width": 40, "height": 24},
        "mouth_occluded": True,
    })

    audio = {
        "sample_rate_hz": SAMPLE_RATE,
        "channels": 1,
        "sample_width_bytes": 2,
        "encoding": "pcm_s16le",
        "total_samples": TOTAL_SAMPLES,
        "offset_samples": 0,
        "license_ref": "synthetic_test",
    }
    files["manifest.json"] = json_bytes({
        "schema_version": "1.0",
        "song_id": "synthetic_song_a",
        "seed": SEED,
        "fps": FPS,
        "master": {"path": "master.wav", **audio},
        "vocal_stem": {"path": "vocal_stem.wav", "speaker_id": SPEAKER, **audio},
        "lyrics": "lyrics.txt",
        "timing_sheet": "timing_sheet.json",
        "sections": "sections.json",
        "mouth_box_format": "pixel coordinates from the top-left corner",
        "frames": frames,
        "sha256": {name: sha256(files[name]) for name in sorted(files)},
    })
    return files


def generate(output_dir: Path | str) -> dict[str, str]:
    """Write the fixture set into a new or empty directory and return file hashes."""
    root = Path(output_dir)
    if root.is_symlink():
        raise ValueError("output directory must not be a symlink")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise FileExistsError(f"output directory must be new or empty: {root}")
    files = build_files()
    root.mkdir(parents=True, exist_ok=True)
    for name in sorted(files):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(files[name])
    return {name: sha256(files[name]) for name in sorted(files)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True,
                        help="new or empty directory for the generated fixture set")
    args = parser.parse_args(argv)
    print(json.dumps(generate(args.output_dir), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
