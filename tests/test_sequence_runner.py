"""Offline tests for the deterministic SequenceContract planner and runner (v1.2 slice 1)."""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path
from typing import Any, cast

import pytest

from animepipe.adapter import sequence_runner as sr
from animepipe.adapter.sequence_runner import (
    SequenceCheckpointError,
    SequenceCycleError,
    SequenceRunner,
    SequenceRunnerError,
    StageNode,
    default_checkpoint_path,
    load_checkpoint,
    plan_sequence,
    run_sequence,
    topological_stage_order,
)
from animepipe.contract.sequence import SequenceContract

ROOT = Path(__file__).resolve().parents[1]
SYN = ROOT / "tests" / "fixtures" / "synthetic_3shot"
SMOKE_RUN = ROOT / "runs" / "v0_smoke_clean"
SHOT_FILES = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
SHOT_IDS = ("syn_shot_01_dialogue", "syn_shot_02_bridge", "syn_shot_03_hold")
MODULE_PATH = ROOT / "animepipe" / "adapter" / "sequence_runner.py"


@pytest.fixture()
def seq_dir(tmp_path: Path) -> Path:
    dst = tmp_path / "seq"
    shutil.copytree(SYN, dst)
    return dst


@pytest.fixture()
def smoke_copy(tmp_path: Path) -> Path:
    dst = tmp_path / "smoke"
    shutil.copytree(SMOKE_RUN, dst)
    return dst


def _doc(**overrides: Any) -> dict:
    doc = {
        "sequence_id": "syn_sequence_01",
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "shots": [
            {"shot_id": sid, "contract_path": fname, "scene_id": "scene_01"}
            for sid, fname in zip(SHOT_IDS, SHOT_FILES)
        ],
    }
    doc.update(overrides)
    return doc


def _write(seq_dir: Path, doc: dict, name: str = "sequence_contract.json") -> Path:
    path = seq_dir / name
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


def _forbidden_prefix() -> str:
    return "/" + "work" + "space" + "/"


# --------------------------------------------------------------------------- #
# Planning and DAG
# --------------------------------------------------------------------------- #
def test_plan_valid_sequence_builds_expected_dag(seq_dir: Path, tmp_path: Path) -> None:
    plan = plan_sequence(_write(seq_dir, _doc()), tmp_path / "run")
    assert plan.valid, plan.errors
    assert plan.sequence_id == "syn_sequence_01"
    assert len(plan.nodes) == 3 * 3 + 1
    assert plan.order == [
        "syn_shot_01_dialogue/validate",
        "syn_shot_02_bridge/validate",
        "syn_shot_03_hold/validate",
        "syn_shot_01_dialogue/puppet_2d",
        "syn_shot_02_bridge/skinning",
        "syn_shot_03_hold/puppet_2d",
        "syn_shot_01_dialogue/post",
        "syn_shot_02_bridge/post",
        "syn_shot_03_hold/post",
        "$sequence/assemble",
    ]
    assemble = plan.node("$sequence/assemble")
    assert sorted(assemble.depends_on) == sorted(f"{s}/post" for s in SHOT_IDS)
    assert plan.node("syn_shot_02_bridge/post").depends_on == ["syn_shot_02_bridge/skinning"]
    assert [s["route"] for s in plan.shots] == ["PuppetRoute", "BlueprintRoute", "PuppetRoute"]
    assert [s["contract_path"] for s in plan.shots] == list(SHOT_FILES)
    assert plan.sequence_path == "sequence_contract.json"


def test_plan_order_respects_every_dependency(seq_dir: Path, tmp_path: Path) -> None:
    plan = plan_sequence(_write(seq_dir, _doc()), tmp_path / "run")
    pos = {nid: i for i, nid in enumerate(plan.order)}
    for node in plan.nodes:
        for dep in node.depends_on:
            assert pos[dep] < pos[node.node_id]


def test_plan_is_deterministic_and_read_only(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    a = plan_sequence(path, run_dir).to_json()
    b = plan_sequence(path, run_dir).to_json()
    assert a == b
    assert not run_dir.exists()
    assert _forbidden_prefix() not in a


def test_plan_accepts_loaded_contract_and_dict(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    from_path = plan_sequence(path, tmp_path / "run").to_dict()
    loaded = SequenceContract.load(path)
    assert plan_sequence(loaded, tmp_path / "run").to_dict() == from_path
    assert plan_sequence(_doc(), tmp_path / "run", base_dir=seq_dir).order == from_path["order"]
    assert sr.plan_sequence_contract is plan_sequence


def test_plan_rejects_unsupported_input_type(tmp_path: Path) -> None:
    with pytest.raises(SequenceRunnerError):
        plan_sequence(cast(Any, 42), tmp_path)


def test_plan_missing_sequence_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        plan_sequence(tmp_path / "missing.json", tmp_path / "run")


def test_plan_invalid_sequence_reports_errors(seq_dir: Path, tmp_path: Path) -> None:
    doc = _doc()
    doc["shots"][1]["shot_id"] = doc["shots"][0]["shot_id"]
    plan = plan_sequence(_write(seq_dir, doc), tmp_path / "run")
    assert not plan.valid
    assert plan.errors
    assert plan.nodes == [] and plan.order == []


def test_plan_schema_invalid_sequence_reports_errors(seq_dir: Path, tmp_path: Path) -> None:
    doc = _doc()
    del doc["fps"]
    plan = plan_sequence(_write(seq_dir, doc), tmp_path / "run")
    assert not plan.valid
    assert any(e.startswith("schema:sequence_contract") for e in plan.errors)


def test_empty_run_dir_predicts_all_cache_misses(seq_dir: Path, tmp_path: Path) -> None:
    plan = plan_sequence(_write(seq_dir, _doc()), tmp_path / "run")
    assert plan.cache_hits == 0
    assert plan.cache_misses == 7
    assert all(plan.node(f"{s}/validate").cache == "not_cached" for s in SHOT_IDS)


def test_smoke_run_predicts_per_shot_cache_hits(seq_dir: Path, smoke_copy: Path) -> None:
    plan = plan_sequence(_write(seq_dir, _doc()), smoke_copy)
    assert plan.valid, plan.errors
    for sid, stage in zip(SHOT_IDS, ("puppet_2d", "skinning", "puppet_2d")):
        assert plan.node(f"{sid}/{stage}").cache == "hit"
        assert plan.node(f"{sid}/post").cache == "hit"
    assert plan.node("$sequence/assemble").cache == "hit"
    assert plan.cache_hits == 7 and plan.cache_misses == 0


def test_smoke_run_missing_render_receipt_is_miss_and_blocks_post_hit(seq_dir: Path, smoke_copy: Path) -> None:
    (smoke_copy / "runs" / "receipts" / SHOT_IDS[0] / "puppet_2d.receipt.json").unlink()
    plan = plan_sequence(_write(seq_dir, _doc()), smoke_copy)
    assert plan.node(f"{SHOT_IDS[0]}/puppet_2d").cache == "miss"
    assert plan.node(f"{SHOT_IDS[0]}/post").cache == "miss"
    assert plan.node(f"{SHOT_IDS[1]}/post").cache == "hit"
    assert plan.node("$sequence/assemble").cache == "miss"


def test_non_cut_transition_links_shot_to_previous_post(seq_dir: Path, tmp_path: Path) -> None:
    doc = _doc()
    doc["shots"][0]["transition_out"] = "whip_pan"
    doc["shots"][1]["transition_in"] = "whip_pan"
    plan = plan_sequence(_write(seq_dir, doc), tmp_path / "run")
    assert plan.valid, plan.errors
    render = plan.node("syn_shot_02_bridge/skinning")
    assert "syn_shot_01_dialogue/post" in render.depends_on
    assert plan.shots[1]["linked_to_previous"] is True
    assert plan.shots[2]["linked_to_previous"] is False
    pos = {nid: i for i, nid in enumerate(plan.order)}
    assert pos["syn_shot_01_dialogue/post"] < pos["syn_shot_02_bridge/skinning"]


def test_plain_cut_entries_do_not_link_shots(seq_dir: Path, tmp_path: Path) -> None:
    doc = _doc()
    doc["shots"][0]["transition_out"] = "cut"
    doc["shots"][1]["transition_in"] = "cut"
    plan = plan_sequence(_write(seq_dir, doc), tmp_path / "run")
    assert plan.valid, plan.errors
    assert "syn_shot_01_dialogue/post" not in plan.node("syn_shot_02_bridge/skinning").depends_on


def test_topological_sort_detects_cycle_and_unknown_dependency() -> None:
    a = StageNode("a", "s", 0, "validate", ["b"])
    b = StageNode("b", "s", 0, "post", ["a"])
    with pytest.raises(SequenceCycleError):
        topological_stage_order({"a": a, "b": b})
    with pytest.raises(SequenceRunnerError):
        topological_stage_order({"a": StageNode("a", "s", 0, "post", ["ghost"])})


def test_topological_sort_is_deterministic_for_ties() -> None:
    nodes = {
        "z/validate": StageNode("z/validate", "z", 1, "validate"),
        "a/validate": StageNode("a/validate", "a", 0, "validate"),
        "m/post": StageNode("m/post", "m", 0, "post"),
    }
    assert topological_stage_order(nodes) == ["a/validate", "z/validate", "m/post"]
    assert topological_stage_order(dict(reversed(list(nodes.items())))) == topological_stage_order(nodes)


# --------------------------------------------------------------------------- #
# Dry-run execution and checkpoints
# --------------------------------------------------------------------------- #
def test_dry_run_plans_all_misses_and_writes_checkpoint(seq_dir: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    result = run_sequence(_write(seq_dir, _doc()), run_dir)
    assert result.dry_run and result.passed and result.finished
    assert result.cost_usd == 0.0
    assert set(result.statuses.values()) == {"planned"}
    ckpt_path = default_checkpoint_path(run_dir, "syn_sequence_01")
    assert ckpt_path.is_file()
    ckpt = load_checkpoint(ckpt_path)
    assert ckpt is not None
    assert ckpt["format"] == sr.CHECKPOINT_FORMAT and ckpt["finished"] is True
    assert all(v["status"] == "planned" for v in ckpt["nodes"].values())
    assert result.checkpoint_path is not None
    assert _forbidden_prefix() not in result.to_json()
    assert _forbidden_prefix() not in ckpt_path.read_text(encoding="utf-8")


def test_dry_run_is_byte_deterministic(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    first = run_sequence(path, run_dir, resume=False).to_json()
    second = run_sequence(path, run_dir, resume=False).to_json()
    assert first == second
    c1 = default_checkpoint_path(run_dir, "syn_sequence_01").read_bytes()
    run_sequence(path, run_dir, resume=False)
    c2 = default_checkpoint_path(run_dir, "syn_sequence_01").read_bytes()
    assert c1 == c2


def test_dry_run_never_calls_executor(seq_dir: Path, tmp_path: Path) -> None:
    calls: list[str] = []

    def executor(node: StageNode, run_dir: Path) -> dict:
        calls.append(node.node_id)
        return {"passed": True}

    result = run_sequence(_write(seq_dir, _doc()), tmp_path / "run", executor=executor)
    assert result.dry_run and calls == []


def test_dry_run_marks_cache_hits_as_cached(seq_dir: Path, smoke_copy: Path) -> None:
    result = run_sequence(_write(seq_dir, _doc()), smoke_copy)
    assert result.passed
    for nid, status in result.statuses.items():
        if nid.endswith("/validate"):
            assert status == "planned"
        else:
            assert status == "cached"


def test_dry_run_resume_skips_previously_planned_nodes(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    run_sequence(path, run_dir)
    again = run_sequence(path, run_dir)
    assert again.resumed_from_checkpoint
    assert set(again.statuses.values()) == {"resumed"}
    assert again.passed


def test_partial_run_checkpoints_and_resumes(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    partial = run_sequence(path, run_dir, max_nodes=4)
    assert not partial.finished and not partial.passed
    counts = partial.to_dict()["status_counts"]
    assert counts["planned"] == 4
    assert counts.get("pending", 0) + counts.get("blocked", 0) == 6
    ckpt = load_checkpoint(default_checkpoint_path(run_dir, "syn_sequence_01"))
    assert ckpt is not None and ckpt["finished"] is False

    resumed = run_sequence(path, run_dir)
    assert resumed.resumed_from_checkpoint and resumed.finished and resumed.passed
    assert list(resumed.statuses.values()).count("resumed") == 4
    assert list(resumed.statuses.values()).count("planned") == 6


def test_resume_disabled_replans_everything(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    run_sequence(path, run_dir)
    fresh = run_sequence(path, run_dir, resume=False)
    assert not fresh.resumed_from_checkpoint
    assert set(fresh.statuses.values()) == {"planned"}


def test_changed_shot_contract_makes_checkpoint_stale(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    run_sequence(path, run_dir)
    shot = seq_dir / SHOT_FILES[2]
    data = json.loads(shot.read_text(encoding="utf-8"))
    data["seed"] = int(data["seed"]) + 1
    shot.write_text(json.dumps(data, indent=2), encoding="utf-8")
    result = run_sequence(path, run_dir)
    assert result.checkpoint_stale and not result.resumed_from_checkpoint
    assert set(result.statuses.values()) == {"planned"}
    assert any("stale" in w for w in result.warnings)


def test_corrupt_checkpoint_raises(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    ckpt = default_checkpoint_path(run_dir, "syn_sequence_01")
    ckpt.parent.mkdir(parents=True)
    ckpt.write_text("{not json", encoding="utf-8")
    with pytest.raises(SequenceCheckpointError):
        run_sequence(path, run_dir)
    ckpt.write_text(json.dumps({"format": "other"}), encoding="utf-8")
    with pytest.raises(SequenceCheckpointError):
        load_checkpoint(ckpt)


def test_load_checkpoint_absent_returns_none(tmp_path: Path) -> None:
    assert load_checkpoint(tmp_path / "none.json") is None


def test_write_checkpoint_false_writes_nothing(seq_dir: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    result = run_sequence(_write(seq_dir, _doc()), run_dir, write_checkpoint=False)
    assert result.passed and result.checkpoint_path is None
    assert not run_dir.exists()


def test_custom_checkpoint_path(seq_dir: Path, tmp_path: Path) -> None:
    custom = tmp_path / "custom" / "ckpt.json"
    result = run_sequence(_write(seq_dir, _doc()), tmp_path / "run", checkpoint_path=custom)
    assert result.passed and custom.is_file()


def test_negative_max_nodes_rejected(seq_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(SequenceRunnerError):
        run_sequence(_write(seq_dir, _doc()), tmp_path / "run", max_nodes=-1)


def test_invalid_sequence_run_fails_without_checkpoint(seq_dir: Path, tmp_path: Path) -> None:
    doc = _doc()
    del doc["shots"]
    run_dir = tmp_path / "run"
    result = run_sequence(_write(seq_dir, doc), run_dir)
    assert not result.passed and not result.finished
    assert result.errors and result.statuses == {}
    assert not run_dir.exists()


# --------------------------------------------------------------------------- #
# Executor mode (injected, local, $0)
# --------------------------------------------------------------------------- #
def test_non_dry_run_without_executor_is_refused(seq_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(SequenceRunnerError):
        run_sequence(_write(seq_dir, _doc()), tmp_path / "run", dry_run=False)


def test_executor_runs_nodes_in_topological_order(seq_dir: Path, tmp_path: Path) -> None:
    calls: list[str] = []

    def executor(node: StageNode, run_dir: Path) -> dict:
        calls.append(node.node_id)
        return {"passed": True, "cost_usd": 0.0}

    result = run_sequence(_write(seq_dir, _doc()), tmp_path / "run", dry_run=False, executor=executor)
    assert result.passed and not result.dry_run
    assert calls == result.plan.order
    assert set(result.statuses.values()) == {"completed"}
    assert result.cost_usd == 0.0


def test_executor_resume_continues_after_partial_run(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    calls: list[str] = []

    def executor(node: StageNode, run_dir: Path) -> dict:
        calls.append(node.node_id)
        return None

    first = run_sequence(path, run_dir, dry_run=False, executor=executor, max_nodes=3)
    assert not first.finished and len(calls) == 3
    calls.clear()
    second = run_sequence(path, run_dir, dry_run=False, executor=executor)
    assert second.finished and second.passed
    assert len(calls) == 7
    assert set(calls).isdisjoint(set(second.plan.order[:3]))


def test_real_run_does_not_trust_dry_run_planned_nodes(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    run_sequence(path, run_dir)
    calls: list[str] = []

    def executor(node: StageNode, run_dir: Path) -> dict:
        calls.append(node.node_id)
        return {"passed": True}

    result = run_sequence(path, run_dir, dry_run=False, executor=executor)
    assert result.passed
    assert calls == result.plan.order


def test_executor_failure_blocks_dependents(seq_dir: Path, tmp_path: Path) -> None:
    def executor(node: StageNode, run_dir: Path) -> dict:
        if node.node_id == "syn_shot_02_bridge/skinning":
            return {"passed": False, "errors": ["synthetic failure"]}
        return {"passed": True}

    result = run_sequence(_write(seq_dir, _doc()), tmp_path / "run", dry_run=False, executor=executor)
    assert not result.passed
    assert result.statuses["syn_shot_02_bridge/skinning"] == "failed"
    assert result.statuses["syn_shot_02_bridge/post"] == "blocked"
    assert result.statuses["$sequence/assemble"] == "blocked"
    assert result.statuses["syn_shot_01_dialogue/post"] == "completed"
    assert any("synthetic failure" in e for e in result.errors)


def test_executor_exception_is_recorded_as_failure(seq_dir: Path, tmp_path: Path) -> None:
    def executor(node: StageNode, run_dir: Path) -> dict:
        if node.stage == "validate" and node.shot_index == 0:
            raise RuntimeError("boom")
        return {"passed": True}

    result = run_sequence(_write(seq_dir, _doc()), tmp_path / "run", dry_run=False, executor=executor)
    assert result.statuses["syn_shot_01_dialogue/validate"] == "failed"
    assert any("RuntimeError: boom" in e for e in result.errors)


def test_failed_node_is_retried_on_resume(seq_dir: Path, tmp_path: Path) -> None:
    path = _write(seq_dir, _doc())
    run_dir = tmp_path / "run"
    fail = {"on": True}

    def executor(node: StageNode, run_dir: Path) -> dict:
        if fail["on"] and node.node_id == "syn_shot_03_hold/post":
            return {"passed": False}
        return {"passed": True}

    assert not run_sequence(path, run_dir, dry_run=False, executor=executor).passed
    fail["on"] = False
    calls: list[str] = []

    def executor2(node: StageNode, run_dir: Path) -> dict:
        calls.append(node.node_id)
        return {"passed": True}

    result = run_sequence(path, run_dir, dry_run=False, executor=executor2)
    assert result.passed
    assert calls == ["syn_shot_03_hold/post", "$sequence/assemble"]


def test_runner_class_wraps_plan_and_run(seq_dir: Path, tmp_path: Path) -> None:
    runner = SequenceRunner(_write(seq_dir, _doc()), tmp_path / "run")
    plan = runner.plan()
    result = runner.run()
    assert result.plan.order == plan.order and result.passed
    with pytest.raises(SequenceRunnerError):
        runner.run(dry_run=False)


# --------------------------------------------------------------------------- #
# Hygiene
# --------------------------------------------------------------------------- #
def test_module_has_no_network_or_sleep_imports() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned = {"requests", "httpx", "aiohttp", "urllib", "urllib.request", "http", "http.client", "socket", "time"}
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    assert not (found & banned), found & banned
    assert "sleep(" not in MODULE_PATH.read_text(encoding="utf-8")


def test_sources_contain_no_absolute_workspace_literal() -> None:
    for path in (MODULE_PATH, Path(__file__).resolve()):
        assert _forbidden_prefix() not in path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Checkpoint path containment
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad_id", ["../../escape", "..", "../..", "/abs/escape", "a/b", "", "..."])
def test_default_checkpoint_path_contains_unsafe_sequence_ids(tmp_path: Path, bad_id: str) -> None:
    run_dir = tmp_path / "run"
    ckpt_dir = (run_dir / sr.CHECKPOINTS_DIR_NAME).resolve()
    path = default_checkpoint_path(run_dir, bad_id).resolve()
    assert path.parent == ckpt_dir
    assert path.name.endswith(".sequence_checkpoint.json")
    stem = path.name[: -len(".sequence_checkpoint.json")]
    assert stem not in ("", ".", "..")
    assert "/" not in stem and "\\" not in stem


def test_default_checkpoint_path_keeps_safe_sequence_ids(tmp_path: Path) -> None:
    path = default_checkpoint_path(tmp_path, "syn_sequence_01")
    assert path.name == "syn_sequence_01.sequence_checkpoint.json"
    assert "/" not in sr.safe_sequence_id("../../escape")
