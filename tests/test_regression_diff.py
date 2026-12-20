"""Offline tests for animepipe.qa.regression_diff (Wave 3 Slice 15)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from typing import Any, cast
import pytest

from animepipe.qa.regression_diff import (
    DEFAULT_TOLERANCES,
    MetricDrift,
    RegressionDiffError,
    RegressionDiffReport,
    diff_against_keeper,
    diff_receipt_files,
)


def _keeper_baseline() -> dict:
    return {
        "shot_id": "shot_001",
        "output_path": "keepers/shot_001_abcdef.mp4",
        "sha256": "0" * 64,
        "clip": {
            "mean_luma": 100.0,
            "duration_s": 4.0,
            "palette_distance": 0.10,
            "passed": True,
        },
        "audio": {"loudness_lufs": -16.0, "passed": True},
        "passed": True,
    }


def _candidate(**changes: object) -> dict:
    cand = copy.deepcopy(_keeper_baseline())
    cand["output_path"] = "runs/shot_001/final.mp4"
    for key, value in changes.items():
        if key in ("mean_luma", "duration_s", "palette_distance"):
            cand["clip"][key] = value
        elif key == "loudness_lufs":
            cand["audio"][key] = value
        else:
            cand[key] = value
    return cand


def _drift(report: RegressionDiffReport, metric: str) -> MetricDrift:
    matches = [d for d in report.drifts if d.metric == metric]
    assert len(matches) == 1, f"expected one {metric} drift, got {len(matches)}"
    return matches[0]


# ---------------------------------------------------------------- clean match


def test_clean_match_passes_with_all_metrics() -> None:
    report = diff_against_keeper(_keeper_baseline(), _candidate())
    assert report.shot_id == "shot_001"
    assert report.passed is True
    assert [d.metric for d in report.drifts] == ["luma", "duration", "loudness", "palette", "status"]
    assert all(not d.regressed for d in report.drifts)
    assert all(d.delta == 0.0 for d in report.drifts)
    assert report.summary == "PASS: 5 metric(s) compared, 0 regression(s)."


def test_small_drift_within_default_tolerance_passes() -> None:
    cand = _candidate(mean_luma=101.5, duration_s=4.05, loudness_lufs=-16.8, palette_distance=0.13)
    report = diff_against_keeper(_keeper_baseline(), cand)
    assert report.passed is True


def test_delta_exactly_at_tolerance_passes() -> None:
    cand = _candidate(duration_s=4.0 + DEFAULT_TOLERANCES["duration"])
    report = diff_against_keeper(_keeper_baseline(), cand)
    assert _drift(report, "duration").regressed is False
    assert report.passed is True


def test_inputs_are_not_mutated() -> None:
    base, cand = _keeper_baseline(), _candidate(mean_luma=50.0)
    base_copy, cand_copy = copy.deepcopy(base), copy.deepcopy(cand)
    diff_against_keeper(base, cand)
    assert base == base_copy and cand == cand_copy


# ------------------------------------------------------- single regressions


@pytest.mark.parametrize(
    ("metric", "changes"),
    [
        ("luma", {"mean_luma": 120.0}),
        ("luma", {"mean_luma": 80.0}),
        ("duration", {"duration_s": 4.5}),
        ("duration", {"duration_s": 3.0}),
        ("loudness", {"loudness_lufs": -10.0}),
        ("loudness", {"loudness_lufs": -22.0}),
        ("palette", {"palette_distance": 0.4}),
    ],
)
def test_single_metric_regression(metric: str, changes: dict) -> None:
    report = diff_against_keeper(_keeper_baseline(), _candidate(**changes))
    assert report.passed is False
    assert [d.metric for d in report.drifts if d.regressed] == [metric]
    d = _drift(report, metric)
    key = next(iter(changes))
    expected_base = (
        _keeper_baseline()["audio"][key] if key == "loudness_lufs" else _keeper_baseline()["clip"][key]
    )
    assert d.baseline_value == pytest.approx(expected_base)
    assert d.candidate_value == pytest.approx(changes[key])
    assert d.delta == pytest.approx(changes[key] - expected_base)
    assert d.tolerance == DEFAULT_TOLERANCES[metric]
    assert report.summary == f"FAIL: 5 metric(s) compared, 1 regression(s): {metric}."


def test_status_pass_to_fail_is_regression() -> None:
    report = diff_against_keeper(_keeper_baseline(), _candidate(passed=False))
    d = _drift(report, "status")
    assert d.regressed is True
    assert d.baseline_value is True and d.candidate_value is False
    assert d.delta == -1.0 and d.tolerance is None
    assert report.passed is False


def test_status_fail_to_pass_is_not_regression() -> None:
    base = _keeper_baseline()
    base["passed"] = False
    report = diff_against_keeper(base, _candidate(passed=True))
    d = _drift(report, "status")
    assert d.regressed is False and d.delta == 1.0
    assert report.passed is True


def test_status_strings_are_understood() -> None:
    base = {"shot_id": "s", "status": "passed"}
    cand = {"shot_id": "s", "status": "failed"}
    report = diff_against_keeper(base, cand)
    assert _drift(report, "status").regressed is True
    assert report.passed is False


def test_nested_clip_passed_used_when_no_overall_status() -> None:
    base = {"clip": {"duration_s": 2.0, "passed": True}}
    cand = {"clip": {"duration_s": 2.0, "passed": False}}
    report = diff_against_keeper(base, cand)
    assert _drift(report, "status").regressed is True


def test_multiple_regressions_listed_in_fixed_order() -> None:
    cand = _candidate(mean_luma=130.0, loudness_lufs=-5.0, passed=False)
    report = diff_against_keeper(_keeper_baseline(), cand)
    assert report.summary == "FAIL: 5 metric(s) compared, 3 regression(s): luma, loudness, status."


def test_shot_id_mismatch_fails() -> None:
    report = diff_against_keeper(_keeper_baseline(), _candidate(shot_id="shot_002"))
    assert report.passed is False
    assert "shot_id mismatch" in report.summary
    assert report.shot_id == "shot_001"


# ---------------------------------------------------------- custom tolerances


def test_custom_tolerance_allows_larger_drift() -> None:
    cand = _candidate(mean_luma=110.0)
    assert diff_against_keeper(_keeper_baseline(), cand).passed is False
    report = diff_against_keeper(_keeper_baseline(), cand, tolerances={"luma": 10.0})
    assert report.passed is True
    assert _drift(report, "luma").tolerance == 10.0


def test_custom_tolerance_can_tighten() -> None:
    cand = _candidate(duration_s=4.05)
    assert diff_against_keeper(_keeper_baseline(), cand).passed is True
    report = diff_against_keeper(_keeper_baseline(), cand, tolerances={"duration": 0.01})
    assert _drift(report, "duration").regressed is True


def test_custom_tolerance_accepts_alias_key() -> None:
    cand = _candidate(loudness_lufs=-14.0)
    report = diff_against_keeper(_keeper_baseline(), cand, tolerances={"lufs": 3.0})
    assert report.passed is True


def test_zero_tolerance_flags_any_change() -> None:
    cand = _candidate(palette_distance=0.100001)
    report = diff_against_keeper(_keeper_baseline(), cand, tolerances={"palette": 0})
    assert _drift(report, "palette").regressed is True


@pytest.mark.parametrize(
    "bad",
    [{"luma": -1.0}, {"luma": float("nan")}, {"luma": "1"}, {"luma": True}, {"unknown": 1.0}],
)
def test_invalid_tolerances_raise(bad: dict) -> None:
    with pytest.raises(RegressionDiffError):
        diff_against_keeper(_keeper_baseline(), _candidate(), tolerances=bad)


def test_tolerances_must_be_mapping() -> None:
    with pytest.raises(RegressionDiffError):
        diff_against_keeper(_keeper_baseline(), _candidate(), tolerances=cast(Any, [1.0]))


# ---------------------------------------------------- missing optional metrics


def test_missing_optional_metrics_are_skipped() -> None:
    base = {"shot_id": "shot_001", "clip": {"duration_s": 4.0}}
    cand = {"shot_id": "shot_001", "clip": {"duration_s": 4.02, "mean_luma": 90.0}}
    report = diff_against_keeper(base, cand)
    assert [d.metric for d in report.drifts] == ["duration"]
    assert report.passed is True


def test_no_comparable_metrics_passes_with_empty_drifts() -> None:
    report = diff_against_keeper({"shot_id": "shot_001"}, {"shot_id": "shot_001"})
    assert report.drifts == []
    assert report.passed is True
    assert report.summary == "PASS: 0 metric(s) compared, 0 regression(s)."


def test_null_metric_values_are_skipped() -> None:
    base = {"mean_luma": None, "duration_s": 1.0}
    cand = {"mean_luma": 50.0, "duration_s": 1.0}
    report = diff_against_keeper(base, cand)
    assert [d.metric for d in report.drifts] == ["duration"]


def test_keeper_handoff_without_metrics() -> None:
    handoff = {
        "shot_id": "shot_001",
        "output_path": "keepers/shot_001_abc.mp4",
        "sha256": "a" * 64,
        "leo_quote": "use this",
        "timestamp_utc": "2026-01-01T00:00:00Z",
        "target_gate": "Lore Protection Agent -> Lore Verifier",
    }
    report = diff_against_keeper(handoff, dict(handoff))
    assert report.shot_id == "shot_001"
    assert report.passed is True and report.drifts == []


def test_qa_command_output_shape() -> None:
    base = {
        "command": "qa",
        "passed": True,
        "clip": {"path": "keepers/a.mp4", "duration_s": 3.0, "black_frame_ratio": 0.0, "passed": True},
        "audio": {"audio_path": "keepers/a.wav", "duration_s": 3.0, "rms_dbfs": -18.0, "passed": True},
    }
    cand = copy.deepcopy(base)
    cand["clip"]["duration_s"] = 3.5
    cand["passed"] = False
    cand["clip"]["passed"] = False
    report = diff_against_keeper(base, cand)
    assert [d.metric for d in report.drifts] == ["duration", "status"]
    assert report.passed is False


def test_nested_metrics_container_and_aliases() -> None:
    base = {"metrics": {"luminance": 0.5, "lufs": -14.0, "chroma": 0.2}}
    cand = {"metrics": {"luminance": 0.5, "lufs": -14.5, "chroma": 0.21}}
    report = diff_against_keeper(base, cand)
    assert [d.metric for d in report.drifts] == ["luma", "loudness", "palette"]
    assert report.passed is True


def test_palette_vectors_use_euclidean_distance() -> None:
    base = {"palette": [0.1, 0.2, 0.3]}
    cand = {"palette": [0.1, 0.2, 0.4]}
    report = diff_against_keeper(base, cand)
    d = _drift(report, "palette")
    assert d.delta == pytest.approx(0.1)
    assert d.regressed is True
    assert d.baseline_value == [0.1, 0.2, 0.3]


def test_palette_vector_length_mismatch_raises() -> None:
    with pytest.raises(RegressionDiffError):
        diff_against_keeper({"palette": [0.1, 0.2]}, {"palette": [0.1, 0.2, 0.3]})


@pytest.mark.parametrize("bad", ["loud", float("inf"), [True]])
def test_non_numeric_metric_raises(bad: object) -> None:
    with pytest.raises(RegressionDiffError):
        diff_against_keeper({"loudness_lufs": -14.0}, {"loudness_lufs": bad})


@pytest.mark.parametrize("bad", [[], "x", None, 3])
def test_non_dict_inputs_raise(bad: object) -> None:
    with pytest.raises(RegressionDiffError):
        diff_against_keeper(cast(Any, bad), {})
    with pytest.raises(RegressionDiffError):
        diff_against_keeper({}, cast(Any, bad))


# ---------------------------------------------------------------- file inputs


def test_diff_receipt_files(tmp_path: Path) -> None:
    b = tmp_path / "baseline.json"
    c = tmp_path / "candidate.json"
    b.write_text(json.dumps(_keeper_baseline()), encoding="utf-8")
    c.write_text(json.dumps(_candidate(duration_s=5.0)), encoding="utf-8")
    report = diff_receipt_files(str(b), c)
    assert report.passed is False
    assert _drift(report, "duration").regressed is True
    assert report.to_dict() == diff_against_keeper(_keeper_baseline(), _candidate(duration_s=5.0)).to_dict()


def test_diff_receipt_files_custom_tolerances(tmp_path: Path) -> None:
    b = tmp_path / "b.json"
    c = tmp_path / "c.json"
    b.write_text(json.dumps(_keeper_baseline()), encoding="utf-8")
    c.write_text(json.dumps(_candidate(duration_s=5.0)), encoding="utf-8")
    assert diff_receipt_files(b, c, tolerances={"duration": 2.0}).passed is True


def test_diff_receipt_files_missing_file(tmp_path: Path) -> None:
    b = tmp_path / "b.json"
    b.write_text("{}", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        diff_receipt_files(b, tmp_path / "nope.json")


def test_diff_receipt_files_invalid_json(tmp_path: Path) -> None:
    b = tmp_path / "b.json"
    c = tmp_path / "c.json"
    b.write_text("{not json", encoding="utf-8")
    c.write_text("{}", encoding="utf-8")
    with pytest.raises(RegressionDiffError):
        diff_receipt_files(b, c)


def test_diff_receipt_files_non_object(tmp_path: Path) -> None:
    b = tmp_path / "b.json"
    c = tmp_path / "c.json"
    b.write_text("{}", encoding="utf-8")
    c.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(RegressionDiffError):
        diff_receipt_files(b, c)


# ------------------------------------------------ Markdown / JSON determinism


def test_to_dict_key_order_and_json_roundtrip() -> None:
    report = diff_against_keeper(_keeper_baseline(), _candidate(mean_luma=120.0))
    data = report.to_dict()
    assert list(data) == ["shot_id", "passed", "drifts", "summary"]
    assert list(data["drifts"][0]) == [
        "metric", "baseline_value", "candidate_value", "delta", "tolerance", "regressed",
    ]
    assert json.loads(report.to_json()) == data


def test_json_and_markdown_are_deterministic() -> None:
    cand = _candidate(mean_luma=120.0, duration_s=4.5)
    first = diff_against_keeper(_keeper_baseline(), cand)
    second = diff_against_keeper(copy.deepcopy(_keeper_baseline()), copy.deepcopy(cand))
    assert first.to_json() == second.to_json()
    assert first.to_markdown() == second.to_markdown()
    assert first.to_json().endswith("\n")
    assert first.to_markdown().endswith("\n")


def test_markdown_contents() -> None:
    md = diff_against_keeper(_keeper_baseline(), _candidate(mean_luma=120.0)).to_markdown()
    lines = md.splitlines()
    assert lines[0] == "# Regression diff: shot_001"
    assert "Result: FAIL" in lines
    assert "| metric | baseline | candidate | delta | tolerance | regressed |" in lines
    assert "| luma | 100.000000 | 120.000000 | 20.000000 | 2.000000 | yes |" in lines
    assert "| status | pass | pass | 0.000000 | - | no |" in lines
    assert lines[-1] == "Summary: FAIL: 5 metric(s) compared, 1 regression(s): luma."


def test_markdown_empty_report() -> None:
    md = diff_against_keeper({}, {}).to_markdown()
    assert "# Regression diff: (unknown shot)" in md
    assert "| - | - | - | - | - | - |" in md


def test_floats_are_rounded_to_six_decimals() -> None:
    report = diff_against_keeper({"duration_s": 0.1}, {"duration_s": 0.2})
    d = _drift(report, "duration")
    assert d.delta == 0.1
    assert "0.100000" in report.to_markdown()


def test_reports_never_contain_workspace_absolute_paths() -> None:
    base = {"shot_id": "/workspace/animepipe-v0/keepers/shot_001", "status": "/workspace/x/passed"}
    cand = {"shot_id": "/workspace/animepipe-v0/runs/shot_002", "status": "passed",
            "output_path": "/workspace/animepipe-v0/runs/a.mp4"}
    report = diff_against_keeper(base, cand)
    blob = report.to_json() + report.to_markdown() + report.summary + report.shot_id
    assert "/workspace" not in blob
    assert "shot_001" in report.shot_id


def test_module_exports() -> None:
    import animepipe.qa.regression_diff as mod

    for name in mod.__all__:
        assert hasattr(mod, name)
    assert issubclass(RegressionDiffError, ValueError)
