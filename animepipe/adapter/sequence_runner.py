"""Deterministic multi-shot sequence planner and runner for SequenceContract (v1.2).

Consumes a SequenceContract (file path, loaded object, or dict) and builds a stage DAG
whose nodes are the per-shot stages used by the pipeline runner and the batch planner:

    validate -> render (puppet_2d for PuppetRoute, skinning for BlueprintRoute) -> post

plus one sequence-level "assemble" node that depends on every shot's post stage. A shot
whose incoming transition is not a plain cut (transition_in on the shot entry, or the
previous shot's ShotContract transition) also depends on the previous shot's post
stage, because such a transition blends the neighbouring shots.

The DAG is ordered with a deterministic topological sort (Kahn's algorithm; ties go to
the lower stage rank, then the lower shot index, then node id). Per-shot dag_cache
hits and misses are predicted with the batch planner's runner-identical rules, and a
post hit requires its render stage to hit; an assemble hit requires every post stage
to hit.

Execution is $0 and offline. dry_run=True (the default) never calls a stage executor:
cached nodes are recorded as "cached", the rest as "planned". dry_run=False requires
an injected stage executor; without one it refuses to run, so the runner itself can
never reach a paid SkinProvider. After every processed node a resumable JSON
checkpoint is written atomically under the run directory. No sleeps, no network.

Serialized plans and checkpoints contain portable relative POSIX paths only.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from animepipe.adapter import batch_planner as _bp
from animepipe.cache import contract_input_hash, hash_bytes, hash_file
from animepipe.contract.sequence import SequenceContract

CHECKPOINT_FORMAT = "animepipe.sequence_checkpoint"
CHECKPOINT_VERSION = 1
CHECKPOINTS_DIR_NAME = "checkpoints"

VALIDATE_STAGE = "validate"
POST_STAGE = "post"
ASSEMBLE_STAGE = "assemble"
RENDER_STAGES = ("puppet_2d", "skinning", "render/skinning")
STAGE_RANK = {VALIDATE_STAGE: 0, "puppet_2d": 1, "skinning": 1, "render/skinning": 1, POST_STAGE: 2, ASSEMBLE_STAGE: 3}
SEQUENCE_SCOPE = "$sequence"
PLAIN_TRANSITION = "cut"

STATUS_CACHED = "cached"
STATUS_PLANNED = "planned"
STATUS_COMPLETED = "completed"
STATUS_RESUMED = "resumed"
STATUS_FAILED = "failed"
STATUS_BLOCKED = "blocked"
STATUS_PENDING = "pending"
DONE_STATUSES = frozenset({STATUS_CACHED, STATUS_PLANNED, STATUS_COMPLETED, STATUS_RESUMED})
CHECKPOINT_DONE_REAL = frozenset({STATUS_CACHED, STATUS_COMPLETED, STATUS_RESUMED})

StageExecutor = Callable[["StageNode", Path], "Mapping[str, Any] | None"]


class SequenceRunnerError(ValueError):
    """Invalid input, invalid SequenceContract, or an impossible run request."""


class SequenceCycleError(SequenceRunnerError):
    """The stage DAG contains a cycle."""


class SequenceCheckpointError(SequenceRunnerError):
    """A checkpoint file exists but is unreadable or not a sequence checkpoint."""


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _portable(path: str | Path, base: Path) -> str:
    """Relative POSIX path from base (kept as given when already relative)."""
    p = Path(path)
    if not p.is_absolute():
        return p.as_posix()
    return Path(os.path.relpath(p.resolve(), base.resolve())).as_posix()


def _coerce_sequence(
    sequence: SequenceContract | str | Path | Mapping[str, Any], base_dir: str | Path | None
) -> SequenceContract:
    if isinstance(sequence, SequenceContract):
        return sequence
    if isinstance(sequence, Mapping):
        return SequenceContract(dict(sequence), base_dir if base_dir is not None else Path.cwd())
    if isinstance(sequence, (str, Path)):
        return SequenceContract.load(sequence)
    raise SequenceRunnerError("sequence must be a SequenceContract, a file path, or a dict")


def _atomic_write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def _read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def _node_id(scope: str, stage: str) -> str:
    return f"{scope}/{stage}"


def _sort_key(node: "StageNode") -> tuple[int, int, str]:
    return (STAGE_RANK.get(node.stage, 9), node.shot_index, node.node_id)


# --------------------------------------------------------------------------- #
# Records
# --------------------------------------------------------------------------- #
@dataclass
class StageNode:
    """One stage of one shot (or the sequence-level assemble) in the stage DAG."""

    node_id: str
    shot_id: str | None
    shot_index: int
    stage: str
    depends_on: list[str] = field(default_factory=list)
    cache: str = "miss"
    input_hash: str = ""
    route: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "shot_id": self.shot_id,
            "shot_index": self.shot_index,
            "stage": self.stage,
            "depends_on": list(self.depends_on),
            "cache": self.cache,
            "input_hash": self.input_hash,
            "route": self.route,
        }


@dataclass
class SequencePlan:
    """Deterministic plan: DAG nodes, topological order, cache predictions, and errors."""

    sequence_id: str
    sequence_path: str | None
    run_dir: str
    valid: bool
    nodes: list[StageNode]
    order: list[str]
    shots: list[dict[str, Any]]
    sequence_hash: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def node(self, node_id: str) -> StageNode:
        for n in self.nodes:
            if n.node_id == node_id:
                return n
        raise KeyError(node_id)

    @property
    def cache_hits(self) -> int:
        return sum(1 for n in self.nodes if n.cache == "hit")

    @property
    def cache_misses(self) -> int:
        return sum(1 for n in self.nodes if n.cache == "miss")

    def to_dict(self) -> dict[str, Any]:
        by_id = {n.node_id: n for n in self.nodes}
        return {
            "dry_run": True,
            "sequence_id": self.sequence_id,
            "sequence_path": self.sequence_path,
            "run_dir": self.run_dir,
            "valid": self.valid,
            "sequence_hash": self.sequence_hash,
            "shot_count": len(self.shots),
            "shots": [dict(s) for s in self.shots],
            "nodes": [by_id[i].to_dict() for i in self.order],
            "order": list(self.order),
            "edges": sorted([dep, i] for i in self.order for dep in by_id[i].depends_on),
            "cache_summary": {"hits": self.cache_hits, "misses": self.cache_misses},
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


@dataclass
class SequenceRunResult:
    """Outcome of one run_sequence call."""

    sequence_id: str
    dry_run: bool
    passed: bool
    finished: bool
    plan: SequencePlan
    statuses: dict[str, str]
    checkpoint_path: str | None
    resumed_from_checkpoint: bool = False
    checkpoint_stale: bool = False
    cost_usd: float = 0.0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for s in self.statuses.values():
            counts[s] = counts.get(s, 0) + 1
        return {
            "sequence_id": self.sequence_id,
            "dry_run": self.dry_run,
            "passed": self.passed,
            "finished": self.finished,
            "statuses": {k: self.statuses[k] for k in self.plan.order if k in self.statuses},
            "status_counts": dict(sorted(counts.items())),
            "checkpoint_path": self.checkpoint_path,
            "resumed_from_checkpoint": self.resumed_from_checkpoint,
            "checkpoint_stale": self.checkpoint_stale,
            "cost_usd": round(float(self.cost_usd), 6),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "plan": self.plan.to_dict(),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# DAG
# --------------------------------------------------------------------------- #
def topological_stage_order(nodes: Mapping[str, StageNode]) -> list[str]:
    """Deterministic topological order: ties by stage rank, shot index, then node id."""
    indegree = {nid: 0 for nid in nodes}
    children: dict[str, list[str]] = {nid: [] for nid in nodes}
    for nid, node in nodes.items():
        for dep in node.depends_on:
            if dep not in nodes:
                raise SequenceRunnerError(f"stage node {nid} depends on unknown node {dep}")
            children[dep].append(nid)
            indegree[nid] += 1
    ready = sorted((nid for nid, d in indegree.items() if d == 0), key=lambda i: _sort_key(nodes[i]))
    order: list[str] = []
    while ready:
        nid = ready.pop(0)
        order.append(nid)
        for child in children[nid]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
        ready.sort(key=lambda i: _sort_key(nodes[i]))
    if len(order) != len(nodes):
        cyclic = sorted(nid for nid, d in indegree.items() if d > 0)
        raise SequenceCycleError("stage DAG contains a cycle involving: " + ", ".join(cyclic))
    return order


def _transition_links(prev_entry: Mapping[str, Any], entry: Mapping[str, Any], prev_contract: dict | None) -> bool:
    """True when the transition into this shot is not a plain cut."""
    candidates = [entry.get("transition_in"), prev_entry.get("transition_out")]
    if all(c is None for c in candidates) and isinstance(prev_contract, dict):
        candidates.append(prev_contract.get("transition"))
    return any(isinstance(c, str) and c != PLAIN_TRANSITION for c in candidates)


def _sequence_hash(seq: SequenceContract) -> str:
    parts = [seq.canonical_json()]
    for p in seq.resolved_contract_paths():
        parts.append(hash_file(p) if p.is_file() else "missing")
    return hash_bytes("\n".join(parts).encode("utf-8"))


def _plan(seq: SequenceContract, run_dir: str | Path) -> SequencePlan:
    run_path = Path(run_dir)
    portable_base = seq.base_dir
    validation = seq.validate(check_files=True)
    errors = list(validation.errors)
    warnings = list(validation.warnings)
    doc = seq.doc
    sequence_id = doc.get("sequence_id") if isinstance(doc.get("sequence_id"), str) else ""
    entries = doc.get("shots") if isinstance(doc.get("shots"), list) else []

    shots: list[dict[str, Any]] = []
    nodes: dict[str, StageNode] = {}
    order: list[str] = []
    if validation.passed:
        paths = seq.resolved_contract_paths()
        batch = _bp.plan_sequence(paths, run_path)
        errors.extend(e for e in batch.errors if e not in errors)
        prev_post: str | None = None
        prev_entry: Mapping[str, Any] = {}
        prev_contract: dict | None = None
        post_ids: list[str] = []
        for index, item in enumerate(batch.shots):
            entry = entries[index] if index < len(entries) and isinstance(entries[index], dict) else {}
            shot_id = item.shot_id
            contract = _read_json_object(paths[index]) if index < len(paths) else None
            render_stage = item.stages[1]
            v_id = _node_id(shot_id, VALIDATE_STAGE)
            r_id = _node_id(shot_id, render_stage)
            p_id = _node_id(shot_id, POST_STAGE)
            render_deps = [v_id]
            linked = (
                index > 0
                and prev_post is not None
                and _transition_links(prev_entry, entry, prev_contract)
            )
            if linked and prev_post is not None:
                render_deps.append(prev_post)
            chash = contract_input_hash(contract) if contract is not None else ""
            nodes[v_id] = StageNode(v_id, shot_id, index, VALIDATE_STAGE, [], "not_cached", chash, item.route)
            nodes[r_id] = StageNode(
                r_id, shot_id, index, render_stage, render_deps,
                item.cache.get(render_stage, "miss"),
                hash_bytes(f"{render_stage}:{chash}".encode("utf-8")), item.route,
            )
            nodes[p_id] = StageNode(
                p_id, shot_id, index, POST_STAGE, [r_id], item.cache.get(POST_STAGE, "miss"),
                hash_bytes(f"{POST_STAGE}:{chash}".encode("utf-8")), item.route,
            )
            post_ids.append(p_id)
            shots.append({
                "index": index,
                "shot_id": shot_id,
                "contract_path": _portable(paths[index], portable_base) if index < len(paths) else "",
                "route": item.route,
                "scene_id": entry.get("scene_id"),
                "render_stage": render_stage,
                "linked_to_previous": bool(linked),
                "valid": item.valid,
                "errors": list(item.errors),
            })
            prev_post, prev_entry, prev_contract = p_id, entry, contract
        a_id = _node_id(SEQUENCE_SCOPE, ASSEMBLE_STAGE)
        nodes[a_id] = StageNode(
            a_id, None, len(batch.shots), ASSEMBLE_STAGE, list(post_ids), batch.assemble_cache,
            hash_bytes(("assemble:" + ",".join(post_ids)).encode("utf-8")), None,
        )
        order = topological_stage_order(nodes)

    valid = validation.passed and not errors and all(s["valid"] for s in shots)
    return SequencePlan(
        sequence_id=sequence_id or "",
        sequence_path=_portable(seq.source_path, portable_base) if seq.source_path is not None else None,
        run_dir=_portable(run_path, portable_base),
        valid=valid,
        nodes=[nodes[i] for i in order],
        order=order,
        shots=shots,
        sequence_hash=_sequence_hash(seq),
        errors=errors,
        warnings=warnings,
    )


def plan_sequence(
    sequence: SequenceContract | str | Path | Mapping[str, Any],
    run_dir: str | Path,
    *,
    base_dir: str | Path | None = None,
) -> SequencePlan:
    """Plan a SequenceContract against a run directory (read-only, $0, deterministic)."""
    return _plan(_coerce_sequence(sequence, base_dir), run_dir)


plan_sequence_contract = plan_sequence


# --------------------------------------------------------------------------- #
# Checkpoints
# --------------------------------------------------------------------------- #
def safe_sequence_id(sequence_id: Any) -> str:
    """Filesystem-safe sequence id for checkpoint file names (no path separators or '..')."""
    cleaned = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(sequence_id or "sequence"))
    return cleaned.strip(".") or "sequence"


def default_checkpoint_path(run_dir: str | Path, sequence_id: str) -> Path:
    safe = safe_sequence_id(sequence_id)
    return Path(run_dir) / CHECKPOINTS_DIR_NAME / f"{safe}.sequence_checkpoint.json"


def load_checkpoint(path: str | Path) -> dict[str, Any] | None:
    """Return the checkpoint dict, None when absent; raise SequenceCheckpointError when corrupt."""
    p = Path(path)
    if not p.exists():
        return None
    doc = _read_json_object(p)
    if doc is None or doc.get("format") != CHECKPOINT_FORMAT or doc.get("version") != CHECKPOINT_VERSION:
        raise SequenceCheckpointError(f"not a valid sequence checkpoint: {p.name}")
    if not isinstance(doc.get("nodes"), dict):
        raise SequenceCheckpointError(f"sequence checkpoint has no nodes map: {p.name}")
    return doc


def _checkpoint_doc(
    plan: SequencePlan, statuses: Mapping[str, str], dry_run: bool, finished: bool
) -> dict[str, Any]:
    by_id = {n.node_id: n for n in plan.nodes}
    return {
        "format": CHECKPOINT_FORMAT,
        "version": CHECKPOINT_VERSION,
        "sequence_id": plan.sequence_id,
        "sequence_hash": plan.sequence_hash,
        "dry_run": bool(dry_run),
        "finished": bool(finished),
        "order": list(plan.order),
        "nodes": {
            nid: {
                "stage": by_id[nid].stage,
                "shot_id": by_id[nid].shot_id,
                "input_hash": by_id[nid].input_hash,
                "status": statuses.get(nid, STATUS_PENDING),
            }
            for nid in plan.order
        },
    }


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #
class SequenceRunner:
    """Plans and runs one SequenceContract against one run directory."""

    def __init__(
        self,
        sequence: SequenceContract | str | Path | Mapping[str, Any],
        run_dir: str | Path,
        *,
        base_dir: str | Path | None = None,
        dry_run: bool = True,
        resume: bool = True,
        executor: StageExecutor | None = None,
        checkpoint_path: str | Path | None = None,
    ) -> None:
        self.sequence = _coerce_sequence(sequence, base_dir)
        self.run_dir = Path(run_dir)
        self.dry_run = bool(dry_run)
        self.resume = bool(resume)
        self.executor = executor
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path is not None else None

    def plan(self) -> SequencePlan:
        return _plan(self.sequence, self.run_dir)

    def run(
        self,
        *,
        dry_run: bool | None = None,
        resume: bool | None = None,
        max_nodes: int | None = None,
        write_checkpoint: bool = True,
    ) -> SequenceRunResult:
        dry = self.dry_run if dry_run is None else bool(dry_run)
        res = self.resume if resume is None else bool(resume)
        if max_nodes is not None and max_nodes < 0:
            raise SequenceRunnerError("max_nodes must be >= 0")
        plan = self.plan()
        portable_base = self.sequence.base_dir
        ckpt_path = self.checkpoint_path or default_checkpoint_path(self.run_dir, plan.sequence_id)
        ckpt_portable = _portable(ckpt_path, portable_base)

        if not plan.valid:
            return SequenceRunResult(
                sequence_id=plan.sequence_id, dry_run=dry, passed=False, finished=False, plan=plan,
                statuses={}, checkpoint_path=None, errors=list(plan.errors) or ["SequenceContract is invalid"],
                warnings=list(plan.warnings),
            )
        if not dry and self.executor is None:
            raise SequenceRunnerError(
                "dry_run=False requires an injected stage executor; the sequence runner never calls a paid SkinProvider"
            )

        warnings = list(plan.warnings)
        prior: dict[str, Any] = {}
        resumed = False
        stale = False
        if res:
            ckpt = load_checkpoint(ckpt_path)
            if ckpt is not None:
                if ckpt.get("sequence_hash") == plan.sequence_hash and ckpt.get("sequence_id") == plan.sequence_id:
                    prior = dict(ckpt["nodes"])
                    resumed = True
                else:
                    stale = True
                    warnings.append("checkpoint is stale (SequenceContract or shot inputs changed); starting fresh")

        by_id = {n.node_id: n for n in plan.nodes}
        statuses: dict[str, str] = {}
        errors: list[str] = []
        cost = 0.0
        worked = 0
        stopped = False

        def save(finished: bool) -> None:
            if write_checkpoint:
                _atomic_write_json(ckpt_path, _checkpoint_doc(plan, statuses, dry, finished))

        for nid in plan.order:
            node = by_id[nid]
            if any(statuses.get(d) not in DONE_STATUSES for d in node.depends_on):
                statuses[nid] = STATUS_BLOCKED
                continue
            if node.cache == "hit":
                statuses[nid] = STATUS_CACHED
                save(False)
                continue
            prev = prior.get(nid)
            if isinstance(prev, dict) and prev.get("input_hash") == node.input_hash:
                prev_status = prev.get("status")
                if prev_status in CHECKPOINT_DONE_REAL or (dry and prev_status == STATUS_PLANNED):
                    statuses[nid] = STATUS_RESUMED
                    save(False)
                    continue
            if max_nodes is not None and worked >= max_nodes:
                stopped = True
                statuses[nid] = STATUS_PENDING
                continue
            worked += 1
            if dry:
                statuses[nid] = STATUS_PLANNED
            else:
                executor = self.executor
                assert executor is not None
                try:
                    outcome = executor(node, self.run_dir)
                except Exception as exc:  # executor failures are recorded, not propagated
                    outcome = {"passed": False, "errors": [f"{type(exc).__name__}: {exc}"]}
                out = dict(outcome) if isinstance(outcome, Mapping) else {}
                node_cost = out.get("cost_usd", 0.0)
                if isinstance(node_cost, bool) or not isinstance(node_cost, (int, float)) or node_cost < 0:
                    node_cost = 0.0
                cost += float(node_cost)
                if out.get("passed", True) is False:
                    statuses[nid] = STATUS_FAILED
                    for e in out.get("errors") or ["stage failed"]:
                        errors.append(f"{nid}: {e}")
                else:
                    statuses[nid] = STATUS_COMPLETED
            save(False)

        finished = not stopped and all(s in DONE_STATUSES for s in statuses.values())
        if write_checkpoint:
            save(finished)
        passed = finished and not errors
        return SequenceRunResult(
            sequence_id=plan.sequence_id,
            dry_run=dry,
            passed=passed,
            finished=finished,
            plan=plan,
            statuses=statuses,
            checkpoint_path=ckpt_portable if write_checkpoint else None,
            resumed_from_checkpoint=resumed,
            checkpoint_stale=stale,
            cost_usd=cost,
            errors=errors,
            warnings=warnings,
        )


def run_sequence(
    sequence: SequenceContract | str | Path | Mapping[str, Any],
    run_dir: str | Path,
    *,
    base_dir: str | Path | None = None,
    dry_run: bool = True,
    resume: bool = True,
    executor: StageExecutor | None = None,
    max_nodes: int | None = None,
    checkpoint_path: str | Path | None = None,
    write_checkpoint: bool = True,
) -> SequenceRunResult:
    """Run (default: $0 dry-run) a SequenceContract, writing a resumable JSON checkpoint."""
    runner = SequenceRunner(
        sequence, run_dir, base_dir=base_dir, dry_run=dry_run, resume=resume,
        executor=executor, checkpoint_path=checkpoint_path,
    )
    return runner.run(max_nodes=max_nodes, write_checkpoint=write_checkpoint)


__all__ = [
    "ASSEMBLE_STAGE",
    "CHECKPOINT_FORMAT",
    "CHECKPOINT_VERSION",
    "POST_STAGE",
    "VALIDATE_STAGE",
    "SequenceCheckpointError",
    "SequenceCycleError",
    "SequencePlan",
    "SequenceRunResult",
    "SequenceRunner",
    "SequenceRunnerError",
    "StageExecutor",
    "StageNode",
    "default_checkpoint_path",
    "load_checkpoint",
    "plan_sequence",
    "plan_sequence_contract",
    "run_sequence",
    "safe_sequence_id",
    "topological_stage_order",
]
