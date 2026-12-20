"""Unit tests for ops/cost_ledger.py.

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from animepipe.ops.cost_ledger import CostEntry, CostLedgerReport, build_cost_ledger

H = "a" * 64


def _receipt(shot_id: str, stage: str, cost: float = 0.0, **extra: Any) -> dict[str, Any]:
    doc = {
        "shot_id": shot_id,
        "stage": stage,
        "input_hash": H,
        "output_paths": [],
        "output_hashes": [],
        "stochastic": False,
        "passed": True,
        "errors": [],
        "cost_usd": cost,
        "timestamp_utc": "2026-12-20T09:05:38Z",
    }
    doc.update(extra)
    return doc


def _write(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _stage_path(runs_dir: Path, shot_id: str, stage: str) -> Path:
    return runs_dir / "receipts" / shot_id / f"{stage}.receipt.json"


# ---------------------------------------------------------------------- #
# Basic aggregation
# ---------------------------------------------------------------------- #
def test_empty_directory_passes_with_zero_totals(tmp_path: Path) -> None:
    report = build_cost_ledger(tmp_path)
    assert isinstance(report, CostLedgerReport)
    assert report.entries == []
    assert report.by_provider == {}
    assert report.total_estimated_usd == 0.0
    assert report.total_actual_usd == 0.0
    assert report.variance_usd == 0.0
    assert report.allow_paid is False
    assert report.passed_budget_gate is True
    assert report.violations == []


def test_free_zero_cost_receipts_pass_gate() -> None:
    report = build_cost_ledger([_receipt("s1", "puppet_2d"), _receipt("s1", "post")])
    assert len(report.entries) == 2
    assert all(isinstance(e, CostEntry) for e in report.entries)
    assert report.passed_budget_gate is True
    assert report.total_actual_usd == 0.0


def test_plain_stage_receipt_uses_cost_usd_for_both_and_unknown_provider() -> None:
    report = build_cost_ledger([_receipt("s1", "skinning", 0.25)], allow_paid=True, budget_cap_usd=1.0)
    e = report.entries[0]
    assert e.estimated_usd == 0.25
    assert e.actual_usd == 0.25
    assert e.variance_usd == 0.0
    assert e.provider == "unknown"
    assert e.receipt == ""


def test_estimated_vs_actual_and_variance() -> None:
    receipts = [
        _receipt("s1", "skinning", 0.30, estimated_cost_usd=0.20, provider="prov_a"),
        _receipt("s2", "skinning", 0.10, estimated_cost_usd=0.15, provider="prov_b"),
    ]
    report = build_cost_ledger(receipts, allow_paid=True, budget_cap_usd=5.0)
    assert report.total_estimated_usd == 0.35
    assert report.total_actual_usd == 0.40
    assert report.variance_usd == 0.05
    by = {e.shot_id: e for e in report.entries}
    assert by["s1"].variance_usd == 0.10
    assert by["s2"].variance_usd == -0.05


def test_actual_cost_alias_and_estimated_alias() -> None:
    r = _receipt("s1", "skinning", 9.0, actual_cost_usd=0.5, estimated_usd=0.4, provider="prov_a")
    e = build_cost_ledger([r], allow_paid=True, budget_cap_usd=1.0).entries[0]
    assert e.actual_usd == 0.5
    assert e.estimated_usd == 0.4


def test_by_provider_grouping_sorted() -> None:
    receipts = [
        _receipt("s2", "skinning", 0.2, provider="zeta"),
        _receipt("s1", "skinning", 0.1, provider="alpha"),
        _receipt("s3", "skinning", 0.3, estimated_cost_usd=0.25, provider="alpha"),
        _receipt("s3", "post", 0.0),
    ]
    report = build_cost_ledger(receipts, allow_paid=True, budget_cap_usd=1.0)
    assert list(report.by_provider) == ["alpha", "unknown", "zeta"]
    assert report.by_provider["alpha"] == {
        "entry_count": 2,
        "estimated_usd": 0.35,
        "actual_usd": 0.4,
        "variance_usd": 0.05,
    }
    assert report.by_provider["zeta"]["actual_usd"] == 0.2
    assert report.by_provider["unknown"]["entry_count"] == 1


def test_entries_sorted_deterministically_regardless_of_input_order() -> None:
    a = [_receipt("s2", "post"), _receipt("s1", "skinning"), _receipt("s1", "post")]
    r1 = build_cost_ledger(a).to_json()
    r2 = build_cost_ledger(list(reversed(a))).to_json()
    assert r1 == r2
    keys = [(e.shot_id, e.stage) for e in build_cost_ledger(a).entries]
    assert keys == [("s1", "post"), ("s1", "skinning"), ("s2", "post")]


def test_rounding_to_four_decimals_without_float_drift() -> None:
    receipts = [_receipt(f"s{i}", "post", 0.1) for i in range(3)]
    receipts.append(_receipt("s9", "post", 0.123456))
    report = build_cost_ledger(receipts, allow_paid=True, budget_cap_usd=1.0)
    assert report.total_actual_usd == 0.4235
    assert report.entries[-1].actual_usd == 0.1235
    assert "0.30000000" not in report.to_json()


# ---------------------------------------------------------------------- #
# Budget gate
# ---------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "extra,cost",
    [
        ({}, 0.01),
        ({"estimated_cost_usd": 0.5}, 0.0),
        ({"actual_cost_usd": 0.2, "estimated_cost_usd": 0.0}, 0.0),
    ],
)
def test_allow_paid_false_fails_on_any_nonzero_cost(extra: dict[str, Any], cost: float) -> None:
    report = build_cost_ledger([_receipt("s1", "post"), _receipt("s2", "skinning", cost, **extra)])
    assert report.passed_budget_gate is False
    assert len(report.violations) == 1
    assert "allow_paid is false" in report.violations[0]
    assert "s2/skinning" in report.violations[0]


def test_allow_paid_false_ignores_large_cap() -> None:
    report = build_cost_ledger([_receipt("s1", "skinning", 0.01)], allow_paid=False, budget_cap_usd=100.0)
    assert report.passed_budget_gate is False


def test_allow_paid_true_within_cap_passes() -> None:
    report = build_cost_ledger([_receipt("s1", "skinning", 0.4)], allow_paid=True, budget_cap_usd=0.4)
    assert report.passed_budget_gate is True
    assert report.violations == []


def test_allow_paid_true_default_cap_zero_fails_on_spend() -> None:
    report = build_cost_ledger([_receipt("s1", "skinning", 0.4)], allow_paid=True)
    assert report.passed_budget_gate is False
    assert any("actual spend" in v for v in report.violations)


def test_allow_paid_true_estimated_over_cap_fails() -> None:
    r = _receipt("s1", "skinning", 0.1, estimated_cost_usd=2.0)
    report = build_cost_ledger([r], allow_paid=True, budget_cap_usd=1.0)
    assert report.passed_budget_gate is False
    assert report.violations == ["total estimated spend 2.0000 USD exceeds budget cap 1.0000 USD"]


def test_allow_paid_true_actual_over_cap_fails() -> None:
    r = _receipt("s1", "skinning", 1.5, estimated_cost_usd=0.5)
    report = build_cost_ledger([r], allow_paid=True, budget_cap_usd=1.0)
    assert report.passed_budget_gate is False
    assert report.violations == ["total actual spend 1.5000 USD exceeds budget cap 1.0000 USD"]


@pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf"), True, "1"])
def test_invalid_budget_cap_is_violation(bad: Any) -> None:
    report = build_cost_ledger([], allow_paid=True, budget_cap_usd=bad)
    assert report.passed_budget_gate is False
    assert report.budget_cap_usd == 0.0
    assert any("budget_cap_usd" in v for v in report.violations)


@pytest.mark.parametrize("bad", [-0.5, "0.2", float("nan"), True])
def test_invalid_cost_values_are_violations(bad: Any) -> None:
    report = build_cost_ledger([_receipt("s1", "post", bad)])
    assert report.passed_budget_gate is False
    assert report.total_actual_usd == 0.0
    assert any("invalid actual cost" in v for v in report.violations)


def test_invalid_estimated_cost_is_violation() -> None:
    report = build_cost_ledger([_receipt("s1", "post", 0.0, estimated_cost_usd=-1)])
    assert report.passed_budget_gate is False
    assert any("invalid estimated cost" in v for v in report.violations)


def test_truthy_non_bool_allow_paid_does_not_enable_paid() -> None:
    report = build_cost_ledger([_receipt("s1", "post", 1.0)], allow_paid=cast(Any, "yes"), budget_cap_usd=10.0)
    assert report.allow_paid is False
    assert report.passed_budget_gate is False


# ---------------------------------------------------------------------- #
# Directory scanning
# ---------------------------------------------------------------------- #
def test_scans_runs_dir_recursively(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    _write(_stage_path(runs, "s1", "puppet_2d"), _receipt("s1", "puppet_2d"))
    _write(_stage_path(runs, "s1", "post"), _receipt("s1", "post"))
    _write(runs / "s1" / "run_status.json", {"shot_id": "s1"})
    report = build_cost_ledger(runs)
    assert [(e.shot_id, e.stage, e.receipt) for e in report.entries] == [
        ("s1", "post", "receipts/s1/post.receipt.json"),
        ("s1", "puppet_2d", "receipts/s1/puppet_2d.receipt.json"),
    ]
    assert report.passed_budget_gate is True


def test_outer_run_dir_prefers_nested_runs_receipts_and_includes_dailies(tmp_path: Path) -> None:
    outer = tmp_path / "run_outer"
    _write(_stage_path(outer / "runs", "s1", "post"), _receipt("s1", "post"))
    # Stale copy elsewhere with a paid cost must be ignored.
    _write(outer / "backup" / "s1" / "post.receipt.json", _receipt("s1", "post", 3.0))
    _write(outer / "dailies" / "dailies.receipt.json", _receipt("dailies_reel", "dailies"))
    report = build_cost_ledger(str(outer))
    assert [(e.shot_id, e.stage, e.receipt) for e in report.entries] == [
        ("dailies_reel", "dailies", "dailies/dailies.receipt.json"),
        ("s1", "post", "runs/receipts/s1/post.receipt.json"),
    ]
    assert report.total_actual_usd == 0.0
    assert report.passed_budget_gate is True


def test_duplicate_receipts_canonical_runs_receipts_wins(tmp_path: Path) -> None:
    _write(tmp_path / "a_copy" / "s1" / "post.receipt.json", _receipt("s1", "post", 2.0))
    _write(_stage_path(tmp_path / "runs", "s1", "post"), _receipt("s1", "post", 0.0))
    # runs/receipts exists, so the copy under a_copy is ignored.
    report = build_cost_ledger(tmp_path)
    assert len(report.entries) == 1
    assert report.entries[0].actual_usd == 0.0


def test_duplicate_in_memory_receipts_counted_once() -> None:
    report = build_cost_ledger([_receipt("s1", "post", 0.5), _receipt("s1", "post", 0.5)],
                               allow_paid=True, budget_cap_usd=1.0)
    assert len(report.entries) == 1
    assert report.total_actual_usd == 0.5


def test_single_receipt_file(tmp_path: Path) -> None:
    p = _write(tmp_path / "post.receipt.json", _receipt("s1", "post"))
    report = build_cost_ledger(p)
    assert report.entries[0].receipt == "post.receipt.json"


def test_sequence_of_file_paths(tmp_path: Path) -> None:
    p1 = _write(_stage_path(tmp_path, "s1", "post"), _receipt("s1", "post"))
    p2 = _write(_stage_path(tmp_path, "s2", "post"), _receipt("s2", "post"))
    report = build_cost_ledger([p1, str(p2), _receipt("s3", "post")])
    assert [e.shot_id for e in report.entries] == ["s1", "s2", "s3"]
    assert report.entries[0].receipt == "post.receipt.json"


def test_single_mapping() -> None:
    report = build_cost_ledger(_receipt("s1", "post"))
    assert len(report.entries) == 1


def test_malformed_and_invalid_receipts_are_violations(tmp_path: Path) -> None:
    _write(_stage_path(tmp_path, "s1", "post"), _receipt("s1", "post"))
    _write(_stage_path(tmp_path, "s2", "post"), "{not json")
    _write(_stage_path(tmp_path, "s3", "post"), {"foo": 1})
    report = build_cost_ledger(tmp_path)
    assert len(report.entries) == 1
    assert report.passed_budget_gate is False
    assert report.violations == [
        "invalid receipt skipped: receipts/s2/post.receipt.json",
        "invalid receipt skipped: receipts/s3/post.receipt.json",
    ]


def test_symlinked_receipts_are_skipped(tmp_path: Path) -> None:
    real = _write(tmp_path / "elsewhere" / "x.json", _receipt("s9", "post", 5.0))
    link = _stage_path(tmp_path / "runs", "s9", "post")
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    assert build_cost_ledger(tmp_path / "runs").entries == []


def test_missing_source_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        build_cost_ledger(tmp_path / "nope")
    with pytest.raises(FileNotFoundError):
        build_cost_ledger([tmp_path / "nope.receipt.json"])


def test_unsupported_source_type_raises() -> None:
    with pytest.raises(TypeError):
        build_cost_ledger(42)


# ---------------------------------------------------------------------- #
# Output portability
# ---------------------------------------------------------------------- #
def test_outputs_contain_no_absolute_or_workspace_paths(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    _write(_stage_path(runs, "s1", "post"), _receipt("s1", "post", 1.0, provider=str(tmp_path / "prov")))
    _write(_stage_path(runs, str(tmp_path), "post"), _receipt(str(tmp_path / "s2"), "/abs/stage"))
    report = build_cost_ledger(runs)
    blob = report.to_json() + report.to_markdown()
    assert "/" + "workspace/" not in blob
    assert str(tmp_path) not in blob
    assert "<external>" in blob
    json.loads(report.to_json())


def test_markdown_summary_contents() -> None:
    ok = build_cost_ledger([_receipt("s1", "post", provider="prov_a")]).to_markdown()
    assert ok.startswith("# Cost Ledger\n")
    assert "Budget gate: **PASS**" in ok
    assert "| prov_a | 1 | 0.0000 | 0.0000 | 0.0000 |" in ok
    assert ok.endswith("None.\n")
    bad = build_cost_ledger([_receipt("s1", "post", 0.3)]).to_markdown()
    assert "Budget gate: **FAIL**" in bad
    assert "## Violations" in bad
    assert "allow_paid is false" in bad


def test_markdown_empty_ledger() -> None:
    md = build_cost_ledger([]).to_markdown()
    assert md.count("None.") == 3


def test_to_dict_shape_and_determinism(tmp_path: Path) -> None:
    _write(_stage_path(tmp_path, "s1", "post"), _receipt("s1", "post"))
    d = build_cost_ledger(tmp_path).to_dict()
    assert set(d) == {
        "total_estimated_usd", "total_actual_usd", "variance_usd", "allow_paid", "budget_cap_usd",
        "passed_budget_gate", "entry_count", "violations", "by_provider", "entries",
    }
    assert d["entry_count"] == 1
    assert build_cost_ledger(tmp_path).to_json() == build_cost_ledger(str(tmp_path)).to_json()


def test_does_not_modify_receipt_files(tmp_path: Path) -> None:
    p = _write(_stage_path(tmp_path, "s1", "post"), _receipt("s1", "post"))
    before = p.read_bytes()
    build_cost_ledger(tmp_path)
    assert p.read_bytes() == before
    assert sorted(x.name for x in tmp_path.iterdir()) == ["receipts"]
