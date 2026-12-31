"""animepipe stateless JSON command-line interface (v0).

Every command prints exactly one JSON document on stdout (`--json` is accepted
for explicitness; JSON is always the output format). Exit code 0 means success,
1 means the command failed or a gate rejected the input.

Commands:
  doctor
  validate      --contract P | --beat-sheet P --contracts P... [--check-files]
  run           --contract P --runs-dir D [--fallback-on-missing-manual]
  assemble      --shots MP4... --output-dir D
  mark-keeper   --shot-id ID --artifact P --quote TEXT --keepers-dir D
  gc            --workspace D [--dry-run | --apply]      (default: dry-run)
  prompt-batch  --contract P --output-dir D
  qa            [--clip MP4] [--audio A] [--sequence C [C ...]] [--frame-pairs OUT IN ...]
  ingest-clip   --contract P --clip MP4 --run-dir D
  scaffold      --shot-id ID --route PuppetRoute|BlueprintRoute --output-dir D [--performance-recipe ID]
  plan          --contracts P [P ...] --run-dir D
  report        --run-dir D [--markdown OUT.md]
  rpc           [--request JSON | --file P]   (default: one JSON-RPC 2.0 request from stdin)

Relative paths inside a ShotContract (asset_pack, audio.path, blueprint images,
blueprint.manual_clip_path) resolve against the directory that holds the
ShotContract file.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from pathlib import Path
from collections.abc import Mapping
from typing import Any

from animepipe.cache import (
    load_receipt,
    build_receipt,
    lookup_cache,
    receipt_path_for,
    write_receipt,
)
from animepipe.adapter.batch_planner import plan_sequence
from animepipe.adapter.brief_intake import (
    compile_brief_to_sequence,
    compile_brief_to_shot_contract,
    validate_brief_request,
)
from animepipe.adapter.json_rpc import handle_rpc_request
from animepipe.contract.episode_manifest import validate_episode_manifest
from animepipe.contract.migration import migrate_sequence_contract, migrate_shot_contract
from animepipe.contract.provenance import (
    CLEARANCE_STATUSES,
    ProvenanceLedger,
    check_clearance_ready,
    record_asset_provenance,
    verify_provenance_ledger,
)
from animepipe.ops.release_packager import build_release_package, verify_release_package
from animepipe.ops.telemetry_summary import aggregate_run_reports, render_digest_markdown
from animepipe.post.caption_burnin import CaptionStyle, burn_in_captions
from animepipe.post.social_reframe import AspectPreset, ReframeConfig, reframe_clip
from animepipe.post.teaser_cutdown import CutdownSpec, build_teaser_cutdown
from animepipe.post.thumbnail_picker import extract_thumbnail_candidates, pick_hero_thumbnail
from animepipe.qa.delivery_audit import audit_delivery_package
from animepipe.qa.hook_pacing import FORMAT_PRESETS as PACING_FORMAT_PRESETS
from animepipe.qa.hook_pacing import analyze_shot_pacing, evaluate_hook_strength
from animepipe.qa.safe_zone import PLATFORM_SAFE_ZONES, audit_frame_safe_zones
from animepipe.cache.dag_cache import validate_receipt
from animepipe.contract import ValidationGate
from animepipe.contract.paths import (
    input_files as _input_files,
    portable_contract,
    portable_label,
    resolve_contract_paths,
    stage_input_hash as _stage_input_hash,
)
from animepipe.contract.scaffold import SUPPORTED_ROUTES, scaffold_shot
from animepipe.contract.sequence import load_sequence_contract
from animepipe.ops.doctor import run_doctor
from animepipe.ops.gc import run_gc, validate_durable_path
from animepipe.ops.keeper import mark_keeper
from animepipe.ops.run_report import build_run_report, render_run_report_md
from animepipe.qa.audio_metrics import analyze_audio
from animepipe.qa.continuity import check_sequence_continuity
from animepipe.qa.frame_metrics import analyze_clip
from animepipe.post import apply_post_recipe, assemble_dailies_reel
from animepipe.post.processor import PostRecipeError
from animepipe.puppet_2d import render_puppet_shot
from animepipe.blueprint_3d.contact_sheet import ContactSheetTile, build_contact_sheet
from animepipe.cache.bundle import export_cache_bundle, import_cache_bundle, verify_cache_integrity
from animepipe.contract.asset_audit import audit_asset_pack
from animepipe.ops.cost_ledger import build_cost_ledger
from animepipe.ops.dailies_index import build_dailies_index
from animepipe.post.edl_export import export_cmx3600_edl as export_edl_cmx3600
from animepipe.post.edl_export import export_otio_json
from animepipe.qa.gate import PROFILES as QA_PROFILES, evaluate_clip_gate
from animepipe.qa.regression_diff import diff_receipt_files
from animepipe.skinning import (
    FallbackLadder,
    export_batch_handoff,
    get_skin_provider,
    to_stage_receipt,
)
from animepipe.adapter.sequence_runner import ASSEMBLE_STAGE, POST_STAGE, VALIDATE_STAGE, run_sequence
from animepipe.contract.scene_splitter import split_scene_to_shots, write_scene_split
from animepipe.ops.hygiene import audit_repo_hygiene
from animepipe.ops.profiler import (
    DEFAULT_TOP_N as DEFAULT_PROFILE_TOP_N,
    profile_run_receipts,
    write_profile_reports,
)
from animepipe.post.mastering import PROFILE_NAMES as MASTERING_PROFILE_NAMES, run_mastering
from animepipe.qa.av_sync import (
    DEFAULT_DRIFT_TOLERANCE_S as DEFAULT_AV_DRIFT_TOLERANCE_S,
    DEFAULT_MAX_LAG_S as DEFAULT_AV_MAX_LAG_S,
    measure_av_sync,
)
from animepipe.skinning.dropbox_matcher import (
    DEFAULT_DURATION_TOLERANCE_S as DEFAULT_DROPBOX_DURATION_TOLERANCE_S,
    DEFAULT_MIN_SCORE as DEFAULT_DROPBOX_MIN_SCORE,
    match_dropbox_clips,
    write_ingest_plan,
)
from animepipe.skinning.ingest import ingest_clip, resolve_provider
from animepipe.skinning.prompt_compiler import (
    OVERFLOW_POLICIES as PROMPT_OVERFLOW_POLICIES,
    compile_provider_prompt,
    compile_structured_prompt,
)

from animepipe.adapter.fan_loop import build_fan_response_pack, triage_fan_prompt
from animepipe.adapter.playbook_export import build_playbook_bundle, validate_playbook_bundle
from animepipe.contract.cast_sheet import resolve_shot_cast, validate_cast_sheet
from animepipe.contract.chapter_markers import (
    build_chapter_track,
    export_ffmetadata_chapters,
    export_youtube_chapters,
    validate_chapter_track,
)
from animepipe.contract.localization import check_locale_parity, validate_localization_pack
from animepipe.ops.snapshot_verify import (
    build_snapshot_inventory,
    compare_snapshot_inventories,
    load_snapshot_inventory,
    refuse_symlink_ancestors,
    write_snapshot_inventory,
)
from animepipe.performance.dialogue_timing import build_dialogue_timeline
from animepipe.post.audio_stems_export import (
    StemSpec,
    export_me_and_dialogue_stems,
    validate_stem_set,
)
from animepipe.post.end_card import EndCardSpec, render_end_card_frame, render_end_card_video
from animepipe.post.gif_preview import PreviewSpec, render_gif_preview, render_webp_preview
from animepipe.qa.audio_clipping import audit_audio_clipping
from animepipe.qa.flicker_detect import audit_video_flicker
from animepipe.skinning.prompt_ab import diff_prompt_variants, generate_prompt_variants

from animepipe.adapter.demo_episode import DEFAULT_EPISODE_ID as DEFAULT_DEMO_EPISODE_ID
from animepipe.adapter.demo_episode import generate_demo_episode
from animepipe.adapter.rpc_studio import dispatch_studio_rpc
from animepipe.contract.asset_index import (
    find_duplicate_assets,
    index_asset_directory,
    lookup_asset_by_hash,
)
from animepipe.contract.series_continuity import (
    SeriesLedger,
    audit_series_continuity,
    new_series_ledger,
    record_episode_state,
    series_ledger_to_json,
)
from animepipe.contract.sfx_cue_sheet import (
    SfxCueSheet,
    export_sfx_edl_markers,
    validate_sfx_cue_sheet,
)
from animepipe.ops.benchmark import run_local_benchmark
from animepipe.ops.dag_graph import build_sequence_dag, render_dot_dag, render_mermaid_dag
from animepipe.ops.preflight import DEFAULT_MIN_FREE_MB as DEFAULT_PREFLIGHT_MIN_FREE_MB
from animepipe.ops.preflight import run_preflight, serialize_preflight_report
from animepipe.ops.project_config import (
    load_project_config,
    resolve_effective_config,
    serialize_project_config,
    validate_project_config,
)
from animepipe.ops.project_init import PROJECT_CONFIG_FILENAME, init_project_workspace
from animepipe.ops.release_notes import build_release_notes
from animepipe.performance.pose_tween import sample_pose_track
from animepipe.post.loudness_presets import (
    check_loudness_compliance,
    get_loudness_preset,
    list_loudness_presets,
)
from animepipe.post.subtitle_sync import (
    fix_cue_overlaps,
    format_srt,
    format_vtt,
    shift_subtitles,
)
from animepipe.puppet_2d.camera_shake import ShakeSpec, generate_shake_offsets
from animepipe.puppet_2d.sprite_slicer import detect_sprite_bboxes, slice_sprite_grid
from animepipe.qa.aspect_audit import (
    DEFAULT_LUMA_THRESHOLD as DEFAULT_ASPECT_LUMA_THRESHOLD,
    DEFAULT_MIN_BAR_PX as DEFAULT_ASPECT_MIN_BAR_PX,
    DEFAULT_TIMEOUT_S as DEFAULT_ASPECT_TIMEOUT_S,
    DEFAULT_TOLERANCE as DEFAULT_ASPECT_TOLERANCE,
    audit_clip_aspect,
)
from animepipe.qa.subtitle_qa import audit_subtitles
from animepipe.skinning.provider_router import (
    RoutingRequest,
    list_routable_providers,
    select_skin_provider,
)

GATE = ValidationGate()

MAX_LADDER_STEPS = 4


def _build_skin_provider(contract: dict) -> Any:
    bp = contract.get("blueprint") or {}
    name = resolve_provider(contract)
    execution_mode = str(bp.get("execution_mode") or "manual_handoff")
    budget = contract.get("budget") or {}
    allow_paid = bool(budget.get("allow_paid", False))
    return get_skin_provider(name, allow_paid=allow_paid, execution_mode=execution_mode)


PROMPT_COMPILE_KLING_MODELS: tuple[str, ...] = ("kling-4.0", "kling-4.5-preview", "kling-3.0", "kling-2.6")


class CliError(Exception):
    """User-facing error; reported as JSON with exit code 1."""


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _read_json(path: str | Path) -> Any:
    p = Path(path)
    if not p.is_file():
        raise CliError(f"file not found: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CliError(f"not valid JSON: {p}: {exc}") from exc


def _write_json(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path








# --------------------------------------------------------------------------- #
# Workspace-relative paths (portable receipts and cache keys)
# --------------------------------------------------------------------------- #






def _portable(value: str, anchors: list[tuple[str, Path]]) -> str:
    """Workspace-relative path label (shared helper in animepipe.contract.paths)."""
    return portable_label(value, anchors)


def _portable_contract(value: Any, anchors: list[tuple[str, Path]], key: str | None = None) -> Any:
    """Portable contract payload for cache keys (shared helper in animepipe.contract.paths)."""
    return portable_contract(value, anchors, key)


def _rel_output(path: str | Path, runs_dir: Path) -> str:
    """Receipt output path relative to runs_dir (POSIX); absolute only if outside runs_dir."""
    p = Path(path).resolve()
    try:
        return p.relative_to(runs_dir).as_posix()
    except ValueError:
        return p.as_posix()


def _abs_output(path: str, runs_dir: Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else runs_dir / p


def _outputs_exist(receipt: dict, runs_dir: Path) -> bool:
    return bool(receipt.get("output_paths")) and all(
        _abs_output(p, runs_dir).is_file() for p in receipt["output_paths"]
    )


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_doctor(_args: argparse.Namespace) -> tuple[dict, int]:
    result = run_doctor()
    return {"command": "doctor", **result}, (0 if result["passed"] else 1)


def cmd_validate(args: argparse.Namespace) -> tuple[dict, int]:
    if not args.contract and not args.beat_sheet:
        raise CliError("validate needs --contract and/or --beat-sheet")
    report: dict[str, Any] = {"command": "validate", "passed": True, "check_files": bool(args.check_files)}
    if args.contract:
        path = Path(args.contract)
        doc = _read_json(path)
        checked = resolve_contract_paths(doc, path.resolve().parent) if args.check_files and isinstance(doc, dict) else doc
        res = GATE.validate_shot_contract(checked, check_files=args.check_files).to_dict()
        report["contract"] = {"path": str(path), **res}
        report["passed"] = report["passed"] and res["passed"]
    if args.beat_sheet:
        if not args.contracts:
            raise CliError("--beat-sheet needs --contracts")
        beat_sheet = _read_json(args.beat_sheet)
        contracts = []
        per_contract = []
        for cp in args.contracts:
            doc = _read_json(cp)
            contracts.append(doc)
            checked = resolve_contract_paths(doc, Path(cp).resolve().parent) if args.check_files and isinstance(doc, dict) else doc
            res = GATE.validate_shot_contract(checked, check_files=args.check_files).to_dict()
            per_contract.append({"path": str(cp), "shot_id": doc.get("shot_id") if isinstance(doc, dict) else None, **res})
        bs = GATE.validate_beat_sheet(beat_sheet, contracts).to_dict()
        report["contracts"] = per_contract
        report["beat_sheet"] = {"path": str(args.beat_sheet), **bs}
        report["passed"] = report["passed"] and bs["passed"] and all(c["passed"] for c in per_contract)
    return report, (0 if report["passed"] else 1)


def _render_stage(
    contract: dict,
    shot_dir: Path,
    receipts_dir: Path,
    shot_id: str,
    fallback_audit: dict | None,
    anchors: list[tuple[str, Path]],
) -> tuple[dict, str, bool]:
    """Run (or reuse) the PuppetRoute / BlueprintRoute render stage.

    Returns (receipt, absolute video path, cache_hit). Receipts store output paths
    relative to runs_dir so they stay valid when the workspace moves.
    """
    runs_dir = shot_dir.parent
    route = contract["route"]
    stage = "puppet_2d" if route == "PuppetRoute" else "skinning"
    stage_dir = shot_dir / stage
    input_hash = _stage_input_hash(stage, contract, _input_files(contract), anchors)
    rp = receipt_path_for(receipts_dir, shot_id, stage)
    # A stochastic Skinning receipt is reusable only when it is the byte copy of a
    # manual_handoff clip whose content hash is part of the input hash.
    manual_ok = (
        stage == "skinning"
        and (contract.get("blueprint") or {}).get("execution_mode", "manual_handoff") == "manual_handoff"
        and isinstance((contract.get("blueprint") or {}).get("manual_clip_path"), str)
        and Path(contract["blueprint"]["manual_clip_path"]).is_file()
    )
    cached = lookup_cache(rp, input_hash, base_dir=runs_dir, allow_stochastic=manual_ok)
    if cached is not None and cached.get("fallback_audit") == fallback_audit and _outputs_exist(cached, runs_dir):
        video = next(p for p in cached["output_paths"] if p.endswith(".mp4"))
        return cached, str(_abs_output(video, runs_dir)), True

    if stage == "puppet_2d":
        raw = render_puppet_shot(contract, stage_dir)
        receipt = build_receipt(
            shot_id, stage, input_hash, [_rel_output(p, runs_dir) for p in raw["output_paths"]], stochastic=False,
            passed=raw["passed"], errors=raw["errors"], cost_usd=raw.get("cost_usd", 0.0),
            fallback_audit=fallback_audit, base_dir=runs_dir,
        ) if raw["passed"] else {
            "shot_id": shot_id, "stage": stage, "input_hash": input_hash, "output_paths": [],
            "output_hashes": [], "stochastic": False, "passed": False, "errors": raw["errors"],
            "cost_usd": 0.0, "timestamp_utc": raw["timestamp_utc"],
            **({"fallback_audit": fallback_audit} if fallback_audit else {}),
        }
    else:
        provider = _build_skin_provider(contract)
        raw = provider.execute(contract, stage_dir)
        projected = to_stage_receipt(raw, fallback_audit)
        outs = projected["output_paths"] if projected["passed"] else []
        resolved_outs = [p if Path(p).is_absolute() else str(stage_dir / p) for p in outs]
        receipt = build_receipt(
            shot_id, stage, input_hash, [_rel_output(p, runs_dir) for p in resolved_outs], stochastic=True, passed=projected["passed"],
            errors=projected["errors"], cost_usd=projected.get("cost_usd", 0.0), fallback_audit=fallback_audit,
            base_dir=runs_dir,
        )
        receipt["_status"] = raw.get("status")
    status = receipt.pop("_status", None)
    validate_receipt(receipt)
    write_receipt(rp, receipt)
    receipt_out = dict(receipt)
    if status is not None:
        receipt_out["status"] = status
    video = next((p for p in receipt["output_paths"] if p.endswith(".mp4")), "")
    return receipt_out, (str(_abs_output(video, runs_dir)) if video else ""), False


def _post_stage(
    contract: dict, video: str, shot_dir: Path, receipts_dir: Path, shot_id: str, anchors: list[tuple[str, Path]]
) -> tuple[dict, bool]:
    runs_dir = shot_dir.parent
    stage = "post"
    inputs = [Path(video)]
    audio = contract.get("audio")
    if isinstance(audio, dict) and isinstance(audio.get("path"), str) and Path(audio["path"]).is_file():
        inputs.append(Path(audio["path"]))
    input_hash = _stage_input_hash(stage, {"shot_id": shot_id, "post": contract["post"],
                                           "audio": audio, "fps": contract.get("fps", 24)}, inputs, anchors)
    rp = receipt_path_for(receipts_dir, shot_id, stage)
    cached = lookup_cache(rp, input_hash, base_dir=runs_dir)
    if cached is not None and _outputs_exist(cached, runs_dir):
        return cached, True
    raw = apply_post_recipe(Path(video), contract, shot_dir / "post")
    receipt = build_receipt(
        shot_id, stage, input_hash, [_rel_output(p, runs_dir) for p in raw["output_paths"]],
        stochastic=False, passed=raw["passed"],
        errors=raw["errors"], cost_usd=raw.get("cost_usd", 0.0), base_dir=runs_dir,
    )
    write_receipt(rp, receipt)
    return receipt, False


def cmd_run(args: argparse.Namespace) -> tuple[dict, int]:
    contract_path = Path(args.contract)
    original = _read_json(contract_path)
    if not isinstance(original, dict):
        raise CliError("ShotContract must be a JSON object")
    base = contract_path.resolve().parent
    resolved = resolve_contract_paths(original, base)
    gate = GATE.validate_shot_contract(resolved, check_files=True).to_dict()
    result: dict[str, Any] = {"command": "run", "contract": str(contract_path),
                              "shot_id": original.get("shot_id"), "validation": gate}
    if not gate["passed"]:
        result.update(passed=False, errors=gate["errors"])
        return result, 1

    runs_dir = Path(args.runs_dir).resolve()
    validate_durable_path(runs_dir)
    shot_id = resolved["shot_id"]
    shot_dir = runs_dir / shot_id
    receipts_dir = runs_dir / "receipts"
    shot_dir.mkdir(parents=True, exist_ok=True)
    _write_json(shot_dir / "run_status.json", {"status": "open", "shot_id": shot_id})
    try:
        return _run_stages(args, resolved, result, runs_dir, shot_dir, receipts_dir, shot_id, base)
    except (PostRecipeError, Exception) as exc:  # any stage failure must close the run as failed
        error = f"{type(exc).__name__}: {exc}"
        _write_json(shot_dir / "run_status.json", {"status": "failed", "shot_id": shot_id, "errors": [error]})
        result.update(passed=False, status="failed", errors=[error], shot_dir=str(shot_dir))
        return result, 1


def _run_stages(
    args: argparse.Namespace,
    resolved: dict,
    result: dict[str, Any],
    runs_dir: Path,
    shot_dir: Path,
    receipts_dir: Path,
    shot_id: str,
    contract_dir: Path,
) -> tuple[dict, int]:
    # Anchor order: contract-relative inputs first, then run outputs under runs_dir.
    anchors: list[tuple[str, Path]] = [("contract", contract_dir), ("runs", runs_dir)]
    effective = resolved
    fallback_audit: dict | None = None
    ladder_log: list[dict] = []
    receipts: list[dict] = []
    cache: dict[str, bool] = {}

    receipt, video, hit = _render_stage(effective, shot_dir, receipts_dir, shot_id, None, anchors)
    receipts.append(receipt)
    cache[receipt["stage"]] = hit
    attempted_skinning = receipt if receipt["stage"] == "skinning" and not receipt["passed"] else None

    if not receipt["passed"] and effective["route"] == "BlueprintRoute":
        bp = effective.get("blueprint") or {}
        clip = bp.get("manual_clip_path")
        missing_manual = bp.get("execution_mode", "manual_handoff") == "manual_handoff" and (
            not isinstance(clip, str) or not Path(clip).is_file()
        )
        if missing_manual and args.fallback_on_missing_manual:
            # Stable trigger: the failed Skinning StageReceipt's input_hash (content-derived),
            # so a re-run produces the identical fallback_audit and can hit the DAG cache.
            trigger = receipt["input_hash"]
            ladder = FallbackLadder()
            reason = "manual_handoff clip missing" + (f": {clip}" if clip else ": blueprint.manual_clip_path not set")
            for _ in range(MAX_LADDER_STEPS):
                candidate, audit = ladder.escalate(effective, reason, trigger)
                audit = GATE.record_fallback_audit(**audit)
                ladder_log.append(audit)
                check = GATE.validate_shot_contract(candidate, check_files=False).to_dict()
                if not check["passed"]:
                    reason = "fallback contract invalid: " + "; ".join(check["errors"])
                    effective = candidate
                    if audit["rung"] >= 4:
                        break
                    continue
                effective, fallback_audit = candidate, audit
                if candidate["route"] == "PuppetRoute":
                    receipt, video, hit = _render_stage(
                        effective, shot_dir, receipts_dir, shot_id, fallback_audit, anchors
                    )
                    receipts.append(receipt)
                    cache[receipt["stage"]] = hit
                    if receipt["passed"] or audit["rung"] >= 4:
                        break
                    reason = "fallback render failed: " + "; ".join(receipt["errors"])
                else:
                    # Rung 2 is still BlueprintRoute manual_handoff: the clip is still missing.
                    reason = "surgical gap_bridge still needs a manual_handoff clip"
            _write_json(shot_dir / "fallback_effective_contract.json",
                        {k: v for k, v in effective.items()})

    result["fallback_ladder"] = ladder_log
    result["effective_route"] = effective["route"]
    if not receipt["passed"] or not video:
        _write_json(shot_dir / "run_status.json", {"status": "blocked", "shot_id": shot_id})
        result.update(passed=False, receipts=receipts, cache=cache,
                      errors=receipt["errors"] or [f"render stage status: {receipt.get('status', 'failed')}"],
                      status=receipt.get("status"))
        return result, 1

    post_receipt, post_hit = _post_stage(effective, video, shot_dir, receipts_dir, shot_id, anchors)
    receipts.append(post_receipt)
    cache["post"] = post_hit
    ok = bool(post_receipt["passed"])
    _write_json(shot_dir / "run_status.json", {"status": "closed" if ok else "failed", "shot_id": shot_id})
    result.update(
        passed=ok,
        receipts=receipts,
        cache=cache,
        # cache_hit covers the stages that produced the delivered shot; a failed
        # manual_handoff attempt that triggered the Fallback Ladder is reported separately.
        cache_hit=all(v for k, v in cache.items() if not (attempted_skinning is not None and k == "skinning")),
        fallback_audit=fallback_audit,
        render_output=video,
        final_output=(
            str(_abs_output(post_receipt["output_paths"][0], runs_dir)) if post_receipt["output_paths"] else None
        ),
        cost_usd=sum(float(r.get("cost_usd", 0.0)) for r in receipts),
        errors=post_receipt["errors"],
        shot_dir=str(shot_dir),
    )
    return result, (0 if ok else 1)


def cmd_assemble(args: argparse.Namespace) -> tuple[dict, int]:
    shots = [Path(p) for p in args.shots]
    for p in shots:
        if not p.is_file():
            raise CliError(f"shot video not found: {p}")
    out_dir = Path(args.output_dir)
    validate_durable_path(out_dir)
    meta = [{"shot_id": p.name[: -len("_post.mp4")] if p.name.endswith("_post.mp4") else p.stem} for p in shots]
    out_dir = out_dir.resolve()
    shots = [p.resolve() for p in shots]
    receipt = assemble_dailies_reel(shots, meta, out_dir)
    validate_receipt(receipt)
    write_receipt(out_dir / "dailies.receipt.json", receipt)
    return {"command": "assemble", **receipt, "sequence_path": str(out_dir / "sequence.json"),
            "dailies_reel": str(out_dir / "dailies_reel.mp4")}, (0 if receipt["passed"] else 1)


def cmd_mark_keeper(args: argparse.Namespace) -> tuple[dict, int]:
    handoff = mark_keeper(args.shot_id, Path(args.artifact), args.quote, Path(args.keepers_dir))
    return {"command": "mark-keeper", "passed": True, "keeper_handoff": handoff,
            "keeper_handoff_path": str(Path(args.keepers_dir) / f"{args.shot_id}_keeper_handoff.json")}, 0


def cmd_gc(args: argparse.Namespace) -> tuple[dict, int]:
    dry_run = not args.apply
    report = run_gc(Path(args.workspace), dry_run=dry_run)
    ok = not report.get("errors")
    return {"command": "gc", "passed": ok, **report}, (0 if ok else 1)


def cmd_prompt_batch(args: argparse.Namespace) -> tuple[dict, int]:
    contract_path = Path(args.contract)
    doc = _read_json(contract_path)
    if not isinstance(doc, dict):
        raise CliError("ShotContract must be a JSON object")
    resolved = resolve_contract_paths(doc, contract_path.resolve().parent)
    gate = GATE.validate_shot_contract(resolved, check_files=False).to_dict()
    if not gate["passed"]:
        return {"command": "prompt-batch", "passed": False, "validation": gate, "errors": gate["errors"]}, 1
    if resolved["route"] != "BlueprintRoute":
        raise CliError("prompt-batch applies to BlueprintRoute ShotContracts only")
    out_dir = Path(args.output_dir).resolve()
    validate_durable_path(out_dir)
    provider = _build_skin_provider(resolved)
    if hasattr(provider, "write_handoff_spec"):
        spec = provider.compile_handoff_spec(resolved)
        spec_path = provider.write_handoff_spec(spec, out_dir)
        return {
            "command": "prompt-batch",
            "passed": True,
            "provider": provider.name,
            "handoff_spec_path": _portable_label(spec_path, Path.cwd()),
            "handoff_spec": spec,
            "cost_usd": 0.0,
        }, 0
    manifest = provider.compile_handoff_manifest(resolved)
    written = provider.write_bundle(manifest, out_dir)
    spec_path = next((p for p in written if p.name == "handoff_manifest.json"), written[0])
    return {
        "command": "prompt-batch",
        "passed": True,
        "provider": provider.name,
        "handoff_spec_path": _portable_label(spec_path, Path.cwd()),
        "handoff_spec": manifest,
        "files": [p.resolve().relative_to(out_dir).as_posix() for p in written],
        "cost_usd": 0.0,
    }, 0


def _portable_label(path: str | Path, base: Path) -> str:
    """Path as given when relative, else relative to base (cwd); never leaks unrelated absolute prefixes."""
    p = Path(path)
    if not p.is_absolute():
        return p.as_posix()
    return Path(os.path.relpath(p.resolve(), base.resolve())).as_posix()


def cmd_qa(args: argparse.Namespace) -> tuple[dict, int]:
    if not args.clip and not args.audio and not args.sequence:
        raise CliError("qa needs at least one of --clip, --audio, or --sequence")
    if args.frame_pairs and not args.sequence:
        raise CliError("--frame-pairs requires --sequence")
    if args.frame_pairs and len(args.frame_pairs) % 2:
        raise CliError("--frame-pairs needs OUT IN pairs (even number of paths)")
    result: dict[str, Any] = {"command": "qa", "passed": True}
    if args.clip:
        clip = analyze_clip(args.clip).to_dict()
        result["clip"] = {"path": args.clip, **clip}
        result["passed"] = result["passed"] and bool(clip["passed"])
    if args.audio:
        audio = analyze_audio(args.audio, args.clip).to_dict()
        cwd = Path.cwd()
        audio["audio_path"] = _portable_label(args.audio, cwd)
        if audio.get("video_path") is not None and args.clip:
            audio["video_path"] = _portable_label(args.clip, cwd)
        result["audio"] = audio
        result["passed"] = result["passed"] and bool(audio["passed"])
    if args.sequence:
        contracts: list[Any] = []
        beats_by_shot: dict[str, list[Any]] = {}
        if args.beat_sheet:
            beat_sheet = _read_json(args.beat_sheet)
            beats = beat_sheet.get("beats") if isinstance(beat_sheet, dict) else None
            for beat in beats if isinstance(beats, list) else []:
                if isinstance(beat, dict) and isinstance(beat.get("shot_id"), str):
                    beats_by_shot.setdefault(beat["shot_id"], []).append(beat)
        sequence_errors: list[str] = []
        for cp in args.sequence:
            doc = _read_json(cp)
            if not isinstance(doc, dict):
                raise CliError(f"qa --sequence expects a ShotContract JSON object: {cp}")
            gate = GATE.validate_shot_contract(doc, check_files=False).to_dict()
            if not gate["passed"]:
                sequence_errors.extend(f"{cp}: {e}" for e in gate["errors"])
            if "beats" not in doc and doc.get("shot_id") in beats_by_shot:
                doc = {**doc, "beats": beats_by_shot[doc["shot_id"]]}
            contracts.append(doc)
        pairs = None
        if args.frame_pairs:
            flat = list(args.frame_pairs)
            pairs = [(flat[i], flat[i + 1]) for i in range(0, len(flat), 2)]
        if sequence_errors:
            result["continuity"] = {"contracts": list(args.sequence), "passed": False,
                                    "errors": sequence_errors}
            result["passed"] = False
            return result, 1
        continuity = check_sequence_continuity(contracts, pairs).to_dict()
        result["continuity"] = {"contracts": list(args.sequence), **continuity}
        result["passed"] = result["passed"] and bool(continuity["passed"])
    return result, (0 if result["passed"] else 1)


def cmd_ingest_clip(args: argparse.Namespace) -> tuple[dict, int]:
    contract_path = Path(args.contract)
    doc = _read_json(contract_path)
    if not isinstance(doc, dict):
        raise CliError("ShotContract must be a JSON object")
    run_dir = Path(args.run_dir)
    validate_durable_path(run_dir)
    gate = GATE.validate_shot_contract(doc, check_files=False).to_dict()
    if not gate["passed"]:
        return {"command": "ingest-clip", "passed": False, "validation": gate, "errors": gate["errors"]}, 1
    outcome = ingest_clip(doc, args.clip, run_dir).to_dict()
    return {"command": "ingest-clip", **outcome}, (0 if outcome["passed"] else 1)


def cmd_scaffold(args: argparse.Namespace) -> tuple[dict, int]:
    out_dir = Path(args.output_dir).resolve()
    validate_durable_path(out_dir)
    paths = scaffold_shot(args.shot_id, args.route, out_dir, performance_recipe=args.performance_recipe)
    contract = json.loads(paths["shot_contract"].read_text(encoding="utf-8"))
    beat_sheet = json.loads(paths["beat_sheet"].read_text(encoding="utf-8"))
    gate = {
        "shot_contract": GATE.validate_shot_contract(contract, check_files=False).to_dict(),
        "beat_sheet": GATE.validate_beat_sheet(beat_sheet, [contract]).to_dict(),
    }
    ok = gate["shot_contract"]["passed"] and gate["beat_sheet"]["passed"]
    return {
        "command": "scaffold",
        "passed": ok,
        "shot_id": args.shot_id,
        "route": args.route,
        "performance_recipe": args.performance_recipe,
        "output_dir": args.output_dir,
        "files": {k: Path(v).resolve().relative_to(out_dir).as_posix() for k, v in paths.items()},
        "asset_pack_sheet": "asset_pack/sheet.json",
        "validation": gate,
    }, (0 if ok else 1)


def cmd_plan(args: argparse.Namespace) -> tuple[dict, int]:
    plan = plan_sequence(list(args.contracts), args.run_dir).to_dict()
    return {"command": "plan", "passed": bool(plan["valid"]), **plan}, (0 if plan["valid"] else 1)


def cmd_report(args: argparse.Namespace) -> tuple[dict, int]:
    run_dir = Path(args.run_dir)
    report = build_run_report(run_dir)
    result: dict[str, Any] = {"command": "report", "passed": True, **report}
    if args.markdown:
        md_path = Path(args.markdown)
        validate_durable_path(md_path.parent)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_run_report_md(report), encoding="utf-8")
        result["markdown_path"] = _portable_label(md_path, Path.cwd())
    return result, 0


def cmd_rpc(args: argparse.Namespace) -> tuple[dict, int]:
    if args.request is not None:
        raw = args.request
    elif args.file is not None:
        fp = Path(args.file)
        if not fp.is_file():
            raise CliError(f"file not found: {fp}")
        raw = fp.read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    try:
        request = json.loads(raw)
    except json.JSONDecodeError:
        return {"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"}, "id": None}, 1
    if isinstance(request, list):
        return {"jsonrpc": "2.0", "error": {"code": -32600, "message": "Invalid Request: batch requests are not supported"},
                "id": None}, 1
    response = handle_rpc_request(request)
    return response, (1 if "error" in response else 0)



def cmd_batch_handoff(args: argparse.Namespace) -> tuple[dict, int]:
    out_dir = Path(args.output_dir).resolve()
    validate_durable_path(out_dir)
    summary = export_batch_handoff(list(args.contracts), out_dir)
    return {"command": "batch-handoff", "passed": True, **summary}, 0


def cmd_edl(args: argparse.Namespace) -> tuple[dict, int]:
    seq_path = Path(args.sequence)
    raw = _read_json(seq_path)
    if isinstance(raw, list):
        cuts = raw
    elif isinstance(raw, dict):
        cuts = raw.get("cuts") if "cuts" in raw else raw.get("entries") if "entries" in raw else raw.get("shots")
        if not isinstance(cuts, list):
            raise CliError("sequence JSON object must contain a 'cuts', 'entries', or 'shots' list")
    else:
        raise CliError("sequence JSON must be a list of cuts or an object containing a cuts list")
    out_path = Path(args.output).resolve()
    validate_durable_path(out_path.parent)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fmt = args.format
    if fmt == "cmx3600":
        export_edl_cmx3600(cuts, title=args.title, fps=args.fps, output_path=out_path)
    else:
        export_otio_json(cuts, name=args.title, fps=args.fps, output_path=out_path)
    return {
        "command": "edl",
        "passed": True,
        "format": fmt,
        "title": args.title,
        "fps": args.fps,
        "cut_count": len(cuts),
        "output_path": _portable_label(out_path, Path.cwd()),
    }, 0


def cmd_qa_gate(args: argparse.Namespace) -> tuple[dict, int]:
    report = evaluate_clip_gate(
        args.clip,
        profile=args.profile,
        reference_clip=args.reference_clip,
    )
    payload = report.to_dict()
    return {"command": "qa-gate", **payload}, (0 if report.passed else 1)


def cmd_diff_keeper(args: argparse.Namespace) -> tuple[dict, int]:
    report = diff_receipt_files(args.baseline, args.candidate)
    payload = report.to_dict()
    return {"command": "diff-keeper", **payload}, (0 if report.passed else 1)


def cmd_audit_pack(args: argparse.Namespace) -> tuple[dict, int]:
    report = audit_asset_pack(args.pack)
    payload = report.to_dict()
    return {"command": "audit-pack", **payload}, (0 if report.passed else 1)


def cmd_cost_ledger(args: argparse.Namespace) -> tuple[dict, int]:
    report = build_cost_ledger(
        args.run_dir,
        allow_paid=bool(args.allow_paid),
        budget_cap_usd=float(args.budget_cap),
    )
    payload = report.to_dict()
    ok = bool(report.passed_budget_gate)
    return {"command": "cost-ledger", "passed": ok, **payload}, (0 if ok else 1)


def cmd_cache_bundle(args: argparse.Namespace) -> tuple[dict, int]:
    if args.verify:
        report = verify_cache_integrity(args.cache_dir)
        payload = report.to_dict()
        return {"command": "cache-bundle", "mode": "verify", **payload}, (0 if report.passed else 1)
    if args.export:
        if not args.bundle:
            raise CliError("--bundle is required with --export")
        bundle_path = Path(args.bundle).resolve()
        validate_durable_path(bundle_path.parent)
        info = export_cache_bundle(args.cache_dir, bundle_path)
        info["bundle_path"] = _portable_label(bundle_path, Path.cwd())
        return {"command": "cache-bundle", "mode": "export", "passed": True, **info}, 0
    if not args.bundle:
        raise CliError("--bundle is required with --import")
    target_dir = Path(args.cache_dir).resolve()
    validate_durable_path(target_dir)
    info = import_cache_bundle(args.bundle, target_dir)
    info["target_cache_dir"] = _portable_label(target_dir, Path.cwd())
    ok = bool(info.get("verified", True))
    return {"command": "cache-bundle", "mode": "import", "passed": ok, **info}, (0 if ok else 1)


def cmd_dailies_index(args: argparse.Namespace) -> tuple[dict, int]:
    out_dir = Path(args.output_dir).resolve()
    validate_durable_path(out_dir)
    res = build_dailies_index(args.runs_dir, out_dir, title=args.title)
    return {
        "command": "dailies-index",
        "passed": True,
        "title": res.title,
        "shot_count": len(res.shots),
        "reel_count": len(res.reels),
        "html_path": _portable_label(res.html_path, Path.cwd()),
        "markdown_path": _portable_label(res.markdown_path, Path.cwd()),
    }, 0


def cmd_contact_sheet(args: argparse.Namespace) -> tuple[dict, int]:
    tiles_path = Path(args.tiles)
    raw = _read_json(tiles_path)
    if not isinstance(raw, list):
        raise CliError("--tiles JSON must be a list of tile objects")
    base = tiles_path.resolve().parent
    tiles: list[ContactSheetTile] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise CliError(f"tile[{idx}] must be a JSON object")
        img = item.get("image_path")
        shot_id = item.get("shot_id")
        if not isinstance(img, str) or not img.strip():
            raise CliError(f"tile[{idx}].image_path must be a non-empty string")
        if not isinstance(shot_id, str) or not shot_id.strip():
            raise CliError(f"tile[{idx}].shot_id must be a non-empty string")
        img_p = Path(img) if Path(img).is_absolute() else (base / img)
        tiles.append(
            ContactSheetTile(
                image_path=img_p,
                shot_id=shot_id,
                timecode=str(item.get("timecode", "")),
                beat_label=str(item.get("beat_label", "")),
                qa_status=str(item.get("qa_status", "")),
            )
        )
    out_path = Path(args.output).resolve()
    validate_durable_path(out_path.parent)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    res = build_contact_sheet(
        tiles,
        out_path,
        columns=args.columns,
        header_title=args.title,
    )
    return {
        "command": "contact-sheet",
        "passed": True,
        "output_path": _portable_label(out_path, Path.cwd()),
        "tile_count": res.tile_count,
        "columns": res.columns,
        "rows": res.rows,
        "width": res.width,
        "height": res.height,
        "sha256": res.sha256,
    }, 0




class _LocalSequenceExecutor:
    """$0 local stage executor for sequence-run --execute.

    Runs validate, puppet_2d / manual_handoff skinning, post, and assemble locally.
    api_live Skinning and any contract with budget.allow_paid true are refused, so the
    CLI execution path can never reach a paid SkinProvider.
    """

    def __init__(self, sequence_path: Path) -> None:
        self.sequence = load_sequence_contract(sequence_path)
        self.contracts: dict[str, tuple[Path, Path]] = {}
        for cpath in self.sequence.resolved_contract_paths():
            doc = _read_json(cpath)
            if isinstance(doc, dict) and isinstance(doc.get("shot_id"), str):
                self.contracts[doc["shot_id"]] = (cpath, cpath.parent)
        self.rendered: dict[str, Path] = {}
        self.posted: dict[str, Path] = {}
        self.order: list[str] = []

    @staticmethod
    def _fail(*errors: str) -> dict[str, Any]:
        return {"passed": False, "errors": list(errors), "cost_usd": 0.0}

    def _load(self, shot_id: str) -> dict:
        cpath, base = self.contracts[shot_id]
        doc = _read_json(cpath)
        if not isinstance(doc, dict):
            raise CliError(f"ShotContract must be a JSON object: {cpath.name}")
        return resolve_contract_paths(doc, base)

    @staticmethod
    def _paid_requested(contract: dict) -> bool:
        budget = contract.get("budget") or {}
        bp = contract.get("blueprint") or {}
        return bool(budget.get("allow_paid", False)) or bp.get("execution_mode", "manual_handoff") == "api_live"

    def __call__(self, node: Any, run_dir: Path) -> dict[str, Any]:
        run_dir = Path(run_dir)
        receipts_dir = run_dir / "receipts"
        stage = node.stage
        if stage == ASSEMBLE_STAGE:
            return self._assemble(run_dir)
        shot_id = str(node.shot_id)
        if shot_id not in self.contracts:
            return self._fail(f"no ShotContract found for shot {shot_id!r}")
        contract = self._load(shot_id)
        if self._paid_requested(contract):
            return self._fail("sequence-run --execute is $0 only: api_live or allow_paid contracts are refused")
        shot_dir = run_dir / shot_id
        _, contract_dir = self.contracts[shot_id]
        anchors: list[tuple[str, Path]] = [("contract", contract_dir), ("runs", run_dir)]
        if stage == VALIDATE_STAGE:
            gate = GATE.validate_shot_contract(contract, check_files=True).to_dict()
            if shot_id not in self.order:
                self.order.append(shot_id)
            return {"passed": bool(gate["passed"]), "errors": list(gate["errors"]), "cost_usd": 0.0}
        shot_dir.mkdir(parents=True, exist_ok=True)
        if stage in ("puppet_2d", "skinning", "render/skinning"):
            receipt, video, _hit = _render_stage(contract, shot_dir, receipts_dir, shot_id, None, anchors)
            if not receipt.get("passed") or not video:
                errs = list(receipt.get("errors") or [])
                if receipt.get("status"):
                    errs.append(f"render stage status: {receipt['status']}")
                return self._fail(*(errs or ["render stage failed"]))
            self.rendered[shot_id] = Path(video)
            return {"passed": True, "cost_usd": float(receipt.get("cost_usd", 0.0))}
        if stage == POST_STAGE:
            video = self.rendered.get(shot_id)
            if video is None:
                rp = receipt_path_for(receipts_dir, shot_id, "puppet_2d" if contract["route"] == "PuppetRoute" else "skinning")
                cached = load_receipt(rp) if rp.is_file() else None
                outs = [p for p in (cached or {}).get("output_paths", []) if str(p).endswith(".mp4")]
                if not outs:
                    return self._fail("render output missing for post stage")
                video = _abs_output(outs[0], run_dir)
            receipt, _hit = _post_stage(contract, str(video), shot_dir, receipts_dir, shot_id, anchors)
            if not receipt.get("passed"):
                return self._fail(*(list(receipt.get("errors") or []) or ["post stage failed"]))
            outs = [p for p in receipt.get("output_paths", []) if str(p).endswith(".mp4")]
            if not outs:
                return self._fail("post stage produced no .mp4 output")
            self.posted[shot_id] = _abs_output(outs[0], run_dir)
            if shot_id not in self.order:
                self.order.append(shot_id)
            return {"passed": True, "cost_usd": float(receipt.get("cost_usd", 0.0))}
        return self._fail(f"unknown stage {stage!r}")

    def _assemble(self, run_dir: Path) -> dict[str, Any]:
        order = [sid for sid in self.contracts if sid in self.posted] or list(self.posted)
        videos: list[Path] = []
        for sid in order:
            p = self.posted.get(sid)
            if p is None:
                candidates = sorted((run_dir / sid / "post").glob("*_post.mp4")) if (run_dir / sid / "post").is_dir() else []
                if not candidates:
                    return self._fail(f"post output missing for shot {sid!r}")
                p = candidates[0]
            videos.append(p)
        if not videos:
            return self._fail("no post outputs to assemble")
        out_dir = run_dir / "dailies"
        receipt = assemble_dailies_reel(videos, [{"shot_id": sid} for sid in order], out_dir)
        validate_receipt(receipt)
        write_receipt(out_dir / "dailies.receipt.json", receipt)
        if not receipt.get("passed"):
            return self._fail(*(list(receipt.get("errors") or []) or ["assemble failed"]))
        return {"passed": True, "cost_usd": float(receipt.get("cost_usd", 0.0))}


def cmd_sequence_run(args: argparse.Namespace) -> tuple[dict, int]:
    seq_path = Path(args.sequence)
    raw = _read_json(seq_path)
    if not isinstance(raw, dict):
        raise CliError("SequenceContract must be a JSON object")
    run_dir = Path(args.run_dir).resolve()
    validate_durable_path(run_dir)
    execute = bool(args.execute)
    res = run_sequence(
        seq_path.resolve(),
        run_dir,
        dry_run=not execute,
        executor=_LocalSequenceExecutor(seq_path.resolve()) if execute else None,
        resume=not bool(args.no_resume),
        max_nodes=args.max_nodes,
        write_checkpoint=not bool(args.no_checkpoint),
    )
    payload = res.to_dict()
    if payload.get("checkpoint_path"):
        payload["checkpoint_path"] = _portable_label(payload["checkpoint_path"], Path.cwd())
    return {"command": "sequence-run", **payload}, (0 if res.passed else 1)


def cmd_scene_split(args: argparse.Namespace) -> tuple[dict, int]:
    beat_path = Path(args.beat_sheet)
    seq_path = Path(args.sequence)
    beat_raw = _read_json(beat_path)
    if not isinstance(beat_raw, dict):
        raise CliError("BeatSheet must be a JSON object")
    seq_raw = _read_json(seq_path)
    if not isinstance(seq_raw, dict):
        raise CliError("SequenceContract must be a JSON object")
    res = split_scene_to_shots(
        beat_path.resolve(),
        seq_path.resolve(),
        scene_id=args.scene_id,
        carry_hero_frames=not bool(args.no_carry_hero_frames),
    )
    payload: dict[str, Any] = {
        "command": "scene-split",
        "passed": True,
        "sequence_id": res.sequence_id,
        "beat_sheet_id": res.beat_sheet_id,
        "shot_count": len(res.shots),
        "shot_ids": res.shot_ids,
        "shots": [s.to_dict() for s in res.shots],
        "carries": [c.to_dict() for c in res.carries],
        "warnings": list(res.warnings),
    }
    if args.output_dir:
        out_dir = Path(args.output_dir).resolve()
        validate_durable_path(out_dir)
        written = write_scene_split(res, out_dir)
        payload["output_dir"] = _portable_label(out_dir, Path.cwd())
        payload["files"] = [p.resolve().relative_to(out_dir).as_posix() for p in written]
    return payload, 0


def cmd_master(args: argparse.Namespace) -> tuple[dict, int]:
    in_path = Path(args.input).resolve()
    if not in_path.is_file():
        raise CliError(f"input clip not found: {args.input}")
    out_path = Path(args.output).resolve()
    validate_durable_path(out_path.parent)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report = run_mastering(
        in_path,
        out_path,
        args.profile,
        validate=not bool(args.no_validate),
    )
    payload = report.to_dict()
    cwd = Path.cwd()
    in_label = _portable_label(in_path, cwd)
    out_label = _portable_label(out_path, cwd)
    payload["output_path"] = out_label
    payload["ffmpeg_cmd"] = [
        in_label if tok == str(in_path) else (out_label if tok == str(out_path) else tok)
        for tok in payload.get("ffmpeg_cmd", [])
    ]
    passed = True if report.validation is None else bool(report.validation.passed)
    return {"command": "master", "passed": passed, **payload}, (0 if passed else 1)


def cmd_dropbox_match(args: argparse.Namespace) -> tuple[dict, int]:
    dropbox = Path(args.dropbox).resolve()
    if not dropbox.is_dir():
        raise CliError(f"dropbox directory not found: {args.dropbox}")
    contract_paths: list[Path] = []
    for raw_p in args.contracts:
        p = Path(raw_p)
        doc = _read_json(p)
        if not isinstance(doc, dict):
            raise CliError(f"ShotContract must be a JSON object: {raw_p}")
        contract_paths.append(p.resolve())
    plan = match_dropbox_clips(
        dropbox,
        contract_paths,
        min_score=float(args.min_score),
        duration_tolerance_s=float(args.duration_tolerance),
        recursive=bool(args.recursive),
    )
    payload = plan.to_dict()
    if args.output:
        out_path = Path(args.output).resolve()
        validate_durable_path(out_path.parent)
        write_ingest_plan(plan, out_path)
        payload["output_path"] = _portable_label(out_path, Path.cwd())
    return {"command": "dropbox-match", "passed": bool(plan.complete), **payload}, (0 if plan.complete else 1)


def cmd_av_sync(args: argparse.Namespace) -> tuple[dict, int]:
    clip_path = Path(args.clip).resolve()
    if not clip_path.exists():
        raise CliError(f"clip path not found: {args.clip}")
    frames_arg: Any = clip_path
    if clip_path.is_dir():
        frame_files = sorted(clip_path.glob("*.png"))
        if not frame_files:
            raise CliError(f"no PNG frames found in directory: {args.clip}")
        frames_arg = frame_files
    audio_path: Path | None = None
    if args.audio:
        audio_path = Path(args.audio).resolve()
        if not audio_path.is_file():
            raise CliError(f"audio file not found: {args.audio}")
    report = measure_av_sync(
        frames_arg,
        audio=audio_path,
        fps=args.fps,
        drift_tolerance_s=float(args.drift_tolerance),
        max_lag_s=float(args.max_lag),
    )
    payload = report.to_dict()
    return {"command": "av-sync", **payload}, (0 if report.passed else 1)


def cmd_profile(args: argparse.Namespace) -> tuple[dict, int]:
    run_dir = Path(args.run_dir).resolve()
    if not run_dir.is_dir():
        raise CliError(f"run directory not found: {args.run_dir}")
    report = profile_run_receipts(run_dir, top_n=int(args.top_n))
    payload = report.to_dict()
    if args.output_dir:
        out_dir = Path(args.output_dir).resolve()
        validate_durable_path(out_dir)
        written = write_profile_reports(report, out_dir, title=args.title)
        cwd = Path.cwd()
        payload["reports"] = {k: _portable_label(v, cwd) for k, v in written.items()}
    return {"command": "profile", "passed": True, **payload}, 0


def cmd_hygiene(args: argparse.Namespace) -> tuple[dict, int]:
    root_path = Path(args.root).resolve()
    if not root_path.is_dir():
        raise CliError(f"hygiene root is not a directory: {args.root}")
    report = audit_repo_hygiene(root_path, exclude_dirs=tuple(args.exclude_dirs or ()))
    payload = report.to_dict()
    payload["root"] = _portable_label(root_path, Path.cwd())
    if args.markdown:
        md_path = Path(args.markdown).resolve()
        validate_durable_path(md_path.parent)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(report.render_markdown(), encoding="utf-8")
        payload["markdown_path"] = _portable_label(md_path, Path.cwd())
    return {"command": "hygiene", **payload}, (0 if report.passed else 1)


def _safe_cli_label(path: Any) -> str:
    """Basename-only, surrogate-safe label (never leaks host directories)."""
    name = str(path).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if name in ("", ".", ".."):
        name = "<invalid>"
    return name.encode("utf-8", "replace").decode("utf-8")


def _read_json_sanitized(path: str | Path) -> Any:
    """Like _read_json, but error messages name only the file basename."""
    p = Path(path)
    label = _safe_cli_label(path)
    if p.is_dir():
        raise CliError(f"path is a directory, not a file: {label}")
    if not p.is_file():
        raise CliError(f"file not found: {label}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CliError(f"not valid JSON: {label}: {exc.msg} (line {exc.lineno})") from exc
    except (UnicodeDecodeError, OSError, RecursionError) as exc:
        raise CliError(f"cannot read JSON file: {label}: {type(exc).__name__}") from exc


def cmd_prompt_compile(args: argparse.Namespace) -> tuple[dict, int]:
    contract_path = Path(args.contract)
    contract_doc = _read_json_sanitized(contract_path)
    if not isinstance(contract_doc, dict):
        raise CliError("ShotContract must be a JSON object")
    beat_doc: dict | None = None
    if args.beat_sheet:
        raw_beat = _read_json_sanitized(args.beat_sheet)
        if not isinstance(raw_beat, dict):
            raise CliError("BeatSheet must be a JSON object")
        beat_doc = raw_beat
    asset_doc: dict | None = None
    if getattr(args, "asset_pack", None):
        raw_pack = _read_json_sanitized(Path(args.asset_pack))
        if not isinstance(raw_pack, dict):
            raise CliError("AssetPack must be a JSON object")
        asset_doc = raw_pack
    if args.provider:
        eff_prov = args.provider
    elif isinstance(contract_doc.get("blueprint"), dict):
        eff_prov = resolve_provider(contract_doc)
    else:
        eff_prov = None
    use_structured = bool(
        getattr(args, "structured", False)
        or getattr(args, "asset_pack", None)
        or getattr(args, "prompt_brief", None)
        or getattr(args, "model", None)
        or eff_prov == "kling"
    )
    cli_model = getattr(args, "model", None)
    if cli_model is not None and cli_model not in PROMPT_COMPILE_KLING_MODELS:
        raise CliError(
            f"unknown --model {cli_model!r}; supported: {', '.join(PROMPT_COMPILE_KLING_MODELS)}"
        )
    bp_model = (contract_doc.get("blueprint") or {}).get("model") if isinstance(contract_doc.get("blueprint"), dict) else None
    if use_structured and bp_model is not None and bp_model not in PROMPT_COMPILE_KLING_MODELS:
        raise CliError(
            f"unknown blueprint.model {bp_model!r}; supported: {', '.join(PROMPT_COMPILE_KLING_MODELS)}"
        )
    if use_structured:
        compiled_s = compile_structured_prompt(
            contract_doc,
            asset_pack=asset_doc,
            beat_sheet=beat_doc,
            prompt_brief_path=getattr(args, "prompt_brief", None),
            provider=args.provider or eff_prov,
            model=getattr(args, "model", None),
            strict=False,
        )
        payload = compiled_s.to_dict()
        ok = bool(compiled_s.passed)
        return {"command": "prompt-compile", **payload, "passed": ok}, (0 if ok else 1)
    compiled = compile_provider_prompt(
        contract_doc,
        beat_sheet=beat_doc,
        performance_recipe=args.performance_recipe,
        provider=args.provider or eff_prov,
        max_chars=args.max_chars,
        on_overflow=args.on_overflow,
    )
    payload = compiled.to_dict()
    ok = bool(compiled.lint.passed)
    return {"command": "prompt-compile", "passed": ok, **payload}, (0 if ok else 1)


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #
def cmd_brief_compile(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.brief))
    val = validate_brief_request(raw)
    if not val.accepted or val.request is None:
        return {
            "command": "brief-compile",
            "passed": False,
            "mode": args.mode,
            "errors": list(val.errors),
            "warnings": list(val.warnings),
        }, 1
    if args.mode == "shot":
        compiled = compile_brief_to_shot_contract(val.request)
    else:
        compiled = compile_brief_to_sequence(val.request)
    payload: dict[str, Any] = {
        "command": "brief-compile",
        "passed": True,
        "mode": args.mode,
        "warnings": list(val.warnings),
        "result": compiled,
    }
    if args.output:
        out_path = Path(args.output).resolve()
        validate_durable_path(out_path.parent)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(compiled, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        payload["output_path"] = _portable_label(out_path, Path.cwd())
    return payload, 0


def cmd_reframe(args: argparse.Namespace) -> tuple[dict, int]:
    src = Path(args.input).resolve()
    dst = Path(args.output).resolve()
    validate_durable_path(dst.parent)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cfg = ReframeConfig(
        preset=AspectPreset(args.preset),
        focus_x=args.focus_x,
        focus_y=args.focus_y,
        out_width=args.width,
        out_height=args.height,
        keep_audio=not bool(args.no_audio),
    )
    res = reframe_clip(src, dst, cfg)
    return {
        "command": "reframe",
        "passed": True,
        "preset": res.preset,
        "src_width": res.src_width,
        "src_height": res.src_height,
        "out_width": res.out_width,
        "out_height": res.out_height,
        "crop": res.crop.to_dict(),
        "output_path": _portable_label(dst, Path.cwd()),
        "sha256": res.sha256,
        "size_bytes": res.size_bytes,
    }, 0


def cmd_teaser(args: argparse.Namespace) -> tuple[dict, int]:
    shots_path = Path(args.shots).resolve()
    raw = _read_json(shots_path)
    items = raw.get("shots") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise CliError("--shots JSON must be a non-empty list or an object with a 'shots' list")
    resolved_shots: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise CliError("each shot entry must be a JSON object")
        entry = dict(item)
        p = entry.get("path")
        if isinstance(p, str) and p and not Path(p).is_absolute():
            entry["path"] = str((shots_path.parent / p).resolve())
        resolved_shots.append(entry)
    dst = Path(args.output).resolve()
    validate_durable_path(dst.parent)
    dst.parent.mkdir(parents=True, exist_ok=True)
    spec = CutdownSpec(
        shots=tuple(resolved_shots),
        target_s=args.target_s,
        fade_to_black=bool(args.fade_to_black),
        fade_s=args.fade_s,
        fps=args.fps,
        width=args.width,
        height=args.height,
        include_audio=not bool(args.no_audio),
    )
    res = build_teaser_cutdown(spec, dst)
    return {
        "command": "teaser",
        "passed": True,
        "output_path": _portable_label(dst, Path.cwd()),
        "target_s": res.target_s,
        "duration_s": res.duration_s,
        "fps": res.fps,
        "width": res.width,
        "height": res.height,
        "has_audio": res.has_audio,
        "fade_to_black": res.fade_to_black,
        "segment_count": len(res.segments),
    }, 0


def cmd_thumbnail(args: argparse.Namespace) -> tuple[dict, int]:
    video = Path(args.video).resolve()
    out = Path(args.output).resolve()
    if args.count == 1:
        validate_durable_path(out.parent)
        out.parent.mkdir(parents=True, exist_ok=True)
        rep = pick_hero_thumbnail(video, out)
        mode = "hero"
    else:
        validate_durable_path(out)
        out.mkdir(parents=True, exist_ok=True)
        rep = extract_thumbnail_candidates(video, out, count=args.count)
        mode = "candidates"
    return {
        "command": "thumbnail",
        "passed": True,
        "mode": mode,
        "output_path": _portable_label(out, Path.cwd()),
        "width": rep.width,
        "height": rep.height,
        "fps": rep.fps,
        "frame_count": rep.frame_count,
        "candidate_count": len(rep.candidates),
        "hero": rep.hero.to_dict() if rep.hero is not None else None,
    }, 0


def cmd_caption_burnin(args: argparse.Namespace) -> tuple[dict, int]:
    src = Path(args.input).resolve()
    srt = Path(args.srt).resolve()
    dst = Path(args.output).resolve()
    validate_durable_path(dst.parent)
    dst.parent.mkdir(parents=True, exist_ok=True)
    style = CaptionStyle(
        font_size=args.font_size,
        position=args.position,
        platform=args.platform,
    )
    res = burn_in_captions(src, srt, dst, style, engine=args.engine)
    return {
        "command": "caption-burnin",
        "passed": True,
        "output_path": _portable_label(dst, Path.cwd()),
        "engine": res.engine,
        "width": res.width,
        "height": res.height,
        "cue_count": res.cue_count,
        "fps": res.fps,
        "has_audio": res.has_audio,
    }, 0


def cmd_provenance(args: argparse.Namespace) -> tuple[dict, int]:
    ledger_path = Path(args.ledger).resolve()
    root_dir = Path(args.root).resolve()
    if args.action == "record":
        if not args.asset:
            raise CliError("--asset is required when --action record")
        validate_durable_path(ledger_path.parent)
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger = ProvenanceLedger.load(ledger_path) if ledger_path.is_file() else ProvenanceLedger()
        ledger.root = str(root_dir)
        entry = record_asset_provenance(ledger, args.asset, args.origin, args.clearance)
        ledger.save(ledger_path)
        return {
            "command": "provenance",
            "action": "record",
            "passed": True,
            "ledger_path": _portable_label(ledger_path, Path.cwd()),
            "entry": entry.to_dict(),
            "entry_count": len(ledger.entries),
        }, 0
    ledger = ProvenanceLedger.load(ledger_path)
    if args.action == "verify":
        ver = verify_provenance_ledger(ledger, root_dir)
        clr = check_clearance_ready(ledger)
        ok = bool(ver["ok"])
        return {
            "command": "provenance",
            "action": "verify",
            "passed": ok,
            "verify": ver,
            "clearance": clr,
        }, (0 if ok else 1)
    clr = check_clearance_ready(ledger)
    ready = bool(clr["ready"])
    return {
        "command": "provenance",
        "action": "clearance",
        "passed": ready,
        "clearance": clr,
    }, (0 if ready else 1)


def cmd_episode_validate(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.manifest))
    res = validate_episode_manifest(raw)
    return {"command": "episode-validate", **res.to_dict()}, (0 if res.passed else 1)


def cmd_migrate_contract(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.input))
    if not isinstance(raw, dict):
        raise CliError("contract input must be a JSON object")
    if args.kind == "sequence":
        res = migrate_sequence_contract(raw)
    else:
        res = migrate_shot_contract(raw)
    payload: dict[str, Any] = {
        "command": "migrate-contract",
        "passed": bool(res.valid),
        "kind": args.kind,
        **res.to_dict(),
    }
    if args.output and res.valid:
        out_path = Path(args.output).resolve()
        validate_durable_path(out_path.parent)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(res.migrated, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        payload["output_path"] = _portable_label(out_path, Path.cwd())
    return payload, (0 if res.valid else 1)


def cmd_hook_pacing(args: argparse.Namespace) -> tuple[dict, int]:
    metrics = analyze_shot_pacing(
        args.durations,
        intro_silence_s=args.intro_silence,
        outro_silence_s=args.outro_silence,
    )
    report = evaluate_hook_strength(metrics, format_kind=args.format)
    return {"command": "hook-pacing", **report.to_dict()}, (0 if report.passed else 1)


def cmd_safe_zone(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.elements))
    elements = raw.get("elements") if isinstance(raw, dict) else raw
    if not isinstance(elements, list):
        raise CliError("--elements JSON must be a list or an object with an 'elements' list")
    report = audit_frame_safe_zones(elements, args.platform, args.width, args.height)
    return {
        "command": "safe-zone",
        "passed": bool(report.passed),
        **report.to_dict(),
    }, (0 if report.passed else 1)


def cmd_delivery_audit(args: argparse.Namespace) -> tuple[dict, int]:
    spec: dict[str, Any] = {}
    if args.spec:
        raw_spec = _read_json(Path(args.spec))
        if not isinstance(raw_spec, dict):
            raise CliError("--spec JSON must be an object")
        spec = dict(raw_spec)
    if args.require_provenance:
        spec["require_provenance"] = True
    report = audit_delivery_package(Path(args.package_dir).resolve(), spec or None)
    return {"command": "delivery-audit", **report.to_dict()}, (0 if report.passed else 1)


def cmd_release_package(args: argparse.Namespace) -> tuple[dict, int]:
    if args.verify:
        ver = verify_release_package(Path(args.verify).resolve())
        return {
            "command": "release-package",
            "mode": "verify",
            **ver,
        }, (0 if ver.get("passed") else 1)
    if not args.release_id or not args.artifacts or not args.output_dir:
        raise CliError("--release-id, --artifacts, and --output-dir are required unless --verify is used")
    art_path = Path(args.artifacts).resolve()
    raw = _read_json(art_path)
    if isinstance(raw, dict):
        artifacts: Any = {
            k: str((art_path.parent / v).resolve()) if isinstance(v, str) and not Path(v).is_absolute() else v
            for k, v in raw.items()
        }
    elif isinstance(raw, list):
        artifacts = [
            str((art_path.parent / v).resolve()) if isinstance(v, str) and not Path(v).is_absolute() else v
            for v in raw
        ]
    else:
        raise CliError("--artifacts JSON must be an object mapping rel_path->src_path or a list of paths")
    out_dir = Path(args.output_dir).resolve()
    validate_durable_path(out_dir)
    pkg = build_release_package(args.release_id, artifacts, out_dir, archive=bool(args.archive))
    return {
        "command": "release-package",
        "mode": "build",
        "passed": True,
        **pkg.to_dict(),
    }, 0


def cmd_telemetry_digest(args: argparse.Namespace) -> tuple[dict, int]:
    digest = aggregate_run_reports(
        [Path(p).resolve() for p in args.reports],
        ledger_path=Path(args.ledger).resolve() if args.ledger else None,
        event_log_path=Path(args.events).resolve() if args.events else None,
    )
    payload: dict[str, Any] = {
        "command": "telemetry-digest",
        "passed": True,
        **digest.to_dict(),
    }
    if args.markdown:
        md_path = Path(args.markdown).resolve()
        validate_durable_path(md_path.parent)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_digest_markdown(digest), encoding="utf-8")
        payload["markdown_path"] = _portable_label(md_path, Path.cwd())
    return payload, 0



def cmd_fan_triage(args: argparse.Namespace) -> tuple[dict, int]:
    prompt_raw = _read_json(Path(args.prompt))
    history_raw = _read_json(Path(args.history)) if args.history else None
    policy_raw = _read_json(Path(args.policy)) if args.policy else None
    decision = triage_fan_prompt(prompt_raw, history=history_raw, policy=policy_raw)
    payload: dict[str, Any] = {
        "command": "fan-triage",
        "passed": decision.decision != "reject",
        "decision": decision.to_dict(),
    }
    if args.reply is not None:
        pack = build_fan_response_pack(decision, reply_text=args.reply)
        payload["response_pack"] = pack.to_dict()
    return payload, (0 if payload["passed"] else 1)


def cmd_playbook_export(args: argparse.Namespace) -> tuple[dict, int]:
    ch_raw = _read_json(Path(args.channels))
    channels = ch_raw["channels"] if isinstance(ch_raw, dict) and "channels" in ch_raw else ch_raw
    it_raw = _read_json(Path(args.items))
    items = it_raw["items"] if isinstance(it_raw, dict) and "items" in it_raw else it_raw
    bundle = build_playbook_bundle(channels, items, bundle_id=args.bundle_id)
    validation = validate_playbook_bundle(bundle)
    passed = bool(validation.get("ok"))
    payload: dict[str, Any] = {
        "command": "playbook-export",
        "passed": passed,
        "bundle": bundle.to_dict(),
        "validation": validation,
    }
    if args.output:
        out_path = Path(args.output).resolve()
        validate_durable_path(out_path.parent)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(bundle.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        payload["output_path"] = _portable_label(out_path, Path.cwd())
    return payload, (0 if passed else 1)


def cmd_localize_validate(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.pack))
    val = validate_localization_pack(raw)
    passed = bool(val.passed)
    payload: dict[str, Any] = {
        "command": "localize-validate",
        "passed": passed,
        "validation": val.to_dict(),
    }
    if args.check_parity:
        parity = check_locale_parity(
            raw,
            reference_locale=args.reference_locale,
            required_kinds=args.required_kinds,
            duration_tolerance_s=float(args.duration_tolerance),
        )
        payload["parity"] = parity.to_dict()
        passed = passed and bool(parity.passed)
        payload["passed"] = passed
    return payload, (0 if passed else 1)


def cmd_cast_validate(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.sheet))
    val = validate_cast_sheet(raw)
    passed = bool(val.passed)
    payload: dict[str, Any] = {
        "command": "cast-validate",
        "passed": passed,
        "validation": val.to_dict(),
    }
    if args.shot:
        shot_raw = _read_json(Path(args.shot))
        resolved = resolve_shot_cast(raw, shot_raw, strict=not bool(args.non_strict))
        payload["resolved_shot"] = resolved
    return payload, (0 if passed else 1)


def cmd_chapters_export(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.chapters))
    if isinstance(raw, dict):
        chapters = raw.get("chapters") if "chapters" in raw else raw.get("markers")
        if not isinstance(chapters, list):
            raise CliError("chapters JSON object must contain a 'chapters' or 'markers' list")
        dur = args.duration if args.duration is not None else raw.get("duration_s")
        track_id = args.track_id or str(raw.get("track_id") or "chapters")
    elif isinstance(raw, list):
        chapters = raw
        dur = args.duration
        track_id = args.track_id or "chapters"
    else:
        raise CliError("chapters input must be a JSON object or list")
    if dur is None:
        raise CliError("--duration is required when chapters JSON has no 'duration_s'")
    track = build_chapter_track(chapters, float(dur), track_id=track_id)
    errors = validate_chapter_track(track)
    passed = len(errors) == 0
    payload: dict[str, Any] = {
        "command": "chapters-export",
        "passed": passed,
        "errors": errors,
        "track": track.to_dict(),
    }
    if passed:
        if args.format in ("ffmetadata", "both"):
            payload["ffmetadata"] = export_ffmetadata_chapters(track)
        if args.format in ("youtube", "both"):
            payload["youtube"] = export_youtube_chapters(track, strict=not bool(args.non_strict))
        if args.output:
            out_path = Path(args.output).resolve()
            validate_durable_path(out_path.parent)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if args.format == "ffmetadata":
                out_path.write_text(payload["ffmetadata"], encoding="utf-8")
            elif args.format == "youtube":
                out_path.write_text(payload["youtube"], encoding="utf-8")
            else:
                out_path.write_text(
                    json.dumps(
                        {
                            "track": payload["track"],
                            "ffmetadata": payload["ffmetadata"],
                            "youtube": payload["youtube"],
                        },
                        indent=2,
                        sort_keys=True,
                    )
                    + "\n",
                    encoding="utf-8",
                )
            payload["output_path"] = _portable_label(out_path, Path.cwd())
    return payload, (0 if passed else 1)


def cmd_dialogue_timing(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.lines))
    lines = raw["lines"] if isinstance(raw, dict) and "lines" in raw else raw
    if not isinstance(lines, list):
        raise CliError("lines input must be a JSON list or an object with a 'lines' list")
    beats = build_dialogue_timeline(
        lines,
        start_s=float(args.start_s),
        words_per_minute=float(args.wpm),
        gap_s=float(args.gap_s),
        speaker_change_gap_s=float(args.speaker_change_gap_s),
        fps=float(args.fps) if args.fps is not None else None,
    )
    beat_dicts = [b.to_dict() for b in beats]
    total_s = round(beats[-1].end_s - float(args.start_s), 6) if beats else 0.0
    payload: dict[str, Any] = {
        "command": "dialogue-timing",
        "passed": True,
        "beat_count": len(beat_dicts),
        "total_duration_s": total_s,
        "beats": beat_dicts,
    }
    if args.output:
        out_path = Path(args.output).resolve()
        validate_durable_path(out_path.parent)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        payload["output_path"] = _portable_label(out_path, Path.cwd())
    return payload, 0


def cmd_stems_export(args: argparse.Namespace) -> tuple[dict, int]:
    stems_file = Path(args.stems).resolve()
    raw = _read_json(stems_file)
    entries = raw["stems"] if isinstance(raw, dict) and "stems" in raw else raw
    if not isinstance(entries, list):
        raise CliError("stems input must be a JSON list or an object with a 'stems' list")
    specs: list[StemSpec] = []
    for item in entries:
        if not isinstance(item, dict):
            raise CliError("each stem entry must be a JSON object")
        raw_p = Path(str(item.get("path", "")))
        resolved_p = raw_p if raw_p.is_absolute() else (stems_file.parent / raw_p)
        specs.append(
            StemSpec(
                stem_id=str(item.get("stem_id", "")),
                path=resolved_p,
                role=str(item.get("role", "")),
                gain_db=float(item.get("gain_db", 0.0)),
                start_s=float(item.get("start_s", 0.0)),
            )
        )
    errors = validate_stem_set(specs, check_files=True)
    if errors:
        return {"command": "stems-export", "passed": False, "errors": list(errors)}, 1
    out_dir = Path(args.output_dir).resolve()
    validate_durable_path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    res = export_me_and_dialogue_stems(
        specs,
        out_dir,
        duration_s=float(args.duration) if args.duration is not None else None,
        sample_rate_hz=int(args.sample_rate),
        overwrite=not bool(args.no_overwrite),
        allow_paid=False,
    )
    return {"command": "stems-export", "passed": True, **res.to_dict()}, 0


def cmd_gif_preview(args: argparse.Namespace) -> tuple[dict, int]:
    src = Path(args.source).resolve()
    dst = Path(args.output).resolve()
    validate_durable_path(dst.parent)
    dst.parent.mkdir(parents=True, exist_ok=True)
    spec = PreviewSpec(
        source_path=src,
        start_s=float(args.start_s),
        duration_s=float(args.duration_s) if args.duration_s is not None else None,
        fps=float(args.fps),
        width=int(args.width) if args.width is not None else None,
        height=int(args.height) if args.height is not None else None,
        max_colors=int(args.max_colors),
        quality=int(args.quality),
        loop=int(args.loop),
        allow_paid=False,
    )
    if args.format == "webp":
        res = render_webp_preview(spec, dst)
    else:
        res = render_gif_preview(spec, dst)
    return {
        "command": "gif-preview",
        "passed": True,
        "format": res.format,
        "output_path": _portable_label(dst, Path.cwd()),
        "width": res.width,
        "height": res.height,
        "frame_count": res.frame_count,
        "fps": res.fps,
        "duration_s": res.duration_s,
        "size_bytes": res.size_bytes,
        "sha256": res.sha256,
    }, 0


def cmd_end_card(args: argparse.Namespace) -> tuple[dict, int]:
    dst = Path(args.output).resolve()
    validate_durable_path(dst.parent)
    dst.parent.mkdir(parents=True, exist_ok=True)
    spec = EndCardSpec(
        aspect_ratio=args.aspect_ratio,
        width=int(args.width) if args.width is not None else None,
        height=int(args.height) if args.height is not None else None,
        title=args.title,
        subtitle=args.subtitle,
        cta_text=args.cta,
        duration_s=float(args.duration_s),
        fps=float(args.fps),
        fade_in_s=float(args.fade_in_s),
        fade_out_s=float(args.fade_out_s),
        allow_paid=False,
    )
    if args.mode == "frame":
        img = render_end_card_frame(spec)
        img.save(dst)
        return {
            "command": "end-card",
            "mode": "frame",
            "passed": True,
            "output_path": _portable_label(dst, Path.cwd()),
            "width": img.width,
            "height": img.height,
        }, 0
    res = render_end_card_video(spec, dst)
    return {
        "command": "end-card",
        "mode": "video",
        "passed": True,
        "output_path": _portable_label(dst, Path.cwd()),
        **res.to_dict(),
    }, 0


def cmd_audio_clipping(args: argparse.Namespace) -> tuple[dict, int]:
    report = audit_audio_clipping(Path(args.audio))
    return {"command": "audio-clipping", **report.to_dict()}, (0 if report.passed else 1)


def cmd_flicker_detect(args: argparse.Namespace) -> tuple[dict, int]:
    report = audit_video_flicker(
        Path(args.video),
        fps=float(args.fps) if args.fps is not None else None,
        luma_threshold=float(args.luma_threshold),
        chroma_threshold=float(args.chroma_threshold),
        max_flicker_ratio=float(args.max_flicker_ratio),
        max_frames=int(args.max_frames) if args.max_frames is not None else None,
    )
    return {"command": "flicker-detect", **report.to_dict()}, (0 if report.passed else 1)


def cmd_prompt_ab(args: argparse.Namespace) -> tuple[dict, int]:
    if args.prompt and args.prompt_file:
        raise CliError("pass either --prompt or --prompt-file, not both")
    if args.prompt_file:
        base_prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip()
    elif args.prompt:
        base_prompt = args.prompt
    else:
        raise CliError("one of --prompt or --prompt-file is required")
    variants = generate_prompt_variants(
        base_prompt,
        strategies=args.strategies,
        max_variants=int(args.max_variants),
    )
    report = diff_prompt_variants(variants, reference_id=args.reference_id)
    return {
        "command": "prompt-ab",
        "passed": True,
        "variants": [v.to_dict() for v in variants],
        "report": report.to_dict(),
    }, 0


def _load_snapshot_arg(path: Path):
    """Load a snapshot directory or inventory file without dereferencing symlinks.

    Paths stay unresolved so snapshot_verify.py can refuse symlinks itself.
    """
    if not path.is_symlink() and path.is_dir():
        return build_snapshot_inventory(path)
    return load_snapshot_inventory(path)


def cmd_snapshot_verify(args: argparse.Namespace) -> tuple[dict, int]:
    if args.baseline:
        baseline_inv = _load_snapshot_arg(Path(args.baseline))
        cur_arg = args.current or args.root
        if not cur_arg:
            raise CliError("--current or --root is required when --baseline is provided")
        current_inv = _load_snapshot_arg(Path(cur_arg))
        diff = compare_snapshot_inventories(baseline_inv, current_inv)
        passed = not diff.drifted
        return {
            "command": "snapshot-verify",
            "mode": "compare",
            "passed": passed,
            "diff": diff.to_dict(),
        }, (0 if passed else 1)
    if not args.root:
        raise CliError("--root is required when --baseline is not provided")
    inv = build_snapshot_inventory(Path(args.root))
    payload: dict[str, Any] = {
        "command": "snapshot-verify",
        "mode": "inventory",
        "passed": True,
        "file_count": len(inv.files),
        "total_bytes": inv.total_bytes,
        "inventory_sha256": inv.inventory_sha256,
    }
    if args.output:
        out_path = Path(args.output)
        # Refuse the output and every symlinked ancestor before any mkdir, so a
        # symlinked parent directory can never receive the inventory.
        refuse_symlink_ancestors(out_path, "inventory output path")
        validate_durable_path(out_path.parent.resolve())
        out_path.parent.mkdir(parents=True, exist_ok=True)
        write_snapshot_inventory(inv, out_path)
        payload["output_path"] = _portable_label(out_path, Path.cwd())
    return payload, 0



# --------------------------------------------------------------------------- #
# v1.5 (Wave 7) subcommands: all local, deterministic where the underlying
# module is, and $0 (allow_paid is never enabled).
# --------------------------------------------------------------------------- #
def _v15_refuse_symlink_write(path: Path) -> None:
    """Refuse an output path, or any existing ancestor of it, that is a symlink."""
    if ".." in path.parts:
        raise CliError("output path must not contain '..' components")
    absolute = path if path.is_absolute() else Path.cwd() / path
    parts = absolute.parts
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        if current.is_symlink():
            raise CliError(f"refusing to write through a symlink: {current.name!r}")


def _v15_write_text(path_str: str | Path, text: str) -> str:
    out_path = Path(path_str)
    _v15_refuse_symlink_write(out_path)
    validate_durable_path(out_path.parent)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8", newline="\n")
    return _portable_label(out_path, Path.cwd())


def _v15_json_text(doc: Any) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _v15_read_text(path_str: str | Path) -> str:
    p = Path(path_str)
    if not p.is_file():
        raise CliError(f"file not found: {p}")
    try:
        return p.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CliError(f"not valid UTF-8 text: {p}") from exc


def _v15_plain(value: Any) -> Any:
    """Turn dataclasses / mappings into JSON-safe plain data."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        to_dict = getattr(value, "to_dict", None)
        if callable(to_dict):
            return _v15_plain(to_dict())
        return {f.name: _v15_plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {str(k): _v15_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_v15_plain(v) for v in value]
    if isinstance(value, Path):
        return value.as_posix()
    return value


def cmd_project_init(args: argparse.Namespace) -> tuple[dict, int]:
    result = init_project_workspace(
        args.target_dir,
        project_name=args.project_name,
        fps=int(args.fps),
        width=int(args.width),
        height=int(args.height),
        route=args.route,
        allow_paid=False,
        include_sample_pack=not bool(args.no_sample_pack),
        overwrite=bool(args.overwrite),
    )
    config_path = Path(args.target_dir) / PROJECT_CONFIG_FILENAME
    config = load_project_config(config_path)
    return {
        "command": "project-init",
        "passed": True,
        "allow_paid": config.allow_paid,
        "result": result.to_dict(),
        "config": config.to_dict(),
    }, 0


def cmd_project_config(args: argparse.Namespace) -> tuple[dict, int]:
    overrides: dict[str, Any] = {}
    for item in args.set or []:
        if "=" not in item:
            raise CliError(f"--set expects KEY=VALUE, got {item!r}")
        key, raw = item.split("=", 1)
        key = key.strip()
        if not key:
            raise CliError("--set key must not be empty")
        try:
            overrides[key] = json.loads(raw)
        except json.JSONDecodeError:
            overrides[key] = raw
    effective = resolve_effective_config(
        project_file=args.config if args.config else None,
        cli_overrides=overrides or None,
    )
    issues = validate_project_config(effective)
    payload: dict[str, Any] = {
        "command": "project-config",
        "passed": not issues,
        "allow_paid": effective.allow_paid,
        "config": effective.to_dict(),
        "issues": list(issues),
    }
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, serialize_project_config(effective))
    return payload, (0 if not issues else 1)


def cmd_preflight(args: argparse.Namespace) -> tuple[dict, int]:
    config = None
    if args.config:
        config = load_project_config(args.config).to_dict()
    kwargs: dict[str, Any] = {
        "min_free_mb": float(args.min_free_mb),
        "check_writable": not bool(args.no_writable_check),
        "output_dir": args.output_dir,
        "probe_versions": bool(args.probe_versions),
        "allow_paid": False,
        "config": config,
        "required_paths": args.required_path or None,
    }
    if args.required_tool:
        kwargs["required_tools"] = tuple(args.required_tool)
    report = run_preflight(args.workspace, **kwargs)
    return {
        "command": "preflight",
        "passed": bool(report.ready),
        "report": json.loads(serialize_preflight_report(report)),
    }, (0 if report.ready else 1)


def cmd_dag_graph(args: argparse.Namespace) -> tuple[dict, int]:
    spec = _read_json(Path(args.sequence))
    graph = build_sequence_dag(
        spec,
        graph_id=args.graph_id,
        default_route=args.default_route,
        link_shots=not bool(args.no_link_shots),
    )
    if args.format == "dot":
        text = render_dot_dag(graph, rankdir=args.direction)
    else:
        text = render_mermaid_dag(graph, direction=args.direction)
    payload: dict[str, Any] = {
        "command": "dag-graph",
        "passed": True,
        "format": args.format,
        "graph_id": graph.graph_id,
        "node_count": len(graph.nodes),
        "edge_count": len(graph.edges),
        "diagram": text,
    }
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, text)
    return payload, 0


def cmd_benchmark(args: argparse.Namespace) -> tuple[dict, int]:
    report = run_local_benchmark(
        args.work_dir,
        iterations=int(args.iterations),
        timeout_s=float(args.timeout),
        include_ffmpeg=bool(args.include_ffmpeg),
        include_subprocess=not bool(args.no_subprocess),
    )
    return {"command": "benchmark", **report.to_dict()}, (0 if report.passed else 1)


def cmd_release_notes(args: argparse.Namespace) -> tuple[dict, int]:
    notes = build_release_notes(
        Path(args.before),
        Path(args.after),
        title=args.title,
        highlights=tuple(args.highlight or ()),
    )
    payload: dict[str, Any] = {"command": "release-notes", "passed": True, **notes.to_dict()}
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, notes.markdown)
    return payload, 0


def cmd_series_continuity(args: argparse.Namespace) -> tuple[dict, int]:
    if args.new:
        if args.ledger or args.episode or args.facts:
            raise CliError("--new cannot be combined with --ledger, --episode, or --facts")
        ledger = new_series_ledger(args.new)
    else:
        if not args.ledger:
            raise CliError("--ledger or --new is required")
        ledger = SeriesLedger.from_dict(_read_json(Path(args.ledger)))
    if bool(args.episode) != bool(args.facts):
        raise CliError("--episode and --facts must be given together")
    if args.episode:
        facts = _read_json(Path(args.facts))
        if isinstance(facts, dict):
            facts = facts.get("facts")
        if not isinstance(facts, list):
            raise CliError("--facts JSON must be a list or an object with a 'facts' list")
        ledger = record_episode_state(ledger, args.episode, facts)
    audit = audit_series_continuity(ledger)
    payload = {
        "command": "series-continuity",
        "passed": bool(audit.passed),
        "ledger": json.loads(series_ledger_to_json(ledger)),
        "audit": audit.to_dict(),
    }
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, series_ledger_to_json(ledger))
    return payload, (0 if audit.passed else 1)


def cmd_asset_index(args: argparse.Namespace) -> tuple[dict, int]:
    index = index_asset_directory(
        args.root,
        extensions=tuple(args.extension) if args.extension else None,
    )
    duplicates = find_duplicate_assets(index)
    payload: dict[str, Any] = {
        "command": "asset-index",
        "passed": True,
        "index": index.to_dict(),
        "duplicates": duplicates.to_dict(),
    }
    if args.lookup:
        payload["lookup"] = [r.to_dict() for r in lookup_asset_by_hash(index, args.lookup)]
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, _v15_json_text(index.to_dict()))
    return payload, 0


def cmd_sfx_cue_sheet(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.sheet))
    errors = validate_sfx_cue_sheet(raw)
    payload: dict[str, Any] = {
        "command": "sfx-cue-sheet",
        "passed": not errors,
        "errors": list(errors),
    }
    if errors:
        return payload, 1
    sheet = SfxCueSheet.from_dict(raw)
    payload["sheet"] = sheet.to_dict()
    payload["cue_count"] = len(sheet.cues)
    if args.edl:
        payload["edl_path"] = _v15_write_text(args.edl, export_sfx_edl_markers(sheet, title=args.title))
    return payload, 0


def cmd_pose_tween(args: argparse.Namespace) -> tuple[dict, int]:
    raw = _read_json(Path(args.keyframes))
    if isinstance(raw, dict):
        raw = raw.get("keyframes")
    if not isinstance(raw, list):
        raise CliError("--keyframes JSON must be a list or an object with a 'keyframes' list")
    start = int(args.start_frame) if args.start_frame is not None else None
    end = int(args.end_frame) if args.end_frame is not None else None
    if start is None or end is None:
        frames = [kf.get("frame") for kf in raw if isinstance(kf, dict)]
        if not frames or not all(isinstance(f, int) for f in frames):
            raise CliError("every keyframe needs an integer 'frame'")
        start = min(frames) if start is None else start
        end = max(frames) if end is None else end
    samples = sample_pose_track(
        raw,
        start,
        end,
        step=int(args.step),
        shortest_angle=not bool(args.no_shortest_angle),
    )
    payload = {
        "command": "pose-tween",
        "passed": True,
        "start_frame": start,
        "end_frame": end,
        "sample_count": len(samples),
        "samples": [_v15_plain(s) for s in samples],
    }
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, _v15_json_text(payload["samples"]))
    return payload, 0


def cmd_camera_shake(args: argparse.Namespace) -> tuple[dict, int]:
    spec = ShakeSpec(
        amplitude_x=float(args.amplitude_x),
        amplitude_y=float(args.amplitude_y),
        rotation_deg=float(args.rotation_deg),
        frequency_hz=float(args.frequency_hz),
        decay=float(args.decay),
        seed=int(args.seed),
        impact_frame=int(args.impact_frame),
        duration_frames=int(args.duration_frames),
        fps=float(args.fps),
    )
    offsets = generate_shake_offsets(spec)
    payload = {
        "command": "camera-shake",
        "passed": True,
        "spec": _v15_plain(spec),
        "offset_count": len(offsets),
        "offsets": [_v15_plain(o) for o in offsets],
    }
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, _v15_json_text(payload["offsets"]))
    return payload, 0


def cmd_sprite_slice(args: argparse.Namespace) -> tuple[dict, int]:
    image = Path(args.image)
    if not image.is_file():
        raise CliError(f"file not found: {image}")
    if args.mode == "grid":
        if args.cell_width is None or args.cell_height is None:
            raise CliError("--cell-width and --cell-height are required for --mode grid")
        result = slice_sprite_grid(
            image,
            cell_width=int(args.cell_width),
            cell_height=int(args.cell_height),
            margin=int(args.margin),
            spacing=int(args.spacing),
            skip_empty=not bool(args.keep_empty),
            alpha_threshold=int(args.alpha_threshold),
        )
    else:
        result = detect_sprite_bboxes(
            image,
            alpha_threshold=int(args.alpha_threshold),
            min_area=int(args.min_area),
            padding=int(args.padding),
        )
    payload = {
        "command": "sprite-slice",
        "passed": True,
        "region_count": len(result.regions),
        "result": _v15_plain(result.to_dict()),
    }
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, _v15_json_text(payload["result"]))
    return payload, 0


def cmd_loudness_presets(args: argparse.Namespace) -> tuple[dict, int]:
    if args.preset is None:
        if args.integrated_lufs is not None or args.true_peak_dbtp is not None:
            raise CliError("--preset is required when checking measured loudness")
        presets = [get_loudness_preset(name).to_dict() for name in list_loudness_presets()]
        return {
            "command": "loudness-presets",
            "passed": True,
            "preset_ids": list(list_loudness_presets()),
            "presets": presets,
        }, 0
    preset = get_loudness_preset(args.preset)
    if args.integrated_lufs is None and args.true_peak_dbtp is None:
        return {
            "command": "loudness-presets",
            "passed": True,
            "preset": preset.to_dict(),
        }, 0
    if args.integrated_lufs is None or args.true_peak_dbtp is None:
        raise CliError("--integrated-lufs and --true-peak-dbtp must be given together")
    compliance = check_loudness_compliance(
        preset,
        integrated_lufs=float(args.integrated_lufs),
        true_peak_dbtp=float(args.true_peak_dbtp),
        lra_lu=float(args.lra_lu) if args.lra_lu is not None else None,
    )
    return {
        "command": "loudness-presets",
        "passed": bool(compliance.passed),
        "compliance": compliance.to_dict(),
    }, (0 if compliance.passed else 1)


def _v15_subtitle_format(text: str, requested: str) -> str:
    if requested != "same":
        return requested
    return "vtt" if text.lstrip("\ufeff").lstrip().startswith("WEBVTT") else "srt"


def cmd_subtitle_sync(args: argparse.Namespace) -> tuple[dict, int]:
    text = _v15_read_text(args.input)
    result = shift_subtitles(
        text,
        offset_ms=int(args.offset_ms),
        speed_factor=float(args.speed_factor),
        min_duration_ms=int(args.min_duration_ms),
    )
    overlaps_fixed = 0
    cues = result.cues
    if args.fix_overlaps:
        fixed = fix_cue_overlaps(
            cues,
            min_gap_ms=int(args.min_gap_ms),
            min_duration_ms=int(args.min_duration_ms),
        )
        overlaps_fixed = fixed.overlaps_fixed
        cues = fixed.cues
    fmt = _v15_subtitle_format(text, args.format)
    rendered = format_vtt(cues) if fmt == "vtt" else format_srt(cues)
    payload: dict[str, Any] = {
        "command": "subtitle-sync",
        "passed": True,
        "format": fmt,
        "cue_count": len(cues),
        "shifted_count": result.shifted_count,
        "clamped_count": result.clamped_count,
        "overlaps_fixed": overlaps_fixed,
        "subtitles": rendered,
    }
    if args.output:
        payload["output_path"] = _v15_write_text(args.output, rendered)
    return payload, 0


def cmd_provider_router(args: argparse.Namespace) -> tuple[dict, int]:
    if args.list:
        return {
            "command": "provider-router",
            "passed": True,
            "allow_paid": False,
            "providers": list(list_routable_providers()),
        }, 0
    request = RoutingRequest(
        route_kind=args.route_kind,
        needs_control_pass=bool(args.needs_control_pass),
        duration_s=float(args.duration_s),
        width=int(args.width),
        height=int(args.height),
        allow_paid=False,
        preferred_provider=args.preferred_provider,
        require_local=not bool(args.allow_remote),
        control_mode=args.control_mode,
    )
    decision = select_skin_provider(
        request,
        available_providers=tuple(args.available) if args.available else None,
    )
    return {
        "command": "provider-router",
        "passed": True,
        "allow_paid": False,
        "decision": decision.to_dict(),
    }, 0


def cmd_subtitle_qa(args: argparse.Namespace) -> tuple[dict, int]:
    text = _v15_read_text(args.input)
    report = audit_subtitles(
        text,
        max_cps=float(args.max_cps),
        max_line_length=int(args.max_line_length),
        max_lines=int(args.max_lines),
        min_duration_ms=float(args.min_duration_ms),
        max_duration_ms=float(args.max_duration_ms),
        min_gap_ms=float(args.min_gap_ms),
    )
    return {"command": "subtitle-qa", **report.to_dict()}, (0 if report.passed else 1)


def cmd_aspect_audit(args: argparse.Namespace) -> tuple[dict, int]:
    report = audit_clip_aspect(
        args.clip,
        expected_aspect_ratio=float(args.expected_aspect),
        tolerance=float(args.tolerance),
        luma_threshold=int(args.luma_threshold),
        min_bar_px=int(args.min_bar_px),
        timeout_s=float(args.timeout),
    )
    doc = report.to_dict()
    doc["path"] = _portable_label(args.clip, Path.cwd())
    return {"command": "aspect-audit", **doc}, (0 if report.passed else 1)


def cmd_studio_rpc(args: argparse.Namespace) -> tuple[dict, int]:
    if args.request is not None and args.file is not None:
        raise CliError("pass either --request or --file, not both")
    if args.request is not None:
        payload_in: Any = args.request
    elif args.file is not None:
        payload_in = _v15_read_text(args.file)
    else:
        payload_in = sys.stdin.read()
    response = dispatch_studio_rpc(payload_in)
    if response is None:
        return {"command": "studio-rpc", "passed": True, "notification": True, "response": None}, 0
    items = response if isinstance(response, list) else [response]
    ok = all(isinstance(item, dict) and "error" not in item for item in items)
    return {
        "command": "studio-rpc",
        "passed": ok,
        "response": response,
    }, (0 if ok else 1)


def cmd_demo_episode(args: argparse.Namespace) -> tuple[dict, int]:
    result = generate_demo_episode(
        args.output_dir,
        episode_id=args.episode_id,
        width=int(args.width),
        height=int(args.height),
        fps=int(args.fps),
        frames_per_shot=int(args.frames_per_shot),
        seed=int(args.seed),
        allow_paid=False,
    )
    doc = _v15_plain(result.to_dict())
    return {
        "command": "demo-episode",
        "passed": bool(result.validation_passed),
        "allow_paid": False,
        "demo": doc,
    }, (0 if result.validation_passed else 1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="animepipe", description="animepipe v0 headless JSON CLI")
    parser.add_argument("--json", action="store_true", help="emit JSON (always on; accepted for explicitness)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="check Python, libraries, ffmpeg/ffprobe")

    v = sub.add_parser("validate", help="run the ValidationGate on a ShotContract and/or BeatSheet")
    v.add_argument("--contract")
    v.add_argument("--beat-sheet")
    v.add_argument("--contracts", nargs="+")
    v.add_argument("--check-files", action="store_true")

    r = sub.add_parser("run", help="validate, render (PuppetRoute/BlueprintRoute), PostRecipe")
    r.add_argument("--contract", required=True)
    r.add_argument("--runs-dir", required=True)
    r.add_argument("--fallback-on-missing-manual", action="store_true",
                   help="when a manual_handoff clip is missing, descend the Fallback Ladder and log the audit")

    a = sub.add_parser("assemble", help="build sequence.json + dailies_reel.mp4")
    a.add_argument("--shots", nargs="+", required=True)
    a.add_argument("--output-dir", required=True)

    k = sub.add_parser("mark-keeper", help="pin a LEO-selected Keeper and emit keeper_handoff.json")
    k.add_argument("--shot-id", required=True)
    k.add_argument("--artifact", required=True)
    k.add_argument("--quote", required=True)
    k.add_argument("--keepers-dir", required=True)

    g = sub.add_parser("gc", help="retention report (dry-run by default)")
    g.add_argument("--workspace", required=True)
    mode = g.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="report only (default)")
    mode.add_argument("--apply", action="store_true", help="delete eligible closed-run intermediates")

    p = sub.add_parser("prompt-batch", help="compile the $0 manual_handoff handoff_spec.json")
    p.add_argument("--contract", required=True)
    p.add_argument("--output-dir", required=True)

    q = sub.add_parser("qa", help="clip / audio QA metrics and optional sequence continuity check")
    q.add_argument("--clip", help="video clip to analyze")
    q.add_argument("--audio", help="audio file to analyze (A/V drift is measured against --clip when given)")
    q.add_argument("--sequence", nargs="+", help="ordered ShotContracts for the continuity check")
    q.add_argument("--beat-sheet", help="optional BeatSheet whose beats feed the emotional continuity check")
    q.add_argument("--frame-pairs", nargs="+", help="OUT IN boundary frame pairs for --sequence")

    i = sub.add_parser("ingest-clip", help="ingest a returned manual_handoff clip into a run directory")
    i.add_argument("--contract", required=True)
    i.add_argument("--clip", required=True)
    i.add_argument("--run-dir", required=True)

    sc = sub.add_parser("scaffold", help="write starter ShotContract, BeatSheet and AssetPack JSONs")
    sc.add_argument("--shot-id", required=True)
    sc.add_argument("--route", required=True, choices=list(SUPPORTED_ROUTES))
    sc.add_argument("--output-dir", required=True)
    sc.add_argument("--performance-recipe")

    pl = sub.add_parser("plan", help="$0 dry-run DAG plan with cache hit/miss prediction")
    pl.add_argument("--contracts", nargs="+", required=True)
    pl.add_argument("--run-dir", required=True)

    rp = sub.add_parser("report", help="deterministic run report from StageReceipts and run logs")
    rp.add_argument("--run-dir", required=True)
    rp.add_argument("--markdown", help="also write the Markdown report to this file")

    rc = sub.add_parser("rpc", help="dispatch one JSON-RPC 2.0 request")
    src = rc.add_mutually_exclusive_group()
    src.add_argument("--request", help="JSON-RPC 2.0 request as a JSON string")
    src.add_argument("--file", help="file containing one JSON-RPC 2.0 request")
    bh = sub.add_parser("batch-handoff", help="compile a multi-shot $0 manual_handoff batch directory")
    bh.add_argument("--contracts", nargs="+", required=True)
    bh.add_argument("--output-dir", required=True)

    ed = sub.add_parser("edl", help="export a sequence of cuts to CMX 3600 EDL or OTIO JSON")
    ed.add_argument("--sequence", required=True)
    ed.add_argument("--output", required=True)
    ed.add_argument("--format", choices=["cmx3600", "otio"], default="cmx3600")
    ed.add_argument("--title", default="ANIMEPIPE_SEQ")
    ed.add_argument("--fps", type=float, default=24.0)

    qg = sub.add_parser("qa-gate", help="evaluate a clip against a named QA threshold profile")
    qg.add_argument("--clip", required=True)
    qg.add_argument("--profile", choices=sorted(QA_PROFILES), default="dailies")
    qg.add_argument("--reference-clip")

    dk = sub.add_parser("diff-keeper", help="compare a candidate receipt against a Keeper baseline receipt")
    dk.add_argument("--baseline", required=True)
    dk.add_argument("--candidate", required=True)

    ap = sub.add_parser("audit-pack", help="audit an AssetPack for turnaround, license, and alpha hygiene")
    ap.add_argument("--pack", required=True)

    cl = sub.add_parser("cost-ledger", help="aggregate StageReceipt spend and enforce the $0 budget cap")
    cl.add_argument("--run-dir", required=True)
    cl.add_argument("--allow-paid", action="store_true")
    cl.add_argument("--budget-cap", type=float, default=0.0)

    cb = sub.add_parser("cache-bundle", help="verify, export, or import a portable DAG cache bundle")
    cb_mode = cb.add_mutually_exclusive_group(required=True)
    cb_mode.add_argument("--verify", action="store_true")
    cb_mode.add_argument("--export", action="store_true")
    cb_mode.add_argument("--import", dest="import_bundle", action="store_true")
    cb.add_argument("--cache-dir", required=True)
    cb.add_argument("--bundle")

    di = sub.add_parser("dailies-index", help="build a static offline HTML dailies review index")
    di.add_argument("--runs-dir", required=True)
    di.add_argument("--output-dir", required=True)
    di.add_argument("--title", default="animepipe Dailies")

    cs = sub.add_parser("contact-sheet", help="render a deterministic labeled contact sheet PNG")
    cs.add_argument("--tiles", required=True)
    cs.add_argument("--output", required=True)
    cs.add_argument("--columns", type=int, default=4)
    cs.add_argument("--title", default="animepipe Contact Sheet")

    sr = sub.add_parser("sequence-run", help="plan or run a multi-shot SequenceContract DAG with checkpoints")
    sr.add_argument("--sequence", required=True)
    sr.add_argument("--run-dir", required=True)
    sr.add_argument("--execute", action="store_true")
    sr.add_argument("--no-resume", action="store_true")
    sr.add_argument("--max-nodes", type=int, default=None)
    sr.add_argument("--no-checkpoint", action="store_true")

    ss = sub.add_parser("scene-split", help="split a scene BeatSheet + SequenceContract into ShotContracts")
    ss.add_argument("--beat-sheet", required=True)
    ss.add_argument("--sequence", required=True)
    ss.add_argument("--output-dir", default=None)
    ss.add_argument("--scene-id", default=None)
    ss.add_argument("--no-carry-hero-frames", action="store_true")

    ms = sub.add_parser("master", help="transcode and validate a delivery master clip for a locked profile")
    ms.add_argument("--input", required=True)
    ms.add_argument("--output", required=True)
    ms.add_argument("--profile", required=True, choices=list(MASTERING_PROFILE_NAMES))
    ms.add_argument("--no-validate", action="store_true")

    dm = sub.add_parser("dropbox-match", help="match returned manual Skinning clips to ShotContracts")
    dm.add_argument("--dropbox", required=True)
    dm.add_argument("--contracts", nargs="+", required=True)
    dm.add_argument("--output", default=None)
    dm.add_argument("--min-score", type=float, default=DEFAULT_DROPBOX_MIN_SCORE)
    dm.add_argument("--duration-tolerance", type=float, default=DEFAULT_DROPBOX_DURATION_TOLERANCE_S)
    dm.add_argument("--recursive", action="store_true")

    av = sub.add_parser("av-sync", help="measure lip-sync and A/V drift on a clip or frame sequence")
    av.add_argument("--clip", required=True)
    av.add_argument("--audio", default=None)
    av.add_argument("--fps", type=float, default=None)
    av.add_argument("--drift-tolerance", type=float, default=DEFAULT_AV_DRIFT_TOLERANCE_S)
    av.add_argument("--max-lag", type=float, default=DEFAULT_AV_MAX_LAG_S)

    pr = sub.add_parser("profile", help="aggregate StageReceipt timing, cache hits, and bottlenecks")
    pr.add_argument("--run-dir", required=True)
    pr.add_argument("--output-dir", default=None)
    pr.add_argument("--top-n", type=int, default=DEFAULT_PROFILE_TOP_N)
    pr.add_argument("--title", default="animepipe Stage Timing Profile")

    hy = sub.add_parser("hygiene", help="audit a directory for clean-room and guardrail hygiene")
    hy.add_argument("--root", default=".")
    hy.add_argument("--exclude-dirs", nargs="*", default=())
    hy.add_argument("--markdown", default=None)

    pc = sub.add_parser("prompt-compile", help="compile and lint a provider-aware ShotContract prompt")
    pc.add_argument("--contract", required=True)
    pc.add_argument("--beat-sheet", default=None)
    pc.add_argument("--provider", default=None)
    pc.add_argument("--performance-recipe", default=None)
    pc.add_argument("--max-chars", type=int, default=None)
    pc.add_argument("--asset-pack", default=None)
    pc.add_argument("--prompt-brief", default=None)
    pc.add_argument("--model", default=None)
    pc.add_argument("--structured", action="store_true")
    pc.add_argument("--on-overflow", choices=list(PROMPT_OVERFLOW_POLICIES), default="error")

    bc = sub.add_parser("brief-compile", help="validate and compile a structured brief into a $0 contract or sequence")
    bc.add_argument("--brief", required=True)
    bc.add_argument("--mode", choices=["shot", "sequence"], default="sequence")
    bc.add_argument("--output", default=None)

    rf = sub.add_parser("reframe", help="reframe a clip to a social aspect preset with focal-point cropping")
    rf.add_argument("--input", required=True)
    rf.add_argument("--output", required=True)
    rf.add_argument("--preset", choices=[p.value for p in AspectPreset], default="9:16")
    rf.add_argument("--focus-x", type=float, default=0.5)
    rf.add_argument("--focus-y", type=float, default=0.5)
    rf.add_argument("--width", type=int, default=None)
    rf.add_argument("--height", type=int, default=None)
    rf.add_argument("--no-audio", action="store_true")

    ts = sub.add_parser("teaser", help="assemble a deterministic social teaser cutdown from shot clips")
    ts.add_argument("--shots", required=True)
    ts.add_argument("--output", required=True)
    ts.add_argument("--target-s", type=float, default=15.0)
    ts.add_argument("--fps", type=int, default=24)
    ts.add_argument("--width", type=int, default=None)
    ts.add_argument("--height", type=int, default=None)
    ts.add_argument("--fade-to-black", action="store_true")
    ts.add_argument("--fade-s", type=float, default=1.0)
    ts.add_argument("--no-audio", action="store_true")

    th = sub.add_parser("thumbnail", help="extract deterministic thumbnail candidates or pick the hero thumbnail")
    th.add_argument("--video", required=True)
    th.add_argument("--output", required=True)
    th.add_argument("--count", type=int, default=1)

    cb = sub.add_parser("caption-burnin", help="burn styled SRT captions into a video clip offline")
    cb.add_argument("--input", required=True)
    cb.add_argument("--srt", required=True)
    cb.add_argument("--output", required=True)
    cb.add_argument("--font-size", type=int, default=48)
    cb.add_argument("--position", choices=["bottom", "top", "center"], default="bottom")
    cb.add_argument("--platform", default="generic")
    cb.add_argument("--engine", choices=["auto", "ass", "drawtext"], default="auto")

    pv = sub.add_parser("provenance", help="record, verify, or check clearance on an asset provenance ledger")
    pv.add_argument("--action", choices=["record", "verify", "clearance"], required=True)
    pv.add_argument("--ledger", required=True)
    pv.add_argument("--root", default=".")
    pv.add_argument("--asset", default=None)
    pv.add_argument("--origin", default="local synthetic")
    pv.add_argument("--clearance", choices=list(CLEARANCE_STATUSES), default="cleared")

    ev = sub.add_parser("episode-validate", help="validate an episode manifest JSON and compute runtime")
    ev.add_argument("--manifest", required=True)

    mc = sub.add_parser("migrate-contract", help="migrate a legacy v0/v1.0/v1.1 ShotContract or SequenceContract to v1.2")
    mc.add_argument("--input", required=True)
    mc.add_argument("--kind", choices=["shot", "sequence"], default="shot")
    mc.add_argument("--output", default=None)

    hp = sub.add_parser("hook-pacing", help="analyze shot durations for hook strength and retention pacing")
    hp.add_argument("--durations", type=float, nargs="+", required=True)
    hp.add_argument("--format", choices=sorted(PACING_FORMAT_PRESETS), default="short")
    hp.add_argument("--intro-silence", type=float, default=0.0)
    hp.add_argument("--outro-silence", type=float, default=0.0)

    sz = sub.add_parser("safe-zone", help="audit frame UI/caption bounding boxes against platform safe zones")
    sz.add_argument("--elements", required=True)
    sz.add_argument("--platform", choices=sorted(PLATFORM_SAFE_ZONES), required=True)
    sz.add_argument("--width", type=int, required=True)
    sz.add_argument("--height", type=int, required=True)

    da = sub.add_parser("delivery-audit", help="run pre-publish checksum, media spec, stray-file, and provenance checks")
    da.add_argument("--package-dir", required=True)
    da.add_argument("--spec", default=None)
    da.add_argument("--require-provenance", action="store_true")

    rp = sub.add_parser("release-package", help="build or verify a deterministic release package and optional .tar.gz archive")
    rp.add_argument("--release-id", default=None)
    rp.add_argument("--artifacts", default=None)
    rp.add_argument("--output-dir", default=None)
    rp.add_argument("--archive", action="store_true")
    rp.add_argument("--verify", default=None)

    td = sub.add_parser("telemetry-digest", help="aggregate run reports, cost ledgers, and event logs into a telemetry digest")
    td.add_argument("--reports", nargs="+", required=True)
    td.add_argument("--ledger", default=None)
    td.add_argument("--events", default=None)
    td.add_argument("--markdown", default=None)

    ft = sub.add_parser("fan-triage", help="triage a fan prompt against safety/rate-limit policy and optionally build a response pack")
    ft.add_argument("--prompt", required=True)
    ft.add_argument("--history", default=None)
    ft.add_argument("--policy", default=None)
    ft.add_argument("--reply", default=None)

    pe = sub.add_parser("playbook-export", help="build and validate a channel-partitioned social playbook export bundle")
    pe.add_argument("--channels", required=True)
    pe.add_argument("--items", required=True)
    pe.add_argument("--bundle-id", default="playbook")
    pe.add_argument("--output", default=None)

    lv = sub.add_parser("localize-validate", help="validate a localization pack JSON and optionally check cross-locale parity")
    lv.add_argument("--pack", required=True)
    lv.add_argument("--check-parity", action="store_true")
    lv.add_argument("--reference-locale", default=None)
    lv.add_argument("--required-kinds", nargs="+", default=None)
    lv.add_argument("--duration-tolerance", type=float, default=0.5)

    cv = sub.add_parser("cast-validate", help="validate a cast sheet JSON and optionally resolve a ShotContract against it")
    cv.add_argument("--sheet", required=True)
    cv.add_argument("--shot", default=None)
    cv.add_argument("--non-strict", action="store_true")

    ce = sub.add_parser("chapters-export", help="validate chapter markers and export FFmetadata and/or YouTube timestamps")
    ce.add_argument("--chapters", required=True)
    ce.add_argument("--duration", type=float, default=None)
    ce.add_argument("--track-id", default=None)
    ce.add_argument("--format", choices=["ffmetadata", "youtube", "both"], default="both")
    ce.add_argument("--non-strict", action="store_true")
    ce.add_argument("--output", default=None)

    dt = sub.add_parser("dialogue-timing", help="compute deterministic spoken dialogue timing beats from script lines")
    dt.add_argument("--lines", required=True)
    dt.add_argument("--start-s", type=float, default=0.0)
    dt.add_argument("--wpm", type=float, default=150.0)
    dt.add_argument("--gap-s", type=float, default=0.0)
    dt.add_argument("--speaker-change-gap-s", type=float, default=0.0)
    dt.add_argument("--fps", type=float, default=None)
    dt.add_argument("--output", default=None)

    se = sub.add_parser("stems-export", help="mix and export 48 kHz WAV dialogue and M&E stems with manifest ($0 local)")
    se.add_argument("--stems", required=True)
    se.add_argument("--output-dir", required=True)
    se.add_argument("--duration", type=float, default=None)
    se.add_argument("--sample-rate", type=int, default=48000)
    se.add_argument("--no-overwrite", action="store_true")

    gp = sub.add_parser("gif-preview", help="render a local $0 animated GIF or WebP preview from a video clip")
    gp.add_argument("--source", required=True)
    gp.add_argument("--output", required=True)
    gp.add_argument("--format", choices=["gif", "webp"], default="gif")
    gp.add_argument("--start-s", type=float, default=0.0)
    gp.add_argument("--duration-s", type=float, default=None)
    gp.add_argument("--fps", type=float, default=12.0)
    gp.add_argument("--width", type=int, default=None)
    gp.add_argument("--height", type=int, default=None)
    gp.add_argument("--max-colors", type=int, default=256)
    gp.add_argument("--quality", type=int, default=75)
    gp.add_argument("--loop", type=int, default=0)

    ec = sub.add_parser("end-card", help="render a deterministic local $0 end-card still frame or MP4 video")
    ec.add_argument("--output", required=True)
    ec.add_argument("--mode", choices=["video", "frame"], default="video")
    ec.add_argument("--aspect-ratio", default="16:9")
    ec.add_argument("--width", type=int, default=None)
    ec.add_argument("--height", type=int, default=None)
    ec.add_argument("--title", default="")
    ec.add_argument("--subtitle", default="")
    ec.add_argument("--cta", default="")
    ec.add_argument("--duration-s", type=float, default=5.0)
    ec.add_argument("--fps", type=float, default=24.0)
    ec.add_argument("--fade-in-s", type=float, default=0.0)
    ec.add_argument("--fade-out-s", type=float, default=0.0)

    ac = sub.add_parser("audio-clipping", help="audit an audio/video file for true-peak clipping, DC offset, and dropouts")
    ac.add_argument("--audio", required=True)

    fd = sub.add_parser("flicker-detect", help="audit a video clip for luma and chroma temporal flicker")
    fd.add_argument("--video", required=True)
    fd.add_argument("--fps", type=float, default=None)
    fd.add_argument("--luma-threshold", type=float, default=2.0)
    fd.add_argument("--chroma-threshold", type=float, default=1.5)
    fd.add_argument("--max-flicker-ratio", type=float, default=0.1)
    fd.add_argument("--max-frames", type=int, default=None)

    pa = sub.add_parser("prompt-ab", help="generate deterministic A/B prompt variants and diff report")
    pa.add_argument("--prompt", default=None)
    pa.add_argument("--prompt-file", default=None)
    pa.add_argument("--strategies", nargs="+", default=None)
    pa.add_argument("--max-variants", type=int, default=4)
    pa.add_argument("--reference-id", default=None)

    sv = sub.add_parser("snapshot-verify", help="build a deterministic snapshot inventory or compare two snapshots for drift")
    sv.add_argument("--root", default=None)
    sv.add_argument("--output", default=None)
    sv.add_argument("--baseline", default=None)
    sv.add_argument("--current", default=None)

    pi = sub.add_parser("project-init", help="bootstrap a deterministic $0 project workspace")
    pi.add_argument("--target-dir", required=True)
    pi.add_argument("--project-name", default=None)
    pi.add_argument("--fps", type=int, default=24)
    pi.add_argument("--width", type=int, default=1920)
    pi.add_argument("--height", type=int, default=1080)
    pi.add_argument("--route", choices=list(SUPPORTED_ROUTES), default="PuppetRoute")
    pi.add_argument("--no-sample-pack", action="store_true")
    pi.add_argument("--overwrite", action="store_true")

    pcfg = sub.add_parser("project-config", help="load and validate a layered $0 project config")
    pcfg.add_argument("--config", default=None)
    pcfg.add_argument("--set", action="append", default=None, metavar="KEY=VALUE")
    pcfg.add_argument("--output", default=None)

    pf = sub.add_parser("preflight", help="run the pre-render preflight checks on a workspace")
    pf.add_argument("--workspace", required=True)
    pf.add_argument("--config", default=None)
    pf.add_argument("--required-path", action="append", default=None)
    pf.add_argument("--required-tool", action="append", default=None)
    pf.add_argument("--min-free-mb", type=float, default=DEFAULT_PREFLIGHT_MIN_FREE_MB)
    pf.add_argument("--output-dir", default=None)
    pf.add_argument("--no-writable-check", action="store_true")
    pf.add_argument("--probe-versions", action="store_true")

    dg = sub.add_parser("dag-graph", help="render a pipeline DAG as Mermaid or DOT text")
    dg.add_argument("--sequence", required=True)
    dg.add_argument("--format", choices=("mermaid", "dot"), default="mermaid")
    dg.add_argument("--direction", choices=("LR", "TB", "RL", "BT"), default="LR")
    dg.add_argument("--graph-id", default=None)
    dg.add_argument("--default-route", choices=("auto", "PuppetRoute", "BlueprintRoute"), default="auto")
    dg.add_argument("--no-link-shots", action="store_true")
    dg.add_argument("--output", default=None)

    bm = sub.add_parser("benchmark", help="run the local $0 micro-benchmark suite")
    bm.add_argument("--work-dir", default=None)
    bm.add_argument("--iterations", type=int, default=3)
    bm.add_argument("--timeout", type=float, default=30.0)
    bm.add_argument("--include-ffmpeg", action="store_true")
    bm.add_argument("--no-subprocess", action="store_true")

    rn = sub.add_parser("release-notes", help="diff two release manifests into release notes")
    rn.add_argument("--before", required=True)
    rn.add_argument("--after", required=True)
    rn.add_argument("--title", default=None)
    rn.add_argument("--highlight", action="append", default=None)
    rn.add_argument("--output", default=None)

    sc = sub.add_parser("series-continuity", help="create, extend, or audit a series continuity ledger")
    sc.add_argument("--ledger", default=None)
    sc.add_argument("--new", default=None, metavar="SERIES_ID")
    sc.add_argument("--episode", default=None)
    sc.add_argument("--facts", default=None)
    sc.add_argument("--output", default=None)

    ai = sub.add_parser("asset-index", help="index an asset directory by SHA-256 and report duplicates")
    ai.add_argument("--root", required=True)
    ai.add_argument("--extension", action="append", default=None)
    ai.add_argument("--lookup", default=None)
    ai.add_argument("--output", default=None)

    sfx = sub.add_parser("sfx-cue-sheet", help="validate an SFX cue sheet and optionally export EDL markers")
    sfx.add_argument("--sheet", required=True)
    sfx.add_argument("--edl", default=None)
    sfx.add_argument("--title", default=None)

    pt = sub.add_parser("pose-tween", help="sample an eased 2D rig pose keyframe track")
    pt.add_argument("--keyframes", required=True)
    pt.add_argument("--start-frame", type=int, default=None)
    pt.add_argument("--end-frame", type=int, default=None)
    pt.add_argument("--step", type=int, default=1)
    pt.add_argument("--no-shortest-angle", action="store_true")
    pt.add_argument("--output", default=None)

    csh = sub.add_parser("camera-shake", help="generate deterministic seeded camera shake offsets")
    csh.add_argument("--amplitude-x", type=float, default=8.0)
    csh.add_argument("--amplitude-y", type=float, default=8.0)
    csh.add_argument("--rotation-deg", type=float, default=1.0)
    csh.add_argument("--frequency-hz", type=float, default=12.0)
    csh.add_argument("--decay", type=float, default=0.15)
    csh.add_argument("--seed", type=int, default=0)
    csh.add_argument("--impact-frame", type=int, default=0)
    csh.add_argument("--duration-frames", type=int, default=24)
    csh.add_argument("--fps", type=float, default=24.0)
    csh.add_argument("--output", default=None)

    sps = sub.add_parser("sprite-slice", help="slice a sprite sheet by grid or alpha bounding boxes")
    sps.add_argument("--image", required=True)
    sps.add_argument("--mode", choices=("grid", "bbox"), default="bbox")
    sps.add_argument("--cell-width", type=int, default=None)
    sps.add_argument("--cell-height", type=int, default=None)
    sps.add_argument("--margin", type=int, default=0)
    sps.add_argument("--spacing", type=int, default=0)
    sps.add_argument("--keep-empty", action="store_true")
    sps.add_argument("--alpha-threshold", type=int, default=1)
    sps.add_argument("--min-area", type=int, default=1)
    sps.add_argument("--padding", type=int, default=0)
    sps.add_argument("--output", default=None)

    lp = sub.add_parser("loudness-presets", help="list loudness presets or check measured loudness compliance")
    lp.add_argument("--preset", default=None)
    lp.add_argument("--integrated-lufs", type=float, default=None)
    lp.add_argument("--true-peak-dbtp", type=float, default=None)
    lp.add_argument("--lra-lu", type=float, default=None)

    sy = sub.add_parser("subtitle-sync", help="shift, speed-scale, or de-overlap SRT/WebVTT subtitles")
    sy.add_argument("--input", required=True)
    sy.add_argument("--offset-ms", type=int, default=0)
    sy.add_argument("--speed-factor", type=float, default=1.0)
    sy.add_argument("--min-duration-ms", type=int, default=100)
    sy.add_argument("--fix-overlaps", action="store_true")
    sy.add_argument("--min-gap-ms", type=int, default=0)
    sy.add_argument("--format", choices=("same", "srt", "vtt"), default="same")
    sy.add_argument("--output", default=None)

    prt = sub.add_parser("provider-router", help="pick a deterministic $0 SkinProvider route for a shot")
    prt.add_argument("--list", action="store_true")
    prt.add_argument("--route-kind", choices=("puppet", "blueprint", "hero_frame"), default="puppet")
    prt.add_argument("--needs-control-pass", action="store_true")
    prt.add_argument("--control-mode", default=None)
    prt.add_argument("--duration-s", type=float, default=2.0)
    prt.add_argument("--width", type=int, default=1920)
    prt.add_argument("--height", type=int, default=1080)
    prt.add_argument("--preferred-provider", default=None)
    prt.add_argument("--available", action="append", default=None)
    prt.add_argument("--allow-remote", action="store_true")

    sq = sub.add_parser("subtitle-qa", help="audit SRT/WebVTT subtitles for readability")
    sq.add_argument("--input", required=True)
    sq.add_argument("--max-cps", type=float, default=20.0)
    sq.add_argument("--max-line-length", type=int, default=42)
    sq.add_argument("--max-lines", type=int, default=2)
    sq.add_argument("--min-duration-ms", type=float, default=500)
    sq.add_argument("--max-duration-ms", type=float, default=7000)
    sq.add_argument("--min-gap-ms", type=float, default=0)

    aa = sub.add_parser("aspect-audit", help="audit a clip for letterbox/pillarbox bars and aspect ratio")
    aa.add_argument("--clip", required=True)
    aa.add_argument("--expected-aspect", type=float, default=16.0 / 9.0)
    aa.add_argument("--tolerance", type=float, default=DEFAULT_ASPECT_TOLERANCE)
    aa.add_argument("--luma-threshold", type=int, default=DEFAULT_ASPECT_LUMA_THRESHOLD)
    aa.add_argument("--min-bar-px", type=int, default=DEFAULT_ASPECT_MIN_BAR_PX)
    aa.add_argument("--timeout", type=float, default=DEFAULT_ASPECT_TIMEOUT_S)

    srp = sub.add_parser("studio-rpc", help="dispatch one studio JSON-RPC 2.0 request or batch")
    srp.add_argument("--request", default=None)
    srp.add_argument("--file", default=None)

    de = sub.add_parser("demo-episode", help="generate a synthetic $0 2-scene demo episode")
    de.add_argument("--output-dir", required=True)
    de.add_argument("--episode-id", default=DEFAULT_DEMO_EPISODE_ID)
    de.add_argument("--width", type=int, default=320)
    de.add_argument("--height", type=int, default=180)
    de.add_argument("--fps", type=int, default=12)
    de.add_argument("--frames-per-shot", type=int, default=6)
    de.add_argument("--seed", type=int, default=42)

    return parser


HANDLERS = {
    "doctor": cmd_doctor,
    "validate": cmd_validate,
    "run": cmd_run,
    "assemble": cmd_assemble,
    "mark-keeper": cmd_mark_keeper,
    "gc": cmd_gc,
    "prompt-batch": cmd_prompt_batch,
    "qa": cmd_qa,
    "ingest-clip": cmd_ingest_clip,
    "scaffold": cmd_scaffold,
    "plan": cmd_plan,
    "report": cmd_report,
    "rpc": cmd_rpc,
    "batch-handoff": cmd_batch_handoff,
    "edl": cmd_edl,
    "qa-gate": cmd_qa_gate,
    "diff-keeper": cmd_diff_keeper,
    "audit-pack": cmd_audit_pack,
    "cost-ledger": cmd_cost_ledger,
    "cache-bundle": cmd_cache_bundle,
    "dailies-index": cmd_dailies_index,
    "contact-sheet": cmd_contact_sheet,
    "sequence-run": cmd_sequence_run,
    "scene-split": cmd_scene_split,
    "master": cmd_master,
    "dropbox-match": cmd_dropbox_match,
    "av-sync": cmd_av_sync,
    "profile": cmd_profile,
    "hygiene": cmd_hygiene,
    "prompt-compile": cmd_prompt_compile,
    "brief-compile": cmd_brief_compile,
    "reframe": cmd_reframe,
    "teaser": cmd_teaser,
    "thumbnail": cmd_thumbnail,
    "caption-burnin": cmd_caption_burnin,
    "provenance": cmd_provenance,
    "episode-validate": cmd_episode_validate,
    "migrate-contract": cmd_migrate_contract,
    "hook-pacing": cmd_hook_pacing,
    "safe-zone": cmd_safe_zone,
    "delivery-audit": cmd_delivery_audit,
    "release-package": cmd_release_package,
    "telemetry-digest": cmd_telemetry_digest,
    "fan-triage": cmd_fan_triage,
    "playbook-export": cmd_playbook_export,
    "localize-validate": cmd_localize_validate,
    "cast-validate": cmd_cast_validate,
    "chapters-export": cmd_chapters_export,
    "dialogue-timing": cmd_dialogue_timing,
    "stems-export": cmd_stems_export,
    "gif-preview": cmd_gif_preview,
    "end-card": cmd_end_card,
    "audio-clipping": cmd_audio_clipping,
    "flicker-detect": cmd_flicker_detect,
    "prompt-ab": cmd_prompt_ab,
    "snapshot-verify": cmd_snapshot_verify,
    "project-init": cmd_project_init,
    "project-config": cmd_project_config,
    "preflight": cmd_preflight,
    "dag-graph": cmd_dag_graph,
    "benchmark": cmd_benchmark,
    "release-notes": cmd_release_notes,
    "series-continuity": cmd_series_continuity,
    "asset-index": cmd_asset_index,
    "sfx-cue-sheet": cmd_sfx_cue_sheet,
    "pose-tween": cmd_pose_tween,
    "camera-shake": cmd_camera_shake,
    "sprite-slice": cmd_sprite_slice,
    "loudness-presets": cmd_loudness_presets,
    "subtitle-sync": cmd_subtitle_sync,
    "provider-router": cmd_provider_router,
    "subtitle-qa": cmd_subtitle_qa,
    "aspect-audit": cmd_aspect_audit,
    "studio-rpc": cmd_studio_rpc,
    "demo-episode": cmd_demo_episode,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        print(json.dumps({"passed": False, "errors": ["invalid command line arguments"]}))
        return 1
    try:
        result, code = HANDLERS[args.command](args)
    except (CliError, TypeError, ValueError, FileNotFoundError, PermissionError, RuntimeError, OSError) as exc:
        result, code = {"command": args.command, "passed": False, "errors": [f"{type(exc).__name__}: {exc}"]}, 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
