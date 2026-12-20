"""Deterministic run telemetry and stage timing profiler built from StageReceipt files.

:func:`profile_run_receipts` aggregates stage receipts into per-stage timing
statistics (count, total, mean, median, p95, max), per-shot totals, the
slowest shots ranking, cache hit/miss counts and ratios, and bottleneck
rankings (stages by share of total time, receipts by duration). Reports are
rendered as deterministic JSON (:meth:`StageTimingReport.to_json`) and
Markdown (:func:`render_profile_markdown`), and can be written with
:func:`write_profile_reports`. The module reads only local files, never
imports a network client, and never reads the clock, so the same inputs
always produce byte-identical output.

Receipt sources accepted by :func:`profile_run_receipts`:

- a directory: every `*.receipt.json` below it is read in sorted POSIX path
  order (symlinks skipped). When the directory is an outer run directory that
  nests `runs/receipts/`, that canonical store plus the sibling `dailies/`
  assemble receipts are used and copies elsewhere are ignored. JSON run logs
  written by the `run` command (objects carrying `shot_id`, a per-stage
  `cache` map and `receipts`) supply cache status, exactly as in
  :mod:`animepipe.ops.run_report`;
- a single `*.receipt.json` file;
- one receipt mapping, or a sequence of receipt mappings, run-log mappings
  and/or file paths.

Duplicate receipts for one `(shot_id, stage)` are counted once: the copy
under `runs/receipts/` wins, then one under `receipts/`, then the first in
discovery order. Malformed receipts are skipped and listed under `skipped`.

Durations, per receipt, first match wins:

1. a recorded finite non-negative number in `duration_s`, `elapsed_s`,
   `duration_seconds` or `elapsed_seconds` (`recorded`);
2. otherwise an estimate from `timestamp_utc` (whole-second resolution):
   each stage lasts from the previous stage receipt timestamp of the same
   invocation (the matching run log of its shot, else the shot) until its own
   timestamp; the first stage of an invocation gets 0.0
   (`receipt_timestamp_estimate`, the method of
   :mod:`animepipe.ops.run_report`);
3. otherwise the receipt is untimed (`missing`) and excluded from timing
   statistics.

StageReceipt files do not record cache status, so cache hits and misses come
from a receipt's own `cache_hit` boolean when present, else from the latest
matching run log of its shot.

Percentiles use the nearest-rank method on the sorted durations. Every path in
a report is relative to the scanned directory (or the file name for a single
file); absolute path tokens inside labels are replaced with `<external>`.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_TOP_N",
    "JSON_REPORT_NAME",
    "MARKDOWN_REPORT_NAME",
    "ProfileEntry",
    "ShotTiming",
    "StageStats",
    "StageTimingReport",
    "percentile_nearest_rank",
    "profile_run_receipts",
    "render_profile_markdown",
    "write_profile_reports",
]

RECEIPT_SUFFIX = ".receipt.json"
RECEIPTS_DIR_NAME = "receipts"
RUNS_DIR_NAME = "runs"
DAILIES_DIR_NAME = "dailies"
JSON_REPORT_NAME = "profile.json"
MARKDOWN_REPORT_NAME = "profile.md"
DEFAULT_TITLE = "Run Telemetry and Stage Timing Profile"
DEFAULT_TOP_N = 5
EXTERNAL = "<external>"

DURATION_RECORDED = "recorded"
DURATION_ESTIMATED = "receipt_timestamp_estimate"
DURATION_MISSING = "missing"
CACHE_HIT = "hit"
CACHE_MISS = "miss"
CACHE_UNKNOWN = "unknown"

_RECEIPT_KEYS = ("shot_id", "stage")
_DURATION_KEYS = ("duration_s", "elapsed_s", "duration_seconds", "elapsed_seconds")
_SKIP_DIR_NAMES = {"__pycache__", ".git"}
_ABS_TOKEN = re.compile(r"(?:[A-Za-z]:[\\/]|/)[^\s'\"()\[\]<>,;]*")
_SECONDS_DECIMALS = 3
_RATIO_DECIMALS = 6

# Canonical pipeline stage order, shared with animepipe.ops.run_report.
_STAGE_RANK_ASSEMBLE = 2
_STAGE_RANKS = {
    "puppet_2d": 0,
    "skinning": 0,
    "render": 0,
    "post": 1,
    "assemble": _STAGE_RANK_ASSEMBLE,
    "dailies": _STAGE_RANK_ASSEMBLE,
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _round_s(value: float) -> float:
    return round(float(value), _SECONDS_DECIMALS)


def _ratio(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        return 0.0
    return round(float(numerator) / float(denominator), _RATIO_DECIMALS)


def _finite_non_negative(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    if not math.isfinite(v) or v < 0:
        return None
    return v


def _recorded_duration(doc: dict[str, Any]) -> tuple[bool, float | None]:
    """(present, value) for the first recorded duration key; value None when invalid."""
    for key in _DURATION_KEYS:
        if key in doc and doc[key] is not None:
            return True, _finite_non_negative(doc[key])
    return False, None


def _parse_ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _stage_rank(stage: str) -> int:
    return _STAGE_RANKS.get(stage, 3)


def _portable(text: Any) -> str:
    """Replace absolute path tokens in a label with `<external>`."""
    s = str(text)

    def repl(m: re.Match[str]) -> str:
        token = m.group(0)
        start = m.start()
        if start > 0 and (s[start - 1].isalnum() or s[start - 1] in "._\\-"):
            return token
        return EXTERNAL

    return _ABS_TOKEN.sub(repl, s)


def _cell(text: Any) -> str:
    return _portable(text).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _md_title(text: Any) -> str:
    return _cell(text).replace("#", "\\#")


def _secs(value: float | None) -> str:
    return "-" if value is None else f"{value:.{_SECONDS_DECIMALS}f}"


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def percentile_nearest_rank(values: list[float] | tuple[float, ...], percentile: float) -> float:
    """Nearest-rank percentile: the value at rank `ceil(percentile / 100 * n)`.

    `percentile` must be in `(0, 100]` and `values` non-empty.
    """
    if not values:
        raise ValueError("percentile_nearest_rank needs at least one value")
    if isinstance(percentile, bool) or not isinstance(percentile, (int, float)):
        raise ValueError("percentile must be a number in (0, 100]")
    if not (0 < float(percentile) <= 100):
        raise ValueError("percentile must be a number in (0, 100]")
    ordered = sorted(float(v) for v in values)
    rank = math.ceil(float(percentile) / 100.0 * len(ordered) - 1e-9)
    return ordered[max(1, rank) - 1]


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ProfileEntry:
    """One deduplicated stage receipt as profiled."""

    shot_id: str
    stage: str
    duration_s: float | None
    duration_source: str
    cache: str
    passed: bool
    receipt: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "stage": self.stage,
            "duration_s": self.duration_s,
            "duration_source": self.duration_source,
            "cache": self.cache,
            "passed": self.passed,
            "receipt": self.receipt,
        }


@dataclass(frozen=True)
class StageStats:
    """Timing and cache statistics for one stage across all shots."""

    stage: str
    count: int
    timed_count: int
    total_s: float
    mean_s: float
    median_s: float
    p95_s: float
    max_s: float
    share_of_total: float
    passed_count: int
    failed_count: int
    cache_hits: int
    cache_misses: int
    cache_unknown: int
    cache_hit_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "count": self.count,
            "timed_count": self.timed_count,
            "total_s": self.total_s,
            "mean_s": self.mean_s,
            "median_s": self.median_s,
            "p95_s": self.p95_s,
            "max_s": self.max_s,
            "share_of_total": self.share_of_total,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_unknown": self.cache_unknown,
            "cache_hit_ratio": self.cache_hit_ratio,
        }


@dataclass(frozen=True)
class ShotTiming:
    """Timing totals for one shot across its stages."""

    shot_id: str
    stage_count: int
    timed_count: int
    total_s: float
    slowest_stage: str | None
    slowest_stage_s: float | None
    passed: bool
    cache_hits: int
    cache_misses: int
    cache_unknown: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "stage_count": self.stage_count,
            "timed_count": self.timed_count,
            "total_s": self.total_s,
            "slowest_stage": self.slowest_stage,
            "slowest_stage_s": self.slowest_stage_s,
            "passed": self.passed,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_unknown": self.cache_unknown,
        }


@dataclass
class StageTimingReport:
    """Aggregated run telemetry. Every path is relative or `<external>`."""

    entries: list[ProfileEntry] = field(default_factory=list)
    stages: list[StageStats] = field(default_factory=list)
    shots: list[ShotTiming] = field(default_factory=list)
    slowest_shots: list[ShotTiming] = field(default_factory=list)
    bottleneck_stages: list[StageStats] = field(default_factory=list)
    bottleneck_entries: list[ProfileEntry] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    top_n: int = DEFAULT_TOP_N

    @property
    def total_duration_s(self) -> float:
        return _round_s(sum(e.duration_s for e in self.entries if e.duration_s is not None))

    def duration_sources(self) -> dict[str, int]:
        return {
            DURATION_RECORDED: sum(1 for e in self.entries if e.duration_source == DURATION_RECORDED),
            DURATION_ESTIMATED: sum(1 for e in self.entries if e.duration_source == DURATION_ESTIMATED),
            DURATION_MISSING: sum(1 for e in self.entries if e.duration_source == DURATION_MISSING),
        }

    def cache_summary(self) -> dict[str, Any]:
        hits = sum(1 for e in self.entries if e.cache == CACHE_HIT)
        misses = sum(1 for e in self.entries if e.cache == CACHE_MISS)
        return {
            "hits": hits,
            "misses": misses,
            "unknown": len(self.entries) - hits - misses,
            "hit_ratio": _ratio(hits, hits + misses),
        }

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable report; `json.dumps(..., sort_keys=True)` is deterministic."""
        return {
            "receipt_count": len(self.entries),
            "shot_count": len(self.shots),
            "stage_count": len(self.stages),
            "passed_count": sum(1 for e in self.entries if e.passed),
            "failed_count": sum(1 for e in self.entries if not e.passed),
            "total_duration_s": self.total_duration_s,
            "duration_sources": self.duration_sources(),
            "cache": self.cache_summary(),
            "top_n": self.top_n,
            "stages": [s.to_dict() for s in self.stages],
            "shots": [s.to_dict() for s in self.shots],
            "slowest_shots": [dict(s.to_dict(), rank=i) for i, s in enumerate(self.slowest_shots, start=1)],
            "bottlenecks": {
                "stages": [dict(s.to_dict(), rank=i) for i, s in enumerate(self.bottleneck_stages, start=1)],
                "receipts": [dict(e.to_dict(), rank=i) for i, e in enumerate(self.bottleneck_entries, start=1)],
            },
            "entries": [e.to_dict() for e in self.entries],
            "skipped": list(self.skipped),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    def to_markdown(self, title: str = DEFAULT_TITLE) -> str:
        return render_profile_markdown(self, title=title)


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _is_receipt(doc: Any) -> bool:
    return isinstance(doc, dict) and all(isinstance(doc.get(k), str) and doc.get(k) for k in _RECEIPT_KEYS)


def _is_run_log(doc: Any) -> bool:
    return (
        isinstance(doc, dict)
        and isinstance(doc.get("shot_id"), str)
        and bool(doc["shot_id"])
        and isinstance(doc.get("cache"), dict)
        and isinstance(doc.get("receipts"), list)
        and doc.get("command", "run") == "run"
    )


def _walk_json(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES and not Path(dirpath, d).is_symlink())
        for name in sorted(filenames):
            p = Path(dirpath, name)
            if name.endswith(".json") and p.is_file() and not p.is_symlink():
                found.append(p)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def _scan_root_files(root: Path) -> list[Path]:
    """JSON files under `root`, applying `runs/receipts/` canonical precedence."""
    files = _walk_json(root)
    nested = root / RUNS_DIR_NAME / RECEIPTS_DIR_NAME
    if root.name != RECEIPTS_DIR_NAME and nested.is_dir():
        keep_roots = (nested, root / DAILIES_DIR_NAME)
        files = [
            f
            for f in files
            if not f.name.endswith(RECEIPT_SUFFIX) or any(f.is_relative_to(k) for k in keep_roots if k.is_dir())
        ]
    return files


def _load_sources(source: Any) -> tuple[list[tuple[str, Any]], Path | None]:
    """Return `(label, document)` pairs in deterministic order and the scan root."""
    if isinstance(source, (str, Path)):
        p = Path(source)
        if p.is_dir():
            root = p.resolve()
            return [(f.relative_to(root).as_posix(), _read_json(f)) for f in _scan_root_files(root)], root
        if p.is_file():
            return [(p.name, _read_json(p))], None
        raise FileNotFoundError(f"receipts source not found: {p.name}")
    if isinstance(source, dict):
        return [("", source)], None
    if isinstance(source, (list, tuple)):
        out: list[tuple[str, Any]] = []
        for item in source:
            if isinstance(item, (str, Path)):
                fp = Path(item)
                if not fp.is_file():
                    raise FileNotFoundError(f"receipt file not found: {fp.name}")
                out.append((fp.name, _read_json(fp)))
            else:
                out.append(("", item))
        return out, None
    raise TypeError("receipts_or_dir must be a directory, a receipt file, a receipt mapping, or a sequence of them")


def _priority(label: str) -> int:
    parts = Path(label).parts[:-1] if label else ()
    for i in range(len(parts) - 1):
        if parts[i] == RUNS_DIR_NAME and parts[i + 1] == RECEIPTS_DIR_NAME:
            return 0
    if RECEIPTS_DIR_NAME in parts:
        return 1
    return 2


def _check_top_n(top_n: Any) -> int:
    if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n < 1:
        raise ValueError(f"top_n must be a positive int, got {top_n!r}")
    return top_n


# --------------------------------------------------------------------------- #
# Profiling
# --------------------------------------------------------------------------- #
@dataclass
class _Chosen:
    order: int
    label: str
    doc: dict[str, Any]


def _matching_log_cache(
    logs: list[tuple[int, str, dict[str, Any]]], chosen: dict[tuple[str, str], _Chosen]
) -> tuple[dict[tuple[str, str], bool], dict[tuple[str, str], int]]:
    """Cache status and invocation index per receipt from matching run logs."""
    matched: list[dict[str, Any]] = []
    for order, label, log in logs:
        embedded = [r for r in log["receipts"] if isinstance(r, dict) and isinstance(r.get("stage"), str)]
        if not embedded:
            continue
        stamps: list[tuple[str, str]] = []
        times: list[float] = []
        ok = True
        for r in embedded:
            sid = r.get("shot_id", log["shot_id"])
            stored = chosen.get((str(sid), r["stage"]))
            if (
                stored is None
                or stored.doc.get("input_hash") != r.get("input_hash")
                or stored.doc.get("timestamp_utc") != r.get("timestamp_utc")
            ):
                ok = False
                break
            stamps.append((r["stage"], str(r.get("timestamp_utc"))))
            ts = _parse_ts(r.get("timestamp_utc"))
            times.append(ts if ts is not None else 0.0)
        if ok:
            matched.append(
                {
                    "shot_id": log["shot_id"],
                    "stages": [r["stage"] for r in embedded],
                    "stamps": tuple(sorted(stamps)),
                    "cache": {str(k): v for k, v in log["cache"].items() if isinstance(v, bool)},
                    "order": (max(times), label, order),
                }
            )

    cache_status: dict[tuple[str, str], bool] = {}
    invocation_of: dict[tuple[str, str], int] = {}
    idx = 0
    for shot_id in sorted({m["shot_id"] for m in matched}):
        clusters: dict[tuple[tuple[str, str], ...], list[dict[str, Any]]] = {}
        for m in sorted((m for m in matched if m["shot_id"] == shot_id), key=lambda m: m["order"]):
            clusters.setdefault(m["stamps"], []).append(m)
        for cluster in clusters.values():
            latest = cluster[-1]
            for m in cluster:
                for stage in m["stages"]:
                    key = (m["shot_id"], stage)
                    if key in chosen:
                        invocation_of.setdefault(key, idx)
            for stage, hit in latest["cache"].items():
                if (latest["shot_id"], stage) in chosen:
                    cache_status[(latest["shot_id"], stage)] = hit
            idx += 1
    return cache_status, invocation_of


def profile_run_receipts(receipts_or_dir: Any, *, top_n: int = DEFAULT_TOP_N) -> StageTimingReport:
    """Profile stage receipts: per-stage timings, cache ratios, slowest shots, bottlenecks.

    `top_n` limits the slowest-shots and bottleneck rankings (positive int).
    Raises `FileNotFoundError` for a missing path, `TypeError` for an
    unsupported source type, and `ValueError` for an invalid `top_n`.
    """
    top_n = _check_top_n(top_n)
    sources, root = _load_sources(receipts_or_dir)

    skipped: list[str] = []
    logs: list[tuple[int, str, dict[str, Any]]] = []
    ranked: dict[tuple[str, str], tuple[int, _Chosen]] = {}
    for order, (label, doc) in enumerate(sources):
        if _is_run_log(doc) and not label.endswith(RECEIPT_SUFFIX):
            logs.append((order, label, doc))
            continue
        is_receipt_file = label.endswith(RECEIPT_SUFFIX)
        if not _is_receipt(doc):
            if not label or is_receipt_file or (not label.endswith(".json") and isinstance(doc, dict)):
                skipped.append(_portable(label) if label else f"item {order}")
            elif label and not isinstance(doc, (dict, list)):
                skipped.append(_portable(label))
            continue
        key = (doc["shot_id"], doc["stage"])
        rank = _priority(label) if root is not None else 2
        prev = ranked.get(key)
        if prev is None or rank < prev[0]:
            ranked[key] = (rank, _Chosen(order, label, doc))
    chosen = {k: v[1] for k, v in ranked.items()}

    log_cache, invocation_of = _matching_log_cache(logs, chosen)

    # Timestamp estimates follow wall-clock order within each invocation.
    estimates: dict[tuple[str, str], float | None] = {}
    prev_in_invocation: dict[Any, float] = {}
    chrono = sorted(
        chosen.items(),
        key=lambda kv: (
            _parse_ts(kv[1].doc.get("timestamp_utc")) or 0.0,
            _stage_rank(kv[0][1]),
            kv[0][0],
            kv[0][1],
        ),
    )
    for key, item in chrono:
        ts = _parse_ts(item.doc.get("timestamp_utc"))
        if ts is None:
            estimates[key] = None
            continue
        inv: Any = invocation_of.get(key, ("shot", key[0]))
        duration = ts - prev_in_invocation[inv] if inv in prev_in_invocation else 0.0
        estimates[key] = _round_s(max(0.0, duration))
        prev_in_invocation[inv] = ts

    entries: list[ProfileEntry] = []
    for key in sorted(chosen, key=lambda k: (k[0], _stage_rank(k[1]), k[1])):
        item = chosen[key]
        doc = item.doc
        present, recorded = _recorded_duration(doc)
        if present and recorded is not None:
            duration: float | None = _round_s(recorded)
            source = DURATION_RECORDED
        elif estimates.get(key) is not None:
            duration = estimates[key]
            source = DURATION_ESTIMATED
        else:
            duration = None
            source = DURATION_MISSING

        own = doc.get("cache_hit")
        if isinstance(own, bool):
            cache = CACHE_HIT if own else CACHE_MISS
        elif key in log_cache:
            cache = CACHE_HIT if log_cache[key] else CACHE_MISS
        else:
            cache = CACHE_UNKNOWN

        entries.append(
            ProfileEntry(
                shot_id=_portable(key[0]),
                stage=_portable(key[1]),
                duration_s=duration,
                duration_source=source,
                cache=cache,
                passed=doc.get("passed") is True,
                receipt=_portable(item.label),
            )
        )

    total = sum(e.duration_s for e in entries if e.duration_s is not None)
    stages = _stage_stats(entries, total)
    shots = _shot_timings(entries)

    slowest = sorted(shots, key=lambda s: (-s.total_s, s.shot_id))[:top_n]
    bottleneck_stages = sorted(stages, key=lambda s: (-s.total_s, s.stage))[:top_n]
    timed = [e for e in entries if e.duration_s is not None and e.duration_s > 0]
    bottleneck_entries = sorted(timed, key=lambda e: (-(e.duration_s or 0.0), e.shot_id, e.stage))[:top_n]

    return StageTimingReport(
        entries=entries,
        stages=stages,
        shots=shots,
        slowest_shots=slowest,
        bottleneck_stages=bottleneck_stages,
        bottleneck_entries=bottleneck_entries,
        skipped=skipped,
        top_n=top_n,
    )


def _stage_stats(entries: list[ProfileEntry], total: float) -> list[StageStats]:
    out: list[StageStats] = []
    for stage in sorted({e.stage for e in entries}, key=lambda s: (_stage_rank(s), s)):
        group = [e for e in entries if e.stage == stage]
        durations = [e.duration_s for e in group if e.duration_s is not None]
        hits = sum(1 for e in group if e.cache == CACHE_HIT)
        misses = sum(1 for e in group if e.cache == CACHE_MISS)
        stage_total = sum(durations)
        out.append(
            StageStats(
                stage=stage,
                count=len(group),
                timed_count=len(durations),
                total_s=_round_s(stage_total),
                mean_s=_round_s(stage_total / len(durations)) if durations else 0.0,
                median_s=_round_s(percentile_nearest_rank(durations, 50)) if durations else 0.0,
                p95_s=_round_s(percentile_nearest_rank(durations, 95)) if durations else 0.0,
                max_s=_round_s(max(durations)) if durations else 0.0,
                share_of_total=_ratio(stage_total, total),
                passed_count=sum(1 for e in group if e.passed),
                failed_count=sum(1 for e in group if not e.passed),
                cache_hits=hits,
                cache_misses=misses,
                cache_unknown=len(group) - hits - misses,
                cache_hit_ratio=_ratio(hits, hits + misses),
            )
        )
    return out


def _shot_timings(entries: list[ProfileEntry]) -> list[ShotTiming]:
    out: list[ShotTiming] = []
    for shot_id in sorted({e.shot_id for e in entries}):
        group = [e for e in entries if e.shot_id == shot_id]
        timed = [e for e in group if e.duration_s is not None]
        slowest = sorted(timed, key=lambda e: (-(e.duration_s or 0.0), _stage_rank(e.stage), e.stage))
        hits = sum(1 for e in group if e.cache == CACHE_HIT)
        misses = sum(1 for e in group if e.cache == CACHE_MISS)
        out.append(
            ShotTiming(
                shot_id=shot_id,
                stage_count=len(group),
                timed_count=len(timed),
                total_s=_round_s(sum(e.duration_s or 0.0 for e in timed)),
                slowest_stage=slowest[0].stage if slowest else None,
                slowest_stage_s=slowest[0].duration_s if slowest else None,
                passed=all(e.passed for e in group),
                cache_hits=hits,
                cache_misses=misses,
                cache_unknown=len(group) - hits - misses,
            )
        )
    return out


# --------------------------------------------------------------------------- #
# Rendering and writing
# --------------------------------------------------------------------------- #
def render_profile_markdown(report: StageTimingReport, *, title: str = DEFAULT_TITLE) -> str:
    """Render `report` as deterministic Markdown with no absolute host paths."""
    cache = report.cache_summary()
    sources = report.duration_sources()
    lines = [
        f"# {_md_title(title)}",
        "",
        f"- Receipts counted: {len(report.entries)}",
        f"- Shots: {len(report.shots)}",
        f"- Stages: {len(report.stages)}",
        f"- Passed receipts: {sum(1 for e in report.entries if e.passed)}",
        f"- Failed receipts: {sum(1 for e in report.entries if not e.passed)}",
        f"- Total duration (s): {_secs(report.total_duration_s)}",
        f"- Duration sources: recorded {sources[DURATION_RECORDED]}, "
        f"timestamp estimate {sources[DURATION_ESTIMATED]}, missing {sources[DURATION_MISSING]}",
        f"- Cache hits: {cache['hits']}",
        f"- Cache misses: {cache['misses']}",
        f"- Cache unknown: {cache['unknown']}",
        f"- Cache hit ratio: {_pct(cache['hit_ratio'])}",
        "",
        "## Stage Timings",
        "",
    ]
    if report.stages:
        lines.extend(
            [
                "| Stage | Receipts | Timed | Total (s) | Mean (s) | Median (s) | p95 (s) | Max (s) | "
                "Share | Cache Hits | Cache Misses | Cache Hit Ratio |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for s in report.stages:
            lines.append(
                f"| {_cell(s.stage)} | {s.count} | {s.timed_count} | {_secs(s.total_s)} | {_secs(s.mean_s)} | "
                f"{_secs(s.median_s)} | {_secs(s.p95_s)} | {_secs(s.max_s)} | {_pct(s.share_of_total)} | "
                f"{s.cache_hits} | {s.cache_misses} | {_pct(s.cache_hit_ratio)} |"
            )
    else:
        lines.append("None.")

    lines.extend(["", f"## Slowest Shots (top {report.top_n})", ""])
    if report.slowest_shots:
        lines.extend(
            [
                "| Rank | Shot | Stages | Total (s) | Slowest Stage | Slowest Stage (s) | Passed |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for i, sh in enumerate(report.slowest_shots, start=1):
            lines.append(
                f"| {i} | {_cell(sh.shot_id)} | {sh.stage_count} | {_secs(sh.total_s)} | "
                f"{_cell(sh.slowest_stage) if sh.slowest_stage else '-'} | {_secs(sh.slowest_stage_s)} | "
                f"{'yes' if sh.passed else 'no'} |"
            )
    else:
        lines.append("None.")

    lines.extend(["", f"## Bottleneck Stages (top {report.top_n})", ""])
    if report.bottleneck_stages:
        lines.extend(["| Rank | Stage | Total (s) | Share | p95 (s) |", "| --- | --- | --- | --- | --- |"])
        for i, s in enumerate(report.bottleneck_stages, start=1):
            lines.append(f"| {i} | {_cell(s.stage)} | {_secs(s.total_s)} | {_pct(s.share_of_total)} | {_secs(s.p95_s)} |")
    else:
        lines.append("None.")

    lines.extend(["", f"## Slowest Receipts (top {report.top_n})", ""])
    if report.bottleneck_entries:
        lines.extend(
            [
                "| Rank | Shot | Stage | Duration (s) | Source | Cache | Receipt |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for i, e in enumerate(report.bottleneck_entries, start=1):
            lines.append(
                f"| {i} | {_cell(e.shot_id)} | {_cell(e.stage)} | {_secs(e.duration_s)} | {e.duration_source} | "
                f"{e.cache} | {_cell(e.receipt) if e.receipt else '-'} |"
            )
    else:
        lines.append("None.")

    lines.extend(["", "## Skipped", ""])
    lines.extend([f"- {_cell(s)}" for s in report.skipped] or ["None."])
    return "\n".join(lines) + "\n"


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_profile_reports(
    report: StageTimingReport, output_dir: str | Path, *, title: str = DEFAULT_TITLE
) -> dict[str, str]:
    """Write `profile.json` and `profile.md` into `output_dir` (created if missing).

    Returns the two file names, relative to `output_dir`.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    _atomic_write(out / JSON_REPORT_NAME, report.to_json())
    _atomic_write(out / MARKDOWN_REPORT_NAME, render_profile_markdown(report, title=title))
    return {"json": JSON_REPORT_NAME, "markdown": MARKDOWN_REPORT_NAME}
