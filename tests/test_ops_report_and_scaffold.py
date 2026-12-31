"""Unit tests for ops/run_report.py (Slice 19) and contract/scaffold.py (Slice 20).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from animepipe.cli import resolve_contract_paths
from animepipe.contract import scaffold
from animepipe.contract.asset_pack import AssetPack, compile_sheet
from animepipe.contract.scaffold import (
    SUPPORTED_ROUTES,
    build_asset_pack_sheet,
    build_beat_sheet,
    build_shot_contract,
    scaffold_shot,
)
from animepipe.contract.validation_gate import ValidationGate, load_schema
from animepipe.ops import run_report
from animepipe.ops.run_report import build_run_report, render_run_report_md
from animepipe.performance.registry import list_recipes

# ======================================================================
# Slice 19: run_report
# ======================================================================


def _write(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _receipt(
    shot_id: str,
    stage: str,
    ts: str,
    outputs: list[Any],
    *,
    passed: bool = True,
    cost: Any = 0.0,
    errors: list[Any] | None = None,
    input_hash: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "shot_id": shot_id,
        "stage": stage,
        "input_hash": input_hash or f"hash-{shot_id}-{stage}",
        "output_paths": outputs,
        "output_hashes": ["0" * 64] * len(outputs),
        "stochastic": False,
        "passed": passed,
        "errors": errors or [],
        "cost_usd": cost,
        "timestamp_utc": ts,
    }
    doc.update(extra)
    return doc


def _stage_receipt(root: Path, doc: dict[str, Any]) -> Path:
    return _write(root / "runs" / "receipts" / doc["shot_id"] / f"{doc['stage']}.receipt.json", doc)


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


def _run_log(
    shot_id: str,
    receipts: list[dict[str, Any]],
    cache: dict[str, Any],
    *,
    ladder: Any = None,
    audit: Any = None,
    command: str = "run",
) -> dict[str, Any]:
    return {
        "command": command,
        "shot_id": shot_id,
        "cache": cache,
        "receipts": copy.deepcopy(receipts),
        "fallback_ladder": [] if ladder is None else ladder,
        "fallback_audit": audit,
    }


def _stage(report: dict[str, Any], shot_id: str, stage: str) -> dict[str, Any]:
    matches = [s for s in report["stages"] if s["shot_id"] == shot_id and s["stage"] == stage]
    assert len(matches) == 1
    return matches[0]


def _build_run(root: Path) -> dict[str, dict[str, Any]]:
    """Two shots (render + post each), matching first-pass logs, plus a dailies receipt."""
    docs: dict[str, dict[str, Any]] = {}
    plan = [
        ("shot_a", "puppet_2d", "2026-01-01T00:00:00Z"),
        ("shot_a", "post", "2026-01-01T00:00:05Z"),
        ("shot_b", "skinning", "2026-01-01T00:00:07Z"),
        ("shot_b", "post", "2026-01-01T00:00:10Z"),
    ]
    for shot, stage, ts in plan:
        suffix = "puppet" if stage == "puppet_2d" else ("skinned" if stage == "skinning" else "post")
        rel = f"{shot}/{stage}/{shot}_{suffix}.mp4"
        docs[f"{shot}/{stage}"] = _receipt(shot, stage, ts, [rel], cost=0.25 if stage == "skinning" else 0.0)
        _stage_receipt(root, docs[f"{shot}/{stage}"])
        _touch(root / "runs" / rel)
    for shot in ("shot_a", "shot_b"):
        stages = [docs[k] for k in docs if k.startswith(shot + "/")]
        cache = {d["stage"]: False for d in stages}
        _write(root / f"run_{shot}_pass1.json", _run_log(shot, stages, cache))
    dailies = root / "dailies"
    _touch(dailies / "dailies_reel.mp4")
    _touch(dailies / "sequence.json")
    docs["dailies"] = _receipt(
        "dailies_reel",
        "dailies",
        "2026-01-01T00:00:12.500000Z",
        [str(dailies / "dailies_reel.mp4"), str(dailies / "sequence.json")],
    )
    _write(dailies / "dailies.receipt.json", docs["dailies"])
    return docs


def test_public_symbols() -> None:
    assert run_report.__all__ == ["build_run_report", "render_run_report_md"]
    assert scaffold.__all__ == [
        "SUPPORTED_ROUTES",
        "build_asset_pack_sheet",
        "build_beat_sheet",
        "build_shot_contract",
        "scaffold_shot",
    ]


def test_empty_run_dir(tmp_path: Path) -> None:
    report = build_run_report(tmp_path)
    assert report["run_dir"] == "."
    assert report["total_stages"] == 0
    assert report["passed_stages"] == 0
    assert report["failed_stages"] == 0
    assert report["cache_hit_rate"] == 0.0
    assert report["total_duration_s"] == 0.0
    assert report["total_spend_usd"] == 0.0
    assert report["stages"] == []
    assert report["artifacts"] == []
    assert report["fallback_triggers"] == []
    assert report["run_logs"] == []
    assert report["invalid_receipts"] == []
    assert report["external_artifacts"] == 0
    md = render_run_report_md(report)
    assert "| Total stages | 0 |" in md
    assert md.count("None.") == 2


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_non_directory_raises(tmp_path: Path, kind: str) -> None:
    target = tmp_path / "nope"
    if kind == "file":
        target.write_text("{}", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        build_run_report(target)


def test_basic_report(tmp_path: Path) -> None:
    _build_run(tmp_path)
    report = build_run_report(str(tmp_path))

    assert report["total_stages"] == 5
    assert report["passed_stages"] == 5
    assert report["failed_stages"] == 0
    assert [(s["shot_id"], s["stage"]) for s in report["stages"]] == [
        ("shot_a", "puppet_2d"),
        ("shot_a", "post"),
        ("shot_b", "skinning"),
        ("shot_b", "post"),
        ("dailies_reel", "dailies"),
    ]
    assert report["cache_hits"] == 0
    assert report["cache_misses"] == 4
    assert report["cache_unknown"] == 1
    assert report["cache_hit_rate"] == 0.0
    assert _stage(report, "dailies_reel", "dailies")["cache"] == "unknown"

    # Durations are estimated from receipt timestamps within one invocation.
    durations = {(d["shot_id"], d["stage"]): d["duration_s"] for d in report["stage_durations"]}
    assert durations == {
        ("shot_a", "puppet_2d"): 0.0,
        ("shot_a", "post"): 5.0,
        ("shot_b", "skinning"): 0.0,
        ("shot_b", "post"): 3.0,
        ("dailies_reel", "dailies"): 0.0,
    }
    assert report["total_duration_s"] == 8.0
    assert report["duration_source"] == "receipt_timestamp_estimate"
    assert report["total_spend_usd"] == pytest.approx(0.25)

    assert report["artifacts"] == sorted(
        [
            "dailies/dailies_reel.mp4",
            "dailies/sequence.json",
            "runs/shot_a/post/shot_a_post.mp4",
            "runs/shot_a/puppet_2d/shot_a_puppet.mp4",
            "runs/shot_b/post/shot_b_post.mp4",
            "runs/shot_b/skinning/shot_b_skinned.mp4",
        ]
    )
    assert _stage(report, "shot_a", "post")["receipt"] == "runs/receipts/shot_a/post.receipt.json"
    assert _stage(report, "dailies_reel", "dailies")["artifacts"] == [
        "dailies/dailies_reel.mp4",
        "dailies/sequence.json",
    ]
    assert report["run_logs"] == ["run_shot_a_pass1.json", "run_shot_b_pass1.json"]
    assert report["fallback_triggers"] == []
    assert report["invalid_receipts"] == []

    # JSON serializable and portable: no absolute path leaks anywhere.
    text = json.dumps(report)
    assert str(tmp_path) not in text
    assert build_run_report(tmp_path) == report


def test_cache_hits_from_latest_matching_log(tmp_path: Path) -> None:
    docs = _build_run(tmp_path)
    stages = [docs["shot_a/puppet_2d"], docs["shot_a/post"]]
    _write(tmp_path / "run_shot_a_pass2.json", _run_log("shot_a", stages, {"puppet_2d": True, "post": True}))
    report = build_run_report(tmp_path)
    assert report["cache_hits"] == 2
    assert report["cache_misses"] == 2
    assert report["cache_hit_rate"] == 0.5
    assert _stage(report, "shot_a", "post")["cache"] == "hit"
    assert _stage(report, "shot_b", "post")["cache"] == "miss"
    assert "run_shot_a_pass2.json" in report["run_logs"]
    assert "run_shot_a_pass1.json" not in report["run_logs"]


def test_stale_and_non_run_logs_ignored(tmp_path: Path) -> None:
    docs = _build_run(tmp_path)
    stages = [docs["shot_a/puppet_2d"], docs["shot_a/post"]]
    stale = copy.deepcopy(stages)
    for r in stale:
        r["timestamp_utc"] = "2025-12-31T00:00:00Z"
    _write(tmp_path / "stale.json", _run_log("shot_a", stale, {"puppet_2d": True, "post": True}))
    other_hash = copy.deepcopy(stages)
    other_hash[0]["input_hash"] = "different"
    _write(tmp_path / "other_hash.json", _run_log("shot_a", other_hash, {"puppet_2d": True, "post": True}))
    _write(
        tmp_path / "assemble_like.json",
        _run_log("shot_a", stages, {"puppet_2d": True, "post": True}, command="assemble"),
    )
    _write(tmp_path / "empty_receipts.json", _run_log("shot_a", [], {"puppet_2d": True}))
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    _write(tmp_path / "list.json", [1, 2, 3])

    report = build_run_report(tmp_path)
    assert report["cache_hits"] == 0
    assert report["cache_misses"] == 4
    assert report["run_logs"] == ["run_shot_a_pass1.json", "run_shot_b_pass1.json"]


def test_non_bool_cache_values_stay_unknown(tmp_path: Path) -> None:
    docs = _build_run(tmp_path)
    stages = [docs["shot_b/skinning"], docs["shot_b/post"]]
    _write(tmp_path / "run_shot_b_pass1.json", _run_log("shot_b", stages, {"skinning": "yes", "post": 1}))
    report = build_run_report(tmp_path)
    assert _stage(report, "shot_b", "skinning")["cache"] == "unknown"
    assert _stage(report, "shot_b", "post")["cache"] == "unknown"


def test_receipts_without_logs_grouped_by_shot(tmp_path: Path) -> None:
    _stage_receipt(tmp_path, _receipt("s1", "render", "2026-01-01T00:00:00Z", []))
    _stage_receipt(tmp_path, _receipt("s2", "render", "2026-01-01T00:00:01Z", []))
    _stage_receipt(tmp_path, _receipt("s1", "post", "2026-01-01T00:00:04Z", []))
    report = build_run_report(tmp_path)
    durations = {(d["shot_id"], d["stage"]): d["duration_s"] for d in report["stage_durations"]}
    assert durations == {("s1", "render"): 0.0, ("s2", "render"): 0.0, ("s1", "post"): 4.0}
    assert report["cache_unknown"] == 3
    assert report["cache_hit_rate"] == 0.0


def test_failed_stage_errors_and_bad_costs(tmp_path: Path) -> None:
    inside = tmp_path / "runs" / "shot_f" / "post" / "out.mp4"
    errors = [f"ffmpeg failed writing {inside}.", "missing /elsewhere/secret.bin:", 42]
    _stage_receipt(
        tmp_path,
        _receipt("shot_f", "post", "2026-01-01T00:00:00Z", [], passed=False, errors=errors, cost=True),
    )
    _stage_receipt(tmp_path, _receipt("shot_g", "post", "2026-01-01T00:00:01Z", [], cost="free"))
    _stage_receipt(tmp_path, _receipt("shot_h", "post", "2026-01-01T00:00:02Z", [], cost=float("inf")))
    _stage_receipt(tmp_path, _receipt("shot_i", "post", "not-a-time", [], cost=0.5, stochastic=True))

    report = build_run_report(tmp_path)
    assert report["failed_stages"] == 1
    assert report["passed_stages"] == 3
    failed = _stage(report, "shot_f", "post")
    assert failed["passed"] is False
    assert failed["errors"] == [
        "ffmpeg failed writing runs/shot_f/post/out.mp4.",
        "missing <external>:",
    ]
    assert failed["cost_usd"] == 0.0
    assert _stage(report, "shot_g", "post")["cost_usd"] == 0.0
    assert _stage(report, "shot_h", "post")["cost_usd"] == 0.0
    assert _stage(report, "shot_i", "post")["stochastic"] is True
    assert report["total_spend_usd"] == pytest.approx(0.5)
    assert str(tmp_path) not in json.dumps(report)


def test_invalid_and_duplicate_receipts(tmp_path: Path) -> None:
    good = _receipt("shot_a", "post", "2026-01-01T00:00:00Z", [])
    _stage_receipt(tmp_path, good)
    _write(tmp_path / "copies" / "post.receipt.json", good)
    (tmp_path / "bad.receipt.json").write_text("{oops", encoding="utf-8")
    missing_keys = {"shot_id": "x", "stage": "y"}
    _write(tmp_path / "missing.receipt.json", missing_keys)
    wrong_type = _receipt("shot_z", "post", "2026-01-01T00:00:00Z", [])
    wrong_type["output_paths"] = "not-a-list"
    _write(tmp_path / "wrong.receipt.json", wrong_type)
    _write(tmp_path / "__pycache__" / "cached.receipt.json", _receipt("hidden", "post", "t", []))

    report = build_run_report(tmp_path)
    assert report["total_stages"] == 1
    assert report["invalid_receipts"] == [
        "bad.receipt.json",
        "missing.receipt.json",
        "runs/receipts/shot_a/post.receipt.json",
        "wrong.receipt.json",
    ]
    md = render_run_report_md(report)
    assert "## Invalid or Duplicate Receipts" in md
    for p in report["invalid_receipts"]:
        assert f"- {p}" in md


def test_symlinked_json_ignored(tmp_path: Path) -> None:
    real = tmp_path / "real"
    _stage_receipt(real, _receipt("shot_a", "post", "2026-01-01T00:00:00Z", []))
    run = tmp_path / "run"
    run.mkdir()
    (run / "linked.receipt.json").symlink_to(real / "runs" / "receipts" / "shot_a" / "post.receipt.json")
    (run / "linked_dir").symlink_to(real / "runs", target_is_directory=True)
    report = build_run_report(run)
    assert report["total_stages"] == 0
    assert report["invalid_receipts"] == []


def test_external_and_unusable_outputs(tmp_path: Path) -> None:
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x")
    run = tmp_path / "run"
    run.mkdir()
    _stage_receipt(
        run,
        _receipt(
            "shot_a",
            "post",
            "2026-01-01T00:00:00Z",
            [str(outside), "C:\\videos\\clip.mp4", "", 7, None],
        ),
    )
    report = build_run_report(run)
    assert report["external_artifacts"] == 2
    assert report["artifacts"] == []
    assert _stage(report, "shot_a", "post")["artifacts"] == []
    md = render_run_report_md(report)
    assert "2 artifact(s) outside the run directory omitted." in md
    assert str(tmp_path) not in json.dumps(report)


def test_moved_run_dir_relocates_absolute_outputs(tmp_path: Path) -> None:
    original = tmp_path / "original"
    _build_run(original)
    before = build_run_report(original)
    moved = tmp_path / "elsewhere" / "moved"
    moved.parent.mkdir()
    shutil.move(str(original), str(moved))
    after = build_run_report(moved)
    assert after == before
    assert "dailies/dailies_reel.mp4" in after["artifacts"]
    assert after["external_artifacts"] == 0
    assert str(tmp_path) not in json.dumps(after)


def test_receipt_directly_in_receipts_dir(tmp_path: Path) -> None:
    doc = _receipt("shot_a", "post", "2026-01-01T00:00:00Z", ["shot_a/post/out.mp4"])
    _write(tmp_path / "runs" / "receipts" / "post.receipt.json", doc)
    _touch(tmp_path / "runs" / "shot_a" / "post" / "out.mp4")
    report = build_run_report(tmp_path)
    assert report["artifacts"] == ["runs/shot_a/post/out.mp4"]


def test_fallback_triggers_deduplicated_and_sorted(tmp_path: Path) -> None:
    audit1 = {"rung": 1, "action": "retry_seed", "reason": "render failed", "trigger_hash": "a" * 64}
    audit2 = {
        "rung": 2,
        "action": "use_cached_frame",
        "reason": f"fallback file {tmp_path / 'runs' / 'cache' / 'f.png'}",
        "trigger_hash": "b" * 64,
    }
    r1 = _receipt("shot_a", "render", "2026-01-01T00:00:00Z", [], fallback_audit=audit1)
    r2 = _receipt("shot_a", "post", "2026-01-01T00:00:03Z", [])
    _stage_receipt(tmp_path, r1)
    _stage_receipt(tmp_path, r2)
    # The log repeats audit1 in its ladder and adds audit2, so audit1 must appear once.
    _write(
        tmp_path / "run_shot_a.json",
        _run_log("shot_a", [r1, r2], {"render": False, "post": False}, ladder=[audit1, audit2, "junk"]),
    )
    report = build_run_report(tmp_path)
    triggers = report["fallback_triggers"]
    assert [t["rung"] for t in triggers] == [1, 2]
    assert triggers[0]["stage"] == "render"
    assert triggers[0]["source"] == "runs/receipts/shot_a/render.receipt.json"
    assert triggers[1]["stage"] is None
    assert triggers[1]["source"] == "run_shot_a.json"
    assert triggers[1]["reason"] == "fallback file runs/cache/f.png"
    assert all(t["shot_id"] == "shot_a" for t in triggers)

    md = render_run_report_md(report)
    assert "| Fallback triggers | 2 |" in md
    assert "| shot_a | 1 | retry_seed | render failed |" in md
    assert "## Fallback Triggers" in md


def test_fallback_audit_on_log(tmp_path: Path) -> None:
    r1 = _receipt("shot_a", "render", "2026-01-01T00:00:00Z", [])
    _stage_receipt(tmp_path, r1)
    audit = {"rung": 3, "action": "puppet_fallback", "reason": "skinning failed", "trigger_hash": "c" * 64}
    _write(tmp_path / "run.json", _run_log("shot_a", [r1], {"render": False}, audit=audit))
    report = build_run_report(tmp_path)
    assert len(report["fallback_triggers"]) == 1
    assert report["fallback_triggers"][0]["action"] == "puppet_fallback"


def test_markdown_render(tmp_path: Path) -> None:
    _build_run(tmp_path)
    report = build_run_report(tmp_path)
    md = render_run_report_md(report)
    assert md.startswith("# Run Report\n")
    assert md.endswith("\n")
    assert "| Total stages | 5 |" in md
    assert "| Passed stages | 5 |" in md
    assert "| Cache hit rate | 0.0% |" in md
    assert "| Total duration (s, estimated) | 8.000 |" in md
    assert "| Total spend (USD) | 0.2500 |" in md
    assert "| shot_a | post | yes | miss | 5.000 | 0.0000 | runs/receipts/shot_a/post.receipt.json |" in md
    assert "- dailies/dailies_reel.mp4" in md
    assert "outside the run directory" not in md
    assert "## Invalid or Duplicate Receipts" not in md


def test_markdown_escapes_cells_and_handles_partial_report() -> None:
    md = render_run_report_md(
        {
            "stages": [{"shot_id": "a|b", "stage": "x\ny", "passed": False}],
            "fallback_triggers": [{"shot_id": "s", "rung": "n/a", "action": "p|q"}],
            "artifacts": ["one|two"],
            "total_stages": "bad",
        }
    )
    assert "| a\\|b | x y | no | unknown | 0.000 | 0.0000 |  |" in md
    assert "| s | n/a | p\\|q |  |" in md
    assert "- one\\|two" in md
    assert "| Total stages | 0 |" in md


# ======================================================================
# Slice 20: scaffold
# ======================================================================


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_supported_routes() -> None:
    assert SUPPORTED_ROUTES == ("PuppetRoute", "BlueprintRoute")


@pytest.mark.parametrize("route", ["PuppetRoute", "BlueprintRoute"])
def test_scaffold_layout_and_contents(tmp_path: Path, route: str) -> None:
    out = tmp_path / "nested" / "shot"
    paths = scaffold_shot("shot_01", route, str(out))
    assert set(paths) == {"shot_contract", "beat_sheet", "asset_pack"}
    assert paths["shot_contract"] == out / "shot_contract.json"
    assert paths["beat_sheet"] == out / "beat_sheet.json"
    assert paths["asset_pack"] == out / "asset_pack.json"
    assert all(isinstance(p, Path) and p.is_file() for p in paths.values())

    written = sorted(str(p.relative_to(out)) for p in out.rglob("*"))
    assert written == [
        "asset_pack",
        "asset_pack.json",
        "asset_pack/angles",
        "asset_pack/deltas",
        "asset_pack/expressions",
        "asset_pack/props",
        "asset_pack/sheet.json",
        "beat_sheet.json",
        "shot_contract.json",
    ]
    for category in ("angles", "deltas", "expressions", "props"):
        assert (out / "asset_pack" / category).is_dir()
    assert paths["asset_pack"].read_bytes() == (out / "asset_pack" / "sheet.json").read_bytes()

    contract = _load(paths["shot_contract"])
    assert contract == build_shot_contract("shot_01", route)
    assert contract["asset_pack"] == "asset_pack"
    assert contract["budget"]["allow_paid"] is False
    if route == "PuppetRoute":
        assert contract["puppet"] == {"mode": "harmony_hold"}
        assert "blueprint" not in contract
    else:
        assert contract["blueprint"]["control_mode"] == "start_end_frame"
        assert contract["blueprint"]["provider"] == "kling"
        assert contract["blueprint"]["execution_mode"] == "manual_handoff"
        assert contract["duration_s"] == 3.0
        assert "puppet" not in contract
    assert _load(paths["beat_sheet"]) == build_beat_sheet("shot_01")
    assert _load(paths["asset_pack"]) == build_asset_pack_sheet("shot_01")

    raw = paths["shot_contract"].read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert raw == json.dumps(contract, indent=2, sort_keys=True) + "\n"
    assert str(tmp_path) not in raw


@pytest.mark.parametrize("route", ["PuppetRoute", "BlueprintRoute"])
def test_scaffold_passes_validation_gate(tmp_path: Path, route: str) -> None:
    out = tmp_path / "shot"
    paths = scaffold_shot("shot_02", route, out, performance_recipe="hope")
    gate = ValidationGate()
    contract = _load(paths["shot_contract"])

    res = gate.validate_shot_contract(contract)
    assert res.passed, res.errors
    assert res.errors == []

    checked = resolve_contract_paths(contract, paths["shot_contract"].resolve().parent)
    res_files = gate.validate_shot_contract(checked, check_files=True)
    assert res_files.passed, res_files.errors

    beat = _load(paths["beat_sheet"])
    res_beat = gate.validate_beat_sheet(beat, [contract])
    assert res_beat.passed, res_beat.errors
    assert beat["beats"][0]["performance_recipe"] == "hope"

    sheet = _load(out / "asset_pack" / "sheet.json")
    assert list(Draft202012Validator(load_schema("asset_pack")).iter_errors(sheet)) == []
    assert AssetPack.load(out / "asset_pack").sheet["pack_id"] == "shot_02_pack"
    # compile_sheet omits the optional "version" field, so compare the shared fields.
    compiled = compile_sheet(out / "asset_pack", pack_id="shot_02_pack", write=False)
    assert {k: v for k, v in sheet.items() if k != "version"} == compiled


def test_scaffold_rerun_is_byte_identical(tmp_path: Path) -> None:
    out = tmp_path / "shot"
    first = scaffold_shot("shot_03", "PuppetRoute", out)
    snapshot = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    second = scaffold_shot("shot_03", "PuppetRoute", out)
    assert first == second
    assert {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()} == snapshot

    other = tmp_path / "copy"
    scaffold_shot("shot_03", "PuppetRoute", other)
    assert {p.relative_to(other): p.read_bytes() for p in other.rglob("*") if p.is_file()} == snapshot


@pytest.mark.parametrize(
    "shot_id",
    ["", "a b", "../escape", "-lead", ".dot", "shot/01", 5, None],
)
def test_invalid_shot_id_rejected_without_writes(tmp_path: Path, shot_id: Any) -> None:
    out = tmp_path / "never"
    with pytest.raises(ValueError, match="invalid shot_id"):
        scaffold_shot(shot_id, "PuppetRoute", out)
    assert not out.exists()


@pytest.mark.parametrize("shot_id", ["a", "Shot_01", "shot.01-b", "0"])
def test_valid_shot_ids_accepted(tmp_path: Path, shot_id: str) -> None:
    paths = scaffold_shot(shot_id, "BlueprintRoute", tmp_path / shot_id)
    assert _load(paths["shot_contract"])["shot_id"] == shot_id


@pytest.mark.parametrize("route", ["puppet", "puppetroute", "", "SkinRoute"])
def test_invalid_route_rejected(tmp_path: Path, route: str) -> None:
    out = tmp_path / "never"
    with pytest.raises(ValueError, match="invalid route"):
        scaffold_shot("shot_ok", route, out)
    assert not out.exists()


def test_unknown_performance_recipe_rejected(tmp_path: Path) -> None:
    out = tmp_path / "never"
    with pytest.raises(ValueError, match="unknown performance_recipe"):
        scaffold_shot("shot_ok", "PuppetRoute", out, performance_recipe="not_a_recipe")
    assert not out.exists()


@pytest.mark.parametrize("recipe", list_recipes())
def test_every_known_recipe_accepted(tmp_path: Path, recipe: str) -> None:
    paths = scaffold_shot("shot_r", "PuppetRoute", tmp_path / recipe, performance_recipe=recipe)
    assert _load(paths["beat_sheet"])["beats"][0]["performance_recipe"] == recipe


def test_builders_are_pure_and_independent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    a = build_shot_contract("s", "PuppetRoute")
    b = build_shot_contract("s", "PuppetRoute")
    assert a == b and a is not b
    a["post"]["grade"] = "changed"
    assert b["post"]["grade"] == "elden_dark_fantasy"

    sheet = build_asset_pack_sheet("s")
    assert sheet == {"pack_id": "s_pack", "version": "v0", "angles": {}, "expressions": {}, "props": {}, "deltas": {}}
    beat = build_beat_sheet("s")
    assert beat == {
        "beat_sheet_id": "s_beats",
        "beats": [{"beat_id": "beat_01", "shot_id": "s", "label": "starter beat"}],
    }
    assert list(tmp_path.iterdir()) == []

# --------------------------------------------------------------------------- #
# Deterministic stage ordering (review Should-Fix: wall-clock tie ordering)
# --------------------------------------------------------------------------- #
def test_stage_order_is_independent_of_same_second_timestamps(tmp_path: Path) -> None:
    tied = tmp_path / "tied"
    split = tmp_path / "split"
    _stage_receipt(tied, _receipt("shot_a", "puppet_2d", "2026-01-01T00:00:05Z", []))
    _stage_receipt(tied, _receipt("shot_a", "post", "2026-01-01T00:00:05Z", []))
    _stage_receipt(tied, _receipt("shot_b", "skinning", "2026-01-01T00:00:05Z", []))
    _stage_receipt(tied, _receipt("shot_b", "post", "2026-01-01T00:00:05Z", []))
    _stage_receipt(split, _receipt("shot_a", "puppet_2d", "2026-01-01T00:00:05Z", []))
    _stage_receipt(split, _receipt("shot_a", "post", "2026-01-01T00:00:06Z", []))
    _stage_receipt(split, _receipt("shot_b", "skinning", "2026-01-01T00:00:05Z", []))
    _stage_receipt(split, _receipt("shot_b", "post", "2026-01-01T00:00:06Z", []))

    order_tied = [(s["shot_id"], s["stage"]) for s in build_run_report(tied)["stages"]]
    order_split = [(s["shot_id"], s["stage"]) for s in build_run_report(split)["stages"]]
    expected = [("shot_a", "puppet_2d"), ("shot_a", "post"), ("shot_b", "skinning"), ("shot_b", "post")]
    assert order_tied == expected
    assert order_split == expected


def test_stage_order_ignores_clock_skew_between_render_and_post(tmp_path: Path) -> None:
    _stage_receipt(tmp_path, _receipt("shot_a", "post", "2026-01-01T00:00:01Z", []))
    _stage_receipt(tmp_path, _receipt("shot_a", "puppet_2d", "2026-01-01T00:00:09Z", []))
    _write(tmp_path / "dailies" / "dailies.receipt.json", _receipt("dailies_reel", "dailies", "2026-01-01T00:00:00Z", []))
    order = [(s["shot_id"], s["stage"]) for s in build_run_report(tmp_path)["stages"]]
    assert order == [("shot_a", "puppet_2d"), ("shot_a", "post"), ("dailies_reel", "dailies")]


def test_raw_schema_restricts_seedance_control_modes():
    from animepipe.contract.validation_gate import load_schema

    schema = load_schema("shot_contract")
    assert "seedance" in schema["properties"]["blueprint"]["properties"]["provider"]["enum"]
    rules = [
        r for r in schema.get("allOf", [])
        if r.get("if", {}).get("properties", {}).get("blueprint", {}).get("properties", {})
        .get("provider", {}).get("const") == "seedance"
    ]
    assert len(rules) == 1
    assert rules[0]["then"]["properties"]["blueprint"]["properties"]["control_mode"]["enum"] == [
        "text_to_video", "image_to_video", "first_last_frame", "reference_guided",
    ]


def test_raw_schema_rejects_seedance_with_kling_only_mode():
    base = json.loads((Path(__file__).resolve().parent / "fixtures" / "synthetic_3shot" / "shot_02_bridge.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(load_schema("shot_contract"))
    ok = copy.deepcopy(base)
    ok["blueprint"] = {"provider": "seedance", "execution_mode": "manual_handoff",
                       "control_mode": "image_to_video", "prompt": "x", "image": "frames/hero_start.png"}
    assert list(validator.iter_errors(ok)) == []
    bad = copy.deepcopy(ok)
    bad["blueprint"]["control_mode"] = "motion_control"
    assert list(validator.iter_errors(bad)), "raw schema must reject seedance + motion_control"

