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

Relative paths inside a ShotContract (asset_pack, audio.path, blueprint images,
blueprint.manual_clip_path) resolve against the directory that holds the
ShotContract file.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

from animepipe.cache import (
    build_receipt,
    compute_input_hash,
    lookup_cache,
    receipt_path_for,
    write_receipt,
)
from animepipe.cache.dag_cache import validate_receipt
from animepipe.contract import ValidationGate
from animepipe.ops.doctor import run_doctor
from animepipe.ops.gc import run_gc, validate_durable_path
from animepipe.ops.keeper import mark_keeper
from animepipe.post import apply_post_recipe, assemble_dailies_reel
from animepipe.post.processor import PostRecipeError
from animepipe.puppet_2d import render_puppet_shot
from animepipe.skinning import FallbackLadder, GrokImagineProvider, to_stage_receipt

GATE = ValidationGate()

# PuppetRoute layer / sprite path keys inside contract["puppet"] (mirrors the ValidationGate list).
PUPPET_PATH_KEYS = frozenset({
    "background_path", "background", "bg_path", "bg",
    "foreground_path", "foreground", "character_path", "sprite_path", "fg_path", "fg",
    "mouth_closed_path", "mouth_half_path", "mouth_open_path", "eyes_closed_path",
})
# Contract keys whose string values are file paths (used for workspace-relative portable names).
PATH_KEYS = PUPPET_PATH_KEYS | {
    "asset_pack", "path", "image", "last_frame", "manual_clip_path", "reference_images", "hero_frame",
}
MAX_LADDER_STEPS = 4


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


def _abs(value: Any, base: Path) -> Any:
    if isinstance(value, str) and value:
        p = Path(value)
        return str(p if p.is_absolute() else (base / p).resolve())
    return value


def resolve_contract_paths(contract: dict, base: Path) -> dict:
    """Return a copy of the ShotContract with relative file paths made absolute."""
    c = copy.deepcopy(contract)
    if "asset_pack" in c:
        c["asset_pack"] = _abs(c["asset_pack"], base)
    if isinstance(c.get("audio"), dict) and "path" in c["audio"]:
        c["audio"]["path"] = _abs(c["audio"]["path"], base)
    bp = c.get("blueprint")
    if isinstance(bp, dict):
        for key in ("image", "last_frame", "manual_clip_path"):
            if key in bp:
                bp[key] = _abs(bp[key], base)
        if isinstance(bp.get("reference_images"), list):
            bp["reference_images"] = [_abs(p, base) for p in bp["reference_images"]]
        if isinstance(bp.get("keyframes"), list):
            for kf in bp["keyframes"]:
                if isinstance(kf, dict) and "image" in kf:
                    kf["image"] = _abs(kf["image"], base)
    puppet = c.get("puppet")
    if isinstance(puppet, dict):
        for key, value in puppet.items():
            if key not in PUPPET_PATH_KEYS:
                continue
            if isinstance(value, dict) and "path" in value:
                value["path"] = _abs(value["path"], base)
            elif isinstance(value, str) and value:
                puppet[key] = _abs(value, base)
    return c


def _input_files(contract: dict) -> list[Path]:
    """Existing input files whose content feeds a render stage (ordered, deterministic)."""
    files: list[Path] = []
    pack = contract.get("asset_pack")
    if isinstance(pack, str) and Path(pack).is_dir():
        root = Path(pack)
        sheet = root / "sheet.json"
        if sheet.is_file():
            files.append(sheet)
        files.extend(sorted(p for p in root.rglob("*") if p.is_file() and p != sheet))
    audio = contract.get("audio")
    if isinstance(audio, dict) and isinstance(audio.get("path"), str) and Path(audio["path"]).is_file():
        files.append(Path(audio["path"]))
    bp = contract.get("blueprint")
    if isinstance(bp, dict):
        cands: list[Any] = [bp.get("image"), bp.get("last_frame"), bp.get("manual_clip_path")]
        cands += list(bp.get("reference_images") or [])
        cands += [kf.get("image") for kf in (bp.get("keyframes") or []) if isinstance(kf, dict)]
        for c in cands:
            if isinstance(c, str) and c and Path(c).is_file() and Path(c) not in files:
                files.append(Path(c))
    puppet = contract.get("puppet")
    if isinstance(puppet, dict):
        for key in sorted(PUPPET_PATH_KEYS):
            val = puppet.get(key)
            if isinstance(val, dict):
                val = val.get("path")
            if isinstance(val, str) and val and Path(val).is_file() and Path(val) not in files:
                files.append(Path(val))
    return files


# --------------------------------------------------------------------------- #
# Workspace-relative paths (portable receipts and cache keys)
# --------------------------------------------------------------------------- #
def _portable(value: str, anchors: list[tuple[str, Path]]) -> str:
    """Name a path relative to the first anchor that contains it (prefixed with the anchor tag).

    Anchors are checked in order, e.g. [("contract", contract_dir), ("runs", runs_dir)].
    A path under none of them falls back to a ../-relative path from the first anchor,
    which stays stable as long as the relative layout of the inputs is unchanged.
    """
    p = Path(value)
    if not p.is_absolute():
        return p.as_posix()
    resolved = p.resolve()
    for tag, root in anchors:
        try:
            return f"{tag}:{resolved.relative_to(root).as_posix()}"
        except ValueError:
            continue
    tag, root = anchors[0]
    return f"{tag}:{Path(os.path.relpath(resolved, root)).as_posix()}"


def _portable_contract(value: Any, anchors: list[tuple[str, Path]], key: str | None = None) -> Any:
    """Deep copy of a contract payload with absolute path strings under path-valued keys made portable.

    Only values held by path keys (PATH_KEYS, e.g. audio.path, blueprint.image,
    reference_images items, puppet layer paths) are rewritten, so free text such as a
    blueprint.prompt that happens to start with "/" is preserved verbatim.
    """
    if isinstance(value, dict):
        return {k: _portable_contract(v, anchors, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_portable_contract(v, anchors, key) for v in value]
    if (
        isinstance(value, str)
        and key in PATH_KEYS
        and value.startswith("/")
        and Path(value).is_absolute()
    ):
        return _portable(value, anchors)
    return value


def _stage_input_hash(stage: str, payload: dict, files: list[Path], anchors: list[tuple[str, Path]]) -> str:
    """Stage input hash that depends on content and workspace-relative names, not absolute locations."""
    labels = [_portable(str(f), anchors) for f in files]
    return compute_input_hash(
        {"stage": stage, "contract": _portable_contract(payload, anchors)}, files, path_labels=labels
    )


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
        raw = GrokImagineProvider().execute(contract, stage_dir)
        projected = to_stage_receipt(raw, fallback_audit)
        outs = projected["output_paths"] if projected["passed"] else []
        receipt = build_receipt(
            shot_id, stage, input_hash, [_rel_output(p, runs_dir) for p in outs], stochastic=True, passed=projected["passed"],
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
    out_dir = Path(args.output_dir)
    validate_durable_path(out_dir)
    provider = GrokImagineProvider()
    spec = provider.compile_handoff_spec(resolved)
    spec_path = provider.write_handoff_spec(spec, out_dir)
    return {"command": "prompt-batch", "passed": True, "handoff_spec_path": str(spec_path),
            "handoff_spec": spec, "cost_usd": 0.0}, 0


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
    return parser


HANDLERS = {
    "doctor": cmd_doctor,
    "validate": cmd_validate,
    "run": cmd_run,
    "assemble": cmd_assemble,
    "mark-keeper": cmd_mark_keeper,
    "gc": cmd_gc,
    "prompt-batch": cmd_prompt_batch,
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
    except (CliError, ValueError, FileNotFoundError, PermissionError, RuntimeError, OSError) as exc:
        result, code = {"command": args.command, "passed": False, "errors": [f"{type(exc).__name__}: {exc}"]}, 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
