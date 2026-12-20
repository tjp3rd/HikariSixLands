"""Unit tests for ops/profiler.py.

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

import animepipe.ops.profiler as profiler_module
from animepipe.ops.profiler import (
    DEFAULT_TOP_N,
    JSON_REPORT_NAME,
    MARKDOWN_REPORT_NAME,
    ProfileEntry,
    ShotTiming,
    StageStats,
    StageTimingReport,
    percentile_nearest_rank,
    profile_run_receipts,
    render_profile_markdown,
    write_profile_reports,
)

H = "a" * 64
HOST_PREFIX = "/" + "workspace" + "/"


def _receipt(shot_id: str, stage: str, ts: str = "2026-12-20T09:00:00Z", **extra: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "shot_id": shot_id,
        "stage": stage,
        "input_hash": H,
        "output_paths": [],
        "output_hashes": [],
        "stochastic": False,
        "passed": True,
        "errors": [],
        "cost_usd": 0.0,
        "timestamp_utc": ts,
    }
    doc.update(extra)
    return doc


def _write(path: Path, doc: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _stage_path(runs_dir: Path, shot_id: str, stage: str) -> Path:
    return runs_dir / "receipts" / shot_id / f"{stage}.receipt.json"


def _stage(report: StageTimingReport, name: str) -> StageStats:
    return next(s for s in report.stages if s.stage == name)


def _entry(report: StageTimingReport, shot_id: str, stage: str) -> ProfileEntry:
    return next(e for e in report.entries if e.shot_id == shot_id and e.stage == stage)


# ---------------------------------------------------------------------- #
# Percentiles
# ---------------------------------------------------------------------- #
def test_percentile_nearest_rank_basic() -> None:
    values = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert percentile_nearest_rank(values, 95) == 10
    assert percentile_nearest_rank(values, 50) == 5
    assert percentile_nearest_rank(values, 100) == 10
    assert percentile_nearest_rank([7.5], 95) == 7.5
    assert percentile_nearest_rank([3, 1, 2], 10) == 1


def test_percentile_nearest_rank_twenty_values() -> None:
    assert percentile_nearest_rank(list(range(1, 21)), 95) == 19


@pytest.mark.parametrize("bad", [0, -1, 101, True, "95"])
def test_percentile_rejects_invalid_percentile(bad: Any) -> None:
    with pytest.raises(ValueError):
        percentile_nearest_rank([1.0], bad)


def test_percentile_rejects_empty() -> None:
    with pytest.raises(ValueError):
        percentile_nearest_rank([], 95)


# ---------------------------------------------------------------------- #
# Empty and basic aggregation
# ---------------------------------------------------------------------- #
def test_empty_directory_gives_empty_report(tmp_path: Path) -> None:
    report = profile_run_receipts(tmp_path)
    assert isinstance(report, StageTimingReport)
    assert report.entries == []
    assert report.stages == []
    assert report.shots == []
    assert report.slowest_shots == []
    assert report.total_duration_s == 0.0
    assert report.cache_summary() == {"hits": 0, "misses": 0, "unknown": 0, "hit_ratio": 0.0}
    assert report.top_n == DEFAULT_TOP_N
    md = render_profile_markdown(report)
    assert md.count("None.") == 5


def test_recorded_durations_per_stage_stats() -> None:
    receipts = [
        _receipt("s1", "render", duration_s=1.0),
        _receipt("s2", "render", duration_s=2.0),
        _receipt("s3", "render", duration_s=3.0),
        _receipt("s4", "render", duration_s=10.0),
        _receipt("s1", "post", duration_s=4.0),
    ]
    report = profile_run_receipts(receipts)
    render = _stage(report, "render")
    assert render.count == 4
    assert render.timed_count == 4
    assert render.total_s == 16.0
    assert render.mean_s == 4.0
    assert render.median_s == 2.0
    assert render.p95_s == 10.0
    assert render.max_s == 10.0
    assert render.share_of_total == 0.8
    post = _stage(report, "post")
    assert post.total_s == 4.0
    assert post.share_of_total == 0.2
    assert report.total_duration_s == 20.0
    assert report.duration_sources() == {"recorded": 5, "receipt_timestamp_estimate": 0, "missing": 0}


def test_stage_order_is_canonical_pipeline_order() -> None:
    receipts = [
        _receipt("s1", "assemble", duration_s=1),
        _receipt("s1", "post", duration_s=1),
        _receipt("s1", "zzz_custom", duration_s=1),
        _receipt("s1", "skinning", duration_s=1),
    ]
    report = profile_run_receipts(receipts)
    assert [s.stage for s in report.stages] == ["skinning", "post", "assemble", "zzz_custom"]
    assert [(e.shot_id, e.stage) for e in report.entries] == [
        ("s1", "skinning"),
        ("s1", "post"),
        ("s1", "assemble"),
        ("s1", "zzz_custom"),
    ]


@pytest.mark.parametrize("key", ["duration_s", "elapsed_s", "duration_seconds", "elapsed_seconds"])
def test_duration_aliases(key: str) -> None:
    report = profile_run_receipts([_receipt("s1", "render", **{key: 2.25})])
    e = _entry(report, "s1", "render")
    assert e.duration_s == 2.25
    assert e.duration_source == "recorded"


@pytest.mark.parametrize("bad", [-1, "fast", True, float("nan"), float("inf")])
def test_invalid_recorded_duration_falls_back(bad: Any) -> None:
    report = profile_run_receipts([_receipt("s1", "render", duration_s=bad)])
    e = _entry(report, "s1", "render")
    assert e.duration_source == "receipt_timestamp_estimate"
    assert e.duration_s == 0.0


def test_missing_timestamp_and_duration_is_untimed() -> None:
    doc = _receipt("s1", "render")
    del doc["timestamp_utc"]
    report = profile_run_receipts([doc, _receipt("s2", "render", duration_s=3)])
    e = _entry(report, "s1", "render")
    assert e.duration_s is None
    assert e.duration_source == "missing"
    render = _stage(report, "render")
    assert render.count == 2
    assert render.timed_count == 1
    assert render.mean_s == 3.0
    assert report.duration_sources()["missing"] == 1


def test_passed_and_failed_counts() -> None:
    report = profile_run_receipts(
        [_receipt("s1", "render", duration_s=1), _receipt("s2", "render", duration_s=1, passed=False)]
    )
    render = _stage(report, "render")
    assert render.passed_count == 1
    assert render.failed_count == 1
    assert report.to_dict()["failed_count"] == 1
    shots = {s.shot_id: s for s in report.shots}
    assert shots["s1"].passed is True
    assert shots["s2"].passed is False


# ---------------------------------------------------------------------- #
# Timestamp estimates
# ---------------------------------------------------------------------- #
def test_timestamp_estimate_within_shot() -> None:
    receipts = [
        _receipt("s1", "render", "2026-12-20T09:00:00Z"),
        _receipt("s1", "post", "2026-12-20T09:00:07Z"),
        _receipt("s2", "render", "2026-12-20T09:00:02Z"),
        _receipt("s2", "post", "2026-12-20T09:00:05Z"),
    ]
    report = profile_run_receipts(receipts)
    assert _entry(report, "s1", "render").duration_s == 0.0
    assert _entry(report, "s1", "post").duration_s == 7.0
    assert _entry(report, "s2", "render").duration_s == 0.0
    assert _entry(report, "s2", "post").duration_s == 3.0
    assert all(e.duration_source == "receipt_timestamp_estimate" for e in report.entries)


def test_timestamp_without_zone_treated_as_utc() -> None:
    receipts = [
        _receipt("s1", "render", "2026-12-20T09:00:00"),
        _receipt("s1", "post", "2026-12-20T04:00:04-05:00"),
    ]
    report = profile_run_receipts(receipts)
    assert _entry(report, "s1", "post").duration_s == 4.0


# ---------------------------------------------------------------------- #
# Cache status
# ---------------------------------------------------------------------- #
def test_cache_hit_field_on_receipts() -> None:
    receipts = [
        _receipt("s1", "render", duration_s=1, cache_hit=True),
        _receipt("s2", "render", duration_s=1, cache_hit=False),
        _receipt("s3", "render", duration_s=1, cache_hit=True),
        _receipt("s4", "render", duration_s=1),
    ]
    report = profile_run_receipts(receipts)
    assert report.cache_summary() == {"hits": 2, "misses": 1, "unknown": 1, "hit_ratio": round(2 / 3, 6)}
    render = _stage(report, "render")
    assert (render.cache_hits, render.cache_misses, render.cache_unknown) == (2, 1, 1)
    assert render.cache_hit_ratio == round(2 / 3, 6)


def _run_log(shot_id: str, receipts: list[dict[str, Any]], cache: dict[str, bool]) -> dict[str, Any]:
    return {"command": "run", "shot_id": shot_id, "cache": cache, "receipts": receipts}


def test_cache_status_from_matching_run_log(tmp_path: Path) -> None:
    r1 = _receipt("s1", "render", "2026-12-20T09:00:00Z")
    r2 = _receipt("s1", "post", "2026-12-20T09:00:03Z")
    _write(_stage_path(tmp_path, "s1", "render"), r1)
    _write(_stage_path(tmp_path, "s1", "post"), r2)
    _write(tmp_path / "s1" / "run_log.json", _run_log("s1", [r1, r2], {"render": True, "post": False}))
    report = profile_run_receipts(tmp_path)
    assert _entry(report, "s1", "render").cache == "hit"
    assert _entry(report, "s1", "post").cache == "miss"
    assert _entry(report, "s1", "render").receipt == "receipts/s1/render.receipt.json"


def test_stale_run_log_is_ignored(tmp_path: Path) -> None:
    r1 = _receipt("s1", "render", "2026-12-20T09:00:00Z")
    stale = dict(r1, timestamp_utc="2026-12-19T09:00:00Z")
    _write(_stage_path(tmp_path, "s1", "render"), r1)
    _write(tmp_path / "run_log.json", _run_log("s1", [stale], {"render": True}))
    report = profile_run_receipts(tmp_path)
    assert _entry(report, "s1", "render").cache == "unknown"
    assert report.skipped == []


def test_run_log_in_memory_sequence() -> None:
    r1 = _receipt("s1", "render")
    report = profile_run_receipts([r1, _run_log("s1", [r1], {"render": True})])
    assert len(report.entries) == 1
    assert report.entries[0].cache == "hit"


def test_receipt_cache_hit_overrides_run_log() -> None:
    r1 = _receipt("s1", "render", cache_hit=False)
    report = profile_run_receipts([r1, _run_log("s1", [r1], {"render": True})])
    assert report.entries[0].cache == "miss"


# ---------------------------------------------------------------------- #
# Slowest shots and bottlenecks
# ---------------------------------------------------------------------- #
def test_slowest_shots_ranking_and_top_n() -> None:
    receipts = [
        _receipt("s1", "render", duration_s=1),
        _receipt("s1", "post", duration_s=1),
        _receipt("s2", "render", duration_s=5),
        _receipt("s3", "render", duration_s=2),
        _receipt("s3", "post", duration_s=3),
    ]
    report = profile_run_receipts(receipts, top_n=2)
    assert [s.shot_id for s in report.slowest_shots] == ["s2", "s3"]
    s3 = report.slowest_shots[1]
    assert isinstance(s3, ShotTiming)
    assert s3.total_s == 5.0
    assert s3.slowest_stage == "post"
    assert s3.slowest_stage_s == 3.0
    assert [d["rank"] for d in report.to_dict()["slowest_shots"]] == [1, 2]


def test_slowest_shots_tie_broken_by_shot_id() -> None:
    receipts = [_receipt("b", "render", duration_s=2), _receipt("a", "render", duration_s=2)]
    report = profile_run_receipts(receipts)
    assert [s.shot_id for s in report.slowest_shots] == ["a", "b"]


def test_bottlenecks() -> None:
    receipts = [
        _receipt("s1", "render", duration_s=6),
        _receipt("s2", "render", duration_s=1),
        _receipt("s1", "post", duration_s=2),
        _receipt("s2", "post", duration_s=0),
    ]
    report = profile_run_receipts(receipts, top_n=2)
    assert [s.stage for s in report.bottleneck_stages] == ["render", "post"]
    assert [(e.shot_id, e.stage) for e in report.bottleneck_entries] == [("s1", "render"), ("s1", "post")]
    data = report.to_dict()["bottlenecks"]
    assert data["stages"][0]["rank"] == 1
    assert data["receipts"][0]["duration_s"] == 6.0


@pytest.mark.parametrize("bad", [0, -3, True, 2.5, "5"])
def test_invalid_top_n(bad: Any) -> None:
    with pytest.raises(ValueError):
        profile_run_receipts([], top_n=bad)


# ---------------------------------------------------------------------- #
# Sources, duplicates, skipped
# ---------------------------------------------------------------------- #
def test_single_receipt_file(tmp_path: Path) -> None:
    p = _write(tmp_path / "render.receipt.json", _receipt("s1", "render", duration_s=1.5))
    report = profile_run_receipts(p)
    assert report.entries[0].receipt == "render.receipt.json"
    assert report.entries[0].duration_s == 1.5


def test_sequence_of_file_paths(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.receipt.json", _receipt("s1", "render", duration_s=1))
    b = _write(tmp_path / "b.receipt.json", _receipt("s1", "post", duration_s=2))
    report = profile_run_receipts([str(a), b])
    assert [e.receipt for e in report.entries] == ["a.receipt.json", "b.receipt.json"]


def test_missing_source_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        profile_run_receipts(tmp_path / "nope")
    with pytest.raises(FileNotFoundError):
        profile_run_receipts([tmp_path / "nope.receipt.json"])


def test_unsupported_source_type_raises() -> None:
    with pytest.raises(TypeError):
        profile_run_receipts(42)


def test_malformed_receipts_skipped(tmp_path: Path) -> None:
    _write(_stage_path(tmp_path, "s1", "render"), _receipt("s1", "render", duration_s=1))
    _write(tmp_path / "receipts" / "bad.receipt.json", "{not json")
    _write(tmp_path / "receipts" / "nokeys.receipt.json", {"foo": 1})
    _write(tmp_path / "notes.json", {"unrelated": True})
    report = profile_run_receipts(tmp_path)
    assert len(report.entries) == 1
    assert report.skipped == ["receipts/bad.receipt.json", "receipts/nokeys.receipt.json"]


def test_in_memory_invalid_items_skipped() -> None:
    report = profile_run_receipts([_receipt("s1", "render", duration_s=1), {"shot_id": 5}, ["text"]])
    assert len(report.entries) == 1
    assert report.skipped == ["item 1", "item 2"]


def test_duplicates_counted_once_first_wins_in_memory() -> None:
    report = profile_run_receipts(
        [_receipt("s1", "render", duration_s=1), _receipt("s1", "render", duration_s=9)]
    )
    assert len(report.entries) == 1
    assert report.entries[0].duration_s == 1.0


def test_nested_runs_receipts_precedence(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    _write(outer / "runs" / "receipts" / "s1" / "render.receipt.json", _receipt("s1", "render", duration_s=2))
    _write(outer / "copies" / "s1" / "render.receipt.json", _receipt("s1", "render", duration_s=50))
    _write(outer / "dailies" / "assemble.receipt.json", _receipt("reel", "assemble", duration_s=3))
    report = profile_run_receipts(outer)
    assert _entry(report, "s1", "render").duration_s == 2.0
    assert _entry(report, "s1", "render").receipt == "runs/receipts/s1/render.receipt.json"
    assert _entry(report, "reel", "assemble").receipt == "dailies/assemble.receipt.json"


def test_symlinks_skipped(tmp_path: Path) -> None:
    real = _write(tmp_path / "real" / "render.receipt.json", _receipt("s9", "render", duration_s=1))
    runs = tmp_path / "runs_dir"
    _write(_stage_path(runs, "s1", "render"), _receipt("s1", "render", duration_s=1))
    (runs / "receipts" / "link.receipt.json").symlink_to(real)
    report = profile_run_receipts(runs)
    assert [e.shot_id for e in report.entries] == ["s1"]


# ---------------------------------------------------------------------- #
# Determinism and path hygiene
# ---------------------------------------------------------------------- #
def test_deterministic_and_order_independent() -> None:
    receipts = [
        _receipt("s2", "post", "2026-12-20T09:00:05Z"),
        _receipt("s1", "render", duration_s=2, cache_hit=True),
        _receipt("s2", "render", "2026-12-20T09:00:01Z"),
    ]
    a = profile_run_receipts(receipts)
    b = profile_run_receipts(list(reversed(receipts)))
    assert a.to_json() == b.to_json()
    assert a.to_json() == profile_run_receipts(receipts).to_json()
    assert render_profile_markdown(a) == render_profile_markdown(b)


def test_no_host_paths_in_reports(tmp_path: Path) -> None:
    _write(_stage_path(tmp_path, "s1", "render"), _receipt("s1", "render", duration_s=1))
    _write(tmp_path / "receipts" / "broken.receipt.json", "oops")
    report = profile_run_receipts(tmp_path)
    blob = report.to_json() + render_profile_markdown(report)
    assert str(tmp_path) not in blob
    assert HOST_PREFIX not in blob
    assert all(not e.receipt.startswith("/") for e in report.entries)


def test_absolute_tokens_in_labels_sanitized() -> None:
    host = "/" + "tmp" + "/elsewhere/shot"
    report = profile_run_receipts([_receipt(host, "render", duration_s=1)])
    blob = report.to_json() + render_profile_markdown(report)
    assert "/elsewhere" not in blob
    assert "<external>" in blob


def test_markdown_escapes_pipes() -> None:
    report = profile_run_receipts([_receipt("s|1", "ren|der", duration_s=1)])
    md = render_profile_markdown(report, title="Custom | Title")
    assert "s\\|1" in md
    assert "ren\\|der" in md
    assert md.startswith("# Custom \\| Title")


def test_markdown_contents() -> None:
    report = profile_run_receipts(
        [_receipt("s1", "render", duration_s=2, cache_hit=True), _receipt("s2", "render", duration_s=1)]
    )
    md = render_profile_markdown(report)
    assert md.startswith("# Run Telemetry and Stage Timing Profile")
    assert "## Stage Timings" in md
    assert "## Slowest Shots (top 5)" in md
    assert "## Bottleneck Stages (top 5)" in md
    assert "## Slowest Receipts (top 5)" in md
    assert "- Cache hit ratio: 100.0%" in md
    assert report.to_markdown() == md


def test_write_profile_reports(tmp_path: Path) -> None:
    report = profile_run_receipts([_receipt("s1", "render", duration_s=2)])
    out = tmp_path / "out" / "nested"
    names = write_profile_reports(report, out)
    assert names == {"json": JSON_REPORT_NAME, "markdown": MARKDOWN_REPORT_NAME}
    assert (out / JSON_REPORT_NAME).read_text(encoding="utf-8") == report.to_json()
    assert (out / MARKDOWN_REPORT_NAME).read_text(encoding="utf-8") == render_profile_markdown(report)
    assert json.loads((out / JSON_REPORT_NAME).read_text(encoding="utf-8"))["receipt_count"] == 1
    assert sorted(p.name for p in out.iterdir()) == [JSON_REPORT_NAME, MARKDOWN_REPORT_NAME]
    write_profile_reports(report, out)
    assert (out / JSON_REPORT_NAME).read_text(encoding="utf-8") == report.to_json()


def test_agrees_with_run_report_estimates(tmp_path: Path) -> None:
    from animepipe.ops.run_report import build_run_report

    for shot, (t0, t1) in {"s1": (0, 4), "s2": (1, 6)}.items():
        _write(_stage_path(tmp_path, shot, "render"), _receipt(shot, "render", f"2026-12-20T09:00:0{t0}Z"))
        _write(_stage_path(tmp_path, shot, "post"), _receipt(shot, "post", f"2026-12-20T09:00:0{t1}Z"))
    report = profile_run_receipts(tmp_path)
    rr = build_run_report(tmp_path)
    expected = {(d["shot_id"], d["stage"]): d["duration_s"] for d in rr["stage_durations"]}
    assert {(e.shot_id, e.stage): e.duration_s for e in report.entries} == expected
    assert report.total_duration_s == rr["total_duration_s"]


# ---------------------------------------------------------------------- #
# Module hygiene
# ---------------------------------------------------------------------- #
def test_no_network_or_clock_imports() -> None:
    tree = ast.parse(Path(profiler_module.__file__).read_text(encoding="utf-8"))
    banned = {"socket", "urllib", "http", "requests", "httpx", "aiohttp", "time", "subprocess"}
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    assert not (found & banned)


def test_public_symbols_exported() -> None:
    for name in profiler_module.__all__:
        assert hasattr(profiler_module, name)
    assert "profile_run_receipts" in profiler_module.__all__
    assert "StageTimingReport" in profiler_module.__all__
    assert "render_profile_markdown" in profiler_module.__all__
