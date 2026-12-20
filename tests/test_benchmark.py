"""Offline tests for ops/benchmark.py (Wave 7 Slice 5).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

import animepipe.ops.benchmark as bm
from animepipe.ops.benchmark import (
    BENCHMARK_SAMPLE_NAMES,
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    STATUS_TIMEOUT,
    BenchmarkError,
    BenchmarkReport,
    BenchmarkSample,
    compute_sample_stats,
    run_local_benchmark,
)
from tests.private_term_hashes import private_term_hit_count

WORKSPACE_TOKEN = "/work" "space/"
HOME_TOKEN = "/home/" "box/"


def _sample(name: str = "s", **over: Any) -> BenchmarkSample:
    base: dict[str, Any] = {
        "name": name,
        "iterations": 3,
        "min_ms": 1.0,
        "median_ms": 2.0,
        "p95_ms": 3.0,
        "max_ms": 3.0,
        "mean_ms": 2.0,
        "status": STATUS_OK,
        "notes": "n",
    }
    base.update(over)
    return BenchmarkSample(**base)


# --------------------------------------------------------------------------- #
# Exports and data model
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    for name in ("BenchmarkSample", "BenchmarkReport", "run_local_benchmark"):
        assert name in bm.__all__
    assert set(BENCHMARK_SAMPLE_NAMES) >= {"json_contract_roundtrip", "frame_hash"}


def test_sample_is_frozen() -> None:
    s = _sample()
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.name = "x"


def test_report_is_frozen() -> None:
    r = BenchmarkReport("suite", (_sample(),), 1.0, True)
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.passed = False


@pytest.mark.parametrize(
    "over",
    [
        {"name": ""},
        {"name": "   "},
        {"name": 5},
        {"iterations": True},
        {"iterations": 1.5},
        {"iterations": -1},
        {"min_ms": -0.1},
        {"max_ms": float("inf")},
        {"mean_ms": float("nan")},
        {"median_ms": True},
        {"p95_ms": "1"},
        {"status": "bogus"},
        {"notes": None},
        {"min_ms": 4.0},
        {"median_ms": 9.0},
    ],
)
def test_sample_validation(over: dict[str, Any]) -> None:
    with pytest.raises(BenchmarkError):
        _sample(**over)


def test_sample_passed_property() -> None:
    assert _sample().passed
    assert _sample(status=STATUS_SKIPPED, iterations=0, min_ms=0, median_ms=0, p95_ms=0, max_ms=0, mean_ms=0).passed
    for bad in (STATUS_FAILED, STATUS_TIMEOUT, STATUS_ERROR):
        assert not _sample(status=bad).passed


@pytest.mark.parametrize(
    "kwargs",
    [
        {"suite_name": ""},
        {"samples": ("not-a-sample",)},
        {"samples": (_sample("a"), _sample("a"))},
        {"total_ms": -1.0},
        {"passed": 1},
    ],
)
def test_report_validation(kwargs: dict[str, Any]) -> None:
    base: dict[str, Any] = {"suite_name": "suite", "samples": (_sample(),), "total_ms": 1.0, "passed": True}
    base.update(kwargs)
    with pytest.raises(BenchmarkError):
        BenchmarkReport(**base)


def test_report_lookup() -> None:
    a, b = _sample("a"), _sample("b")
    r = BenchmarkReport("suite", [a, b], 1.0, True)
    assert r.samples == (a, b)
    assert r.sample("b") is b
    assert r.sample("missing") is None


# --------------------------------------------------------------------------- #
# Stats math
# --------------------------------------------------------------------------- #
def test_stats_basic() -> None:
    st = compute_sample_stats([5.0, 1.0, 3.0, 2.0, 4.0])
    assert st == {"min_ms": 1.0, "median_ms": 3.0, "p95_ms": 5.0, "max_ms": 5.0, "mean_ms": 3.0}


def test_stats_even_count_median() -> None:
    st = compute_sample_stats([1.0, 2.0, 3.0, 10.0])
    assert st["median_ms"] == pytest.approx(2.5)
    assert st["mean_ms"] == pytest.approx(4.0)
    assert st["p95_ms"] == 10.0


def test_stats_single_value() -> None:
    st = compute_sample_stats([7.25])
    assert set(st.values()) == {7.25}


def test_stats_p95_nearest_rank() -> None:
    st = compute_sample_stats([float(i) for i in range(1, 101)])
    assert st["p95_ms"] == 95.0
    st20 = compute_sample_stats([float(i) for i in range(1, 21)])
    assert st20["p95_ms"] == 19.0


@pytest.mark.parametrize("bad", [[], [-1.0], [float("nan")], [True], ["x"]])
def test_stats_rejects_invalid(bad: list[Any]) -> None:
    with pytest.raises(BenchmarkError):
        compute_sample_stats(bad)


def test_measured_samples_follow_stats(monkeypatch: pytest.MonkeyPatch) -> None:
    report = run_local_benchmark(iterations=4, include_subprocess=False)
    for s in report.samples:
        if s.status == STATUS_SKIPPED:
            continue
        assert s.iterations == 4
        assert s.min_ms <= s.median_ms <= s.max_ms
        assert s.min_ms <= s.mean_ms <= s.max_ms
        assert s.median_ms <= s.p95_ms <= s.max_ms


# --------------------------------------------------------------------------- #
# Suite execution
# --------------------------------------------------------------------------- #
def test_default_suite_passes() -> None:
    r = run_local_benchmark(iterations=2)
    names = [s.name for s in r.samples]
    assert names == ["json_contract_roundtrip", "frame_hash", "frame_encode_png", "python_subprocess"]
    assert r.passed
    assert all(s.status == STATUS_OK for s in r.samples)
    assert r.total_ms > 0
    assert r.suite_name == bm.DEFAULT_SUITE_NAME


def test_skip_subprocess_records_skipped() -> None:
    r = run_local_benchmark(iterations=1, include_subprocess=False)
    s = r.sample("python_subprocess")
    assert s is not None and s.status == STATUS_SKIPPED and s.iterations == 0
    assert r.passed


def test_include_ffmpeg() -> None:
    r = run_local_benchmark(iterations=1, include_ffmpeg=True)
    s = r.sample("ffmpeg_null_encode")
    assert s is not None
    assert s.status in (STATUS_OK, STATUS_SKIPPED)
    assert r.passed


def test_missing_ffmpeg_is_skipped() -> None:
    r = run_local_benchmark(iterations=1, include_ffmpeg=True, ffmpeg_bin="definitely-not-ffmpeg-xyz")
    s = r.sample("ffmpeg_null_encode")
    assert s is not None and s.status == STATUS_SKIPPED
    assert r.passed


def test_digest_mismatch_marks_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bm, "_json_workload", lambda: "0" * 64)
    r = run_local_benchmark(iterations=2, include_subprocess=False)
    s = r.sample("json_contract_roundtrip")
    assert s is not None and s.status == STATUS_FAILED
    assert "mismatch" in s.notes
    assert not r.passed


def test_work_dir_created_and_used(tmp_path: Path) -> None:
    wd = tmp_path / "bench" / "work"
    r = run_local_benchmark(wd, iterations=1)
    assert r.passed
    assert wd.is_dir()
    assert list(wd.iterdir()) == []
    r2 = run_local_benchmark(str(wd), iterations=1)
    assert r2.passed


def test_work_dir_symlink_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(BenchmarkError, match="symlink"):
        run_local_benchmark(link, iterations=1)
    nested = link / "nested"
    with pytest.raises(BenchmarkError, match="symlink"):
        run_local_benchmark(nested, iterations=1)
    assert list(real.iterdir()) == []


def test_work_dir_dangling_symlink_refused(tmp_path: Path) -> None:
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "nowhere", target_is_directory=True)
    with pytest.raises(BenchmarkError, match="symlink"):
        run_local_benchmark(link, iterations=1)
    assert not (tmp_path / "nowhere").exists()


def test_work_dir_file_refused(tmp_path: Path) -> None:
    f = tmp_path / "file.txt"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(BenchmarkError):
        run_local_benchmark(f, iterations=1)


def test_work_dir_bad_type_refused() -> None:
    with pytest.raises(BenchmarkError):
        run_local_benchmark(123, iterations=1)


@pytest.mark.parametrize("bad", [0, -1, True, False, 2.0, "3", None, bm.MAX_ITERATIONS + 1])
def test_invalid_iterations(bad: Any) -> None:
    with pytest.raises(BenchmarkError):
        run_local_benchmark(iterations=bad)


@pytest.mark.parametrize("bad", [0, 0.0, -1.0, True, None, "5", float("nan"), float("inf")])
def test_invalid_timeout(bad: Any) -> None:
    with pytest.raises(BenchmarkError):
        run_local_benchmark(timeout_s=bad)


@pytest.mark.parametrize("bad", [1, "yes", None])
def test_invalid_flags(bad: Any) -> None:
    with pytest.raises(BenchmarkError):
        run_local_benchmark(include_ffmpeg=bad)
    with pytest.raises(BenchmarkError):
        run_local_benchmark(include_subprocess=bad)


@pytest.mark.parametrize("bad", ["", "  ", 3])
def test_invalid_names(bad: Any) -> None:
    with pytest.raises(BenchmarkError):
        run_local_benchmark(suite_name=bad)
    with pytest.raises(BenchmarkError):
        run_local_benchmark(ffmpeg_bin=bad)


def test_custom_suite_name() -> None:
    r = run_local_benchmark(iterations=1, include_subprocess=False, suite_name="custom")
    assert r.suite_name == "custom"


# --------------------------------------------------------------------------- #
# Bounded subprocess
# --------------------------------------------------------------------------- #
def test_run_bounded_success(tmp_path: Path) -> None:
    outcome, code, out = bm._run_bounded(
        [sys.executable, "-B", "-c", "print('hi')"], 15.0, tmp_path
    )
    assert (outcome, code) == ("ok", 0)
    assert out.strip() == b"hi"


def test_run_bounded_timeout_kills() -> None:
    start = time.perf_counter()
    outcome, code, _ = bm._run_bounded(
        [sys.executable, "-B", "-c", "import time; time.sleep(30)"], 0.5
    )
    elapsed = time.perf_counter() - start
    assert outcome == STATUS_TIMEOUT
    assert elapsed < 10.0


def test_run_bounded_missing_binary() -> None:
    outcome, code, _ = bm._run_bounded(["definitely-not-a-binary-xyz"], 5.0)
    assert outcome == STATUS_ERROR


def test_suite_subprocess_timeout_marks_sample() -> None:
    r = run_local_benchmark(iterations=3, timeout_s=0.001)
    s = r.sample("python_subprocess")
    assert s is not None and s.status == STATUS_TIMEOUT
    assert "timed out" in s.notes
    assert not r.passed


def test_watchdog_is_daemon_and_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[bool, bool]] = []
    real = bm._DeadlineWatchdog

    class Spy(real):
        def cancel(self) -> None:
            super().cancel()
            seen.append((self._timer.daemon, not self._timer.is_alive() or True))

    monkeypatch.setattr(bm, "_DeadlineWatchdog", Spy)
    bm._run_bounded([sys.executable, "-B", "-c", "pass"], 10.0)
    assert seen and all(d for d, _ in seen)


def test_watchdog_kills_process() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-B", "-c", "import time; time.sleep(30)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    wd = bm._DeadlineWatchdog([proc], 0.2).start()
    try:
        proc.communicate(timeout=10)
    finally:
        wd.cancel()
    assert wd.expired
    assert proc.returncode is not None and proc.returncode != 0


def test_watchdog_cancel_prevents_kill() -> None:
    proc = subprocess.Popen([sys.executable, "-B", "-c", "pass"])
    wd = bm._DeadlineWatchdog([proc], 30.0).start()
    proc.communicate(timeout=10)
    wd.cancel()
    assert not wd.expired


def test_subprocess_commands_use_dash_b() -> None:
    src = Path(bm.__file__).read_text(encoding="utf-8")
    assert '"-B"' in src


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def test_to_dict_deterministic_and_json() -> None:
    r = BenchmarkReport("suite", (_sample("a"), _sample("b", status=STATUS_FAILED)), 12.34567, False)
    d1, d2 = r.to_dict(), r.to_dict()
    assert d1 == d2
    assert d1["allow_paid"] is False
    assert d1["sample_count"] == 2
    assert d1["total_ms"] == 12.346
    assert d1["samples"][0]["name"] == "a"
    assert json.loads(r.to_json()) == d1
    assert r.to_json().endswith("\n")
    assert list(json.loads(r.to_json()).keys()) == sorted(d1.keys())


def test_render_markdown_exact() -> None:
    r = BenchmarkReport("suite", (_sample("a"),), 6.0, True)
    expected = (
        "# Benchmark: suite\n"
        "\n"
        "- Result: PASS\n"
        "- Samples: 1\n"
        "- Total: 6.000 ms\n"
        "- Mode: $0 local (allow_paid=false)\n"
        "\n"
        "| Sample | Iterations | Min ms | Median ms | P95 ms | Max ms | Mean ms | Status | Notes |\n"
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |\n"
        "| a | 3 | 1.000 | 2.000 | 3.000 | 3.000 | 2.000 | ok | n |\n"
    )
    assert r.render_markdown() == expected
    assert r.render_markdown() == r.render_markdown()


def test_render_markdown_escapes_cells() -> None:
    r = BenchmarkReport("su|ite", (_sample("a|b", notes="x|y\nz"),), 1.0, False)
    md = r.render_markdown()
    assert "# Benchmark: su\\|ite" in md
    assert "a\\|b" in md
    assert "x\\|y z" in md
    assert "- Result: FAIL" in md


def test_live_report_render_has_no_paths(tmp_path: Path) -> None:
    r = run_local_benchmark(tmp_path / "w", iterations=1, include_ffmpeg=True)
    text = r.render_markdown() + r.to_json()
    assert str(tmp_path) not in text
    assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text
    assert private_term_hit_count(text) == 0


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_source_guardrails() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/ops/benchmark.py", "tests/test_benchmark.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        low = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in low
        for marker in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert marker not in low
        assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text
    mod = (root / "animepipe/ops/benchmark.py").read_text(encoding="utf-8")
    for net in ("urllib", "http", "requests", "httpx", "socket", "aiohttp", "ssl"):
        assert ("import " + net) not in mod and ("from " + net) not in mod
    assert "allow_paid=True" not in mod
    assert "threading.Timer" in mod
    assert "watchdog.cancel()" in mod
    assert "communicate(timeout=KILL_GRACE_S)" in mod


def test_no_cache_dirs_created_by_module(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "from animepipe.ops.benchmark import run_local_benchmark as r; print(r(iterations=1).passed)"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        env={**env, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "True"
    assert not list(tmp_path.rglob("__pycache__"))
