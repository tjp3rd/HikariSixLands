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
import json
import os
import sys
from pathlib import Path
from typing import Any

from animepipe.cache import (
    load_receipt,
    build_receipt,
    lookup_cache,
    receipt_path_for,
    write_receipt,
)
from animepipe.adapter.batch_planner import plan_sequence
from animepipe.adapter.json_rpc import handle_rpc_request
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
from animepipe.skinning.ingest import ingest_clip
from animepipe.skinning.prompt_compiler import (
    OVERFLOW_POLICIES as PROMPT_OVERFLOW_POLICIES,
    compile_provider_prompt,
)

GATE = ValidationGate()

MAX_LADDER_STEPS = 4


def _build_skin_provider(contract: dict) -> Any:
    bp = contract.get("blueprint") or {}
    name = str(bp.get("provider") or "grok_imagine")
    execution_mode = str(bp.get("execution_mode") or "manual_handoff")
    budget = contract.get("budget") or {}
    allow_paid = bool(budget.get("allow_paid", False))
    return get_skin_provider(name, allow_paid=allow_paid, execution_mode=execution_mode)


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


def cmd_prompt_compile(args: argparse.Namespace) -> tuple[dict, int]:
    contract_path = Path(args.contract)
    contract_doc = _read_json(contract_path)
    if not isinstance(contract_doc, dict):
        raise CliError("ShotContract must be a JSON object")
    beat_doc: dict | None = None
    if args.beat_sheet:
        raw_beat = _read_json(args.beat_sheet)
        if not isinstance(raw_beat, dict):
            raise CliError("BeatSheet must be a JSON object")
        beat_doc = raw_beat
    compiled = compile_provider_prompt(
        contract_doc,
        beat_sheet=beat_doc,
        performance_recipe=args.performance_recipe,
        provider=args.provider,
        max_chars=args.max_chars,
        on_overflow=args.on_overflow,
    )
    payload = compiled.to_dict()
    ok = bool(compiled.lint.passed)
    return {"command": "prompt-compile", "passed": ok, **payload}, (0 if ok else 1)


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #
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
    pc.add_argument("--on-overflow", choices=list(PROMPT_OVERFLOW_POLICIES), default="error")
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
