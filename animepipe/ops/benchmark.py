"""Deterministic, $0 local micro-benchmark for the animepipe core.

run_local_benchmark(work_dir=None, *, iterations=3, timeout_s=15.0,
include_ffmpeg=False) times a small fixed set of local workloads and returns a
BenchmarkReport of BenchmarkSample records:

- json_contract_roundtrip: canonical JSON serialisation, parsing and SHA-256
  hashing of a fixed synthetic contract document;
- frame_hash: building a synthetic RGB frame with NumPy and hashing it;
- frame_encode_png: encoding that synthetic frame as PNG with Pillow and
  hashing the bytes;
- python_subprocess: a bounded child Python interpreter (-B) that hashes a
  fixed payload, run with an explicit timeout plus a daemon threading.Timer
  watchdog;
- ffmpeg_null_encode (only when include_ffmpeg=True): a bounded FFmpeg run
  encoding a short synthetic test pattern to the null muxer, with the same
  timeout and watchdog discipline.

Timings use time.perf_counter and naturally vary between runs, but every
workload is fixed: each iteration must reproduce the expected SHA-256 digest
(or exit code 0), otherwise the sample is marked failed. The report layout,
its JSON form (sorted keys) and its Markdown rendering are deterministic for a
given set of samples. The module is offline (standard library, NumPy and
Pillow only, no network client), never spends money, writes only inside the
caller's work_dir when one is given, and records no absolute paths,
timestamps or host details.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "BENCHMARK_SAMPLE_NAMES",
    "DEFAULT_ITERATIONS",
    "DEFAULT_SUITE_NAME",
    "DEFAULT_TIMEOUT_S",
    "STATUS_ERROR",
    "STATUS_FAILED",
    "STATUS_OK",
    "STATUS_SKIPPED",
    "STATUS_TIMEOUT",
    "BenchmarkError",
    "BenchmarkReport",
    "BenchmarkSample",
    "compute_sample_stats",
    "run_local_benchmark",
]

DEFAULT_SUITE_NAME = "animepipe-local-benchmark"
DEFAULT_ITERATIONS = 3
DEFAULT_TIMEOUT_S = 15.0
MAX_ITERATIONS = 1000
KILL_GRACE_S = 5.0

STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_TIMEOUT = "timeout"
STATUS_ERROR = "error"
STATUS_SKIPPED = "skipped"
_STATUSES = frozenset({STATUS_OK, STATUS_FAILED, STATUS_TIMEOUT, STATUS_ERROR, STATUS_SKIPPED})
_PASSING_STATUSES = frozenset({STATUS_OK, STATUS_SKIPPED})

SAMPLE_JSON = "json_contract_roundtrip"
SAMPLE_FRAME_HASH = "frame_hash"
SAMPLE_FRAME_PNG = "frame_encode_png"
SAMPLE_SUBPROCESS = "python_subprocess"
SAMPLE_FFMPEG = "ffmpeg_null_encode"
BENCHMARK_SAMPLE_NAMES = (
    SAMPLE_JSON,
    SAMPLE_FRAME_HASH,
    SAMPLE_FRAME_PNG,
    SAMPLE_SUBPROCESS,
    SAMPLE_FFMPEG,
)

_FRAME_W = 160
_FRAME_H = 90
_JSON_ITEMS = 200
_ROUND_DIGITS = 3


class BenchmarkError(ValueError):
    """Raised when benchmark inputs or parameters are invalid."""


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
def _check_name(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BenchmarkError(f"{what} must be a non-empty string")
    return value


def _check_ms(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BenchmarkError(f"{what} must be a finite non-negative number")
    out = float(value)
    if not math.isfinite(out) or out < 0.0:
        raise BenchmarkError(f"{what} must be a finite non-negative number")
    return out


def _round_ms(value: float) -> float:
    return round(float(value), _ROUND_DIGITS)


@dataclass(frozen=True)
class BenchmarkSample:
    """Timing statistics for one benchmark workload."""

    name: str
    iterations: int
    min_ms: float
    median_ms: float
    p95_ms: float
    max_ms: float
    mean_ms: float
    status: str
    notes: str = ""

    def __post_init__(self) -> None:
        _check_name(self.name, "name")
        if isinstance(self.iterations, bool) or not isinstance(self.iterations, int):
            raise BenchmarkError("iterations must be an integer")
        if self.iterations < 0:
            raise BenchmarkError("iterations must not be negative")
        for field in ("min_ms", "median_ms", "p95_ms", "max_ms", "mean_ms"):
            _check_ms(getattr(self, field), field)
        if self.status not in _STATUSES:
            raise BenchmarkError(f"status must be one of {sorted(_STATUSES)}")
        if not isinstance(self.notes, str):
            raise BenchmarkError("notes must be a string")
        if self.min_ms > self.max_ms:
            raise BenchmarkError("min_ms must not exceed max_ms")
        if not self.min_ms <= self.median_ms <= self.max_ms:
            raise BenchmarkError("median_ms must lie between min_ms and max_ms")

    @property
    def passed(self) -> bool:
        return self.status in _PASSING_STATUSES

    def to_dict(self) -> dict[str, Any]:
        return {
            "iterations": self.iterations,
            "max_ms": _round_ms(self.max_ms),
            "mean_ms": _round_ms(self.mean_ms),
            "median_ms": _round_ms(self.median_ms),
            "min_ms": _round_ms(self.min_ms),
            "name": self.name,
            "notes": self.notes,
            "p95_ms": _round_ms(self.p95_ms),
            "status": self.status,
        }


@dataclass(frozen=True)
class BenchmarkReport:
    """All samples of one benchmark suite plus the suite outcome."""

    suite_name: str
    samples: tuple[BenchmarkSample, ...]
    total_ms: float
    passed: bool

    def __post_init__(self) -> None:
        _check_name(self.suite_name, "suite_name")
        samples = tuple(self.samples)
        for sample in samples:
            if not isinstance(sample, BenchmarkSample):
                raise BenchmarkError("samples must be BenchmarkSample instances")
        names = [s.name for s in samples]
        if len(set(names)) != len(names):
            raise BenchmarkError("sample names must be unique")
        object.__setattr__(self, "samples", samples)
        _check_ms(self.total_ms, "total_ms")
        if not isinstance(self.passed, bool):
            raise BenchmarkError("passed must be a boolean")

    def sample(self, name: str) -> BenchmarkSample | None:
        for s in self.samples:
            if s.name == name:
                return s
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allow_paid": False,
            "passed": self.passed,
            "sample_count": len(self.samples),
            "samples": [s.to_dict() for s in self.samples],
            "suite_name": self.suite_name,
            "total_ms": _round_ms(self.total_ms),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"

    def render_markdown(self) -> str:
        lines = [
            f"# Benchmark: {_md_cell(self.suite_name)}",
            "",
            f"- Result: {'PASS' if self.passed else 'FAIL'}",
            f"- Samples: {len(self.samples)}",
            f"- Total: {_fmt_ms(self.total_ms)} ms",
            "- Mode: $0 local (allow_paid=false)",
            "",
            "| Sample | Iterations | Min ms | Median ms | P95 ms | Max ms | Mean ms | Status | Notes |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
        ]
        for s in self.samples:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_cell(s.name),
                        str(s.iterations),
                        _fmt_ms(s.min_ms),
                        _fmt_ms(s.median_ms),
                        _fmt_ms(s.p95_ms),
                        _fmt_ms(s.max_ms),
                        _fmt_ms(s.mean_ms),
                        _md_cell(s.status),
                        _md_cell(s.notes),
                    ]
                )
                + " |"
            )
        return "\n".join(lines) + "\n"


def _fmt_ms(value: float) -> str:
    return f"{_round_ms(value):.{_ROUND_DIGITS}f}"


def _md_cell(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


# --------------------------------------------------------------------------- #
# Statistics
# --------------------------------------------------------------------------- #
def compute_sample_stats(durations_ms: Sequence[float]) -> dict[str, float]:
    """Return min, median, nearest-rank p95, max and mean of durations in ms."""
    values = [_check_ms(v, "duration") for v in durations_ms]
    if not values:
        raise BenchmarkError("durations_ms must not be empty")
    ordered = sorted(values)
    rank = math.ceil(0.95 * len(ordered) - 1e-9)
    p95 = ordered[max(1, rank) - 1]
    return {
        "min_ms": ordered[0],
        "median_ms": float(statistics.median(ordered)),
        "p95_ms": p95,
        "max_ms": ordered[-1],
        "mean_ms": float(statistics.fmean(ordered)),
    }


# --------------------------------------------------------------------------- #
# Parameter checks
# --------------------------------------------------------------------------- #
def _check_iterations(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BenchmarkError(f"iterations must be an integer, got {value!r}")
    if not 1 <= value <= MAX_ITERATIONS:
        raise BenchmarkError(f"iterations must be in [1, {MAX_ITERATIONS}], got {value!r}")
    return value


def _check_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BenchmarkError(f"timeout_s must be a positive finite number, got {value!r}")
    out = float(value)
    if not math.isfinite(out) or out <= 0.0:
        raise BenchmarkError(f"timeout_s must be a positive finite number, got {value!r}")
    return out


def _check_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise BenchmarkError(f"{name} must be a boolean, got {value!r}")
    return value


def _prepare_work_dir(work_dir: Any) -> Path | None:
    if work_dir is None:
        return None
    if not isinstance(work_dir, (str, Path)):
        raise BenchmarkError("work_dir must be a path or None")
    path = Path(work_dir)
    if path.is_symlink():
        raise BenchmarkError(f"refusing symlink work_dir: {path.name!r}")
    for parent in path.parents:
        if parent.is_symlink():
            raise BenchmarkError(f"refusing work_dir below a symlink: {parent.name!r}")
    if path.exists() and not path.is_dir():
        raise BenchmarkError(f"work_dir is not a directory: {path.name!r}")
    path.mkdir(parents=True, exist_ok=True)
    return path


# --------------------------------------------------------------------------- #
# Subprocess helpers
# --------------------------------------------------------------------------- #
class _DeadlineWatchdog:
    """Daemon timer that kills the given processes once timeout_s has passed."""

    def __init__(self, procs: Iterable[subprocess.Popen[bytes]], timeout_s: float) -> None:
        self.procs = list(procs)
        self.timeout_s = float(timeout_s)
        self._expired = threading.Event()
        self._timer = threading.Timer(self.timeout_s, self._expire)
        self._timer.daemon = True

    def _expire(self) -> None:
        self._expired.set()
        for proc in self.procs:
            try:
                proc.kill()
            except OSError:
                pass

    def start(self) -> _DeadlineWatchdog:
        self._timer.start()
        return self

    def cancel(self) -> None:
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self._expired.is_set()


def _run_bounded(cmd: list[str], timeout_s: float, cwd: Path | None = None) -> tuple[str, int, bytes]:
    """Run cmd under an explicit timeout and a daemon watchdog.

    Returns (outcome, returncode, stdout) where outcome is "ok", "timeout" or
    "error". After a kill the pipes are drained with communicate(timeout=5).
    """
    timeout = _check_timeout(timeout_s)
    try:
        proc = subprocess.Popen(
            pin_ffmpeg_args(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=None if cwd is None else str(cwd),
        )
    except OSError:
        return (STATUS_ERROR, -1, b"")
    watchdog = _DeadlineWatchdog([proc], timeout).start()
    try:
        try:
            out, _err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                out, _err = proc.communicate(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired:
                out = b""
            return (STATUS_TIMEOUT, -1, out or b"")
    finally:
        watchdog.cancel()
    if watchdog.expired:
        return (STATUS_TIMEOUT, -1, out or b"")
    return ("ok", proc.returncode, out or b"")


# --------------------------------------------------------------------------- #
# Workloads (fixed inputs, fixed expected digests)
# --------------------------------------------------------------------------- #
def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _contract_doc() -> dict[str, Any]:
    return {
        "format": "animepipe-benchmark-contract",
        "items": [
            {"index": i, "label": f"item-{i:04d}", "weight": (i * 7) % 13} for i in range(_JSON_ITEMS)
        ],
        "version": 1,
    }


def _json_workload() -> str:
    text = json.dumps(_contract_doc(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    parsed = json.loads(text)
    again = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _sha(again.encode("utf-8"))


def _make_frame() -> np.ndarray:
    ys, xs = np.mgrid[0:_FRAME_H, 0:_FRAME_W]
    frame = np.empty((_FRAME_H, _FRAME_W, 3), dtype=np.uint8)
    frame[..., 0] = (xs * 3 % 256).astype(np.uint8)
    frame[..., 1] = (ys * 5 % 256).astype(np.uint8)
    frame[..., 2] = ((xs + ys) * 2 % 256).astype(np.uint8)
    return frame


def _frame_hash_workload() -> str:
    return _sha(_make_frame().tobytes())


def _frame_png_workload() -> str:
    buf = io.BytesIO()
    Image.fromarray(_make_frame(), mode="RGB").save(buf, format="PNG", compress_level=6)
    return _sha(buf.getvalue())


_SUBPROCESS_PAYLOAD = "animepipe-benchmark-subprocess"
_SUBPROCESS_CODE = (
    "import hashlib,sys;"
    f"sys.stdout.write(hashlib.sha256({_SUBPROCESS_PAYLOAD!r}.encode('utf-8')).hexdigest())"
)


def _measure(
    name: str,
    iterations: int,
    fn: Callable[[], str],
    expected: str,
    note: str,
) -> BenchmarkSample:
    durations: list[float] = []
    mismatches = 0
    for _ in range(iterations):
        start = time.perf_counter()
        result = fn()
        durations.append((time.perf_counter() - start) * 1000.0)
        if result != expected:
            mismatches += 1
    stats = compute_sample_stats(durations)
    status = STATUS_OK if mismatches == 0 else STATUS_FAILED
    notes = note if mismatches == 0 else f"{note}; {mismatches} digest mismatch(es)"
    return BenchmarkSample(name=name, iterations=iterations, status=status, notes=notes, **stats)


def _unmeasured(name: str, status: str, notes: str) -> BenchmarkSample:
    return BenchmarkSample(
        name=name,
        iterations=0,
        min_ms=0.0,
        median_ms=0.0,
        p95_ms=0.0,
        max_ms=0.0,
        mean_ms=0.0,
        status=status,
        notes=notes,
    )


def _measure_subprocess(
    name: str,
    iterations: int,
    cmd: list[str],
    timeout_s: float,
    cwd: Path | None,
    check: Callable[[int, bytes], bool],
    note: str,
) -> BenchmarkSample:
    durations: list[float] = []
    failures = 0
    for _ in range(iterations):
        start = time.perf_counter()
        outcome, code, out = _run_bounded(cmd, timeout_s, cwd)
        durations.append((time.perf_counter() - start) * 1000.0)
        if outcome == STATUS_TIMEOUT:
            done = len(durations)
            return BenchmarkSample(
                name=name,
                iterations=done,
                status=STATUS_TIMEOUT,
                notes=f"{note}; timed out after {timeout_s:g}s",
                **compute_sample_stats(durations),
            )
        if outcome == STATUS_ERROR:
            return _unmeasured(name, STATUS_ERROR, f"{note}; could not start {Path(cmd[0]).name}")
        if not check(code, out):
            failures += 1
    status = STATUS_OK if failures == 0 else STATUS_FAILED
    notes = note if failures == 0 else f"{note}; {failures} failed run(s)"
    return BenchmarkSample(
        name=name, iterations=iterations, status=status, notes=notes, **compute_sample_stats(durations)
    )


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def run_local_benchmark(
    work_dir: str | Path | None = None,
    *,
    iterations: int = DEFAULT_ITERATIONS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    include_ffmpeg: bool = False,
    include_subprocess: bool = True,
    suite_name: str = DEFAULT_SUITE_NAME,
    ffmpeg_bin: str = "ffmpeg",
) -> BenchmarkReport:
    """Run the local $0 micro-benchmark suite and return a BenchmarkReport.

    work_dir, when given, is created if missing and used as the working
    directory for child processes; symlink work dirs (or work dirs below a
    symlink) are refused. iterations must be an integer in [1, 1000] and
    timeout_s a positive finite number of seconds bounding each subprocess.
    """
    iters = _check_iterations(iterations)
    timeout = _check_timeout(timeout_s)
    use_ffmpeg = _check_bool(include_ffmpeg, "include_ffmpeg")
    use_subprocess = _check_bool(include_subprocess, "include_subprocess")
    _check_name(suite_name, "suite_name")
    _check_name(ffmpeg_bin, "ffmpeg_bin")
    target = _prepare_work_dir(work_dir)

    suite_start = time.perf_counter()
    samples: list[BenchmarkSample] = []

    expected_json = _sha(
        json.dumps(_contract_doc(), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    )
    samples.append(
        _measure(SAMPLE_JSON, iters, _json_workload, expected_json, "canonical JSON + SHA-256")
    )
    samples.append(
        _measure(
            SAMPLE_FRAME_HASH,
            iters,
            _frame_hash_workload,
            _sha(_make_frame().tobytes()),
            f"synthetic {_FRAME_W}x{_FRAME_H} RGB frame + SHA-256",
        )
    )
    samples.append(
        _measure(
            SAMPLE_FRAME_PNG,
            iters,
            _frame_png_workload,
            _frame_png_workload(),
            "synthetic frame PNG encode + SHA-256",
        )
    )

    if use_subprocess:
        expected_sub = _sha(_SUBPROCESS_PAYLOAD.encode("utf-8"))
        samples.append(
            _measure_subprocess(
                SAMPLE_SUBPROCESS,
                iters,
                [sys.executable, "-B", "-c", _SUBPROCESS_CODE],
                timeout,
                target,
                lambda code, out: code == 0 and out.decode("utf-8", "replace").strip() == expected_sub,
                "bounded child Python (-B) SHA-256",
            )
        )
    else:
        samples.append(_unmeasured(SAMPLE_SUBPROCESS, STATUS_SKIPPED, "disabled"))

    if use_ffmpeg:
        if shutil.which(ffmpeg_bin) is None:
            samples.append(_unmeasured(SAMPLE_FFMPEG, STATUS_SKIPPED, "ffmpeg not found on PATH"))
        else:
            with tempfile.TemporaryDirectory(prefix="animepipe-bench-") if target is None else _NullCtx(
                target
            ) as cwd_text:
                cwd = Path(cwd_text)
                cmd = [
                    ffmpeg_bin,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    f"testsrc=size={_FRAME_W}x{_FRAME_H}:rate=24",
                    "-frames:v",
                    "12",
                    "-f",
                    "null",
                    "-",
                ]
                samples.append(
                    _measure_subprocess(
                        SAMPLE_FFMPEG,
                        iters,
                        cmd,
                        timeout,
                        cwd,
                        lambda code, out: code == 0,
                        "bounded FFmpeg synthetic 12-frame null encode",
                    )
                )

    total_ms = (time.perf_counter() - suite_start) * 1000.0
    passed = all(s.passed for s in samples)
    return BenchmarkReport(
        suite_name=suite_name, samples=tuple(samples), total_ms=total_ms, passed=passed
    )


class _NullCtx:
    """Context manager yielding a fixed path without cleaning it up."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> str:
        return str(self.path)

    def __exit__(self, *exc: object) -> None:
        return None
