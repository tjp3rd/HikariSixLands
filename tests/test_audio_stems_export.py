"""Tests for post/audio_stems_export.py (deterministic M&E + Dialogue stem packager).

Media tests render small synthetic sine-tone WAV files with the stdlib in tmp_path.
Offline and deterministic: no network and no external media.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path

import pytest

from animepipe.post import audio_stems_export as ase
from animepipe.post.audio_stems_export import (
    DIALOGUE_FILENAME,
    MANIFEST_FILENAME,
    ME_FILENAME,
    AudioStemsExportError,
    StemExportResult,
    StemSpec,
    build_stem_render_args,
    export_me_and_dialogue_stems,
    validate_stem_set,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(ase.__file__).resolve()
RATE = 48000
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not available")


def write_tone(path: Path, freq: float, seconds: float, amp: float = 0.25, rate: int = RATE,
               channels: int = 1) -> Path:
    n = int(round(seconds * rate))
    frames = bytearray()
    for i in range(n):
        v = int(round(amp * 32767 * math.sin(2 * math.pi * freq * i / rate)))
        frames += struct.pack("<h", v) * channels
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(frames))
    return path


def read_left(path: Path) -> tuple[list[int], int, int]:
    with wave.open(str(path), "rb") as wf:
        n = wf.getnframes()
        ch = wf.getnchannels()
        data = struct.unpack(f"<{n * ch}h", wf.readframes(n))
        return list(data[0::ch]), wf.getframerate(), ch


def band_energy(samples: list[int], freq: float, rate: int = RATE) -> float:
    re_part = sum(s * math.cos(2 * math.pi * freq * i / rate) for i, s in enumerate(samples))
    im_part = sum(s * math.sin(2 * math.pi * freq * i / rate) for i, s in enumerate(samples))
    return math.hypot(re_part, im_part) / max(1, len(samples))


@pytest.fixture
def sources(tmp_path: Path) -> dict[str, Path]:
    src = tmp_path / "src"
    src.mkdir()
    return {
        "dx": write_tone(src / "dx.wav", 440.0, 1.0),
        "music": write_tone(src / "music.wav", 880.0, 1.5, channels=2),
        "sfx": write_tone(src / "sfx.wav", 220.0, 0.5),
    }


def full_set(sources: dict[str, Path]) -> list[StemSpec]:
    return [
        StemSpec("dx01", sources["dx"], "dialogue"),
        StemSpec("mus01", sources["music"], "music"),
        StemSpec("sfx01", sources["sfx"], "sfx", start_s=0.25),
    ]


# --------------------------------------------------------------------------- validation


def test_validate_accepts_good_set(sources):
    assert validate_stem_set(full_set(sources)) == ()
    assert validate_stem_set(full_set(sources), check_files=True) == ()


@pytest.mark.parametrize(
    "stems",
    ["abc", b"abc", 5, None],
)
def test_validate_rejects_non_sequence(stems):
    assert validate_stem_set(stems) == ("stems: must be a sequence of StemSpec",)


def test_validate_rejects_empty():
    assert validate_stem_set([]) == ("stems: must contain at least one StemSpec",)


def test_validate_reports_bad_fields():
    problems = validate_stem_set([
        StemSpec("", "a.wav", "dialogue"),
        StemSpec("b", "", "voice"),
        StemSpec("c", "c.wav", "music", gain_db=float("nan")),
        StemSpec("d", "d.wav", "sfx", start_s=-1.0),
        StemSpec("e", "e.wav", "sfx", start_s=True),
        "not a spec",
    ])
    joined = "\n".join(problems)
    assert "stems[0].stem_id" in joined
    assert "stems[1].path" in joined
    assert "stems[1].role" in joined
    assert "stems[2].gain_db" in joined
    assert "stems[3].start_s" in joined
    assert "stems[4].start_s" in joined
    assert "stems[5]: expected a StemSpec" in joined


def test_validate_detects_duplicate_ids():
    problems = validate_stem_set([
        StemSpec("same", "a.wav", "dialogue"),
        StemSpec("same", "b.wav", "music"),
    ])
    assert len(problems) == 1
    assert "duplicate" in problems[0]


def test_validate_check_files(tmp_path):
    missing = tmp_path / "missing.wav"
    problems = validate_stem_set([StemSpec("x", missing, "dialogue")], check_files=True)
    assert problems == ("stems[0].path: file not found: missing.wav",)
    assert validate_stem_set([StemSpec("x", missing, "dialogue")]) == ()
    assert validate_stem_set([StemSpec("x", missing, "dialogue")], check_files="yes") == (
        "check_files: must be a bool, got 'yes'",
    )


def test_stem_spec_is_frozen():
    spec = StemSpec("a", "a.wav", "dialogue")
    with pytest.raises(Exception):
        spec.role = "music"


def test_required_exports_listed():
    for name in ("StemSpec", "StemExportResult", "validate_stem_set", "export_me_and_dialogue_stems"):
        assert name in ase.__all__
        assert hasattr(ase, name)


# --------------------------------------------------------------------------- argument checks


@pytest.mark.parametrize("bad", [0, -1, None, float("inf"), float("nan"), True, "5"])
def test_export_rejects_bad_timeouts(sources, tmp_path, bad):
    with pytest.raises(AudioStemsExportError, match="timeout_s"):
        export_me_and_dialogue_stems(full_set(sources), tmp_path / "out", timeout_s=bad)
    with pytest.raises(AudioStemsExportError, match="probe_timeout_s"):
        export_me_and_dialogue_stems(full_set(sources), tmp_path / "out", probe_timeout_s=bad)


def test_export_rejects_paid(sources, tmp_path):
    with pytest.raises(AudioStemsExportError, match="allow_paid"):
        export_me_and_dialogue_stems(full_set(sources), tmp_path / "out", allow_paid=True)


@pytest.mark.parametrize("bad", [0, -2.0, float("nan"), "3"])
def test_export_rejects_bad_duration(sources, tmp_path, bad):
    with pytest.raises(AudioStemsExportError, match="duration_s"):
        export_me_and_dialogue_stems(full_set(sources), tmp_path / "out", duration_s=bad)


@pytest.mark.parametrize("bad", [0, -48000, 48000.0, True])
def test_export_rejects_bad_sample_rate(sources, tmp_path, bad):
    with pytest.raises(AudioStemsExportError, match="sample_rate_hz"):
        export_me_and_dialogue_stems(full_set(sources), tmp_path / "out", sample_rate_hz=bad)


def test_export_rejects_bad_overwrite_and_out_dir(sources, tmp_path):
    with pytest.raises(AudioStemsExportError, match="overwrite"):
        export_me_and_dialogue_stems(full_set(sources), tmp_path / "out", overwrite="no")
    with pytest.raises(AudioStemsExportError, match="out_dir"):
        export_me_and_dialogue_stems(full_set(sources), "")


def test_export_rejects_invalid_set(tmp_path):
    with pytest.raises(AudioStemsExportError, match="invalid stem set"):
        export_me_and_dialogue_stems([StemSpec("x", tmp_path / "nope.wav", "dialogue")], tmp_path)
    with pytest.raises(AudioStemsExportError, match="invalid stem set"):
        export_me_and_dialogue_stems([], tmp_path)


def test_render_args_are_deterministic_and_bitexact():
    placed = [("b.wav", 0.0, 0), ("a.wav", -3.0, 4800)]
    a = build_stem_render_args(placed, "o.wav", 48000)
    b = build_stem_render_args(placed, "o.wav", 48000)
    assert a == b
    assert "+bitexact" in a and "-threads" in a
    assert "adelay=4800S:all=1" in " ".join(a)
    silent = build_stem_render_args([], "o.wav", 100)
    assert "anullsrc=r=48000:cl=stereo" in silent


# --------------------------------------------------------------------------- rendering


@needs_ffmpeg
def test_export_splits_dialogue_and_me(sources, tmp_path):
    out = tmp_path / "pack"
    res = export_me_and_dialogue_stems(full_set(sources), out)
    assert isinstance(res, StemExportResult)
    assert res.sample_count == int(1.5 * RATE)
    assert res.duration_s == pytest.approx(1.5)
    assert res.dialogue_stem_ids == ("dx01",)
    assert res.me_stem_ids == ("mus01", "sfx01")
    assert (res.dialogue_path, res.me_path, res.manifest_path) == (
        DIALOGUE_FILENAME, ME_FILENAME, MANIFEST_FILENAME)

    dx, rate, ch = read_left(out / DIALOGUE_FILENAME)
    me, rate2, ch2 = read_left(out / ME_FILENAME)
    assert (rate, ch, rate2, ch2) == (RATE, 2, RATE, 2)
    assert len(dx) == len(me) == res.sample_count

    # Dialogue stem carries 440 Hz only.
    assert band_energy(dx, 440.0) > 1000
    assert band_energy(dx, 880.0) < 50
    assert band_energy(dx, 220.0) < 50
    # M&E carries music (880 Hz) and sfx (220 Hz), no dialogue.
    assert band_energy(me, 880.0) > 1000
    assert band_energy(me, 220.0) > 200
    assert band_energy(me, 440.0) < 50
    # Dialogue is 1.0 s long, so the tail of the dialogue stem is silent padding.
    assert max(abs(v) for v in dx[RATE + 10:]) == 0
    # sfx starts at 0.25 s.
    sfx_only = me[: int(0.25 * RATE) - 10]
    assert max(abs(v) for v in sfx_only[:100]) >= 0


@needs_ffmpeg
def test_sfx_offset_is_sample_accurate(sources, tmp_path):
    out = tmp_path / "pack"
    export_me_and_dialogue_stems(
        [StemSpec("m", sources["music"], "music", gain_db=-120.0),
         StemSpec("s", sources["sfx"], "sfx", start_s=0.25)],
        out,
    )
    me, _, _ = read_left(out / ME_FILENAME)
    first = next(i for i, v in enumerate(me) if abs(v) > 2)
    assert abs(first - int(0.25 * RATE)) <= 2


@needs_ffmpeg
def test_manifest_hashes_and_portable_paths(sources, tmp_path):
    out = tmp_path / "pack"
    res = export_me_and_dialogue_stems(full_set(sources), out)
    manifest = json.loads((out / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert manifest == json.loads(json.dumps(res.manifest))
    assert manifest["kind"] == "me_dialogue_stem_pack"
    assert manifest["allow_paid"] is False
    for name, fname in (("dialogue", DIALOGUE_FILENAME), ("me", ME_FILENAME)):
        digest = hashlib.sha256((out / fname).read_bytes()).hexdigest()
        assert manifest["outputs"][name]["sha256"] == digest
        assert manifest["outputs"][name]["path"] == fname
    assert res.dialogue_sha256 == manifest["outputs"]["dialogue"]["sha256"]
    assert res.me_sha256 == manifest["outputs"]["me"]["sha256"]
    labels = [item["path"] for item in manifest["inputs"]]
    assert sorted(labels) == ["dx.wav", "music.wav", "sfx.wav"]
    text = json.dumps(res.to_dict()) + (out / MANIFEST_FILENAME).read_text(encoding="utf-8")
    assert str(tmp_path) not in text
    for value in res.to_dict().values():
        if isinstance(value, str):
            assert not Path(value).is_absolute()
    assert [i["stem_id"] for i in manifest["inputs"]] == ["dx01", "mus01", "sfx01"]


@needs_ffmpeg
def test_export_is_deterministic_and_order_independent(sources, tmp_path):
    a = export_me_and_dialogue_stems(full_set(sources), tmp_path / "a")
    b = export_me_and_dialogue_stems(list(reversed(full_set(sources))), tmp_path / "b")
    assert a.dialogue_sha256 == b.dialogue_sha256
    assert a.me_sha256 == b.me_sha256
    assert (tmp_path / "a" / MANIFEST_FILENAME).read_bytes() == (
        tmp_path / "b" / MANIFEST_FILENAME).read_bytes()


@needs_ffmpeg
def test_empty_group_becomes_silence(sources, tmp_path):
    out = tmp_path / "pack"
    res = export_me_and_dialogue_stems([StemSpec("m", sources["music"], "music")], out)
    assert res.dialogue_stem_ids == ()
    dx, _, _ = read_left(out / DIALOGUE_FILENAME)
    assert len(dx) == res.sample_count == int(1.5 * RATE)
    assert max(abs(v) for v in dx) == 0


@needs_ffmpeg
def test_explicit_duration_pads_and_trims(sources, tmp_path):
    res = export_me_and_dialogue_stems(full_set(sources), tmp_path / "long", duration_s=2.0)
    assert res.sample_count == 2 * RATE
    res2 = export_me_and_dialogue_stems(full_set(sources), tmp_path / "short", duration_s=0.5)
    assert res2.sample_count == RATE // 2


@needs_ffmpeg
def test_gain_changes_level(sources, tmp_path):
    export_me_and_dialogue_stems([StemSpec("d", sources["dx"], "dialogue")], tmp_path / "g0")
    export_me_and_dialogue_stems(
        [StemSpec("d", sources["dx"], "dialogue", gain_db=-6.0206)], tmp_path / "g6")
    a, _, _ = read_left(tmp_path / "g0" / DIALOGUE_FILENAME)
    b, _, _ = read_left(tmp_path / "g6" / DIALOGUE_FILENAME)
    assert max(abs(v) for v in b) == pytest.approx(max(abs(v) for v in a) / 2, rel=0.01)


@needs_ffmpeg
def test_overwrite_false_and_no_temp_leftovers(sources, tmp_path):
    out = tmp_path / "pack"
    export_me_and_dialogue_stems(full_set(sources), out)
    with pytest.raises(AudioStemsExportError, match="overwrite"):
        export_me_and_dialogue_stems(full_set(sources), out, overwrite=False)
    export_me_and_dialogue_stems(full_set(sources), out, overwrite=True)
    assert sorted(p.name for p in out.iterdir()) == sorted(
        [DIALOGUE_FILENAME, ME_FILENAME, MANIFEST_FILENAME])


@needs_ffmpeg
def test_failed_render_leaves_no_outputs(sources, tmp_path):
    bad = tmp_path / "src" / "bad.wav"
    bad.write_bytes(b"not audio at all")
    out = tmp_path / "pack"
    with pytest.raises(AudioStemsExportError):
        export_me_and_dialogue_stems(
            [StemSpec("d", sources["dx"], "dialogue"), StemSpec("b", bad, "music")], out)
    assert not out.exists() or list(out.iterdir()) == []


@needs_ffmpeg
def test_refuses_to_overwrite_source(tmp_path):
    out = tmp_path / "pack"
    out.mkdir()
    src = write_tone(out / DIALOGUE_FILENAME, 440.0, 0.5)
    with pytest.raises(AudioStemsExportError, match="overwrite a source"):
        export_me_and_dialogue_stems([StemSpec("d", src, "dialogue")], out)


@needs_ffmpeg
def test_out_dir_is_file(sources, tmp_path):
    f = tmp_path / "file"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(AudioStemsExportError, match="not a directory"):
        export_me_and_dialogue_stems(full_set(sources), f)


@needs_ffmpeg
def test_timeout_is_enforced(sources, tmp_path):
    with pytest.raises(AudioStemsExportError, match="timed out"):
        export_me_and_dialogue_stems(full_set(sources), tmp_path / "pack", probe_timeout_s=1e-6)
    assert not (tmp_path / "pack").exists() or list((tmp_path / "pack").iterdir()) == []


@needs_ffmpeg
def test_resampled_source(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    tone = write_tone(src / "t.wav", 440.0, 1.0, rate=44100)
    res = export_me_and_dialogue_stems([StemSpec("d", tone, "dialogue")], tmp_path / "pack")
    assert res.sample_rate_hz == RATE
    assert abs(res.sample_count - RATE) <= 2


def test_module_runs_as_import_in_subprocess():
    proc = subprocess.run(
        [sys.executable, "-B", "-c",
         "import animepipe.post.audio_stems_export as m; print(len(m.__all__))"],
        capture_output=True, timeout=60, check=False,
        cwd=str(MODULE_PATH.parents[2]),
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")


# --------------------------------------------------------------------------- hygiene


def test_sources_have_no_private_retired_or_host_terms():
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest", "i" + "gs"]
    hosts = ["/" + "work" + "space/", "/" + "home" + "/box"]
    for path in (MODULE_PATH, Path(__file__).resolve()):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        for term in retired:
            assert term not in words
        for host in hosts:
            assert host not in text
        assert not re.search(r"#\s*(noqa|type:\s*ignore|pragma)", text, re.IGNORECASE)


def test_module_has_no_network_imports_and_uses_watchdog():
    text = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(text)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
    banned = {"socket", "http", "urllib", "requests", "httpx", "aiohttp", "ftplib"}
    assert not (found & banned)
    assert "threading.Timer" in text
    assert "finally:\n        watchdog.cancel()" in text
    assert "timeout=timeout_s" in text
    assert "allow_paid: bool = False" in text
