"""Model-agnostic multi-shot batch planner with dag_cache hit/miss prediction.

Dry-run only: reads ShotContract JSON files and existing StageReceipt files under
the run directory, never renders, never writes, and never spends (local, $0).

Stage names and cache keys mirror the pipeline runner: StageReceipts live at
<runs_dir>/receipts/<shot_id>/<stage>.receipt.json with stage names "puppet_2d"
(PuppetRoute), "skinning" (BlueprintRoute) and "post"; the render/post input
hashes are recomputed exactly as the runner computes them, and a hit is decided
by animepipe.cache.lookup_cache.

Serialized plans contain portable relative paths only (relative to the current
working directory, or ../-relative when outside it).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from animepipe.cache import hash_bytes, hash_file, load_receipt, lookup_cache, receipt_path_for
from animepipe.contract import ValidationGate
from animepipe.contract.paths import (
    input_files as _input_files,
    resolve_contract_paths as _resolve_contract_paths,
    stage_input_hash as _stage_input_hash,
)

RECEIPTS_DIR_NAME = "receipts"
VALIDATE_STAGE = "validate"
RENDER_STAGE_BY_ROUTE = {"PuppetRoute": "puppet_2d", "BlueprintRoute": "skinning"}
POST_STAGE = "post"
ASSEMBLE_STAGE = "assemble"
STAGE_ORDER = (VALIDATE_STAGE, "render/skinning", POST_STAGE, ASSEMBLE_STAGE)


_GATE = ValidationGate()


# --------------------------------------------------------------------------- #
# Path helpers (portable output + runner-identical cache keys)
# --------------------------------------------------------------------------- #
def _portable_out(path: str | Path, base: Path | None = None) -> str:
    """Portable relative POSIX path: as given when relative, else relative to base (cwd)."""
    p = Path(path)
    if not p.is_absolute():
        return p.as_posix()
    root = (base or Path.cwd()).resolve()
    return Path(os.path.relpath(p.resolve(), root)).as_posix()














def _abs_output(path: str, runs_dir: Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else runs_dir / p


def _outputs_exist(receipt: dict, runs_dir: Path) -> bool:
    return bool(receipt.get("output_paths")) and all(
        _abs_output(p, runs_dir).is_file() for p in receipt["output_paths"]
    )


def _locate_runs_dir(run_dir: Path) -> Path:
    """The runs directory holding receipts/ (run_dir itself, or run_dir/runs when nested)."""
    if (run_dir / RECEIPTS_DIR_NAME).is_dir():
        return run_dir
    if (run_dir / "runs" / RECEIPTS_DIR_NAME).is_dir():
        return run_dir / "runs"
    return run_dir


def _budget_value(contract: Any, key: str) -> float:
    if not isinstance(contract, dict):
        return 0.0
    budget = contract.get("budget")
    if not isinstance(budget, dict):
        return 0.0
    value = budget.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return 0.0
    return float(value)


# --------------------------------------------------------------------------- #
# Plan records
# --------------------------------------------------------------------------- #
@dataclass
class ShotPlanItem:
    """Planned stages and cache prediction for one ShotContract."""

    index: int
    shot_id: str
    contract_path: str
    route: str | None
    stages: list[str]
    cache: dict[str, str]
    valid: bool
    errors: list[str] = field(default_factory=list)
    max_cost_usd: float = 0.0
    estimated_cost_usd: float = 0.0
    allow_paid: bool = False

    @property
    def cache_hits(self) -> list[str]:
        return [s for s in self.stages if self.cache.get(s) == "hit"]

    @property
    def cache_misses(self) -> list[str]:
        return [s for s in self.stages if self.cache.get(s) == "miss"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "shot_id": self.shot_id,
            "contract_path": self.contract_path,
            "route": self.route,
            "valid": self.valid,
            "errors": list(self.errors),
            "stages": list(self.stages),
            "cache": {s: self.cache[s] for s in self.stages if s in self.cache},
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "max_cost_usd": float(self.max_cost_usd),
            "estimated_cost_usd": float(self.estimated_cost_usd),
            "allow_paid": bool(self.allow_paid),
        }


@dataclass
class BatchPlan:
    """Deterministic dry-run plan for a sequence of ShotContracts."""

    run_dir: str
    runs_dir: str
    shots: list[ShotPlanItem]
    stage_order: list[str]
    assemble_cache: str
    total_max_cost_usd: float
    total_estimated_cost_usd: float
    errors: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.errors and all(s.valid for s in self.shots)

    @property
    def cache_hits(self) -> int:
        return sum(len(s.cache_hits) for s in self.shots)

    @property
    def cache_misses(self) -> int:
        return sum(len(s.cache_misses) for s in self.shots)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": True,
            "valid": self.valid,
            "run_dir": self.run_dir,
            "runs_dir": self.runs_dir,
            "stage_order": list(self.stage_order),
            "shot_count": len(self.shots),
            "shots": [s.to_dict() for s in self.shots],
            "assemble": {"stage": ASSEMBLE_STAGE, "cache": self.assemble_cache},
            "cache_summary": {"hits": self.cache_hits, "misses": self.cache_misses},
            "total_max_cost_usd": float(self.total_max_cost_usd),
            "total_estimated_cost_usd": float(self.total_estimated_cost_usd),
            "errors": list(self.errors),
        }

    def to_json(self) -> str:
        """Deterministic JSON: sorted keys, two-space indent, trailing newline."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"


# --------------------------------------------------------------------------- #
# Cache prediction
# --------------------------------------------------------------------------- #
def _predict_render(
    contract: dict, stage: str, shot_id: str, runs_dir: Path, anchors: list[tuple[str, Path]]
) -> tuple[bool, str]:
    input_hash = _stage_input_hash(stage, contract, _input_files(contract), anchors)
    rp = receipt_path_for(runs_dir / RECEIPTS_DIR_NAME, shot_id, stage)
    bp = contract.get("blueprint") or {}
    manual_ok = (
        stage == "skinning"
        and isinstance(bp, dict)
        and bp.get("execution_mode", "manual_handoff") == "manual_handoff"
        and isinstance(bp.get("manual_clip_path"), str)
        and Path(bp["manual_clip_path"]).is_file()
    )
    cached = lookup_cache(rp, input_hash, base_dir=runs_dir, allow_stochastic=manual_ok)
    if cached is None or cached.get("fallback_audit") is not None or not _outputs_exist(cached, runs_dir):
        return False, ""
    video = next((p for p in cached["output_paths"] if p.endswith(".mp4")), "")
    return bool(video), video


def _predict_post(
    contract: dict, shot_id: str, video: str, runs_dir: Path, anchors: list[tuple[str, Path]]
) -> bool:
    inputs = [_abs_output(video, runs_dir)]
    audio = contract.get("audio")
    if isinstance(audio, dict) and isinstance(audio.get("path"), str) and Path(audio["path"]).is_file():
        inputs.append(Path(audio["path"]))
    input_hash = _stage_input_hash(
        POST_STAGE,
        {"shot_id": shot_id, "post": contract["post"], "audio": audio, "fps": contract.get("fps", 24)},
        inputs,
        anchors,
    )
    rp = receipt_path_for(runs_dir / RECEIPTS_DIR_NAME, shot_id, POST_STAGE)
    cached = lookup_cache(rp, input_hash, base_dir=runs_dir)
    return cached is not None and _outputs_exist(cached, runs_dir)


def _post_output(shot_id: str, runs_dir: Path) -> Path | None:
    rp = receipt_path_for(runs_dir / RECEIPTS_DIR_NAME, shot_id, POST_STAGE)
    if not rp.is_file():
        return None
    try:
        receipt = load_receipt(rp)
    except (ValueError, OSError):
        return None
    video = next((p for p in receipt["output_paths"] if p.endswith(".mp4")), "")
    return _abs_output(video, runs_dir) if video else None


def _resolve_dailies_output(raw: str, receipt_path: Path, run_dir: Path, runs_dir: Path) -> Path | None:
    """Locate a dailies receipt output inside the current run directory.

    Relative entries resolve against the receipt's own folder (then run_dir / runs_dir).
    Absolute entries recorded at the original location are used only when they still
    point inside this run_dir; after the run directory is copied or moved they are
    relocated by matching the trailing path (e.g. dailies/dailies_reel.mp4) under
    the receipt folder or run_dir, so stale absolute paths never decide the result.
    Returns None when the output cannot be found inside the run directory.
    """
    p = Path(raw)
    receipt_dir = receipt_path.parent
    if not p.is_absolute():
        candidates = [receipt_dir / p, run_dir / p, runs_dir / p]
        return next((c for c in candidates if c.is_file()), candidates[0])
    roots = []
    for r in (run_dir, runs_dir, runs_dir.parent):
        rr = r.resolve()
        if rr not in roots:
            roots.append(rr)
    try:
        resolved = p.resolve()
    except OSError:
        resolved = p
    if any(resolved.is_relative_to(r) for r in roots) and p.is_file():
        return p
    local = receipt_dir / p.name
    if local.is_file():
        return local
    parts = p.parts[1:]
    for root in roots:
        for depth in range(min(len(parts), 4), 0, -1):
            suffix = parts[-depth:]
            matches = sorted(
                c for c in root.rglob(p.name) if c.is_file() and c.parts[-depth:] == suffix
            )
            if len(matches) == 1:
                return matches[0]
            if matches:
                return None  # ambiguous: cannot decide safely
    return None


def _predict_assemble(post_outputs: list[Path | None], run_dir: Path, runs_dir: Path) -> str:
    """Predict the sequence assemble (dailies) cache; the dailies receipt is not a dag_cache entry."""
    if not post_outputs or any(p is None or not p.is_file() for p in post_outputs):
        return "miss"
    candidates = [run_dir / "dailies" / "dailies.receipt.json", runs_dir / "dailies" / "dailies.receipt.json",
                  runs_dir.parent / "dailies" / "dailies.receipt.json"]
    receipt_path = next((c for c in candidates if c.is_file()), None)
    if receipt_path is None:
        return "miss"
    try:
        receipt = load_receipt(receipt_path)
    except (ValueError, OSError):
        return "miss"
    expected = hash_bytes(b"".join(hash_file(p).encode() for p in post_outputs if p is not None))
    if not receipt["passed"] or receipt["input_hash"] != expected:
        return "miss"
    for rel, digest in zip(receipt["output_paths"], receipt["output_hashes"]):
        if not isinstance(rel, str) or not rel:
            return "miss"
        p = _resolve_dailies_output(rel, receipt_path, run_dir, runs_dir)
        if p is None or not p.is_file() or hash_file(p) != digest:
            return "miss"
    return "hit"


# --------------------------------------------------------------------------- #
# Planner
# --------------------------------------------------------------------------- #
def plan_sequence(contract_paths: Sequence[str | Path], run_dir: str | Path) -> BatchPlan:
    """Build a dry-run BatchPlan for ordered ShotContracts against an existing run directory.

    Per shot the topological stage order is validate -> render (puppet_2d or skinning)
    -> post -> assemble. Cached stages (render, post) are predicted hit/miss with the
    runner's dag_cache rules; a post hit additionally requires its render stage to hit
    (otherwise the render output may change). validate always runs (not_cached).
    Missing or unreadable contract files raise FileNotFoundError / ValueError.
    """
    run_path = Path(run_dir)
    runs_dir = _locate_runs_dir(run_path.resolve())
    shots: list[ShotPlanItem] = []
    errors: list[str] = []
    post_outputs: list[Path | None] = []
    seen_ids: dict[str, int] = {}
    total_max = 0.0
    total_est = 0.0

    for index, raw_path in enumerate(contract_paths):
        cpath = Path(raw_path)
        if not cpath.is_file():
            raise FileNotFoundError(f"ShotContract not found: {_portable_out(cpath)}")
        try:
            doc = json.loads(cpath.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"ShotContract is not valid JSON: {_portable_out(cpath)}: {exc}") from exc

        contract_dir = cpath.resolve().parent
        shot_errors: list[str] = []
        if isinstance(doc, dict):
            resolved = _resolve_contract_paths(doc, contract_dir)
            gate = _GATE.validate_shot_contract(resolved, check_files=True).to_dict()
            valid = bool(gate["passed"])
            shot_errors.extend(str(e) for e in gate["errors"])
        else:
            resolved = {}
            valid = False
            shot_errors.append("ShotContract must be a JSON object")

        route = resolved.get("route") if valid else None
        raw_id = doc.get("shot_id") if isinstance(doc, dict) else None
        shot_id = raw_id if isinstance(raw_id, str) and raw_id else cpath.stem
        if shot_id in seen_ids:
            shot_errors.append(f"duplicate shot_id '{shot_id}' (first at index {seen_ids[shot_id]})")
            valid = False
        else:
            seen_ids[shot_id] = index

        render_stage = RENDER_STAGE_BY_ROUTE.get(route or "", "render/skinning")
        stages = [VALIDATE_STAGE, render_stage, POST_STAGE, ASSEMBLE_STAGE]
        cache: dict[str, str] = {VALIDATE_STAGE: "not_cached", render_stage: "miss", POST_STAGE: "miss"}

        post_out: Path | None = None
        if valid:
            anchors: list[tuple[str, Path]] = [("contract", contract_dir), ("runs", runs_dir)]
            render_hit, video = _predict_render(resolved, render_stage, shot_id, runs_dir, anchors)
            cache[render_stage] = "hit" if render_hit else "miss"
            if render_hit and _predict_post(resolved, shot_id, video, runs_dir, anchors):
                cache[POST_STAGE] = "hit"
                post_out = _post_output(shot_id, runs_dir)
        post_outputs.append(post_out)

        max_cost = _budget_value(doc, "max_cost_usd")
        est_cost = _budget_value(doc, "estimated_cost_usd")
        budget = doc.get("budget") if isinstance(doc, dict) else None
        allow_paid = bool(budget.get("allow_paid", False)) if isinstance(budget, dict) else False
        total_max += max_cost
        total_est += est_cost

        for e in shot_errors:
            errors.append(f"{shot_id}: {e}")
        shots.append(ShotPlanItem(
            index=index,
            shot_id=shot_id,
            contract_path=_portable_out(cpath),
            route=route if isinstance(route, str) else None,
            stages=stages,
            cache=cache,
            valid=valid,
            errors=shot_errors,
            max_cost_usd=max_cost,
            estimated_cost_usd=est_cost,
            allow_paid=allow_paid,
        ))

    assemble_cache = _predict_assemble(post_outputs, run_path.resolve(), runs_dir)
    for s in shots:
        s.cache[ASSEMBLE_STAGE] = assemble_cache

    return BatchPlan(
        run_dir=_portable_out(run_path),
        runs_dir=_portable_out(runs_dir),
        shots=shots,
        stage_order=list(STAGE_ORDER),
        assemble_cache=assemble_cache,
        total_max_cost_usd=round(total_max, 6),
        total_estimated_cost_usd=round(total_est, 6),
        errors=errors,
    )


__all__ = ["BatchPlan", "ShotPlanItem", "plan_sequence", "STAGE_ORDER"]
