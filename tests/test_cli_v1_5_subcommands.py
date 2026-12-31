"""End-to-end CLI tests for the animepipe v1.5 Wave 7 subcommands, plus the
bootstrap -> project config round trip and the snapshot ancestor symlink guard."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from animepipe.ops.project_config import (
    ProjectConfigError,
    load_project_config,
    resolve_effective_config,
)
from animepipe.ops.project_init import PROJECT_CONFIG_FILENAME, init_project_workspace
from animepipe.ops.snapshot_verify import (
    SnapshotVerifyError,
    build_snapshot_inventory,
    write_snapshot_inventory,
)

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(
    FFMPEG is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe missing",
)

V15_COMMANDS = (
    "project-init",
    "project-config",
    "preflight",
    "dag-graph",
    "benchmark",
    "release-notes",
    "series-continuity",
    "asset-index",
    "sfx-cue-sheet",
    "pose-tween",
    "camera-shake",
    "sprite-slice",
    "loudness-presets",
    "subtitle-sync",
    "provider-router",
    "subtitle-qa",
    "aspect-audit",
    "studio-rpc",
    "demo-episode",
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
        timeout=120,
    )
    assert proc.stdout.strip(), f"empty stdout (rc={proc.returncode}, stderr={proc.stderr})"
    return proc.returncode, json.loads(proc.stdout)


def _write_json(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _no_absolute_paths(doc: Any, tmp_path: Path) -> None:
    text = json.dumps(doc)
    assert str(tmp_path) not in text


def test_every_v15_subcommand_is_registered() -> None:
    from animepipe.cli import HANDLERS, build_parser

    parser = build_parser()
    choices: set[str] = set()
    for action in parser._actions:
        if getattr(action, "choices", None) and isinstance(action.choices, dict):
            choices |= set(action.choices)
    for cmd in V15_COMMANDS:
        assert cmd in HANDLERS
        assert cmd in choices


# --------------------------------------------------------------------------- #
# project-init / project-config round trip
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("width", "height", "route"),
    [(1920, 1080, "PuppetRoute"), (1280, 720, "BlueprintRoute"), (1080, 1920, "PuppetRoute")],
)
def test_init_project_loads_directly_through_load_project_config(
    tmp_path: Path, width: int, height: int, route: str
) -> None:
    root = tmp_path / "proj"
    init_project_workspace(root, project_name="round_trip", fps=30, width=width, height=height, route=route)
    cfg_path = root / PROJECT_CONFIG_FILENAME
    doc = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert doc["format"] == "animepipe-project-config"
    cfg = load_project_config(cfg_path)
    assert cfg.project_name == "round_trip"
    assert cfg.fps == 30
    assert (cfg.width, cfg.height) == (width, height)
    assert cfg.default_route == route
    assert cfg.allow_paid is False
    assert cfg.budget_usd_cap == 0.0
    assert dict(cfg.extra).keys() == {"directories"}
    assert resolve_effective_config(project_file=cfg_path) == cfg
    assert resolve_effective_config(project_file=doc) == cfg


def test_legacy_bootstrap_format_still_loads(tmp_path: Path) -> None:
    legacy = {
        "format": "animepipe-project",
        "version": 1,
        "project_name": "legacy",
        "fps": 24,
        "resolution": {"width": 640, "height": 360},
        "route": "BlueprintRoute",
        "allow_paid": False,
    }
    path = _write_json(tmp_path / "legacy.json", legacy)
    cfg = load_project_config(path)
    assert (cfg.width, cfg.height, cfg.default_route) == (640, 360, "BlueprintRoute")
    assert cfg.extra == ()
    assert resolve_effective_config(project_file=legacy) == cfg


@pytest.mark.parametrize(
    "doc",
    [
        {"format": "animepipe-project-config", "route": "PuppetRoute", "default_route": "BlueprintRoute"},
        {
            "format": "animepipe-project-config",
            "resolution": {"width": 640, "height": 360},
            "width": 1280,
        },
        {"format": "animepipe-project", "resolution": {"width": 640}},
        {"format": "animepipe-project", "resolution": [640, 360]},
        {"format": "some-other-format"},
    ],
)
def test_conflicting_or_malformed_bootstrap_aliases_are_refused(tmp_path: Path, doc: dict[str, Any]) -> None:
    path = _write_json(tmp_path / "bad.json", doc)
    with pytest.raises(ProjectConfigError):
        load_project_config(path)


def test_cli_project_init_then_project_config(tmp_path: Path) -> None:
    rc, data = _run_cli(
        "project-init", "--target-dir", "proj", "--project-name", "cli_demo",
        "--width", "1280", "--height", "720", "--route", "BlueprintRoute", cwd=tmp_path,
    )
    assert rc == 0, data
    assert data["passed"] is True
    assert data["allow_paid"] is False
    assert data["config"]["default_route"] == "BlueprintRoute"
    assert (tmp_path / "proj" / PROJECT_CONFIG_FILENAME).is_file()
    _no_absolute_paths(data, tmp_path)

    rc2, again = _run_cli("project-init", "--target-dir", "proj", "--project-name", "cli_demo", cwd=tmp_path)
    assert rc2 == 0, again
    assert again["result"]["created_files"] == []

    rc3, cfg = _run_cli(
        "project-config", "--config", "proj/animepipe.project.json", "--set", "max_workers=2",
        "--output", "effective.json", cwd=tmp_path,
    )
    assert rc3 == 0, cfg
    assert cfg["config"]["max_workers"] == 2
    assert cfg["config"]["width"] == 1280  # second init did not overwrite the existing file
    assert cfg["output_path"] == "effective.json"
    assert load_project_config(tmp_path / "effective.json").max_workers == 2


def test_cli_project_init_refuses_symlink_target(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    rc, data = _run_cli("project-init", "--target-dir", str(link))
    assert rc == 1
    assert data["passed"] is False
    assert list(real.iterdir()) == []


def test_cli_project_config_refuses_paid(tmp_path: Path) -> None:
    rc, data = _run_cli("project-config", "--set", "allow_paid=true")
    assert rc == 1
    assert data["passed"] is False
    rc2, data2 = _run_cli("project-config", "--set", "budget_usd_cap=5")
    assert rc2 == 1
    assert data2["passed"] is False
    rc3, data3 = _run_cli("project-config", "--set", "novalue")
    assert rc3 == 1
    rc4, data4 = _run_cli("project-config", "--config", str(tmp_path / "missing.json"))
    assert rc4 == 1


def test_cli_project_config_defaults_without_file() -> None:
    rc, data = _run_cli("project-config", "--set", "fps=25")
    assert rc == 0, data
    assert data["config"]["fps"] == 25
    assert data["allow_paid"] is False


# --------------------------------------------------------------------------- #
# preflight / dag-graph / benchmark
# --------------------------------------------------------------------------- #
def test_cli_preflight_ready_and_missing_workspace(tmp_path: Path) -> None:
    init_project_workspace(tmp_path / "proj")
    rc, data = _run_cli(
        "preflight", "--workspace", "proj", "--config", "proj/animepipe.project.json",
        "--required-path", "animepipe.project.json", cwd=tmp_path,
    )
    assert rc == 0, data
    assert data["passed"] is True
    assert data["report"]["ready"] is True
    rc2, data2 = _run_cli("preflight", "--workspace", "nope", cwd=tmp_path)
    assert rc2 == 1
    assert data2["passed"] is False


def test_cli_dag_graph_mermaid_dot_and_deterministic(tmp_path: Path) -> None:
    _write_json(tmp_path / "seq.json", ["shot_a", "shot_b"])
    rc, a = _run_cli("dag-graph", "--sequence", "seq.json", "--output", "dag.mmd", cwd=tmp_path)
    assert rc == 0, a
    assert a["diagram"].startswith("flowchart LR")
    assert (tmp_path / "dag.mmd").read_text(encoding="utf-8") == a["diagram"]
    rc2, b = _run_cli("dag-graph", "--sequence", "seq.json", cwd=tmp_path)
    assert b["diagram"] == a["diagram"]
    rc3, dot = _run_cli("dag-graph", "--sequence", "seq.json", "--format", "dot", "--direction", "TB", cwd=tmp_path)
    assert rc3 == 0, dot
    assert "digraph" in dot["diagram"]
    rc4, bad = _run_cli("dag-graph", "--sequence", "missing.json", cwd=tmp_path)
    assert rc4 == 1


def test_cli_benchmark_small_suite(tmp_path: Path) -> None:
    rc, data = _run_cli("benchmark", "--iterations", "1", "--no-subprocess", "--work-dir", "bench", cwd=tmp_path)
    assert rc == 0, data
    assert data["passed"] is True
    assert data["allow_paid"] is False
    assert data["sample_count"] >= 1
    rc2, bad = _run_cli("benchmark", "--iterations", "0", cwd=tmp_path)
    assert rc2 == 1


# --------------------------------------------------------------------------- #
# release-notes / series-continuity / asset-index / sfx-cue-sheet
# --------------------------------------------------------------------------- #
def _manifest(release_id: str, files: list[tuple[str, str]], commands: list[str]) -> dict[str, Any]:
    return {
        "format": "animepipe-release-package",
        "release_id": release_id,
        "version": 1,
        "files": [{"path": p, "sha256": c * 64, "size_bytes": 10} for p, c in files],
        "commands": commands,
    }


def test_cli_release_notes(tmp_path: Path) -> None:
    _write_json(tmp_path / "before.json", _manifest("v1.4", [("animepipe/cli.py", "a")], ["gc"]))
    _write_json(
        tmp_path / "after.json",
        _manifest("v1.5", [("animepipe/cli.py", "b"), ("animepipe/ops/preflight.py", "c")], ["gc", "preflight"]),
    )
    rc, data = _run_cli(
        "release-notes", "--before", "before.json", "--after", "after.json",
        "--highlight", "Added preflight", "--output", "notes/NOTES.md", cwd=tmp_path,
    )
    assert rc == 0, data
    assert "Added preflight" in data["markdown"]
    assert (tmp_path / "notes" / "NOTES.md").read_text(encoding="utf-8") == data["markdown"]
    rc2, bad = _run_cli("release-notes", "--before", "missing.json", "--after", "after.json", cwd=tmp_path)
    assert rc2 == 1


def test_cli_series_continuity_new_record_audit(tmp_path: Path) -> None:
    rc, data = _run_cli("series-continuity", "--new", "series_a", "--output", "ledger.json", cwd=tmp_path)
    assert rc == 0, data
    assert data["ledger"]["series_id"] == "series_a"
    _write_json(
        tmp_path / "facts.json",
        [{"entity_id": "prop_a", "attribute": "state", "value": "closed", "shot_id": "s1"}],
    )
    rc2, rec = _run_cli(
        "series-continuity", "--ledger", "ledger.json", "--episode", "ep01", "--facts", "facts.json",
        "--output", "ledger.json", cwd=tmp_path,
    )
    assert rc2 == 0, rec
    assert rec["ledger"]["episodes"] == ["ep01"]
    assert rec["audit"]["facts_checked"] == 1
    rc3, audit = _run_cli("series-continuity", "--ledger", "ledger.json", cwd=tmp_path)
    assert rc3 == 0, audit
    rc4, bad = _run_cli("series-continuity", "--new", "series_b", "--ledger", "ledger.json", cwd=tmp_path)
    assert rc4 == 1
    rc5, bad2 = _run_cli("series-continuity", cwd=tmp_path)
    assert rc5 == 1
    rc6, bad3 = _run_cli("series-continuity", "--ledger", "ledger.json", "--episode", "ep02", cwd=tmp_path)
    assert rc6 == 1


def test_cli_asset_index_duplicates_and_lookup(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "a.txt").write_text("same\n", encoding="utf-8")
    (assets / "b.txt").write_text("same\n", encoding="utf-8")
    (assets / "c.txt").write_text("other\n", encoding="utf-8")
    rc, data = _run_cli("asset-index", "--root", "assets", "--output", "index.json", cwd=tmp_path)
    assert rc == 0, data
    assert data["index"]["record_count"] == 3
    assert data["duplicates"]["duplicate_group_count"] == 1
    digest = data["duplicates"]["groups"][0]["records"][0]["sha256"]
    rc2, look = _run_cli("asset-index", "--root", "assets", "--lookup", digest[:12], cwd=tmp_path)
    assert rc2 == 0, look
    assert sorted(r["rel_path"] for r in look["lookup"]) == ["a.txt", "b.txt"]
    rc3, bad = _run_cli("asset-index", "--root", "missing", cwd=tmp_path)
    assert rc3 == 1


def _cue_sheet() -> dict[str, Any]:
    return {
        "sheet_id": "ep01_sfx",
        "fps": 24.0,
        "total_duration_ms": 10000,
        "cues": [
            {
                "cue_id": "step_01",
                "category": "foley",
                "start_ms": 1000,
                "duration_ms": 250,
                "gain_db": 0.0,
                "track": "FOL",
                "asset_ref": "audio/step.wav",
                "notes": "",
            }
        ],
    }


def test_cli_sfx_cue_sheet_valid_and_invalid(tmp_path: Path) -> None:
    _write_json(tmp_path / "sheet.json", _cue_sheet())
    rc, data = _run_cli("sfx-cue-sheet", "--sheet", "sheet.json", "--edl", "cues.edl", cwd=tmp_path)
    assert rc == 0, data
    assert data["cue_count"] == 1
    assert "TITLE:" in (tmp_path / "cues.edl").read_text(encoding="utf-8")
    bad = _cue_sheet()
    bad["sheet_id"] = ""
    _write_json(tmp_path / "bad.json", bad)
    rc2, data2 = _run_cli("sfx-cue-sheet", "--sheet", "bad.json", cwd=tmp_path)
    assert rc2 == 1
    assert data2["passed"] is False
    assert data2["errors"]


# --------------------------------------------------------------------------- #
# pose-tween / camera-shake / sprite-slice
# --------------------------------------------------------------------------- #
def test_cli_pose_tween(tmp_path: Path) -> None:
    _write_json(
        tmp_path / "kfs.json",
        [{"frame": 0, "joints": {"arm": 0}}, {"frame": 10, "joints": {"arm": 90}}],
    )
    rc, data = _run_cli("pose-tween", "--keyframes", "kfs.json", "--step", "5", "--output", "poses.json", cwd=tmp_path)
    assert rc == 0, data
    assert [s["frame"] for s in data["samples"]] == [0, 5, 10]
    assert data["samples"][1]["joints"]["arm"] == pytest.approx(45.0)
    rc2, mid = _run_cli("pose-tween", "--keyframes", "kfs.json", "--start-frame", "2", "--end-frame", "4", cwd=tmp_path)
    assert rc2 == 0, mid
    assert [s["frame"] for s in mid["samples"]] == [2, 3, 4]
    rc3, bad = _run_cli("pose-tween", "--keyframes", "kfs.json", "--step", "0", cwd=tmp_path)
    assert rc3 == 1


def test_cli_camera_shake_deterministic(tmp_path: Path) -> None:
    rc, a = _run_cli("camera-shake", "--duration-frames", "8", "--seed", "7", "--output", "shake.json", cwd=tmp_path)
    assert rc == 0, a
    assert a["offset_count"] == 8
    rc2, b = _run_cli("camera-shake", "--duration-frames", "8", "--seed", "7", cwd=tmp_path)
    assert a["offsets"] == b["offsets"]
    rc3, c = _run_cli("camera-shake", "--duration-frames", "8", "--seed", "8", cwd=tmp_path)
    assert c["offsets"] != a["offsets"]
    rc4, bad = _run_cli("camera-shake", "--duration-frames", "0", cwd=tmp_path)
    assert rc4 == 1


def _sheet(path: Path) -> None:
    im = Image.new("RGBA", (8, 4), (0, 0, 0, 0))
    for x in range(1, 3):
        for y in range(1, 3):
            im.putpixel((x, y), (255, 0, 0, 255))
    for x in range(5, 7):
        for y in range(0, 2):
            im.putpixel((x, y), (0, 255, 0, 255))
    im.save(path)


def test_cli_sprite_slice_bbox_and_grid(tmp_path: Path) -> None:
    _sheet(tmp_path / "sheet.png")
    rc, data = _run_cli("sprite-slice", "--image", "sheet.png", "--output", "regions.json", cwd=tmp_path)
    assert rc == 0, data
    assert data["region_count"] == 2
    rc2, grid = _run_cli(
        "sprite-slice", "--image", "sheet.png", "--mode", "grid", "--cell-width", "4", "--cell-height", "4",
        cwd=tmp_path,
    )
    assert rc2 == 0, grid
    assert grid["region_count"] == 2
    rc3, bad = _run_cli("sprite-slice", "--image", "sheet.png", "--mode", "grid", cwd=tmp_path)
    assert rc3 == 1
    rc4, missing = _run_cli("sprite-slice", "--image", "missing.png", cwd=tmp_path)
    assert rc4 == 1


# --------------------------------------------------------------------------- #
# loudness / subtitles / provider router
# --------------------------------------------------------------------------- #
def test_cli_loudness_presets_list_show_check() -> None:
    rc, data = _run_cli("loudness-presets")
    assert rc == 0, data
    assert "youtube" in data["preset_ids"]
    rc2, one = _run_cli("loudness-presets", "--preset", "youtube")
    assert rc2 == 0, one
    assert one["preset"]["preset_id"] == "youtube"
    target = one["preset"]["target_lufs"]
    peak = one["preset"]["true_peak_max_dbtp"]
    rc3, ok = _run_cli(
        "loudness-presets", "--preset", "youtube", "--integrated-lufs", str(target), "--true-peak-dbtp", str(peak)
    )
    assert rc3 == 0, ok
    assert ok["compliance"]["passed"] is True
    rc4, bad = _run_cli(
        "loudness-presets", "--preset", "youtube", "--integrated-lufs", str(target + 6), "--true-peak-dbtp", "0"
    )
    assert rc4 == 1
    assert bad["compliance"]["passed"] is False
    rc5, unknown = _run_cli("loudness-presets", "--preset", "no_such_preset")
    assert rc5 == 1
    rc6, partial = _run_cli("loudness-presets", "--preset", "youtube", "--integrated-lufs", "-14")
    assert rc6 == 1


_OVERLAP_SRT = (
    "1\n00:00:01,000 --> 00:00:03,000\nHello there\n\n"
    "2\n00:00:02,500 --> 00:00:05,000\nSecond line\n"
)
_CLEAN_SRT = (
    "1\n00:00:01,000 --> 00:00:03,000\nHello there\n\n"
    "2\n00:00:03,500 --> 00:00:05,500\nSecond line\n"
)


def test_cli_subtitle_sync_shift_and_fix(tmp_path: Path) -> None:
    (tmp_path / "subs.srt").write_text(_OVERLAP_SRT, encoding="utf-8")
    rc, data = _run_cli(
        "subtitle-sync", "--input", "subs.srt", "--offset-ms", "500", "--fix-overlaps",
        "--output", "fixed.srt", cwd=tmp_path,
    )
    assert rc == 0, data
    assert data["shifted_count"] == 2
    assert data["overlaps_fixed"] == 1
    assert data["format"] == "srt"
    assert (tmp_path / "fixed.srt").read_text(encoding="utf-8") == data["subtitles"]
    rc2, vtt = _run_cli("subtitle-sync", "--input", "subs.srt", "--format", "vtt", cwd=tmp_path)
    assert rc2 == 0, vtt
    assert vtt["subtitles"].startswith("WEBVTT")
    (tmp_path / "bad.srt").write_text("not subtitles\n", encoding="utf-8")
    rc3, bad = _run_cli("subtitle-sync", "--input", "bad.srt", cwd=tmp_path)
    assert rc3 == 1


def test_cli_subtitle_qa_pass_and_fail(tmp_path: Path) -> None:
    (tmp_path / "clean.srt").write_text(_CLEAN_SRT, encoding="utf-8")
    rc, data = _run_cli("subtitle-qa", "--input", "clean.srt", cwd=tmp_path)
    assert rc == 0, data
    assert data["passed"] is True
    (tmp_path / "overlap.srt").write_text(_OVERLAP_SRT, encoding="utf-8")
    rc2, bad = _run_cli("subtitle-qa", "--input", "overlap.srt", cwd=tmp_path)
    assert rc2 == 1
    assert bad["passed"] is False
    assert bad["error_count"] >= 1
    rc3, missing = _run_cli("subtitle-qa", "--input", "missing.srt", cwd=tmp_path)
    assert rc3 == 1


def test_cli_provider_router_list_and_route() -> None:
    rc, data = _run_cli("provider-router", "--list")
    assert rc == 0, data
    assert "puppet_2d" in data["providers"]
    rc2, route = _run_cli("provider-router", "--route-kind", "puppet", "--duration-s", "2")
    assert rc2 == 0, route
    assert route["allow_paid"] is False
    assert route["decision"]["estimated_cost_usd"] == 0.0
    rc3, bad = _run_cli("provider-router", "--duration-s", "-1")
    assert rc3 == 1
    rc4, unknown = _run_cli("provider-router", "--preferred-provider", "no_such_provider")
    assert rc4 == 1
    rc5, short_mode = _run_cli(
        "provider-router",
        "--route-kind",
        "blueprint",
        "--duration-s",
        "1",
        "--control-mode",
        "start_end_frame",
        "--preferred-provider",
        "grok_imagine",
    )
    assert rc5 == 1
    assert short_mode["passed"] is False
    assert any("Kling's minimum is 3 s" in e for e in short_mode["errors"])
    rc6, grok_mode = _run_cli(
        "provider-router",
        "--route-kind",
        "blueprint",
        "--duration-s",
        "1",
        "--control-mode",
        "image_to_video",
    )
    assert rc6 == 0, grok_mode
    assert grok_mode["decision"]["provider_id"] == "grok_imagine"


# --------------------------------------------------------------------------- #
# aspect-audit / studio-rpc / demo-episode
# --------------------------------------------------------------------------- #
def _make_clip(path: Path, vf: str | None = None) -> None:
    assert FFMPEG is not None
    cmd = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=12:duration=0.5"]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


@needs_ffmpeg
def test_cli_aspect_audit_clean_and_letterboxed(tmp_path: Path) -> None:
    _make_clip(tmp_path / "clean.mp4")
    rc, data = _run_cli("aspect-audit", "--clip", "clean.mp4", cwd=tmp_path)
    assert rc == 0, data
    assert data["passed"] is True
    assert data["path"] == "clean.mp4"
    _make_clip(tmp_path / "bars.mp4", "pad=320:240:0:30:black")
    rc2, bars = _run_cli("aspect-audit", "--clip", "bars.mp4", cwd=tmp_path)
    assert rc2 == 1, bars
    assert bars["passed"] is False
    assert bars["has_letterbox"] is True
    rc3, missing = _run_cli("aspect-audit", "--clip", "missing.mp4", cwd=tmp_path)
    assert rc3 == 1


def test_cli_studio_rpc_success_and_error() -> None:
    rc, data = _run_cli("studio-rpc", "--request", '{"jsonrpc":"2.0","id":1,"method":"studio.ping"}')
    assert rc == 0, data
    assert data["passed"] is True
    assert "result" in data["response"]
    rc2, err = _run_cli("studio-rpc", "--request", '{"jsonrpc":"2.0","id":2,"method":"nope"}')
    assert rc2 == 1
    assert err["response"]["error"]["code"] == -32601
    rc3, both = _run_cli("studio-rpc", "--request", "{}", "--file", "x.json")
    assert rc3 == 1


@needs_ffmpeg
def test_cli_demo_episode_deterministic(tmp_path: Path) -> None:
    rc, a = _run_cli("demo-episode", "--output-dir", "demo_a", cwd=tmp_path)
    assert rc == 0, a
    assert a["passed"] is True
    assert a["allow_paid"] is False
    rc2, b = _run_cli("demo-episode", "--output-dir", "demo_b", cwd=tmp_path)
    assert rc2 == 0, b
    assert a["demo"]["sha256_manifest"] == b["demo"]["sha256_manifest"]
    _no_absolute_paths(a, tmp_path)
    rc3, bad = _run_cli("demo-episode", "--output-dir", "demo_c", "--width", "3", cwd=tmp_path)
    assert rc3 == 1


# --------------------------------------------------------------------------- #
# output symlink refusal for v1.5 writers
# --------------------------------------------------------------------------- #
def test_cli_v15_output_refuses_symlinked_parent(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "linkdir"
    link.symlink_to(real, target_is_directory=True)
    rc, data = _run_cli("camera-shake", "--output", str(link / "shake.json"))
    assert rc == 1
    assert data["passed"] is False
    assert list(real.iterdir()) == []


# --------------------------------------------------------------------------- #
# snapshot inventory: ancestor symlink refusal
# --------------------------------------------------------------------------- #
def test_write_snapshot_inventory_refuses_symlinked_parent(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("hello\n", encoding="utf-8")
    inv = build_snapshot_inventory(root)
    real = tmp_path / "real_out"
    real.mkdir()
    link = tmp_path / "linkdir"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(SnapshotVerifyError, match="symlink"):
        write_snapshot_inventory(inv, link / "inv.json")
    assert list(real.iterdir()) == []
    nested = link / "new_sub" / "inv.json"
    with pytest.raises(SnapshotVerifyError, match="symlink"):
        write_snapshot_inventory(inv, nested)
    assert list(real.iterdir()) == []
    with pytest.raises(SnapshotVerifyError, match="\\.\\."):
        write_snapshot_inventory(inv, tmp_path / "x" / ".." / "inv.json")
    out = write_snapshot_inventory(inv, tmp_path / "ok" / "inv.json")
    assert out.is_file()


def test_cli_snapshot_verify_rejects_symlinked_output_parent(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("hello\n", encoding="utf-8")
    real = tmp_path / "real_out"
    real.mkdir()
    link = tmp_path / "linkdir"
    link.symlink_to(real, target_is_directory=True)
    rc, data = _run_cli("snapshot-verify", "--root", str(root), "--output", str(link / "inv.json"))
    assert rc == 1, data
    assert data["passed"] is False
    assert any("SnapshotVerifyError" in e for e in data["errors"]), data
    assert list(real.iterdir()) == []
    rc2, data2 = _run_cli(
        "snapshot-verify", "--root", str(root), "--output", str(link / "fresh" / "inv.json")
    )
    assert rc2 == 1, data2
    assert any("SnapshotVerifyError" in e for e in data2["errors"]), data2
    assert list(real.iterdir()) == []
    rc3, ok = _run_cli("snapshot-verify", "--root", str(root), "--output", str(tmp_path / "ok" / "inv.json"))
    assert rc3 == 0, ok
