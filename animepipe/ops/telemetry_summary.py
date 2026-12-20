"""Zero-network local production telemetry and weekly digest aggregation.

`aggregate_run_reports` reads local JSON run reports (as written by
`animepipe.ops.run_report.build_run_report`), an optional cost ledger
(JSON object, JSON array, or JSONL of entries), and an optional event bus
JSONL log (signed envelopes or bare events). It returns a `WeeklyDigest`
holding `ProductionMetrics`: total shots, shot and stage pass/fail rates,
cache hit rate, total duration, fallback count, and a spend summary.
`render_digest_markdown` renders that digest as deterministic Markdown.

Only local files are read; nothing is written and no network is used.

Portability rules: every source is labelled by its file name only, and every
free-text value copied from inputs (shot ids, event types, ledger violations)
has absolute path tokens replaced by `<external>`, so the digest and its
Markdown never contain absolute paths.

Counting rules (deterministic, independent of input order):

- Reports are de-duplicated by resolved path; the first occurrence wins and
  later repeats are listed under `duplicate_reports`.
- A shot is one distinct `shot_id` inside one report. Shots whose stages are
  all `assemble`/`dailies` stages are rollups, not shots, and are excluded.
  A shot passes when every one of its stages passed.
- Stage, cache, duration and spend totals prefer the report's own summary
  fields and fall back to summing its `stages` list.
- Cache hit rate is cache hits divided by stages with known cache status
  (hits plus misses), 0.0 when none are known.
- Spend comes from the cost ledger when one is given, otherwise from the sum
  of run report spend. `zero_spend` is true when that spend is 0.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "ProductionMetrics",
    "WeeklyDigest",
    "aggregate_run_reports",
    "render_digest_markdown",
]

_ROLLUP_STAGES = frozenset({"assemble", "dailies"})
_ABS_TOKEN = re.compile(r"(?:(?<![\w/\\-])|^)(?:[A-Za-z]:[\\/]|/)[^\s'\"()\[\]<>,;]*")
_EXTERNAL = "<external>"
_ENVELOPE_EVENT_KEY = "event"


class TelemetryInputError(ValueError):
    """A telemetry input file is unreadable or not in a supported format."""


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _num(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    v = float(value)
    return v if v == v and abs(v) != float("inf") else 0.0


def _int(value: Any) -> int:
    return int(_num(value))


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 6) if whole else 0.0


def _scrub(text: Any) -> str:
    """Replace absolute path tokens in free text so output stays portable."""
    return _ABS_TOKEN.sub(_EXTERNAL, str(text))


def _cell(value: Any) -> str:
    return _scrub(value).replace("|", "\\|").replace("\n", " ")


def _label(path: Path) -> str:
    return _scrub(path.name) or _EXTERNAL


def _read_text(path: Path, kind: str) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"{kind} not found: {_label(path)}")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TelemetryInputError(f"{kind} unreadable: {_label(path)}") from exc


def _parse_json_or_jsonl(text: str, path: Path, kind: str) -> tuple[Any, bool]:
    """Return (document, is_jsonl). Whole-file JSON is tried first, then JSONL."""
    stripped = text.strip()
    if not stripped:
        return [], True
    try:
        return json.loads(stripped), False
    except json.JSONDecodeError:
        pass
    rows: list[Any] = []
    for lineno, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise TelemetryInputError(f"{kind} {_label(path)}:{lineno}: invalid JSON") from exc
    return rows, True


def _as_paths(value: Any, kind: str) -> list[Path]:
    if value is None:
        return []
    if isinstance(value, (str, Path)):
        return [Path(value)]
    if isinstance(value, Iterable):
        out: list[Path] = []
        for item in value:
            if not isinstance(item, (str, Path)):
                raise TypeError(f"{kind} must be paths")
            out.append(Path(item))
        return out
    raise TypeError(f"{kind} must be a path or an iterable of paths")


# --------------------------------------------------------------------------- #
# Data classes
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ProductionMetrics:
    """Aggregated production telemetry across the run reports in a digest."""

    report_count: int = 0
    total_shots: int = 0
    passed_shots: int = 0
    failed_shots: int = 0
    shot_pass_rate: float = 0.0
    shot_fail_rate: float = 0.0
    total_stages: int = 0
    passed_stages: int = 0
    failed_stages: int = 0
    stage_pass_rate: float = 0.0
    stage_fail_rate: float = 0.0
    cache_hits: int = 0
    cache_misses: int = 0
    cache_unknown: int = 0
    cache_hit_rate: float = 0.0
    total_duration_s: float = 0.0
    fallback_triggers: int = 0
    report_spend_usd: float = 0.0
    ledger_present: bool = False
    ledger_entries: int = 0
    ledger_estimated_usd: float = 0.0
    ledger_actual_usd: float = 0.0
    total_spend_usd: float = 0.0
    zero_spend: bool = True
    event_log_present: bool = False
    event_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_count": self.report_count,
            "total_shots": self.total_shots,
            "passed_shots": self.passed_shots,
            "failed_shots": self.failed_shots,
            "shot_pass_rate": self.shot_pass_rate,
            "shot_fail_rate": self.shot_fail_rate,
            "total_stages": self.total_stages,
            "passed_stages": self.passed_stages,
            "failed_stages": self.failed_stages,
            "stage_pass_rate": self.stage_pass_rate,
            "stage_fail_rate": self.stage_fail_rate,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_unknown": self.cache_unknown,
            "cache_hit_rate": self.cache_hit_rate,
            "total_duration_s": self.total_duration_s,
            "fallback_triggers": self.fallback_triggers,
            "report_spend_usd": self.report_spend_usd,
            "ledger_present": self.ledger_present,
            "ledger_entries": self.ledger_entries,
            "ledger_estimated_usd": self.ledger_estimated_usd,
            "ledger_actual_usd": self.ledger_actual_usd,
            "total_spend_usd": self.total_spend_usd,
            "zero_spend": self.zero_spend,
            "event_log_present": self.event_log_present,
            "event_count": self.event_count,
        }


@dataclass(frozen=True)
class WeeklyDigest:
    """A weekly production digest: metrics plus per-report, ledger, and event detail."""

    metrics: ProductionMetrics = field(default_factory=ProductionMetrics)
    reports: tuple[dict[str, Any], ...] = ()
    duplicate_reports: tuple[str, ...] = ()
    ledger: dict[str, Any] | None = None
    events: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable digest; `json.dumps(..., sort_keys=True)` is deterministic."""
        return {
            "metrics": self.metrics.to_dict(),
            "reports": [dict(r) for r in self.reports],
            "duplicate_reports": list(self.duplicate_reports),
            "ledger": None if self.ledger is None else dict(self.ledger),
            "events": None if self.events is None else dict(self.events),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"


# --------------------------------------------------------------------------- #
# Run reports
# --------------------------------------------------------------------------- #
def _stage_list(doc: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    stages = doc.get("stages")
    if not isinstance(stages, list):
        return []
    return [s for s in stages if isinstance(s, Mapping)]


def _summarize_report(doc: Mapping[str, Any], label: str) -> dict[str, Any]:
    stages = _stage_list(doc)

    shots: dict[str, list[Mapping[str, Any]]] = {}
    for s in stages:
        sid = s.get("shot_id")
        if isinstance(sid, str) and sid:
            shots.setdefault(sid, []).append(s)
    real_shots = {
        sid: rows
        for sid, rows in shots.items()
        if any(str(r.get("stage", "")) not in _ROLLUP_STAGES for r in rows)
    }
    passed_shots = sum(1 for rows in real_shots.values() if all(r.get("passed") is True for r in rows))
    total_shots = len(real_shots)
    if not stages and isinstance(doc.get("total_shots"), (int, float)):
        total_shots = _int(doc.get("total_shots"))
        passed_shots = min(total_shots, _int(doc.get("passed_shots", total_shots)))

    if "total_stages" in doc:
        total_stages = _int(doc.get("total_stages"))
        passed_stages = _int(doc.get("passed_stages"))
        failed_stages = _int(doc.get("failed_stages", total_stages - passed_stages))
    else:
        total_stages = len(stages)
        passed_stages = sum(1 for s in stages if s.get("passed") is True)
        failed_stages = total_stages - passed_stages

    if "cache_hits" in doc or "cache_misses" in doc:
        hits = _int(doc.get("cache_hits"))
        misses = _int(doc.get("cache_misses"))
        unknown = _int(doc.get("cache_unknown", max(0, total_stages - hits - misses)))
    else:
        hits = sum(1 for s in stages if s.get("cache") == "hit" or s.get("cache") is True)
        misses = sum(1 for s in stages if s.get("cache") == "miss" or s.get("cache") is False)
        unknown = max(0, len(stages) - hits - misses)

    if "total_duration_s" in doc:
        duration = _num(doc.get("total_duration_s"))
    else:
        duration = sum(_num(s.get("duration_s")) for s in stages)

    if "total_spend_usd" in doc:
        spend = _num(doc.get("total_spend_usd"))
    else:
        spend = sum(_num(s.get("cost_usd")) for s in stages)

    triggers = doc.get("fallback_triggers")
    fallback = len(triggers) if isinstance(triggers, list) else _int(triggers)

    return {
        "report": label,
        "total_shots": total_shots,
        "passed_shots": passed_shots,
        "failed_shots": total_shots - passed_shots,
        "total_stages": total_stages,
        "passed_stages": passed_stages,
        "failed_stages": failed_stages,
        "cache_hits": hits,
        "cache_misses": misses,
        "cache_unknown": unknown,
        "cache_hit_rate": _rate(hits, hits + misses),
        "total_duration_s": round(duration, 3),
        "spend_usd": round(spend, 6),
        "fallback_triggers": fallback,
    }


def _load_reports(report_paths: Any) -> tuple[list[dict[str, Any]], list[str]]:
    paths = _as_paths(report_paths, "report_paths")
    seen: set[Path] = set()
    rows: list[dict[str, Any]] = []
    duplicates: list[str] = []
    for p in paths:
        try:
            key = p.resolve()
        except OSError:
            key = p
        if key in seen:
            duplicates.append(_label(p))
            continue
        seen.add(key)
        text = _read_text(p, "run report")
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as exc:
            raise TelemetryInputError(f"run report {_label(p)}: invalid JSON") from exc
        docs = doc if isinstance(doc, list) else [doc]
        for idx, item in enumerate(docs):
            if not isinstance(item, Mapping):
                raise TelemetryInputError(f"run report {_label(p)}: expected a JSON object")
            label = _label(p) if not isinstance(doc, list) else f"{_label(p)}#{idx + 1}"
            rows.append(_summarize_report(item, label))
    rows.sort(key=lambda r: (r["report"], json.dumps(r, sort_keys=True)))
    return rows, sorted(duplicates)


# --------------------------------------------------------------------------- #
# Cost ledger
# --------------------------------------------------------------------------- #
def _ledger_entries(doc: Any) -> list[Mapping[str, Any]] | None:
    if isinstance(doc, Mapping):
        entries = doc.get("entries")
        if isinstance(entries, list):
            return [e for e in entries if isinstance(e, Mapping)]
        return [doc]
    if isinstance(doc, list):
        out: list[Mapping[str, Any]] = []
        for item in doc:
            if isinstance(item, Mapping) and isinstance(item.get("entries"), list):
                out.extend(e for e in item["entries"] if isinstance(e, Mapping))
            elif isinstance(item, Mapping):
                out.append(item)
        return out
    return None


def _entry_actual(e: Mapping[str, Any]) -> float:
    for k in ("actual_usd", "cost_usd", "amount_usd"):
        if k in e:
            return _num(e[k])
    return 0.0


def _entry_estimated(e: Mapping[str, Any]) -> float:
    for k in ("estimated_usd", "estimate_usd"):
        if k in e:
            return _num(e[k])
    return 0.0


def _load_ledger(ledger_path: Any) -> dict[str, Any] | None:
    if ledger_path is None:
        return None
    if not isinstance(ledger_path, (str, Path)):
        raise TypeError("ledger_path must be a path or None")
    p = Path(ledger_path)
    doc, is_jsonl = _parse_json_or_jsonl(_read_text(p, "cost ledger"), p, "cost ledger")
    entries = _ledger_entries(doc)
    if entries is None:
        raise TelemetryInputError(f"cost ledger {_label(p)}: expected a JSON object or array")

    summary = doc if isinstance(doc, Mapping) and not is_jsonl else None
    if summary is not None and "total_actual_usd" in summary:
        actual = _num(summary.get("total_actual_usd"))
    else:
        actual = sum(_entry_actual(e) for e in entries)
    if summary is not None and "total_estimated_usd" in summary:
        estimated = _num(summary.get("total_estimated_usd"))
    else:
        estimated = sum(_entry_estimated(e) for e in entries)

    by_provider: dict[str, dict[str, Any]] = {}
    for e in entries:
        name = _scrub(e.get("provider", "unknown")) if isinstance(e.get("provider", "unknown"), str) else "unknown"
        slot = by_provider.setdefault(name, {"entry_count": 0, "actual_usd": 0.0})
        slot["entry_count"] += 1
        slot["actual_usd"] = round(slot["actual_usd"] + _entry_actual(e), 6)

    violations: list[str] = []
    gate: bool | None = None
    if summary is not None:
        raw = summary.get("violations")
        if isinstance(raw, list):
            violations = sorted(_scrub(v) for v in raw)
        if isinstance(summary.get("passed_budget_gate"), bool):
            gate = summary["passed_budget_gate"]
    paid_entries = sum(1 for e in entries if _entry_actual(e) > 0.0)

    return {
        "ledger": _label(p),
        "format": "jsonl" if is_jsonl else "json",
        "entry_count": len(entries),
        "total_estimated_usd": round(estimated, 6),
        "total_actual_usd": round(actual, 6),
        "paid_entries": paid_entries,
        "passed_budget_gate": gate,
        "violations": violations,
        "by_provider": {k: by_provider[k] for k in sorted(by_provider)},
    }


# --------------------------------------------------------------------------- #
# Event log
# --------------------------------------------------------------------------- #
def _event_of(row: Any) -> Mapping[str, Any] | None:
    if not isinstance(row, Mapping):
        return None
    inner = row.get(_ENVELOPE_EVENT_KEY)
    if isinstance(inner, Mapping) and "event_type" in inner:
        return inner
    if "event_type" in row:
        return row
    return None


def _load_events(event_log_path: Any) -> dict[str, Any] | None:
    if event_log_path is None:
        return None
    if not isinstance(event_log_path, (str, Path)):
        raise TypeError("event_log_path must be a path or None")
    p = Path(event_log_path)
    doc, _ = _parse_json_or_jsonl(_read_text(p, "event log"), p, "event log")
    rows = doc if isinstance(doc, list) else [doc]
    by_type: dict[str, int] = {}
    by_stage: dict[str, int] = {}
    shots: set[str] = set()
    count = 0
    invalid = 0
    signed = 0
    for row in rows:
        ev = _event_of(row)
        if ev is None or not isinstance(ev.get("event_type"), str):
            invalid += 1
            continue
        count += 1
        if isinstance(row, Mapping) and isinstance(row.get("signature"), str):
            signed += 1
        etype = _scrub(ev["event_type"])
        by_type[etype] = by_type.get(etype, 0) + 1
        stage = ev.get("stage")
        if isinstance(stage, str):
            s = _scrub(stage)
            by_stage[s] = by_stage.get(s, 0) + 1
        sid = ev.get("shot_id")
        if isinstance(sid, str) and sid:
            shots.add(sid)
    failed = sum(n for t, n in by_type.items() if t.endswith(".failed") or t.endswith(".error"))
    return {
        "event_log": _label(p),
        "event_count": count,
        "invalid_lines": invalid,
        "signed_events": signed,
        "distinct_shots": len(shots),
        "failed_events": failed,
        "by_event_type": {k: by_type[k] for k in sorted(by_type)},
        "by_stage": {k: by_stage[k] for k in sorted(by_stage)},
    }


# --------------------------------------------------------------------------- #
# Aggregation
# --------------------------------------------------------------------------- #
def aggregate_run_reports(
    report_paths: Any,
    ledger_path: str | Path | None = None,
    event_log_path: str | Path | None = None,
) -> WeeklyDigest:
    """Aggregate local run reports, an optional cost ledger, and an optional event log.

    `report_paths` is a path or an iterable of paths to JSON run reports.
    Raises `FileNotFoundError` for a missing input and `TelemetryInputError`
    (a `ValueError`) for unreadable or unsupported content. Error messages name
    files by file name only.
    """
    rows, duplicates = _load_reports(report_paths)
    ledger = _load_ledger(ledger_path)
    events = _load_events(event_log_path)

    total_shots = sum(r["total_shots"] for r in rows)
    passed_shots = sum(r["passed_shots"] for r in rows)
    total_stages = sum(r["total_stages"] for r in rows)
    passed_stages = sum(r["passed_stages"] for r in rows)
    failed_stages = sum(r["failed_stages"] for r in rows)
    hits = sum(r["cache_hits"] for r in rows)
    misses = sum(r["cache_misses"] for r in rows)
    unknown = sum(r["cache_unknown"] for r in rows)
    report_spend = round(sum(r["spend_usd"] for r in rows), 6)
    spend = ledger["total_actual_usd"] if ledger is not None else report_spend

    metrics = ProductionMetrics(
        report_count=len(rows),
        total_shots=total_shots,
        passed_shots=passed_shots,
        failed_shots=total_shots - passed_shots,
        shot_pass_rate=_rate(passed_shots, total_shots),
        shot_fail_rate=_rate(total_shots - passed_shots, total_shots),
        total_stages=total_stages,
        passed_stages=passed_stages,
        failed_stages=failed_stages,
        stage_pass_rate=_rate(passed_stages, total_stages),
        stage_fail_rate=_rate(failed_stages, total_stages),
        cache_hits=hits,
        cache_misses=misses,
        cache_unknown=unknown,
        cache_hit_rate=_rate(hits, hits + misses),
        total_duration_s=round(sum(r["total_duration_s"] for r in rows), 3),
        fallback_triggers=sum(r["fallback_triggers"] for r in rows),
        report_spend_usd=report_spend,
        ledger_present=ledger is not None,
        ledger_entries=0 if ledger is None else int(ledger["entry_count"]),
        ledger_estimated_usd=0.0 if ledger is None else float(ledger["total_estimated_usd"]),
        ledger_actual_usd=0.0 if ledger is None else float(ledger["total_actual_usd"]),
        total_spend_usd=round(spend, 6),
        zero_spend=round(spend, 6) == 0.0,
        event_log_present=events is not None,
        event_count=0 if events is None else int(events["event_count"]),
    )
    return WeeklyDigest(
        metrics=metrics,
        reports=tuple(rows),
        duplicate_reports=tuple(duplicates),
        ledger=ledger,
        events=events,
    )


# --------------------------------------------------------------------------- #
# Markdown
# --------------------------------------------------------------------------- #
def _pct(value: Any) -> str:
    return f"{_num(value) * 100:.1f}%"


def _usd(value: Any) -> str:
    return f"{_num(value):.4f}"


def _digest_dict(digest: Any) -> dict[str, Any]:
    if isinstance(digest, WeeklyDigest):
        return digest.to_dict()
    if isinstance(digest, Mapping):
        return dict(digest)
    raise TypeError("digest must be a WeeklyDigest or a mapping")


def render_digest_markdown(digest: WeeklyDigest | Mapping[str, Any]) -> str:
    """Render a `WeeklyDigest` (or its dict form) as deterministic Markdown."""
    d = _digest_dict(digest)
    m = d.get("metrics")
    if isinstance(m, ProductionMetrics):
        m = m.to_dict()
    if not isinstance(m, Mapping):
        m = {}

    lines = [
        "# Weekly Production Digest",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Reports | {_int(m.get('report_count'))} |",
        f"| Total shots | {_int(m.get('total_shots'))} |",
        f"| Passed shots | {_int(m.get('passed_shots'))} |",
        f"| Failed shots | {_int(m.get('failed_shots'))} |",
        f"| Shot pass rate | {_pct(m.get('shot_pass_rate'))} |",
        f"| Shot fail rate | {_pct(m.get('shot_fail_rate'))} |",
        f"| Total stages | {_int(m.get('total_stages'))} |",
        f"| Passed stages | {_int(m.get('passed_stages'))} |",
        f"| Failed stages | {_int(m.get('failed_stages'))} |",
        f"| Stage pass rate | {_pct(m.get('stage_pass_rate'))} |",
        f"| Stage fail rate | {_pct(m.get('stage_fail_rate'))} |",
        f"| Cache hits | {_int(m.get('cache_hits'))} |",
        f"| Cache misses | {_int(m.get('cache_misses'))} |",
        f"| Cache unknown | {_int(m.get('cache_unknown'))} |",
        f"| Cache hit rate | {_pct(m.get('cache_hit_rate'))} |",
        f"| Total duration (s) | {_num(m.get('total_duration_s')):.3f} |",
        f"| Fallback triggers | {_int(m.get('fallback_triggers'))} |",
        f"| Events | {_int(m.get('event_count'))} |",
        "",
        "## Spend",
        "",
        f"- Run report spend (USD): {_usd(m.get('report_spend_usd'))}",
    ]
    if m.get("ledger_present"):
        lines.extend(
            [
                f"- Ledger estimated (USD): {_usd(m.get('ledger_estimated_usd'))}",
                f"- Ledger actual (USD): {_usd(m.get('ledger_actual_usd'))}",
                f"- Ledger entries: {_int(m.get('ledger_entries'))}",
            ]
        )
    else:
        lines.append("- Cost ledger: not provided")
    source = "cost ledger" if m.get("ledger_present") else "run reports"
    total = _usd(m.get("total_spend_usd"))
    if m.get("zero_spend", True):
        lines.append(f"- Spend summary: $0 ({total} USD from {source}); zero-cost local production.")
    else:
        lines.append(f"- Spend summary: {total} USD from {source}; paid spend recorded.")

    ledger = d.get("ledger")
    if isinstance(ledger, Mapping):
        gate = ledger.get("passed_budget_gate")
        if isinstance(gate, bool):
            lines.append(f"- Budget gate: {'PASS' if gate else 'FAIL'}")
        lines.append(f"- Ledger file: {_cell(ledger.get('ledger', ''))}")
        by_provider = ledger.get("by_provider")
        if isinstance(by_provider, Mapping) and by_provider:
            lines.extend(
                ["", "| Provider | Entries | Actual (USD) |", "| --- | --- | --- |"]
            )
            for name in sorted(by_provider, key=str):
                p = by_provider[name]
                p = p if isinstance(p, Mapping) else {}
                lines.append(f"| {_cell(name)} | {_int(p.get('entry_count'))} | {_usd(p.get('actual_usd'))} |")
        violations = ledger.get("violations")
        if isinstance(violations, list) and violations:
            lines.extend(["", "Ledger violations:", ""])
            lines.extend(f"- {_cell(v)}" for v in violations)

    lines.extend(["", "## Reports", ""])
    reports = d.get("reports")
    if isinstance(reports, (list, tuple)) and reports:
        lines.extend(
            [
                "| Report | Shots | Passed | Failed | Stages | Cache hit rate | Duration (s) | Spend (USD) |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for r in reports:
            if not isinstance(r, Mapping):
                continue
            lines.append(
                f"| {_cell(r.get('report', ''))} | {_int(r.get('total_shots'))} | "
                f"{_int(r.get('passed_shots'))} | {_int(r.get('failed_shots'))} | "
                f"{_int(r.get('total_stages'))} | {_pct(r.get('cache_hit_rate'))} | "
                f"{_num(r.get('total_duration_s')):.3f} | {_usd(r.get('spend_usd'))} |"
            )
    else:
        lines.append("None.")
    dups = d.get("duplicate_reports")
    if isinstance(dups, (list, tuple)) and dups:
        lines.extend(["", "Duplicate report paths counted once: " + ", ".join(_cell(x) for x in dups)])

    lines.extend(["", "## Events", ""])
    events = d.get("events")
    if isinstance(events, Mapping):
        lines.extend(
            [
                f"- Event log: {_cell(events.get('event_log', ''))}",
                f"- Events: {_int(events.get('event_count'))}",
                f"- Signed envelopes: {_int(events.get('signed_events'))}",
                f"- Failed events: {_int(events.get('failed_events'))}",
                f"- Distinct shots: {_int(events.get('distinct_shots'))}",
                f"- Invalid lines: {_int(events.get('invalid_lines'))}",
            ]
        )
        by_type = events.get("by_event_type")
        if isinstance(by_type, Mapping) and by_type:
            lines.extend(["", "| Event type | Count |", "| --- | --- |"])
            for name in sorted(by_type, key=str):
                lines.append(f"| {_cell(name)} | {_int(by_type[name])} |")
        by_stage = events.get("by_stage")
        if isinstance(by_stage, Mapping) and by_stage:
            lines.extend(["", "| Stage | Events |", "| --- | --- |"])
            for name in sorted(by_stage, key=str):
                lines.append(f"| {_cell(name)} | {_int(by_stage[name])} |")
    else:
        lines.append("Event log not provided.")
    return _scrub_markdown("\n".join(lines) + "\n")


def _scrub_markdown(text: str) -> str:
    return _ABS_TOKEN.sub(_EXTERNAL, text)
