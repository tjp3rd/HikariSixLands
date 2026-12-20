"""End-to-end CLI tests for all 13 animepipe v1.3 Wave 5 subcommands."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from animepipe.contract.episode_manifest import build_episode_manifest

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(
    FFMPEG is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe missing",
)


def _run_cli(*args: str, cwd: Path | None = None) -> tuple[int, dict[str, Any]]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "animepipe.cli", *args],
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert proc.stdout.strip(), f"empty stdout (rc={proc.returncode}, stderr={proc.stderr})"
    return proc.returncode, json.loads(proc.stdout)


def _make_clip(path: Path, width: int = 320, height: int = 180, fps: int = 24, duration_s: float = 1.0) -> None:
    assert FFMPEG is not None
    cmd = [
        FFMPEG,
        "-v", "error",
        "-y",
        "-f", "lavfi",
        "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={duration_s}",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-pix_fmt", "yuv420p",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr


def test_cli_brief_compile_shot_and_sequence(tmp_path: Path) -> None:
    brief = {
        "brief_id": "syn_brief_01",
        "fps": 24,
        "resolution": {"width": 1280, "height": 720},
        "shots": [
            {
                "shot_id": "shot_01",
                "duration_s": 2.5,
                "route": "PuppetRoute",
                "asset_pack": "pack_a",
                "prompt": "synthetic dawn scene",
            },
            {
                "shot_id": "shot_02",
                "duration_s": 3.0,
                "route": "PuppetRoute",
                "asset_pack": "pack_a",
                "prompt": "synthetic dusk scene",
            },
        ],
    }
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(json.dumps(brief), encoding="utf-8")
    out_seq = tmp_path / "compiled_seq.json"

    rc, data = _run_cli("brief-compile", "--brief", str(brief_path), "--mode", "sequence", "--output", str(out_seq))
    assert rc == 0, data
    assert data["command"] == "brief-compile"
    assert data["passed"] is True
    assert out_seq.is_file()

    shot_brief = dict(brief, shots=[brief["shots"][0]])
    shot_brief_path = tmp_path / "shot_brief.json"
    shot_brief_path.write_text(json.dumps(shot_brief), encoding="utf-8")
    rc_shot, data_shot = _run_cli("brief-compile", "--brief", str(shot_brief_path), "--mode", "shot")
    assert rc_shot == 0, data_shot
    assert data_shot["result"]["budget"]["allow_paid"] is False

    bad_path = tmp_path / "bad_brief.json"
    bad_path.write_text(json.dumps({"brief_id": "", "shots": []}), encoding="utf-8")
    rc_bad, data_bad = _run_cli("brief-compile", "--brief", str(bad_path))
    assert rc_bad == 1
    assert data_bad["passed"] is False


@needs_ffmpeg
def test_cli_reframe_teaser_thumbnail_and_caption_burnin(tmp_path: Path) -> None:
    clip1 = tmp_path / "clip1.mp4"
    clip2 = tmp_path / "clip2.mp4"
    _make_clip(clip1, 320, 180, 24, 8.0)
    _make_clip(clip2, 320, 180, 24, 8.0)

    # 1. reframe
    reframed = tmp_path / "vertical.mp4"
    rc, data = _run_cli(
        "reframe",
        "--input", str(clip1),
        "--output", str(reframed),
        "--preset", "9:16",
        "--width", "180",
        "--height", "320",
        "--no-audio",
    )
    assert rc == 0, data
    assert data["command"] == "reframe"
    assert data["out_width"] == 180 and data["out_height"] == 320
    assert reframed.is_file()

    # 2. teaser (15s target from two 8s clips)
    shots_doc = [
        {"shot_id": "s1", "path": clip1.name, "duration_s": 8.0, "energy": 0.9},
        {"shot_id": "s2", "path": clip2.name, "duration_s": 8.0, "energy": 0.7},
    ]
    shots_json = tmp_path / "shots.json"
    shots_json.write_text(json.dumps(shots_doc), encoding="utf-8")
    teaser_out = tmp_path / "teaser.mp4"
    rc_t, data_t = _run_cli(
        "teaser",
        "--shots", str(shots_json),
        "--output", str(teaser_out),
        "--target-s", "15",
        "--width", "320",
        "--height", "180",
        "--no-audio",
    )
    assert rc_t == 0, data_t
    assert data_t["command"] == "teaser"
    assert teaser_out.is_file()

    # 3. thumbnail (hero + candidates)
    short_clip = tmp_path / "short.mp4"
    _make_clip(short_clip, 160, 120, 24, 1.0)
    hero_png = tmp_path / "hero.png"
    rc_th, data_th = _run_cli("thumbnail", "--video", str(short_clip), "--output", str(hero_png))
    assert rc_th == 0, data_th
    assert data_th["mode"] == "hero"
    assert hero_png.is_file()

    cand_dir = tmp_path / "thumb_cands"
    rc_tc, data_tc = _run_cli("thumbnail", "--video", str(short_clip), "--output", str(cand_dir), "--count", "3")
    assert rc_tc == 0, data_tc
    assert data_tc["mode"] == "candidates"
    assert data_tc["candidate_count"] >= 1

    # 4. caption-burnin (use 640x360 so default 120px/80px safe margins fit cleanly)
    cap_src = tmp_path / "cap_src.mp4"
    _make_clip(cap_src, 640, 360, 24, 1.0)
    srt = tmp_path / "captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,900\nSynthetic Line\n", encoding="utf-8")
    captioned = tmp_path / "captioned.mp4"
    rc_cb, data_cb = _run_cli(
        "caption-burnin",
        "--input", str(cap_src),
        "--srt", str(srt),
        "--output", str(captioned),
        "--font-size", "18",
    )
    assert rc_cb == 0, data_cb
    assert data_cb["command"] == "caption-burnin"
    assert data_cb["cue_count"] == 1
    assert captioned.is_file()


@needs_ffmpeg
def test_cli_provenance_release_package_and_delivery_audit(tmp_path: Path) -> None:
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    clip = assets_dir / "master.mp4"
    _make_clip(clip, 160, 120, 24, 0.5)
    thumb = assets_dir / "hero.png"
    thumb.write_bytes(b"PNG-SYNTHETIC-CLI")

    ledger_path = assets_dir / "provenance.json"
    for name in ("master.mp4", "hero.png"):
        rc, data = _run_cli(
            "provenance",
            "--action", "record",
            "--ledger", str(ledger_path),
            "--root", str(assets_dir),
            "--asset", name,
            "--origin", "local synthetic",
            "--clearance", "cleared",
        )
        assert rc == 0, data
        assert data["passed"] is True

    rc_v, data_v = _run_cli(
        "provenance", "--action", "verify", "--ledger", str(ledger_path), "--root", str(assets_dir)
    )
    assert rc_v == 0, data_v
    assert data_v["passed"] is True

    rc_c, data_c = _run_cli("provenance", "--action", "clearance", "--ledger", str(ledger_path))
    assert rc_c == 0, data_c
    assert data_c["passed"] is True

    # Build nested release package via CLI
    artifacts_json = tmp_path / "artifacts.json"
    artifacts_json.write_text(
        json.dumps({
            "video/master.mp4": str(clip),
            "thumbs/hero.png": str(thumb),
            "provenance.json": str(ledger_path),
        }),
        encoding="utf-8",
    )
    rel_out = tmp_path / "releases"
    rc_rp, data_rp = _run_cli(
        "release-package",
        "--release-id", "cli_v13_rel",
        "--artifacts", str(artifacts_json),
        "--output-dir", str(rel_out),
        "--archive",
    )
    assert rc_rp == 0, data_rp
    assert data_rp["mode"] == "build"
    assert data_rp["archive_path"] == "cli_v13_rel.tar.gz"

    pkg_dir = rel_out / data_rp["safe_release_id"]
    rc_rv, data_rv = _run_cli("release-package", "--verify", str(pkg_dir))
    assert rc_rv == 0, data_rv
    assert data_rv["mode"] == "verify"
    assert data_rv["passed"] is True

    # Audit nested release package with provenance required
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps({"width": 160, "height": 120, "fps": 24.0}), encoding="utf-8")
    rc_da, data_da = _run_cli(
        "delivery-audit",
        "--package-dir", str(pkg_dir),
        "--spec", str(spec_path),
        "--require-provenance",
    )
    assert rc_da == 0, data_da
    assert data_da["passed"] is True


def test_cli_episode_validate_migrate_hook_pacing_safe_zone_and_telemetry(tmp_path: Path) -> None:
    # 1. episode-validate
    manifest = build_episode_manifest(
        "ep_01",
        [
            {"scene_id": "sc_01", "sequence_path": "scenes/sc_01/sequence.json", "duration_s": 12.0},
            {"scene_id": "sc_02", "sequence_path": "scenes/sc_02/sequence.json", "duration_s": 18.0},
        ],
        season_id="s01",
        episode_number=1,
        title="Synthetic Episode",
        fps=24,
    )
    ep_path = tmp_path / "episode.json"
    ep_path.write_text(json.dumps(manifest), encoding="utf-8")
    rc_ep, data_ep = _run_cli("episode-validate", "--manifest", str(ep_path))
    assert rc_ep == 0, data_ep
    assert data_ep["passed"] is True
    assert data_ep["total_duration_s"] == pytest.approx(30.0)

    # 2. migrate-contract
    fixture = Path(__file__).resolve().parent / "fixtures" / "synthetic_3shot" / "shot_01_dialogue.json"
    legacy_shot = json.loads(fixture.read_text(encoding="utf-8"))
    legacy_shot["version"] = "v0"
    legacy_shot["resolution"] = {"width": 1281, "height": 719}
    legacy_shot["post"]["upscale"] = "realesrgan"
    legacy_shot.pop("budget", None)
    legacy_shot.pop("fps", None)
    legacy_path = tmp_path / "legacy_shot.json"
    legacy_path.write_text(json.dumps(legacy_shot), encoding="utf-8")
    migrated_out = tmp_path / "migrated_shot.json"
    rc_mc, data_mc = _run_cli(
        "migrate-contract",
        "--input", str(legacy_path),
        "--kind", "shot",
        "--output", str(migrated_out),
    )
    assert rc_mc == 0, data_mc
    assert data_mc["passed"] is True
    assert data_mc["target_version"] == "v1.2"
    assert migrated_out.is_file()

    # 3. hook-pacing
    rc_hp, data_hp = _run_cli(
        "hook-pacing",
        "--durations", "1.2", "1.5", "1.8", "2.0", "1.6",
        "--format", "short",
    )
    assert rc_hp == 0, data_hp
    assert data_hp["command"] == "hook-pacing"
    assert data_hp["passed"] is True

    # 4. safe-zone
    elements = [
        {"name": "subtitle", "x": 200, "y": 900, "width": 680, "height": 120},
    ]
    el_path = tmp_path / "elements.json"
    el_path.write_text(json.dumps(elements), encoding="utf-8")
    rc_sz, data_sz = _run_cli(
        "safe-zone",
        "--elements", str(el_path),
        "--platform", "vertical_short",
        "--width", "1080",
        "--height", "1920",
    )
    assert rc_sz == 0, data_sz
    assert data_sz["passed"] is True

    # 5. telemetry-digest
    rep1 = tmp_path / "run_report_1.json"
    rep1.write_text(
        json.dumps({
            "run_id": "run_001",
            "shots_total": 3,
            "shots_passed": 3,
            "shots_failed": 0,
            "cache_hits": 2,
            "cache_misses": 1,
            "total_duration_s": 4.5,
            "total_cost_usd": 0.0,
        }),
        encoding="utf-8",
    )
    md_out = tmp_path / "digest.md"
    rc_td, data_td = _run_cli(
        "telemetry-digest",
        "--reports", str(rep1),
        "--markdown", str(md_out),
    )
    assert rc_td == 0, data_td
    assert data_td["passed"] is True
    assert md_out.is_file()
