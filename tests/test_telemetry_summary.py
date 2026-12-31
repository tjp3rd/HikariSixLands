"""Tests for animepipe.ops.telemetry_summary (Wave 5 local telemetry digest)."""

from __future__ import annotations

import ast
import hashlib
import hmac
import json
import re
from pathlib import Path

import pytest

from animepipe.adapter.event_bus import emit_stage_event
from animepipe.ops import telemetry_summary as ts
from animepipe.ops.cost_ledger import build_cost_ledger
from animepipe.ops.run_report import build_run_report
from animepipe.ops.telemetry_summary import (
    ProductionMetrics,
    WeeklyDigest,
    aggregate_run_reports,
    render_digest_markdown,
)
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "animepipe" / "ops" / "telemetry_summary.py"
# Built from pieces so this file holds no host-path or retired-term literal.
HOST_PREFIXES = ("/" + "workspace" + "/", "/" + "home" + "/" + "box" + "/")
RETIRED = ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest")
ABS_RE = re.compile(r"(?<![\w./\\-])(?:[A-Za-z]:[\\/]|/)[^\s'\"()\[\]<>,;|]*")


def _write(path: Path, doc: object) -> Path:
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _stage(shot: str, stage: str, passed: bool = True, cache: str = "hit", dur: float = 1.0, cost: float = 0.0):
    return {
        "shot_id": shot,
        "stage": stage,
        "passed": passed,
        "cache": cache,
        "duration_s": dur,
        "cost_usd": cost,
    }


def _report(stages: list[dict], fallbacks: int = 0) -> dict:
    hits = sum(1 for s in stages if s["cache"] == "hit")
    misses = sum(1 for s in stages if s["cache"] == "miss")
    return {
        "total_stages": len(stages),
        "passed_stages": sum(1 for s in stages if s["passed"]),
        "failed_stages": sum(1 for s in stages if not s["passed"]),
        "cache_hits": hits,
        "cache_misses": misses,
        "cache_unknown": len(stages) - hits - misses,
        "total_duration_s": sum(s["duration_s"] for s in stages),
        "total_spend_usd": sum(s["cost_usd"] for s in stages),
        "fallback_triggers": [{} for _ in range(fallbacks)],
        "stages": stages,
    }


def _envelope(seq: int, event_type: str, stage: str, shot: str | None, secret: bytes = b"k") -> dict:
    event = {
        "seq": seq,
        "event_type": event_type,
        "stage": stage,
        "shot_id": shot,
        "sequence_id": None,
        "payload": {},
    }
    body = json.dumps(event, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "format": "animepipe.event_envelope",
        "version": 1,
        "algorithm": "hmac-sha256",
        "event": event,
        "signature": hmac.new(secret, body, hashlib.sha256).hexdigest(),
    }


def test_exports_are_exact() -> None:
    assert ts.__all__ == [
        "ProductionMetrics",
        "WeeklyDigest",
        "aggregate_run_reports",
        "render_digest_markdown",
    ]
    for name in ts.__all__:
        assert hasattr(ts, name)


def test_empty_input_yields_zero_digest() -> None:
    digest = aggregate_run_reports([])
    assert isinstance(digest, WeeklyDigest)
    assert isinstance(digest.metrics, ProductionMetrics)
    m = digest.metrics
    assert m.report_count == 0
    assert m.total_shots == 0
    assert m.shot_pass_rate == 0.0
    assert m.cache_hit_rate == 0.0
    assert m.zero_spend is True
    md = render_digest_markdown(digest)
    assert md.startswith("# Weekly Production Digest\n")
    assert "None." in md
    assert "Event log not provided." in md
    assert md.endswith("\n")


def test_real_run_report_from_smoke_run(tmp_path: Path, smoke_run: Path) -> None:
    raw_report = build_run_report(smoke_run)
    report = _write(tmp_path / "run_report.json", raw_report)
    digest = aggregate_run_reports([report])
    m = digest.metrics
    assert m.report_count == 1
    assert m.total_shots == 3  # dailies rollup is not a shot
    assert m.passed_shots == 3
    assert m.total_stages == 7
    assert m.passed_stages == 7
    assert m.cache_hits == 6
    assert m.cache_unknown == 1
    assert m.cache_hit_rate == 1.0
    stage_duration_sum = sum(float(stage["duration_s"]) for stage in raw_report["stage_durations"])
    assert m.total_duration_s >= 0.0
    assert m.total_duration_s == pytest.approx(stage_duration_sum)
    assert m.total_spend_usd == 0.0
    assert digest.reports[0]["report"] == "run_report.json"


def test_real_ledger_and_event_log(tmp_path: Path, smoke_run: Path) -> None:
    report = _write(tmp_path / "r.json", build_run_report(smoke_run))
    ledger = tmp_path / "ledger.json"
    ledger.write_text(build_cost_ledger(smoke_run).to_json(), encoding="utf-8")
    events = tmp_path / "events.jsonl"
    emit_stage_event(events, "secret", "post", "passed", shot_id="syn_shot_01_dialogue")
    emit_stage_event(events, "secret", "post", "failed", shot_id="syn_shot_02_bridge")
    digest = aggregate_run_reports([report], ledger_path=ledger, event_log_path=events)
    m = digest.metrics
    assert m.ledger_present is True
    assert m.ledger_entries == 7
    assert m.ledger_actual_usd == 0.0
    assert m.zero_spend is True
    assert digest.ledger is not None
    assert digest.ledger["passed_budget_gate"] is True
    assert m.event_log_present is True
    assert m.event_count == 2
    assert digest.events is not None
    assert digest.events["signed_events"] == 2
    assert digest.events["failed_events"] == 1
    assert digest.events["distinct_shots"] == 2
    assert digest.events["by_event_type"] == {"stage.failed": 1, "stage.passed": 1}


def test_shot_and_stage_pass_fail_rates(tmp_path: Path) -> None:
    stages = [
        _stage("a", "puppet_2d"),
        _stage("a", "post"),
        _stage("b", "skinning"),
        _stage("b", "post", passed=False, cache="miss"),
        _stage("reel", "dailies", cache="unknown"),
    ]
    p = _write(tmp_path / "one.json", _report(stages, fallbacks=2))
    m = aggregate_run_reports([p]).metrics
    assert (m.total_shots, m.passed_shots, m.failed_shots) == (2, 1, 1)
    assert m.shot_pass_rate == 0.5
    assert m.shot_fail_rate == 0.5
    assert (m.total_stages, m.passed_stages, m.failed_stages) == (5, 4, 1)
    assert m.stage_pass_rate == 0.8
    assert m.stage_fail_rate == 0.2
    assert (m.cache_hits, m.cache_misses, m.cache_unknown) == (3, 1, 1)
    assert m.cache_hit_rate == 0.75
    assert m.fallback_triggers == 2


def test_multiple_reports_aggregate_and_are_order_independent(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.json", _report([_stage("a", "post", dur=2.5)]))
    b = _write(tmp_path / "b.json", _report([_stage("b", "post", passed=False, cache="miss", dur=1.25)]))
    d1 = aggregate_run_reports([a, b])
    d2 = aggregate_run_reports([b, a])
    assert d1.to_json() == d2.to_json()
    assert render_digest_markdown(d1) == render_digest_markdown(d2)
    m = d1.metrics
    assert m.report_count == 2
    assert m.total_shots == 2
    assert m.passed_shots == 1
    assert m.total_duration_s == 3.75
    assert [r["report"] for r in d1.reports] == ["a.json", "b.json"]


def test_duplicate_report_paths_counted_once(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.json", _report([_stage("a", "post")]))
    digest = aggregate_run_reports([a, str(a), tmp_path / "." / "a.json"])
    assert digest.metrics.report_count == 1
    assert digest.duplicate_reports == ("a.json", "a.json")
    assert "Duplicate report paths counted once: a.json, a.json" in render_digest_markdown(digest)


def test_single_path_and_report_list_file(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.json", _report([_stage("a", "post")]))
    assert aggregate_run_reports(a).metrics.total_shots == 1
    many = _write(tmp_path / "many.json", [_report([_stage("x", "post")]), _report([_stage("y", "post")])])
    digest = aggregate_run_reports([many])
    assert digest.metrics.report_count == 2
    assert [r["report"] for r in digest.reports] == ["many.json#1", "many.json#2"]


def test_report_without_summary_fields_falls_back_to_stages(tmp_path: Path) -> None:
    stages = [_stage("a", "post", cache="hit", dur=2.0, cost=0.5), _stage("a", "render", cache="miss", dur=3.0)]
    p = _write(tmp_path / "bare.json", {"stages": stages})
    m = aggregate_run_reports([p]).metrics
    assert m.total_stages == 2
    assert m.cache_hits == 1 and m.cache_misses == 1
    assert m.total_duration_s == 5.0
    assert m.report_spend_usd == 0.5
    assert m.zero_spend is False


def test_ledger_jsonl_entries(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    rows = [
        {"provider": "local", "estimated_usd": 0.0, "actual_usd": 0.0},
        {"provider": "mock", "estimated_usd": 0.25, "actual_usd": 0.5},
    ]
    ledger.write_text("\n".join(json.dumps(r) for r in rows) + "\n\n", encoding="utf-8")
    digest = aggregate_run_reports([], ledger_path=ledger)
    assert digest.ledger is not None
    assert digest.ledger["format"] == "jsonl"
    assert digest.ledger["entry_count"] == 2
    assert digest.ledger["paid_entries"] == 1
    assert digest.metrics.ledger_estimated_usd == 0.25
    assert digest.metrics.total_spend_usd == 0.5
    assert digest.metrics.zero_spend is False
    md = render_digest_markdown(digest)
    assert "paid spend recorded" in md
    assert "| mock | 1 | 0.5000 |" in md


def test_ledger_json_array_and_empty_ledger(tmp_path: Path) -> None:
    arr = _write(tmp_path / "arr.json", [{"cost_usd": 0.0}, {"cost_usd": 0.0}])
    d = aggregate_run_reports([], ledger_path=arr)
    assert d.metrics.ledger_entries == 2
    assert d.metrics.zero_spend is True
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert aggregate_run_reports([], ledger_path=empty).metrics.ledger_entries == 0


def test_ledger_overrides_report_spend(tmp_path: Path) -> None:
    r = _write(tmp_path / "r.json", _report([_stage("a", "post", cost=9.0)]))
    ledger = _write(tmp_path / "l.json", {"total_estimated_usd": 0.0, "total_actual_usd": 0.0, "entries": []})
    m = aggregate_run_reports([r], ledger_path=ledger).metrics
    assert m.report_spend_usd == 9.0
    assert m.total_spend_usd == 0.0
    assert m.zero_spend is True


def test_bare_event_lines_and_invalid_rows(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    lines = [
        json.dumps({"seq": 0, "event_type": "stage.started", "stage": "post", "shot_id": "a"}),
        json.dumps(_envelope(1, "stage.error", "render", None)),
        json.dumps({"unrelated": True}),
        json.dumps([1, 2]),
    ]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    d = aggregate_run_reports([], event_log_path=log)
    assert d.events is not None
    assert d.events["event_count"] == 2
    assert d.events["invalid_lines"] == 2
    assert d.events["signed_events"] == 1
    assert d.events["failed_events"] == 1
    md = render_digest_markdown(d)
    assert "| stage.started | 1 |" in md
    assert "| render | 1 |" in md


def test_absolute_paths_never_appear_in_output(tmp_path: Path) -> None:
    host = "/" + "srv" + "/runs/secret_dir"
    stages = [_stage("a", "post")]
    rep = _report(stages)
    r = _write(tmp_path / "abs_report.json", rep)
    ledger = _write(
        tmp_path / "ledger.json",
        {
            "total_actual_usd": 0.0,
            "entries": [{"provider": host + "/prov", "actual_usd": 0.0}],
            "violations": ["missing file " + host + "/x.json", "drive C:\\temp\\y.json"],
            "passed_budget_gate": False,
        },
    )
    log = tmp_path / "ev.jsonl"
    log.write_text(json.dumps(_envelope(0, "stage." + host, host, "a")) + "\n", encoding="utf-8")
    d = aggregate_run_reports([r.resolve()], ledger_path=ledger.resolve(), event_log_path=log.resolve())
    blob = d.to_json()
    md = render_digest_markdown(d)
    for text in (blob, md):
        assert str(tmp_path) not in text
        assert host not in text
        assert "C:\\" not in text
        assert ABS_RE.search(text) is None, text
    assert "<external>" in blob
    assert "Budget gate: FAIL" in md
    assert "abs_report.json" in md


def test_render_accepts_dict_form_and_rejects_other_types(tmp_path: Path) -> None:
    r = _write(tmp_path / "r.json", _report([_stage("a", "post")]))
    d = aggregate_run_reports([r])
    assert render_digest_markdown(d.to_dict()) == render_digest_markdown(d)
    with pytest.raises(TypeError):
        render_digest_markdown(["not", "a", "digest"])
    assert "| Reports | 0 |" in render_digest_markdown({})


def test_missing_and_invalid_inputs_raise_portable_errors(tmp_path: Path) -> None:
    missing = tmp_path / "nope.json"
    with pytest.raises(FileNotFoundError) as exc:
        aggregate_run_reports([missing])
    assert str(tmp_path) not in str(exc.value)
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ts.TelemetryInputError):
        aggregate_run_reports([bad])
    arr = _write(tmp_path / "arr.json", [1, 2])
    with pytest.raises(ValueError):
        aggregate_run_reports([arr])
    with pytest.raises(FileNotFoundError):
        aggregate_run_reports([], ledger_path=missing)
    with pytest.raises(FileNotFoundError):
        aggregate_run_reports([], event_log_path=missing)
    bad_ledger = tmp_path / "bad_ledger.jsonl"
    bad_ledger.write_text('{"a": 1}\n{oops\n', encoding="utf-8")
    with pytest.raises(ts.TelemetryInputError):
        aggregate_run_reports([], ledger_path=bad_ledger)
    scalar = _write(tmp_path / "scalar.json", 5)
    with pytest.raises(ts.TelemetryInputError):
        aggregate_run_reports([], ledger_path=scalar)
    with pytest.raises(TypeError):
        aggregate_run_reports([object()])
    with pytest.raises(TypeError):
        aggregate_run_reports(42)
    with pytest.raises(TypeError):
        aggregate_run_reports([], ledger_path=5)
    with pytest.raises(TypeError):
        aggregate_run_reports([], event_log_path=5)


def test_markdown_escapes_table_pipes(tmp_path: Path) -> None:
    r = _write(tmp_path / "pi|pe.json", _report([_stage("a", "post")]))
    md = render_digest_markdown(aggregate_run_reports([r]))
    assert "pi\\|pe.json" in md


def test_module_is_offline_and_clean() -> None:
    source = MODULE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    banned = {"socket", "urllib", "http", "requests", "httpx", "aiohttp", "subprocess", "ssl"}
    assert not imported & banned
    for prefix in HOST_PREFIXES:
        assert prefix not in source
    low = source.lower()
    for term in RETIRED:
        assert term not in low
    assert re.search(r"\b" + "IG" + "S" + r"\b", source) is None
    assert not contains_private_term(source)
    assert not contains_private_term(Path(__file__).read_text(encoding="utf-8"))
    assert 'encoding="utf-8"' in source
