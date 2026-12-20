"""Unit tests for PostRecipe (post/) and ops (doctor, gc, keeper). 100% synthetic fixtures."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.ops.doctor import run_doctor
from animepipe.ops.gc import FORBIDDEN_DURABLE_DIRS, run_gc, validate_durable_path
from animepipe.ops.keeper import mark_keeper
from animepipe.post.processor import apply_post_recipe, assemble_dailies_reel, probe

FPS = 12


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _make_frames(d: Path, n: int, w: int = 320, h: int = 180, lead_dup: int = 0, trail_dup: int = 0) -> None:
    d.mkdir(parents=True, exist_ok=True)
    imgs = []
    for i in range(n):
        arr = np.zeros((h, w, 3), dtype=np.uint8)
        arr[..., 0] = 40 + i * 5
        arr[..., 1] = 90
        arr[..., 2] = 160 - i * 3
        x = 10 + i * 8
        arr[60:120, x:x + 40] = (230, 220, 200)  # moving bright block
        imgs.append(arr)
    seq = [imgs[0]] * lead_dup + imgs + [imgs[-1]] * trail_dup
    for i, a in enumerate(seq):
        Image.fromarray(a).save(d / f"f_{i:06d}.png")


def _encode(frames_dir: Path, dest: Path, with_audio: bool = False) -> Path:
    cmd = ["ffmpeg", "-y", "-v", "error", "-framerate", str(FPS), "-i", str(frames_dir / "f_%06d.png")]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-shortest", "-c:a", "aac"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "10", str(dest)]
    subprocess.run(cmd, check=True)
    return dest


def _contract(shot_id: str, **post_over) -> dict:
    post = {
        "strip_ai_audio": True,
        "dedup_frames": True,
        "hit_stop": None,
        "impact_flash": None,
        "camera_shake": None,
        "upscale": "none",
        "grade": "none",
        "loudnorm": False,
    }
    post.update(post_over)
    return {"shot_id": shot_id, "route": "PuppetRoute", "fps": FPS, "post": post}


def _decode(video: Path, d: Path) -> list[np.ndarray]:
    d.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-fps_mode", "passthrough",
                    "-start_number", "0", str(d / "f_%06d.png")], check=True)
    return [np.asarray(Image.open(p).convert("RGB")).astype(int) for p in sorted(d.glob("*.png"))]


def _vstream(p: Path) -> dict:
    return next(s for s in probe(p)["streams"] if s["codec_type"] == "video")


# ---------------------------------------------------------------- doctor

def test_doctor_passes_and_reports_components():
    rep = run_doctor()
    assert rep["passed"] is True
    by = {c["name"]: c for c in rep["checks"]}
    for name in ("python", "jsonschema", "numpy", "PIL", "ffmpeg", "ffprobe", "libx264", "yuv420p"):
        assert by[name]["status"] == "pass", (name, by[name])
    assert "rhubarb" in by and by["rhubarb"]["status"] in ("pass", "warn")
    json.dumps(rep)


# ---------------------------------------------------------------- gc

def _mk(p: Path, size: int = 100) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)


@pytest.fixture
def gc_root(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    _mk(root / "keepers" / "shotA_keeper.mp4", 50)
    _mk(root / "keepers" / "frames" / "k.png", 50)
    _mk(root / "quarantine" / "frames" / "q.png", 50)
    closed = root / "runs" / "run_closed"
    closed.mkdir(parents=True)
    (closed / "run_status.json").write_text(json.dumps({"status": "closed"}))
    _mk(closed / "shotA" / "frames" / "f_000000.png", 300)
    _mk(closed / "shotA" / "intermediates" / "i.png", 200)
    _mk(closed / "shotA" / "post" / "final.mp4", 400)
    _mk(closed / "keepers" / "frames" / "pinned.png", 70)
    opened = root / "runs" / "run_open"
    _mk(opened / "shotB" / "frames" / "f_000000.png", 500)
    (opened / "run_status.json").write_text(json.dumps({"status": "open"}))
    nostatus = root / "runs" / "run_nostatus"
    _mk(nostatus / "frames" / "f.png", 500)
    return root


def test_validate_durable_path_rejects_forbidden():
    assert FORBIDDEN_DURABLE_DIRS == {"build", "dist", "out", "coverage", "target"}
    for bad in sorted(FORBIDDEN_DURABLE_DIRS):
        with pytest.raises(ValueError):
            validate_durable_path(Path(__file__).resolve().parents[1] / bad / "x")
    validate_durable_path(Path(__file__).resolve().parents[1] / "runs" / "r1" / "post")
    validate_durable_path(Path(__file__).resolve().parents[1] / "builder" / "output")


def test_gc_dry_run_reports_without_deleting(gc_root: Path):
    rep = run_gc(gc_root)
    assert rep["dry_run"] is True
    would = set(rep["would_delete"])
    closed = gc_root / "runs" / "run_closed"
    assert would == {str(closed / "shotA" / "frames"), str(closed / "shotA" / "intermediates")}
    assert rep["reclaimable_bytes"] == 500
    assert (closed / "shotA" / "frames").exists()
    assert (gc_root / "runs" / "run_open" / "shotB" / "frames").exists()


def test_gc_real_prunes_only_closed_intermediates(gc_root: Path):
    rep = run_gc(gc_root, dry_run=False)
    closed = gc_root / "runs" / "run_closed"
    assert set(rep["deleted"]) == {str(closed / "shotA" / "frames"), str(closed / "shotA" / "intermediates")}
    assert rep["reclaimed_bytes"] == 500
    assert not (closed / "shotA" / "frames").exists()
    assert not (closed / "shotA" / "intermediates").exists()
    # pinned forever
    assert (gc_root / "keepers" / "shotA_keeper.mp4").exists()
    assert (gc_root / "keepers" / "frames" / "k.png").exists()
    assert (gc_root / "quarantine" / "frames" / "q.png").exists()
    assert (closed / "keepers" / "frames" / "pinned.png").exists()
    # open / unmarked runs skipped, final outputs kept
    assert (gc_root / "runs" / "run_open" / "shotB" / "frames").exists()
    assert (gc_root / "runs" / "run_nostatus" / "frames").exists()
    assert (closed / "shotA" / "post" / "final.mp4").exists()
    assert len(rep["skipped_open_runs"]) == 2


# ---------------------------------------------------------------- keeper

def test_mark_keeper_pins_and_writes_handoff(tmp_path: Path):
    art = tmp_path / "shotX_post.mp4"
    art.write_bytes(b"synthetic keeper bytes" * 10)
    keepers = tmp_path / "keepers"
    quote = "  yes this one is perfect  "
    h = mark_keeper("shotX", art, quote, keepers)
    digest = _sha(art)
    pinned = keepers / f"shotX_{digest[:12]}.mp4"
    assert pinned.exists() and _sha(pinned) == digest
    on_disk = json.loads((keepers / "shotX_keeper_handoff.json").read_text())
    assert on_disk == h
    assert set(on_disk) == {"shot_id", "output_path", "sha256", "leo_quote", "timestamp_utc", "target_gate"}
    assert on_disk["sha256"] == digest
    assert on_disk["leo_quote"] == quote
    assert on_disk["output_path"] == str(pinned)
    assert on_disk["target_gate"] == "Lore Protection Agent -> Lore Verifier"


def test_mark_keeper_rejects_empty_quote_and_forbidden_dir(tmp_path: Path):
    art = tmp_path / "a.mp4"
    art.write_bytes(b"abc")
    with pytest.raises(ValueError):
        mark_keeper("s", art, "   ", tmp_path / "keepers")
    with pytest.raises(ValueError):
        mark_keeper("s", art, "use this", tmp_path / "build" / "keepers")
    with pytest.raises(FileNotFoundError):
        mark_keeper("s", tmp_path / "missing.mp4", "use this", tmp_path / "keepers")


# ---------------------------------------------------------------- PostRecipe

def test_post_recipe_dedup_hit_stop_flash(tmp_path: Path):
    src_frames = tmp_path / "src"
    _make_frames(src_frames, 12, lead_dup=2, trail_dup=1)  # 15 frames total
    src = _encode(src_frames, tmp_path / "src.mp4", with_audio=True)
    out = tmp_path / "post_a"
    c = _contract("shotT1", hit_stop={"timestamp_s": 0.5, "hold_frames": 3},
                  impact_flash={"timestamp_s": 0.75})
    r = apply_post_recipe(src, c, out)
    assert r["passed"] is True, r
    assert r["stage"] == "post" and r["stochastic"] is False and r["cost_usd"] == 0.0
    assert r["shot_id"] == "shotT1"
    video = Path(r["output_paths"][0])
    assert r["output_hashes"][0] == _sha(video)
    info = probe(video)
    assert not any(s["codec_type"] == "audio" for s in info["streams"])  # AI audio stripped
    frames = _decode(video, tmp_path / "dec_a")
    # 15 - 2 leading - 1 trailing = 12, + 3 hold = 15
    assert len(frames) == 15
    audit = json.loads((out / "shotT1_post_audit.json").read_text())
    assert audit["audit"]["dedup"] == {"leading_dropped": 2, "trailing_dropped": 1}
    assert audit["audit"]["hit_stop"] == {"frame": 6, "hold_frames": 3}
    for k in range(1, 4):
        assert np.abs(frames[6 + k] - frames[6]).mean() < 3.0
    assert audit["audit"]["impact_flash"] == {"frame": 12}
    flash = frames[12]
    # H.264 smears pure black/white slightly; a silhouette frame is still bimodal.
    assert np.mean((flash <= 16) | (flash >= 239)) > 0.98
    assert flash.min() < 16 and flash.max() > 239
    assert np.abs(frames[11] - flash).mean() > 20
    assert _vstream(video)["width"] == 320


def test_post_recipe_full_finish_upscale_shake_grade_audio(tmp_path: Path):
    src_frames = tmp_path / "src"
    _make_frames(src_frames, 12, w=640, h=360)
    src = _encode(src_frames, tmp_path / "src.mp4")
    wav = tmp_path / "dlg.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=300:sample_rate=48000:duration=1.0", "-ac", "1", str(wav)], check=True)
    c = _contract("shotT2", hit_stop={"timestamp_s": 0.5, "hold_frames": 2},
                  impact_flash={"timestamp_s": 0.5},
                  camera_shake={"max_shake_px": 12, "crop_margin_px": 16, "seed": 7},
                  upscale="ffmpeg_lanczos", grade="elden_dark_fantasy", loudnorm=True)
    c["audio"] = {"path": str(wav), "sample_rate_hz": 48000, "channels": 1,
                  "license_ref": "synthetic-test", "is_voice": True}
    out = tmp_path / "post_b"
    r = apply_post_recipe(src, c, out)
    assert r["passed"] is True, r
    video = Path(r["output_paths"][0])
    vs = _vstream(video)
    assert (vs["width"], vs["height"]) == (1920, 1080)
    assert vs["pix_fmt"] == "yuv420p"
    streams = probe(video)["streams"]
    a = [s for s in streams if s["codec_type"] == "audio"]
    assert a and int(a[0]["sample_rate"]) == 48000
    audit = json.loads((out / "shotT2_post_audit.json").read_text())
    assert audit["stages"] == ["a_decode_strip_ai_audio", "b_dedup_frames", "c_temporal_punch",
                               "d_upscale_ffmpeg_lanczos", "e_camera_shake", "e_grade_elden_dark_fantasy",
                               "e_audio_mux_loudnorm", "f_ffprobe_verify"]
    # deterministic: rerun gives identical frames (video bitstream may vary only by container metadata)
    r2 = apply_post_recipe(src, c, tmp_path / "post_b2")
    f1 = _decode(video, tmp_path / "d1")
    f2 = _decode(Path(r2["output_paths"][0]), tmp_path / "d2")
    assert len(f1) == len(f2) == 14
    assert max(np.abs(x - y).mean() for x, y in zip(f1, f2)) < 1.0
    # no black borders from shake: border pixels are never pure black
    for f in f1:
        if np.mean((f <= 16) | (f >= 239)) > 0.98:
            continue  # the 1-frame silhouette impact_flash is intentionally black/white
        edges = np.concatenate([f[0], f[-1], f[:, 0], f[:, -1]])
        assert edges.max() > 10


def test_post_recipe_rejects_bad_shake_margin(tmp_path: Path):
    src_frames = tmp_path / "src"
    _make_frames(src_frames, 4)
    src = _encode(src_frames, tmp_path / "src.mp4")
    c = _contract("shotT3", camera_shake={"max_shake_px": 20, "crop_margin_px": 5, "seed": 1})
    with pytest.raises(Exception):
        apply_post_recipe(src, c, tmp_path / "post_c")


def test_assemble_dailies_reel(tmp_path: Path):
    vids = []
    for i, audio in enumerate((False, True)):
        fd = tmp_path / f"s{i}"
        _make_frames(fd, 8)
        vids.append(_encode(fd, tmp_path / f"s{i}.mp4", with_audio=audio))
    out = tmp_path / "dailies"
    r = assemble_dailies_reel(vids, [{"shot_id": "shotD1"}, {"shot_id": "shotD2"}], out)
    assert r["passed"] is True, r
    reel = out / "dailies_reel.mp4"
    assert reel.exists()
    seq = json.loads((out / "sequence.json").read_text())
    assert [e["meta"]["shot_id"] for e in seq["sequence"]] == ["shotD1", "shotD2"]
    assert r["output_hashes"][0] == _sha(reel)
    info = probe(reel)
    assert float(info["format"]["duration"]) > 1.0
    assert any(s["codec_type"] == "audio" for s in info["streams"])





def test_project_root_has_no_forbidden_durable_or_build_dirs():
    root = Path(__file__).resolve().parents[1]
    present = sorted(name for name in FORBIDDEN_DURABLE_DIRS if (root / name).exists())
    assert not present, f"forbidden durable dirs at project root: {present}"
    leftovers = sorted(
        p.name for p in root.iterdir()
        if p.name == "animepipe.egg-info" or p.name == ".ruff_cache"
    )
    assert not leftovers, f"build/lint leftovers at project root: {leftovers}"
