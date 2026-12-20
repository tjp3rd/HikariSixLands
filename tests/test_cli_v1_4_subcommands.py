"""End-to-end CLI tests for all 13 animepipe v1.4 Wave 6 subcommands + Wave 5 nit regressions."""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

import pytest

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


def _make_wav(path: Path, freq_hz: float = 440.0, duration_s: float = 0.5, amp: float = 0.25, sr: int = 48000) -> None:
    n = int(sr * duration_s)
    frames = bytearray()
    for i in range(n):
        v = int(max(-1.0, min(1.0, amp * math.sin(2.0 * math.pi * freq_hz * i / sr))) * 32767)
        frames += struct.pack("<h", v)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))


def _make_clip(path: Path, width: int = 160, height: int = 90, fps: int = 12, duration_s: float = 0.5) -> None:
    assert FFMPEG is not None
    cmd = [
        FFMPEG,
        "-v", "error",
        "-y",
        "-f", "lavfi",
        "-i", f"color=c=0x223344:size={width}x{height}:rate={fps}:duration={duration_s}",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-pix_fmt", "yuv420p",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr


def test_cli_provenance_creates_nested_ledger_parent_dir(tmp_path: Path) -> None:
    asset = tmp_path / "clip.txt"
    asset.write_text("synthetic", encoding="utf-8")
    nested_ledger = tmp_path / "nested" / "deep" / "provenance.json"
    assert not nested_ledger.parent.exists()

    rc, data = _run_cli(
        "provenance",
        "--action", "record",
        "--ledger", str(nested_ledger),
        "--root", str(tmp_path),
        "--asset", str(asset),
        "--origin", "local synthetic",
        "--clearance", "cleared",
    )
    assert rc == 0, data
    assert data["passed"] is True
    assert nested_ledger.is_file()


def test_cli_fan_triage_accept_and_reject(tmp_path: Path) -> None:
    ok_prompt = tmp_path / "ok.json"
    ok_prompt.write_text(
        json.dumps({
            "prompt_id": "fp_01",
            "author_id": "fan_01",
            "text": "Could we see a wide shot of the mountain ridge at dusk?",
            "submitted_at_s": 1000.0,
        }),
        encoding="utf-8",
    )
    rc, data = _run_cli("fan-triage", "--prompt", str(ok_prompt), "--reply", "Thanks for the idea!")
    assert rc == 0, data
    assert data["command"] == "fan-triage"
    assert data["passed"] is True
    assert data["decision"]["decision"] == "accept"
    assert data["response_pack"]["reply_text"] == "Thanks for the idea!"

    bad_prompt = tmp_path / "bad.json"
    bad_prompt.write_text(
        json.dumps({
            "prompt_id": "fp_02",
            "author_id": "fan_02",
            "text": "Visit https://example.com and spend $50 now",
            "submitted_at_s": 1005.0,
        }),
        encoding="utf-8",
    )
    rc2, data2 = _run_cli("fan-triage", "--prompt", str(bad_prompt))
    assert rc2 == 1, data2
    assert data2["passed"] is False
    assert data2["decision"]["decision"] == "reject"


def test_cli_playbook_export(tmp_path: Path) -> None:
    channels = tmp_path / "channels.json"
    channels.write_text(
        json.dumps([{"channel_id": "vertical_short", "aspect_ratios": ["9:16"], "max_duration_s": 60.0}]),
        encoding="utf-8",
    )
    items = tmp_path / "items.json"
    items.write_text(
        json.dumps([
            {
                "item_id": "clip_01",
                "path": "clips/clip_01.mp4",
                "aspect_ratio": "9:16",
                "duration_s": 15.0,
                "clearance": "cleared",
            }
        ]),
        encoding="utf-8",
    )
    out_bundle = tmp_path / "nested" / "playbook.json"
    rc, data = _run_cli(
        "playbook-export",
        "--channels", str(channels),
        "--items", str(items),
        "--bundle-id", "ep01_pb",
        "--output", str(out_bundle),
    )
    assert rc == 0, data
    assert data["command"] == "playbook-export"
    assert data["passed"] is True
    assert out_bundle.is_file()


def test_cli_localize_validate_and_parity(tmp_path: Path) -> None:
    pack = {
        "content_id": "ep01",
        "source_locale": "en",
        "tracks": [
            {"locale": "en", "kind": "subtitle", "path": "subs/en.srt", "line_ids": ["l1", "l2"], "duration_s": 10.0},
            {"locale": "ja", "kind": "subtitle", "path": "subs/ja.srt", "line_ids": ["l1", "l2"], "duration_s": 10.1},
        ],
    }
    pack_path = tmp_path / "loc.json"
    pack_path.write_text(json.dumps(pack), encoding="utf-8")

    rc, data = _run_cli("localize-validate", "--pack", str(pack_path), "--check-parity")
    assert rc == 0, data
    assert data["command"] == "localize-validate"
    assert data["passed"] is True
    assert data["parity"]["passed"] is True


def test_cli_cast_validate_and_resolve(tmp_path: Path) -> None:
    sheet = {
        "sheet_id": "ep01_cast",
        "entries": [
            {
                "entry_id": "hero_a",
                "kind": "character",
                "label": "Hero A",
                "asset_pack_path": "packs/hero_a",
                "variants": ["default", "cloak"],
                "default_variant": "default",
                "aliases": ["a"],
            }
        ],
    }
    shot = {"shot_id": "s01", "cast": [{"entry_id": "a", "variant": "cloak"}]}
    sheet_path = tmp_path / "cast.json"
    shot_path = tmp_path / "shot.json"
    sheet_path.write_text(json.dumps(sheet), encoding="utf-8")
    shot_path.write_text(json.dumps(shot), encoding="utf-8")

    rc, data = _run_cli("cast-validate", "--sheet", str(sheet_path), "--shot", str(shot_path))
    assert rc == 0, data
    assert data["command"] == "cast-validate"
    assert data["passed"] is True
    assert data["resolved_shot"]["resolved"][0]["entry_id"] == "hero_a"


def test_cli_chapters_export(tmp_path: Path) -> None:
    chapters = tmp_path / "chapters.json"
    chapters.write_text(
        json.dumps({
            "track_id": "ep01_ch",
            "duration_s": 90.0,
            "chapters": [
                {"title": "Cold Open", "start_s": 0.0, "end_s": 30.0},
                {"title": "Act One", "start_s": 30.0, "end_s": 60.0},
                {"title": "Credits", "start_s": 60.0, "end_s": 90.0},
            ],
        }),
        encoding="utf-8",
    )
    out_ff = tmp_path / "exports" / "chapters.ffmeta"
    rc, data = _run_cli(
        "chapters-export",
        "--chapters", str(chapters),
        "--format", "ffmetadata",
        "--output", str(out_ff),
    )
    assert rc == 0, data
    assert data["command"] == "chapters-export"
    assert data["passed"] is True
    assert ";FFMETADATA1" in data["ffmetadata"]
    assert out_ff.is_file()


def test_cli_dialogue_timing(tmp_path: Path) -> None:
    lines = tmp_path / "lines.json"
    lines.write_text(
        json.dumps([
            {"line_id": "l1", "speaker": "a", "text": "Hold the line at the ridge."},
            {"line_id": "l2", "speaker": "b", "text": "Storm is closing fast."},
        ]),
        encoding="utf-8",
    )
    out_path = tmp_path / "timing" / "beats.json"
    rc, data = _run_cli(
        "dialogue-timing",
        "--lines", str(lines),
        "--fps", "24",
        "--output", str(out_path),
    )
    assert rc == 0, data
    assert data["command"] == "dialogue-timing"
    assert data["passed"] is True
    assert data["beat_count"] == 2
    assert out_path.is_file()


@needs_ffmpeg
def test_cli_stems_export(tmp_path: Path) -> None:
    dlg = tmp_path / "dlg.wav"
    mus = tmp_path / "mus.wav"
    _make_wav(dlg, freq_hz=440.0, duration_s=0.4)
    _make_wav(mus, freq_hz=220.0, duration_s=0.4)
    stems_json = tmp_path / "stems.json"
    stems_json.write_text(
        json.dumps([
            {"stem_id": "dlg_01", "path": "dlg.wav", "role": "dialogue"},
            {"stem_id": "mus_01", "path": "mus.wav", "role": "music"},
        ]),
        encoding="utf-8",
    )
    out_dir = tmp_path / "exported_stems"
    rc, data = _run_cli("stems-export", "--stems", str(stems_json), "--output-dir", str(out_dir))
    assert rc == 0, data
    assert data["command"] == "stems-export"
    assert data["passed"] is True
    assert (out_dir / data["dialogue_path"]).is_file()
    assert (out_dir / data["me_path"]).is_file()


@needs_ffmpeg
def test_cli_gif_preview(tmp_path: Path) -> None:
    src = tmp_path / "src.mp4"
    _make_clip(src)
    out_gif = tmp_path / "previews" / "out.gif"
    rc, data = _run_cli(
        "gif-preview",
        "--source", str(src),
        "--output", str(out_gif),
        "--format", "gif",
        "--fps", "8",
        "--width", "120",
    )
    assert rc == 0, data
    assert data["command"] == "gif-preview"
    assert data["passed"] is True
    assert data["format"] == "gif"
    assert out_gif.is_file()


@needs_ffmpeg
def test_cli_end_card_frame_and_video(tmp_path: Path) -> None:
    out_png = tmp_path / "cards" / "card.png"
    rc, data = _run_cli(
        "end-card",
        "--output", str(out_png),
        "--mode", "frame",
        "--width", "320",
        "--height", "180",
        "--title", "Episode Complete",
        "--cta", "Watch Next",
    )
    assert rc == 0, data
    assert data["command"] == "end-card"
    assert data["mode"] == "frame"
    assert data["passed"] is True
    assert out_png.is_file()

    out_mp4 = tmp_path / "cards" / "card.mp4"
    rc2, data2 = _run_cli(
        "end-card",
        "--output", str(out_mp4),
        "--mode", "video",
        "--width", "320",
        "--height", "180",
        "--duration-s", "0.5",
        "--fps", "12",
        "--title", "Next Episode",
    )
    assert rc2 == 0, data2
    assert data2["mode"] == "video"
    assert data2["passed"] is True
    assert out_mp4.is_file()


def test_cli_audio_clipping(tmp_path: Path) -> None:
    clean_wav = tmp_path / "clean.wav"
    _make_wav(clean_wav, amp=0.25, duration_s=0.4)
    rc, data = _run_cli("audio-clipping", "--audio", str(clean_wav))
    assert rc == 0, data
    assert data["command"] == "audio-clipping"
    assert data["passed"] is True
    assert data["audio_path"] == "clean.wav"


@needs_ffmpeg
def test_cli_flicker_detect(tmp_path: Path) -> None:
    clip = tmp_path / "steady.mp4"
    _make_clip(clip)
    rc, data = _run_cli("flicker-detect", "--video", str(clip), "--max-frames", "12")
    assert rc == 0, data
    assert data["command"] == "flicker-detect"
    assert data["passed"] is True


def test_cli_prompt_ab(tmp_path: Path) -> None:
    rc, data = _run_cli(
        "prompt-ab",
        "--prompt", "cel-shaded canyon vista at dusk, crisp lineart",
        "--max-variants", "3",
    )
    assert rc == 0, data
    assert data["command"] == "prompt-ab"
    assert data["passed"] is True
    assert len(data["variants"]) == 3


def test_cli_snapshot_verify_inventory_and_compare(tmp_path: Path) -> None:
    snap_a = tmp_path / "snap_a"
    snap_a.mkdir()
    (snap_a / "a.txt").write_text("hello\n", encoding="utf-8")

    inv_path = tmp_path / "inv" / "baseline.json"
    rc, data = _run_cli("snapshot-verify", "--root", str(snap_a), "--output", str(inv_path))
    assert rc == 0, data
    assert data["command"] == "snapshot-verify"
    assert data["mode"] == "inventory"
    assert data["passed"] is True
    assert inv_path.is_file()

    # Identical compare passes
    rc2, data2 = _run_cli("snapshot-verify", "--baseline", str(inv_path), "--current", str(snap_a))
    assert rc2 == 0, data2
    assert data2["mode"] == "compare"
    assert data2["passed"] is True

    # Modified directory fails with exit 1
    (snap_a / "b.txt").write_text("drift\n", encoding="utf-8")
    rc3, data3 = _run_cli("snapshot-verify", "--baseline", str(inv_path), "--current", str(snap_a))
    assert rc3 == 1, data3
    assert data3["passed"] is False
    assert data3["diff"]["added"] == ["b.txt"]


def _assert_snapshot_symlink_rejected(rc: int, data: dict[str, Any]) -> None:
    assert rc == 1, data
    assert data["passed"] is False
    assert any("SnapshotVerifyError" in e for e in data["errors"]), data


def test_cli_snapshot_verify_rejects_symlink_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.txt").write_text("hello\n", encoding="utf-8")
    link = tmp_path / "root_link"
    link.symlink_to(real, target_is_directory=True)
    rc, data = _run_cli("snapshot-verify", "--root", str(link))
    _assert_snapshot_symlink_rejected(rc, data)


def test_cli_snapshot_verify_rejects_symlink_baseline(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.txt").write_text("hello\n", encoding="utf-8")
    inv = tmp_path / "baseline.json"
    rc, data = _run_cli("snapshot-verify", "--root", str(real), "--output", str(inv))
    assert rc == 0, data

    dir_link = tmp_path / "baseline_dir_link"
    dir_link.symlink_to(real, target_is_directory=True)
    rc, data = _run_cli("snapshot-verify", "--baseline", str(dir_link), "--current", str(real))
    _assert_snapshot_symlink_rejected(rc, data)

    file_link = tmp_path / "baseline_file_link.json"
    file_link.symlink_to(inv)
    rc, data = _run_cli("snapshot-verify", "--baseline", str(file_link), "--current", str(real))
    _assert_snapshot_symlink_rejected(rc, data)


def test_cli_snapshot_verify_rejects_symlink_current(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.txt").write_text("hello\n", encoding="utf-8")
    link = tmp_path / "current_link"
    link.symlink_to(real, target_is_directory=True)
    rc, data = _run_cli("snapshot-verify", "--baseline", str(real), "--current", str(link))
    _assert_snapshot_symlink_rejected(rc, data)

    rc, data = _run_cli("snapshot-verify", "--baseline", str(real), "--root", str(link))
    _assert_snapshot_symlink_rejected(rc, data)


def test_cli_snapshot_verify_rejects_symlink_output(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.txt").write_text("hello\n", encoding="utf-8")
    target = tmp_path / "target.json"
    target.write_text("{}\n", encoding="utf-8")
    out_link = tmp_path / "inv_link.json"
    out_link.symlink_to(target)
    rc, data = _run_cli("snapshot-verify", "--root", str(real), "--output", str(out_link))
    _assert_snapshot_symlink_rejected(rc, data)
    assert target.read_text(encoding="utf-8") == "{}\n"
