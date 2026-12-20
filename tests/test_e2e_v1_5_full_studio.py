"""Full $0 offline end-to-end studio chain over the Wave 7 (v1.5 Final RC) Python APIs.

Chain per workspace (synthetic, generic inputs):
project_init + project_config -> preflight + dag_graph -> demo_episode + pose_tween +
camera_shake + sprite_slicer -> sfx_cue_sheet + loudness_presets + subtitle_sync +
subtitle_qa + aspect_audit -> provider_router + series_continuity + asset_index +
rpc_studio + release_notes + benchmark.

The chain runs twice in separate temp workspaces. Byte-stable artifacts are compared
across the two runs, timed benchmark samples are compared only by name and status,
text artifacts must not carry absolute host paths, private terms or retired terms,
and the $0 ceiling (allow_paid false, zero cost) is checked at every paid-capable seam.
Everything is written under the pytest temp directory.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from animepipe.adapter.demo_episode import DemoEpisodeError, DemoEpisodeResult, generate_demo_episode
from animepipe.adapter.rpc_studio import STUDIO_RPC_METHODS, dispatch_studio_rpc
from animepipe.contract.asset_index import (
    AssetLibraryIndex,
    AssetRecord,
    find_duplicate_assets,
    index_asset_directory,
    lookup_asset_by_hash,
)
from animepipe.contract.series_continuity import (
    ContinuityFact,
    SeriesLedger,
    audit_series_continuity,
    new_series_ledger,
    record_episode_state,
)
from animepipe.contract.sfx_cue_sheet import (
    SfxCue,
    SfxCueSheet,
    export_sfx_edl_markers,
    validate_sfx_cue_sheet,
)
from animepipe.ops import hygiene
from animepipe.ops.benchmark import BenchmarkReport, run_local_benchmark
from animepipe.ops.dag_graph import (
    PipelineGraph,
    build_sequence_dag,
    render_dot_dag,
    render_mermaid_dag,
)
from animepipe.ops.preflight import PreflightReport, run_preflight
from animepipe.ops.project_config import (
    ProjectConfig,
    ProjectConfigError,
    load_project_config,
    resolve_effective_config,
    serialize_project_config,
    validate_project_config,
)
from animepipe.ops.project_init import (
    PROJECT_CONFIG_FILENAME,
    ProjectInitResult,
    ProjectInitSpec,
    init_project_workspace,
)
from animepipe.ops.release_notes import build_release_notes
from animepipe.ops.snapshot_verify import build_snapshot_inventory
from animepipe.performance.pose_tween import (
    PoseKeyframe,
    TweenCurve,
    interpolate_pose,
    sample_pose_track,
)
from animepipe.post.loudness_presets import (
    LOUDNESS_PRESETS,
    LoudnessPreset,
    check_loudness_compliance,
    get_loudness_preset,
)
from animepipe.post.subtitle_sync import (
    SubtitleSyncResult,
    fix_cue_overlaps,
    format_srt,
    shift_subtitles,
)
from animepipe.puppet_2d.camera_shake import ShakeSpec, apply_shake_to_frame, generate_shake_offsets
from animepipe.puppet_2d.sprite_slicer import detect_sprite_bboxes, slice_sprite_grid
from animepipe.qa.aspect_audit import audit_clip_aspect, detect_letterbox_bars
from animepipe.qa.subtitle_qa import audit_subtitles
from animepipe.skinning.provider_router import RoutingRequest, select_skin_provider
from tests.private_term_hashes import contains_private_term

HOST_PREFIXES = ("/work" "space/", "/home" "/box/")
RETIRED_TERMS = ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest")
SUPPRESSIONS = ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma")
NETWORK_MODULES = frozenset({"urllib", "http", "requests", "httpx", "socket", "ftplib", "aiohttp"})

DEMO_WIDTH, DEMO_HEIGHT, DEMO_FPS = 320, 180, 24
SHOT_IDS = ("scene_01_shot_01", "scene_01_shot_02", "scene_02_shot_01", "scene_02_shot_02")
READABLE_SRT = (
    "1\n00:00:00,000 --> 00:00:03,000\nThe gate is quiet tonight.\n\n"
    "2\n00:00:03,100 --> 00:00:06,000\nThen we keep watch a little longer.\n\n"
    "3\n00:00:05,500 --> 00:00:08,500\nLook, the clouds are breaking.\n"
)
POSE_TRACK = (
    PoseKeyframe(0, {"arm_l": 0.0, "head": {"x": 0.0, "angle": 10.0}}),
    PoseKeyframe(
        12,
        {"arm_l": 40.0, "head": {"x": 5.0, "angle": -10.0}},
        root_x=10.0,
        curve=TweenCurve.from_value("ease_in_out"),
    ),
)


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_studio(ws: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ws.mkdir(parents=True, exist_ok=True)

    # 1. project_init + project_config.
    init = init_project_workspace(ProjectInitSpec(ws, project_name="studio_demo"))
    assert isinstance(init, ProjectInitResult)
    out["init"] = init.to_dict()
    bootstrap_doc = json.loads((ws / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
    out["bootstrap_doc"] = bootstrap_doc
    # The bootstrap file loads directly through load_project_config (no adaptation).
    cfg = load_project_config(ws / PROJECT_CONFIG_FILENAME)
    assert cfg == resolve_effective_config(project_file=bootstrap_doc)
    assert isinstance(cfg, ProjectConfig)
    out["config_issues"] = list(validate_project_config(cfg))
    out["config"] = cfg.to_dict()
    cfg_path = ws / "docs" / "effective_config.json"
    cfg_path.write_text(serialize_project_config(cfg), encoding="utf-8")
    out["config_roundtrip"] = load_project_config(cfg_path).to_dict()
    out["config_env_override"] = resolve_effective_config(
        project_file=cfg, env_overrides={"fps": "24"}, cli_overrides={"max_workers": 2}
    ).to_dict()

    # 2. preflight (the DAG is built from the demo BeatSheet in step 3).
    pre = run_preflight(
        ws,
        config=bootstrap_doc,
        required_paths=[PROJECT_CONFIG_FILENAME, "contracts/sample_shot/shot_contract.json"],
        output_dir="runs",
    )
    assert isinstance(pre, PreflightReport)
    pre_dict = pre.to_dict()
    # Free disk space is a live host measurement, so it is not comparable across runs.
    for check in pre_dict["checks"]:
        if check["name"] == "disk_space":
            check["message"] = "<live disk space>"
    out["preflight"] = pre_dict

    # 3. demo_episode + dag_graph.
    demo_dir = ws / "runs" / "demo_episode"
    demo = generate_demo_episode(
        demo_dir, width=DEMO_WIDTH, height=DEMO_HEIGHT, fps=DEMO_FPS, frames_per_shot=6, seed=42
    )
    assert isinstance(demo, DemoEpisodeResult)
    out["demo"] = demo.to_dict()
    beat_sheet = json.loads((demo_dir / "beat_sheet.json").read_text(encoding="utf-8"))
    graph = build_sequence_dag(beat_sheet, default_route=cfg.default_route)
    assert isinstance(graph, PipelineGraph)
    out["dag"] = graph.to_dict()
    out["dag_order"] = list(graph.topological_order())
    mermaid = render_mermaid_dag(graph)
    dot = render_dot_dag(graph)
    out["mermaid"], out["dot"] = mermaid, dot
    (ws / "docs" / "pipeline.mmd").write_text(mermaid, encoding="utf-8")
    (ws / "docs" / "pipeline.dot").write_text(dot, encoding="utf-8")

    # 4. pose_tween + camera_shake + sprite_slicer.
    samples = sample_pose_track(POSE_TRACK, 0, 12, step=3)
    out["pose_samples"] = [k.to_dict() for k in samples]
    out["pose_mid"] = interpolate_pose(POSE_TRACK[0], POSE_TRACK[1], 6).to_dict()
    _write_json(ws / "runs" / "pose_track.json", out["pose_samples"])

    hero_path = demo_dir / "hero_frames" / "scene_01_shot_01_hero_start.png"
    hero = np.asarray(Image.open(hero_path).convert("RGB"), dtype=np.uint8).copy()
    shake = ShakeSpec(seed=7, duration_frames=6, fps=float(DEMO_FPS), impact_frame=1)
    offsets = generate_shake_offsets(shake)
    out["shake_offsets"] = [dataclasses.asdict(o) for o in offsets]
    shaken_dir = ws / "runs" / "shaken"
    shaken_dir.mkdir(parents=True, exist_ok=True)
    shaken_shapes = []
    for off in offsets:
        shaken = np.asarray(apply_shake_to_frame(hero, off), dtype=np.uint8)
        shaken_shapes.append(tuple(int(v) for v in shaken.shape))
        Image.fromarray(shaken, "RGB").save(shaken_dir / f"shake_{off.frame:03d}.png")
    out["shaken_shapes"] = shaken_shapes

    sprite = Image.open(demo_dir / "asset_pack" / "angles" / "hero_01_sprite.png").convert("RGBA")
    sheet_img = Image.new("RGBA", (sprite.width * 2, sprite.height), (0, 0, 0, 0))
    sheet_img.paste(sprite, (0, 0))
    sheet_img.paste(sprite, (sprite.width, 0))
    sheet_path = ws / "assets" / "hero_01_sheet.png"
    sheet_img.save(sheet_path)
    grid = slice_sprite_grid(sheet_path, cell_width=sprite.width, cell_height=sprite.height)
    boxes = detect_sprite_bboxes(sprite)
    out["sprite_grid"] = grid.to_dict()
    out["sprite_boxes"] = boxes.to_dict()
    _write_json(
        ws / "assets" / "sprite_regions.json",
        {"grid": out["sprite_grid"], "boxes": out["sprite_boxes"]},
    )

    # 5. sfx_cue_sheet + loudness_presets + subtitle_sync + subtitle_qa + aspect_audit.
    sfx = SfxCueSheet(
        "demo_sfx",
        float(DEMO_FPS),
        1000,
        (
            SfxCue("cue_ambience", "ambience", 0, 1000, asset_ref="audio/stem_tone.wav"),
            SfxCue("cue_step", "foley", 250, 200, gain_db=-6.0),
            SfxCue("cue_hit", "impact", 500, 250, gain_db=-3.0),
        ),
    )
    out["sfx_errors"] = validate_sfx_cue_sheet(sfx)
    edl = export_sfx_edl_markers(sfx, title="DEMO_SFX")
    out["sfx_edl"] = edl
    (ws / "exports" / "sfx_markers.edl").write_text(edl, encoding="utf-8")

    out["preset_ids"] = sorted(LOUDNESS_PRESETS)
    loudness: dict[str, Any] = {}
    for preset_id in sorted(LOUDNESS_PRESETS):
        preset = get_loudness_preset(preset_id)
        assert isinstance(preset, LoudnessPreset)
        loudness[preset_id] = {
            "preset": preset.to_dict(),
            "on_target": check_loudness_compliance(
                preset,
                integrated_lufs=preset.target_lufs,
                true_peak_dbtp=preset.true_peak_max_dbtp - 1.0,
                lra_lu=preset.lra_target_lu,
            ).to_dict(),
            "too_loud": check_loudness_compliance(
                preset_id, integrated_lufs=preset.target_lufs + 8.0, true_peak_dbtp=0.0
            ).to_dict(),
        }
    out["loudness"] = loudness

    demo_srt = (demo_dir / "subtitles" / "demo_ep01.srt").read_text(encoding="utf-8")
    shifted = shift_subtitles(demo_srt, offset_ms=500)
    assert isinstance(shifted, SubtitleSyncResult)
    fixed = fix_cue_overlaps(READABLE_SRT, min_gap_ms=40)
    out["subs_shifted"] = shifted.to_dict()
    out["subs_fixed"] = fixed.to_dict()
    shifted_srt = format_srt(shifted.cues)
    fixed_srt = format_srt(fixed.cues)
    (ws / "exports" / "demo_shifted.srt").write_text(shifted_srt, encoding="utf-8")
    (ws / "exports" / "readable_fixed.srt").write_text(fixed_srt, encoding="utf-8")
    out["qa_demo_subs"] = audit_subtitles(shifted_srt).to_dict()
    out["qa_readable_subs"] = audit_subtitles(fixed_srt).to_dict()

    aspect: dict[str, Any] = {}
    for shot_id in SHOT_IDS:
        clip = demo_dir / "post" / shot_id / f"{shot_id}_post.mp4"
        aspect[shot_id] = audit_clip_aspect(clip).to_dict()
    out["aspect"] = aspect
    out["hero_bars"] = detect_letterbox_bars(hero)

    # 6. provider_router + series_continuity + asset_index + rpc_studio + release_notes + benchmark.
    decisions = {}
    for route_kind, control in (("puppet", True), ("puppet", False), ("blueprint", True)):
        req = RoutingRequest(
            route_kind=route_kind,
            needs_control_pass=control,
            duration_s=0.25,
            width=DEMO_WIDTH,
            height=DEMO_HEIGHT,
            allow_paid=cfg.allow_paid,
        )
        decisions[f"{route_kind}_{control}"] = select_skin_provider(req).to_dict()
    out["routing"] = decisions

    ledger = new_series_ledger("demo_series")
    assert isinstance(ledger, SeriesLedger)
    ledger = record_episode_state(
        ledger,
        "ep01",
        [
            ContinuityFact("hero_01", "lantern", "lit", "ep01", "scene_01_shot_01"),
            ContinuityFact("hero_01", "cloak", "whole", "ep01", "scene_01_shot_02", locked=True),
        ],
    )
    ledger = record_episode_state(
        ledger, "ep02", [ContinuityFact("hero_01", "lantern", "lit", "ep02", "scene_02_shot_01")]
    )
    out["ledger"] = ledger.to_dict()
    out["continuity"] = audit_series_continuity(ledger).to_dict()
    bad = record_episode_state(
        ledger, "ep03", [ContinuityFact("hero_01", "cloak", "torn", "ep03", "scene_02_shot_02")]
    )
    out["continuity_bad"] = audit_series_continuity(bad).to_dict()
    _write_json(ws / "runs" / "series_ledger.json", ledger.to_dict())

    index = index_asset_directory(demo_dir / "asset_pack")
    assert isinstance(index, AssetLibraryIndex)
    assert all(isinstance(rec, AssetRecord) for rec in index.records)
    out["asset_index"] = index.to_dict()
    out["asset_duplicates"] = find_duplicate_assets(index).to_dict()
    sprite_hash = next(
        rec.sha256 for rec in index.records if rec.rel_path.endswith("hero_01_sprite.png")
    )
    out["asset_lookup"] = [rec.rel_path for rec in lookup_asset_by_hash(index, sprite_hash[:12])]
    dup_dir = ws / "assets" / "dup_probe"
    dup_dir.mkdir(parents=True, exist_ok=True)
    src_sprite = demo_dir / "asset_pack" / "angles" / "hero_01_sprite.png"
    shutil.copyfile(src_sprite, dup_dir / "a.png")
    shutil.copyfile(src_sprite, dup_dir / "b_copy.png")
    out["dup_report"] = find_duplicate_assets(index_asset_directory(dup_dir)).to_dict()
    _write_json(ws / "assets" / "asset_index.json", index.to_dict())

    contract = json.loads(
        (demo_dir / "shots" / "scene_01_shot_01" / "shot_contract.json").read_text(encoding="utf-8")
    )
    rpc_requests: list[dict[str, Any]] = [
        {"jsonrpc": "2.0", "id": 1, "method": "studio.ping", "params": {"echo": "studio"}},
        {"jsonrpc": "2.0", "id": 2, "method": "studio.capabilities"},
        {"jsonrpc": "2.0", "id": 3, "method": "studio.list_methods"},
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "studio.validate_contract",
            "params": {"contract": contract},
        },
        {"jsonrpc": "2.0", "id": 5, "method": "studio.plan_shot", "params": {"contract": contract}},
        {"jsonrpc": "2.0", "id": 6, "method": "studio.ping", "params": {"allow_paid": True}},
    ]
    out["rpc"] = [dispatch_studio_rpc(r) for r in rpc_requests]
    out["rpc_batch"] = dispatch_studio_rpc(rpc_requests[:3])
    out["rpc_methods"] = sorted(STUDIO_RPC_METHODS)
    _write_json(ws / "runs" / "rpc_log.json", out["rpc"])

    before = build_snapshot_inventory(ws / "contracts")
    after = build_snapshot_inventory(demo_dir)
    notes = build_release_notes(
        before, after, title="Studio demo release", highlights=["demo episode"]
    )
    out["release_diff"] = notes.diff.to_dict()
    out["release_notes"] = notes.markdown
    (ws / "exports" / "release_notes.md").write_text(notes.markdown, encoding="utf-8")

    bench_dir = ws / "runs" / "bench"
    bench_dir.mkdir(parents=True, exist_ok=True)
    bench = run_local_benchmark(bench_dir, iterations=1, include_ffmpeg=False)
    assert isinstance(bench, BenchmarkReport)
    out["benchmark"] = [(s.name, s.status) for s in bench.samples]
    out["benchmark_passed"] = bench.passed
    return out


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[Path, dict[str, Any]]]:
    base = tmp_path_factory.mktemp("e2e_v1_5")
    result = []
    for name in ("run_a", "run_b"):
        ws = base / name / "studio"
        result.append((ws, run_studio(ws)))
    return result


def test_bootstrap_config_and_preflight(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        init = out["init"]
        assert init["project_name"] == "studio_demo"
        assert init["project_config_path"] == PROJECT_CONFIG_FILENAME
        assert len(init["fingerprint_sha256"]) == 64
        assert out["bootstrap_doc"]["allow_paid"] is False
        assert out["config_issues"] == []
        cfg = out["config"]
        assert cfg["allow_paid"] is False and cfg["budget_usd_cap"] == 0.0
        assert cfg["project_name"] == "studio_demo"
        assert (cfg["width"], cfg["height"], cfg["fps"]) == (1920, 1080, 24)
        assert cfg["default_route"] == "PuppetRoute"
        assert out["config_roundtrip"] == cfg
        assert out["config_env_override"]["max_workers"] == 2
        assert out["config_env_override"]["allow_paid"] is False
        pre = out["preflight"]
        assert pre["ready"] is True, pre
        assert list(pre["blocking_failures"]) == []
        for d in ("assets", "contracts", "docs", "exports", "runs"):
            assert (ws / d).is_dir()


def test_demo_episode_and_dag(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        demo = out["demo"]
        assert demo["validation_passed"] is True
        assert demo["allow_paid"] is False
        assert demo["scene_count"] == 2 and demo["shot_count"] == 4
        demo_dir = ws / "runs" / "demo_episode"
        assert (demo_dir / "demo_manifest.json").is_file()
        for shot_id in SHOT_IDS:
            assert (demo_dir / "post" / shot_id / f"{shot_id}_post.mp4").is_file()
        order = out["dag_order"]
        assert order[0] == "beat_sheet"
        assert len(order) == len(out["dag"]["nodes"]) == 33
        assert out["mermaid"].startswith("flowchart LR")
        assert out["dot"].startswith("digraph")
        for shot_id in SHOT_IDS:
            assert shot_id in out["mermaid"]


def test_pose_shake_and_sprite_slicing(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        assert [k["frame"] for k in out["pose_samples"]] == [0, 3, 6, 9, 12]
        assert out["pose_mid"]["joints"]["arm_l"] == 20.0
        assert out["pose_mid"]["root_x"] == 5.0
        assert len(out["shake_offsets"]) == 6
        assert all(s == (DEMO_HEIGHT, DEMO_WIDTH, 3) for s in out["shaken_shapes"])
        assert len(list((ws / "runs" / "shaken").glob("*.png"))) == 6
        grid = out["sprite_grid"]
        assert len(grid["regions"]) == 2
        assert [reg["col"] for reg in grid["regions"]] == [0, 1]
        assert len(out["sprite_boxes"]["regions"]) == 2


def test_audio_subtitle_and_aspect_stage(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in runs:
        assert out["sfx_errors"] == []
        assert out["sfx_edl"].startswith("TITLE: DEMO_SFX")
        assert out["sfx_edl"].count("FROM CLIP NAME") == 3
        assert (ws / "exports" / "sfx_markers.edl").is_file()
        assert set(out["preset_ids"]) == set(LOUDNESS_PRESETS)
        for preset_id, entry in out["loudness"].items():
            assert entry["on_target"]["passed"] is True, preset_id
            assert entry["too_loud"]["passed"] is False, preset_id
            assert entry["too_loud"]["violations"]
        shifted = out["subs_shifted"]
        assert shifted["shifted_count"] == 4
        assert [c["start_ms"] for c in shifted["cues"]] == [525, 775, 1025, 1275]
        assert out["subs_fixed"]["overlaps_fixed"] == 1
        fixed = out["subs_fixed"]["cues"]
        assert fixed[0]["end_ms"] <= fixed[1]["start_ms"] - 40
        assert out["qa_readable_subs"]["passed"] is True, out["qa_readable_subs"]
        assert out["qa_readable_subs"]["error_count"] == 0
        assert out["qa_demo_subs"]["cue_count"] == 4
        assert out["qa_demo_subs"]["error_count"] == 0
        assert set(out["aspect"]) == set(SHOT_IDS)
        for shot_id, report in out["aspect"].items():
            assert report["passed"] is True, (shot_id, report)
            assert (report["width"], report["height"]) == (DEMO_WIDTH, DEMO_HEIGHT)
            assert report["has_letterbox"] is False and report["has_pillarbox"] is False
        assert out["hero_bars"]["has_letterbox"] is False


def test_routing_continuity_assets_rpc_release_benchmark(
    runs: list[tuple[Path, dict[str, Any]]],
) -> None:
    for _ws, out in runs:
        for key, decision in out["routing"].items():
            assert decision["estimated_cost_usd"] == 0.0, key
            assert decision["provider_id"]
        assert out["routing"]["puppet_True"]["mode"] == "manual_handoff"
        assert out["continuity"]["passed"] is True
        assert out["continuity"]["episodes_checked"] == 2
        assert out["continuity_bad"]["passed"] is False
        assert "locked_fact_violation" in {f["code"] for f in out["continuity_bad"]["findings"]}
        assert out["asset_lookup"] == ["angles/hero_01_sprite.png"]
        assert out["asset_duplicates"]["duplicate_file_count"] == 0
        assert out["dup_report"]["duplicate_file_count"] == 2
        assert out["dup_report"]["reclaimable_bytes"] > 0
        rpc = out["rpc"]
        assert rpc[0]["result"]["echo"] == "studio"
        caps = rpc[1]["result"]
        assert caps["allow_paid"] is False and caps["network"] is False
        assert rpc[3]["result"]["passed"] is True
        plan = rpc[4]["result"]
        assert plan["planned"] is True and plan["allow_paid"] is False
        assert plan["max_cost_usd"] == 0.0
        assert rpc[5]["error"]["code"] == -32602
        assert [resp["id"] for resp in out["rpc_batch"]] == [1, 2, 3]
        assert "studio.plan_shot" in out["rpc_methods"]
        diff = out["release_diff"]
        assert "shots/scene_01_shot_01/shot_contract.json" in diff["added_files"]
        assert out["release_notes"].startswith("# Studio demo release")
        assert out["benchmark_passed"] is True
        assert out["benchmark"]
        assert all(status in ("ok", "skipped") for _name, status in out["benchmark"])


def _roots(ws: Path) -> tuple[str, ...]:
    return tuple(sorted({str(ws.resolve()), ws.as_posix()}, key=len, reverse=True))


def _strip(value: Any, roots: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v, roots) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strip(v, roots) for v in value]
    if isinstance(value, str):
        for root in roots:
            value = value.replace(root, "<ws>")
    return value


def test_repeat_runs_are_deterministic(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    (ws_a, out_a), (ws_b, out_b) = runs

    def digests(ws: Path) -> dict[str, str]:
        return {
            p.relative_to(ws).as_posix(): _sha256(p)
            for p in sorted(ws.rglob("*"))
            if p.is_file() and not p.relative_to(ws).as_posix().startswith("runs/bench")
        }

    a, b = digests(ws_a), digests(ws_b)
    assert "animepipe.project.json" in a
    assert "runs/demo_episode/demo_manifest.json" in a
    assert "exports/release_notes.md" in a and "runs/shaken/shake_000.png" in a
    assert a == b
    assert out_a["init"]["fingerprint_sha256"] == out_b["init"]["fingerprint_sha256"]
    assert out_a["demo"]["sha256_manifest"] == out_b["demo"]["sha256_manifest"]
    for key in sorted(set(out_a) | set(out_b)):
        left = json.dumps(_strip(out_a[key], _roots(ws_a)), sort_keys=True, default=str)
        right = json.dumps(_strip(out_b[key], _roots(ws_b)), sort_keys=True, default=str)
        assert left == right, key


def _assert_no_paid(doc: Any, where: Path) -> None:
    if isinstance(doc, dict):
        for key, value in doc.items():
            if key == "allow_paid":
                assert value is False, where
            if key in ("max_cost_usd", "estimated_cost_usd", "budget_usd_cap"):
                assert value == 0, where
            _assert_no_paid(value, where)
    elif isinstance(doc, list):
        for item in doc:
            _assert_no_paid(item, where)


def test_text_artifacts_are_portable_clean_and_free(runs: list[tuple[Path, dict[str, Any]]]) -> None:
    suffixes = (".json", ".md", ".srt", ".edl", ".mmd", ".dot")
    for ws, out in runs:
        texts = [p for p in ws.rglob("*") if p.is_file() and p.suffix in suffixes]
        assert texts
        for path in texts:
            text = path.read_text(encoding="utf-8")
            for prefix in HOST_PREFIXES:
                assert prefix not in text, path
            assert not contains_private_term(text), path
            for term in RETIRED_TERMS:
                assert term not in text.lower(), path
        for path in ws.rglob("*.json"):
            _assert_no_paid(json.loads(path.read_text(encoding="utf-8")), path)
        assert out["demo"]["allow_paid"] is False


def test_paid_paths_are_rejected(tmp_path: Path) -> None:
    ws = tmp_path / "paid_probe"
    init_project_workspace(ws)
    doc = json.loads((ws / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))
    with pytest.raises(ProjectConfigError):
        resolve_effective_config(project_file={**doc, "allow_paid": True})
    with pytest.raises(ProjectConfigError):
        resolve_effective_config(project_file=doc, cli_overrides={"allow_paid": True})
    with pytest.raises(ProjectConfigError):
        resolve_effective_config(project_file=ws / PROJECT_CONFIG_FILENAME, cli_overrides={"budget_usd_cap": 1.0})
    with pytest.raises(ProjectConfigError):
        resolve_effective_config(env_overrides={"ANIMEPIPE_ALLOW_PAID": "true"})
    assert validate_project_config(ProjectConfig(allow_paid=True)) != ()

    with pytest.raises(PermissionError):
        select_skin_provider(
            RoutingRequest(
                route_kind="puppet",
                needs_control_pass=False,
                duration_s=1.0,
                width=DEMO_WIDTH,
                height=DEMO_HEIGHT,
                allow_paid=True,
            )
        )

    denied = dispatch_studio_rpc(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "studio.plan_shot",
            "params": {"contract": {"shot_id": "x"}, "nested": {"allow_paid": True}},
        }
    )
    assert isinstance(denied, dict) and denied["error"]["code"] == -32602

    demo_out = tmp_path / "paid_demo"
    with pytest.raises(DemoEpisodeError):
        generate_demo_episode(demo_out, allow_paid=True)
    assert not demo_out.exists() or not any(demo_out.iterdir())

    pre = run_preflight(ws, allow_paid=True)
    assert pre.ready is False


def test_this_file_has_no_network_suppressions_or_private_terms() -> None:
    text = Path(__file__).read_text(encoding="utf-8")
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names} & NETWORK_MODULES
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in NETWORK_MODULES
    low = text.lower()
    for token in SUPPRESSIONS:
        assert token not in low
    for prefix in HOST_PREFIXES:
        assert prefix not in text
    assert not contains_private_term(text)
    for term in hygiene.RETIRED_TERMS:
        assert term.lower() not in low
    for term in RETIRED_TERMS:
        assert term not in low
