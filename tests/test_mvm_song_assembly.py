"""W2-C song-assembly mode (BUILD-WAVES section 3.4 row W2-C). Synthetic media only."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from animepipe.lipsync.song_sidecar import build_song_sidecar, serialize_song_sidecar, validate_song_sidecar
from animepipe.post import processor
from animepipe.post.song_assembly import (
    SAMPLES_PER_FRAME,
    SongAssemblyError,
    assemble_song,
    measure_loudness,
)

ROOT = Path(__file__).resolve().parents[1]
FPS = 24
TOTAL = 48000 * 24


def _ff(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", *args], check=True)


def _clip(dest: Path, source: str, frames: int, audio: bool = False) -> Path:
    args = ["-f", "lavfi", "-i", f"{source}=size=320x180:rate=24"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000"]
    args += ["-frames:v", str(frames)]
    if audio:
        args += ["-shortest", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-threads", "1", "-x264-params", "threads=1:sliced-threads=0",
             "-pix_fmt", "yuv420p", str(dest)]
    _ff(args)
    return dest


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class Song:
    def __init__(self, d: Path) -> None:
        self.dir = d
        d.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-B", str(ROOT / "tests/fixtures/make_synthetic_song.py"),
                        "--output-dir", str(d / "fx")], check=True, cwd=ROOT)
        self.master = d / "fx" / "master.wav"
        self.shot_a = _clip(d / "shot_a.mp4", "testsrc", 600)
        self.shot_b = _clip(d / "shot_b.mp4", "testsrc2", 600, audio=True)
        self.story = _clip(d / "story_x.mp4", "smptebars", 120, audio=True)
        doc = build_song_sidecar(self.master, license_ref="synthetic-test", sidecar_id="synthetic_song", base_dir=d)
        doc["story_clips"] = [{"clip_id": "story_x", "path": "story_x.mp4", "sha256": _sha(self.story)}]
        self.sidecar = d / "song_sidecar.json"
        self.sidecar.write_text(serialize_song_sidecar(validate_song_sidecar(doc)), encoding="utf-8")
        self.cuts = [
            {"cut_id": "shot_a1", "clip": "shot_a.mp4", "start_sample": 0, "end_sample": 480000},
            {"cut_id": "story_x", "kind": "story_intercut", "clip": "story_x.mp4",
             "start_sample": 480000, "end_sample": 640000},
            {"cut_id": "shot_b1", "clip": "shot_b.mp4", "start_sample": 640000, "end_sample": TOTAL},
        ]


_SONG: dict[str, Song] = {}


@pytest.fixture(scope="module")
def song(tmp_path_factory: pytest.TempPathFactory) -> Song:
    if "s" not in _SONG:
        _SONG["s"] = Song(tmp_path_factory.mktemp("w2c_song"))
    return _SONG["s"]


def _pcm_from_video(path: Path, channels: int) -> np.ndarray:
    proc = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0",
                           "-f", "s16le", "-"], check=True, stdout=subprocess.PIPE)
    return np.frombuffer(proc.stdout, dtype="<i2").reshape(-1, channels)


def _wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, w.getnchannels())


def _frames(path: Path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                          "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)],
                         check=True, stdout=subprocess.PIPE, text=True)
    return int(out.stdout.strip())


def _assemble(song: Song, out: Path, cuts=None) -> dict:
    return assemble_song(song.cuts if cuts is None else cuts, song.master, song.sidecar, out)


def test_output_audio_equals_master_timeline_by_sample_count(song: Song, tmp_path: Path) -> None:
    out = tmp_path / "o"
    receipt = _assemble(song, out)
    assert receipt["passed"], receipt["errors"]
    audio = _pcm_from_video(out / "song_assembly.mp4", 1)
    assert audio.shape[0] == TOTAL == 1_152_000
    frames = _frames(out / "song_assembly.mp4")
    assert frames == 576
    assert SAMPLES_PER_FRAME == 2000
    assert frames * SAMPLES_PER_FRAME == audio.shape[0]
    assert np.array_equal(audio, _wav(out / "song_master_normalized.wav"))
    assert _wav(song.master).shape[0] == audio.shape[0]


def test_master_is_the_only_audio_clip_audio_is_dropped(song: Song, tmp_path: Path) -> None:
    out = tmp_path / "o"
    _assemble(song, out)
    streams = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json",
                                         str(out / "song_assembly.mp4")], check=True,
                                        stdout=subprocess.PIPE).stdout)["streams"]
    audio = [s for s in streams if s["codec_type"] == "audio"]
    assert len(audio) == 1 and audio[0]["codec_name"] == "pcm_s16le" and audio[0]["sample_rate"] == "48000"
    norm = _wav(out / "song_master_normalized.wav")[:, 0].astype(float)
    master = _wav(song.master)[:, 0].astype(float)
    assert float(np.corrcoef(norm, master)[0, 1]) > 0.99


def test_loudness_within_tolerance_of_minus_14_lufs_and_peak_ceiling(song: Song, tmp_path: Path) -> None:
    out = tmp_path / "o"
    _assemble(song, out)
    audit = json.loads((out / "song_assembly_audit.json").read_text())
    integrated, tp = measure_loudness(out / "song_assembly.mp4")
    assert abs(integrated - (-14.0)) <= 1.0  # tolerance_lu 1.0, loudness_presets.py:88; audio_mix.py:64
    assert tp <= -1.5
    assert audit["loudness"]["tolerance_lu"] == 1.0
    assert abs(audit["loudness"]["output_integrated_lufs"] - integrated) < 0.05


def test_story_intercut_recorded_as_finished_clip_with_lip_sync_disabled(song: Song, tmp_path: Path) -> None:
    out = tmp_path / "o"
    _assemble(song, out)
    cuts = json.loads((out / "song_cut_list.json").read_text())["cuts"]
    story = [c for c in cuts if c["kind"] == "story_intercut"]
    assert len(story) == 1 and story[0]["cut_id"] == "story_x"
    assert story[0]["lip_sync_enabled"] is False
    assert story[0]["record_start_frame"] == 240 and story[0]["record_end_frame"] == 320


def test_story_intercut_with_lip_sync_enabled_is_rejected(song: Song, tmp_path: Path) -> None:
    cuts = [dict(c) for c in song.cuts]
    cuts[1]["lip_sync_enabled"] = True
    with pytest.raises(SongAssemblyError, match="lip sync disabled"):
        _assemble(song, tmp_path / "o", cuts)


def test_story_intercut_must_match_sidecar_story_clip_hash(song: Song, tmp_path: Path) -> None:
    cuts = [dict(c) for c in song.cuts]
    cuts[1]["clip"] = "shot_a.mp4"
    with pytest.raises(SongAssemblyError, match="sha256"):
        _assemble(song, tmp_path / "o", cuts)


@pytest.mark.parametrize("mutate,match", [
    (lambda c: c[1].__setitem__("start_sample", 480001), "gap or overlap"),
    (lambda c: c[2].__setitem__("end_sample", TOTAL - 2000), "master ends"),
    (lambda c: c[0].__setitem__("start_sample", 1), "gap or overlap"),
])
def test_gaps_overlaps_and_short_coverage_are_rejected(song: Song, tmp_path: Path, mutate, match) -> None:
    cuts = [dict(c) for c in song.cuts]
    mutate(cuts)
    with pytest.raises(SongAssemblyError, match=match):
        _assemble(song, tmp_path / "o", cuts)


def test_master_hash_must_match_sidecar(song: Song, tmp_path: Path) -> None:
    other = tmp_path / "other.wav"
    data = bytearray(song.master.read_bytes())
    data[-2:] = b"\x01\x00"
    other.write_bytes(bytes(data))
    with pytest.raises(SongAssemblyError, match="sha256"):
        assemble_song(song.cuts, other, song.sidecar, tmp_path / "o")


def test_receipt_is_written_and_stage_receipt_shaped(song: Song, tmp_path: Path) -> None:
    out = tmp_path / "o"
    receipt = _assemble(song, out)
    saved = json.loads((out / "song_assembly_receipt.json").read_text())
    assert saved == receipt
    schema = json.loads((ROOT / "animepipe/contract/schemas/stage_receipt.schema.json").read_text())
    assert set(schema["required"]) <= set(receipt)
    assert set(receipt) <= set(schema["properties"])
    assert receipt["stage"] == "song_assembly" and receipt["stochastic"] is False
    assert receipt["cost_usd"] == 0.0
    for p, h in zip(receipt["output_paths"], receipt["output_hashes"]):
        assert _sha(Path(p)) == h


def test_cut_list_is_contiguous_and_relative(song: Song, tmp_path: Path) -> None:
    out = tmp_path / "o"
    _assemble(song, out)
    cl = json.loads((out / "song_cut_list.json").read_text())
    assert cl["format"] == "animepipe.song_cut_list" and cl["format_version"] == 1
    cuts = cl["cuts"]
    assert cuts[0]["start_sample"] == 0 and cuts[-1]["end_sample"] == cl["total_samples"] == TOTAL
    for a, b in zip(cuts, cuts[1:]):
        assert a["end_sample"] == b["start_sample"]
        assert a["record_end_frame"] == b["record_start_frame"]
    assert cuts[-1]["record_end_frame"] == cl["total_frames"] == 576
    for c in cuts:
        assert not Path(c["clip"]).is_absolute()
        assert (out / c["clip"]).is_file()
        assert c["source_out_frame"] - c["source_in_frame"] == c["frames"]
        assert c["clip_audio"] == "dropped"


def _media_hashes(out: Path) -> dict[str, str]:
    return {n: _sha(out / n) for n in ("song_assembly.mp4", "song_master_normalized.wav", "song_cut_list.json")}


def test_output_is_deterministic_across_reruns(song: Song, tmp_path: Path) -> None:
    _assemble(song, tmp_path / "a")
    _assemble(song, tmp_path / "b")
    assert _media_hashes(tmp_path / "a") == _media_hashes(tmp_path / "b")


TASKSET = shutil.which("taskset")


@pytest.mark.skipif(TASKSET is None, reason="taskset not available")
def test_output_is_deterministic_across_1_and_4_cpus(song: Song, tmp_path: Path) -> None:
    code = (
        "import json,sys; from animepipe.post.song_assembly import assemble_song;"
        "a=json.loads(sys.argv[1]); r=assemble_song(a['cuts'], a['master'], a['sidecar'], sys.argv[2]);"
        "sys.exit(0 if r['passed'] else 3)"
    )
    args = json.dumps({"cuts": song.cuts, "master": str(song.master), "sidecar": str(song.sidecar)})
    for cpus, name in (("0", "one"), ("0-3", "four")):
        subprocess.run([TASKSET, "-c", cpus, sys.executable, "-B", "-c", code, args, str(tmp_path / name)],
                       check=True, cwd=ROOT)
    assert _media_hashes(tmp_path / "one") == _media_hashes(tmp_path / "four")


# --- processor hook: post.loudnorm forced off for music-video shots -------------------------------

def _post_contract(loudnorm: bool, lip_sync: dict | None) -> dict:
    c = {"shot_id": "shotP", "route": "PuppetRoute", "fps": FPS, "post": {
        "strip_ai_audio": True, "dedup_frames": False, "hit_stop": None, "impact_flash": None,
        "camera_shake": None, "upscale": "none", "grade": "none", "loudnorm": loudnorm}}
    if lip_sync is not None:
        c["lip_sync"] = lip_sync
    return c


def _post_audio(video: Path) -> bytes:
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-map", "0:a:0",
                           "-f", "s16le", "-"], check=True, stdout=subprocess.PIPE).stdout


def _stages(out: Path) -> list[str]:
    return json.loads((out / "shotP_post_audit.json").read_text())["stages"]


@pytest.fixture(scope="module")
def post_loudness(song: Song, tmp_path_factory: pytest.TempPathFactory) -> dict:
    d = tmp_path_factory.mktemp("w2c_post_loudness")
    wav = d / "quiet.wav"
    _ff(["-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=2", "-af", "volume=-20dB", str(wav)])
    results = {}
    for name, loud, lip in (("plain_off", False, None), ("plain_on", True, None),
                            ("dialogue_on", True, {"mode": "dialogue", "start_sample": 0}),
                            ("mv_on", True, {"mode": "sing", "start_sample": 0}),
                            ("sidecar_on", True, {"song_sidecar_ref": "song_sidecar.json", "start_sample": 0}),
                            ("story_on", True, {"enabled": False, "song_sidecar_ref": "song_sidecar.json"})):
        c = _post_contract(loud, lip)
        c["audio"] = {"path": str(wav), "sample_rate_hz": 48000, "channels": 1,
                      "license_ref": "synthetic-test", "is_voice": True}
        r = processor.apply_post_recipe(song.shot_a, c, d / name)
        assert r["passed"], r
        results[name] = (_post_audio(Path(r["output_paths"][0])), d / name)
    return results


def test_dialogue_shot_with_lip_sync_gets_per_shot_loudnorm(post_loudness: dict) -> None:
    # C6 forces post.loudnorm off on music-video shots only; dialogue keeps per-shot loudnorm.
    assert post_loudness["dialogue_on"][0] == post_loudness["plain_on"][0]
    assert post_loudness["dialogue_on"][0] != post_loudness["plain_off"][0]
    assert "e_audio_mux_loudnorm" in _stages(post_loudness["dialogue_on"][1])


@pytest.mark.parametrize("name", ["mv_on", "sidecar_on", "story_on"])
def test_music_video_shot_forces_post_loudnorm_off(post_loudness: dict, name: str) -> None:
    assert post_loudness["plain_on"][0] != post_loudness["plain_off"][0]
    assert "e_audio_mux_loudnorm" in _stages(post_loudness["plain_on"][1])
    assert post_loudness[name][0] == post_loudness["plain_off"][0]
    assert "e_audio_mux_loudnorm" not in _stages(post_loudness[name][1])


@pytest.mark.parametrize("contract,expected", [
    ({"lip_sync": {"mode": "sing"}}, True),
    ({"lip_sync": {"song_sidecar_ref": "song_sidecar.json"}}, True),
    ({"lip_sync": {"mode": "dialogue"}}, False),
    ({"lip_sync": {}}, False),
    ({}, False),
    ({"lip_sync": None}, False),
])
def test_is_music_video_shot_uses_mode_or_song_sidecar(contract: dict, expected: bool) -> None:
    assert processor.is_music_video_shot(contract) is expected
