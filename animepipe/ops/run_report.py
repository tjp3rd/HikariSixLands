"""Deterministic dailies and run summary built from StageReceipt files and run logs.

The report reads only local files under one run directory and is JSON
serializable. Every path in the report is relative to that run directory, so it
stays valid when the workspace is moved or copied.

Files discovered recursively under ``run_dir``:

- StageReceipt files named ``*.receipt.json``. For ``run`` stages these live at
  ``<runs-dir>/receipts/<shot_id>/<stage>.receipt.json``; for ``assemble`` at
  ``<output-dir>/dailies.receipt.json``. Fields follow
  ``stage_receipt.schema.json``: ``shot_id``, ``stage``, ``input_hash``,
  ``output_paths``, ``output_hashes``, ``stochastic``, ``passed``, ``errors``,
  ``cost_usd``, ``timestamp_utc``, and optional ``fallback_audit``.
- Run logs: JSON objects written by the ``run`` command, carrying ``shot_id``,
  the per-stage ``cache`` map, ``receipts``, ``fallback_ladder`` and
  ``fallback_audit``. A log is used only when each of its receipts matches the
  StageReceipt on disk for the same shot and stage (same ``input_hash`` and
  ``timestamp_utc``), so logs from an older or different run are ignored.

StageReceipt files do not record cache status, so cache hits and misses come
from the latest matching run log of each shot. They also do not record
processing time, so stage durations are estimated from ``timestamp_utc``
(whole-second resolution): each stage lasts from the previous stage receipt
timestamp in the same invocation until its own receipt timestamp. The first
stage of an invocation gets 0.0.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any

__all__ = ["build_run_report", "render_run_report_md"]

RECEIPT_SUFFIX = ".receipt.json"
RECEIPTS_DIR_NAME = "receipts"
_RECEIPT_KEYS = ("shot_id", "stage", "input_hash", "output_paths", "passed", "cost_usd", "timestamp_utc")
_SKIP_DIR_NAMES = {"__pycache__", ".git"}
_ABS_TOKEN = re.compile(r"(?<![\w./\\-])(?:[A-Za-z]:[\\/]|/)[^\s'\"()\[\]<>,;]*")
_EXTERNAL = "<external>"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _is_receipt(doc: Any) -> bool:
    return isinstance(doc, dict) and all(k in doc for k in _RECEIPT_KEYS) and isinstance(doc["output_paths"], list)


def _is_run_log(doc: Any) -> bool:
    return (
        isinstance(doc, dict)
        and isinstance(doc.get("shot_id"), str)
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
    return found


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


# Canonical pipeline stage order for run reports.
_STAGE_RANK_ASSEMBLE = 2
_STAGE_RANKS = {
    "puppet_2d": 0,
    "skinning": 0,
    "render": 0,
    "post": 1,
    "assemble": _STAGE_RANK_ASSEMBLE,
    "dailies": _STAGE_RANK_ASSEMBLE,
}


def _stage_rank(stage: Any) -> int:
    """Rank of a stage in the canonical pipeline order; unknown stages sort last."""
    return _STAGE_RANKS.get(str(stage), 3)


def _parse_ts(value: Any) -> float:
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return 0.0
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return 0.0


def _num(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    v = float(value)
    return v if v == v and abs(v) != float("inf") else 0.0


def _key(shot_id: Any, stage: Any) -> tuple[str, str]:
    return str(shot_id), str(stage)


def _runs_dir_for(receipt_path: Path, receipt: dict[str, Any]) -> Path | None:
    """Runs directory that a run-stage receipt's relative output paths resolve against."""
    parent = receipt_path.parent
    if parent.name == str(receipt.get("shot_id", "")) and parent.parent.name == RECEIPTS_DIR_NAME:
        return parent.parent.parent
    if parent.name == RECEIPTS_DIR_NAME:
        return parent.parent
    return None


def _portable_output(raw: Any, receipt_path: Path, receipt: dict[str, Any], root: Path) -> str | None:
    """Return an output path relative to ``root``, ``_EXTERNAL`` if outside it, or None if unusable."""
    if not isinstance(raw, str) or not raw:
        return None
    p = Path(raw)
    if p.is_absolute():
        candidates = [p]
    elif PureWindowsPath(raw).is_absolute():
        return _EXTERNAL
    else:
        candidates = []
        runs_dir = _runs_dir_for(receipt_path, receipt)
        if runs_dir is not None:
            candidates.append(runs_dir / p)
        candidates.extend([receipt_path.parent / p, root / p])
    if p.is_absolute():
        # Recorded absolute paths (assemble receipts) point at the original location;
        # after the run directory moves, relocate them by matching a trailing path suffix.
        try:
            inside = p.resolve().is_relative_to(root)
        except OSError:
            inside = False
        if not inside:
            relocated = _relocate_absolute(p, receipt_path, root)
            if relocated is None:
                return _EXTERNAL
            candidates = [relocated]
    chosen = next((c for c in candidates if c.exists()), candidates[0])
    try:
        rel = chosen.resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return _EXTERNAL
    return None if rel == "." else rel


def _relocate_absolute(p: Path, receipt_path: Path, root: Path) -> Path | None:
    """Find where an absolute output path landed inside a moved ``root``."""
    parts = p.parts[1:]
    bases = [receipt_path.parent, root]
    for base in bases:
        cand = base / p.name
        if cand.is_file():
            return cand
    matches: list[Path] = []
    for depth in range(len(parts), 0, -1):
        suffix = Path(*parts[-depth:])
        matches = [c for c in root.rglob(p.name) if c.is_file() and c.parts[-depth:] == suffix.parts]
        if matches:
            break
    if len(matches) == 1:
        return matches[0]
    # Outputs deleted after the move: accept only when the recorded parent folder
    # is the receipt's own folder (assemble receipts sit beside their outputs).
    if not matches and p.parent.name == receipt_path.parent.name:
        return receipt_path.parent / p.name
    return None


def _portable_text(text: str, root: Path) -> str:
    """Rewrite absolute path tokens in free text to paths relative to ``root``."""

    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        trailing = ""
        while token and token[-1] in ".:":
            trailing = token[-1] + trailing
            token = token[:-1]
        p = Path(token)
        if p.is_absolute():
            try:
                rel = p.resolve().relative_to(root).as_posix()
                return (rel if rel != "." else ".") + trailing
            except (ValueError, OSError):
                pass
        return _EXTERNAL + trailing

    return _ABS_TOKEN.sub(repl, text)


def _scrub(value: Any, root: Path) -> Any:
    if isinstance(value, str):
        return _portable_text(value, root)
    if isinstance(value, list):
        return [_scrub(v, root) for v in value]
    if isinstance(value, dict):
        return {str(k): _scrub(v, root) for k, v in value.items()}
    return value


def _matching_logs(
    logs: list[tuple[str, dict[str, Any]]], receipts: dict[tuple[str, str], dict[str, Any]]
) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for rel, doc in logs:
        embedded = [r for r in doc["receipts"] if isinstance(r, dict) and "stage" in r]
        if not embedded:
            continue
        stamps: list[tuple[str, str]] = []
        ok = True
        for r in embedded:
            stored = receipts.get(_key(r.get("shot_id", doc["shot_id"]), r["stage"]))
            if (
                stored is None
                or stored["doc"].get("input_hash") != r.get("input_hash")
                or stored["doc"].get("timestamp_utc") != r.get("timestamp_utc")
            ):
                ok = False
                break
            stamps.append((str(r["stage"]), str(r.get("timestamp_utc"))))
        if not ok:
            continue
        times = [_parse_ts(r.get("timestamp_utc")) for r in embedded]
        ladder = doc.get("fallback_ladder")
        matched.append(
            {
                "log": rel,
                "shot_id": str(doc["shot_id"]),
                "cache": {str(k): v for k, v in doc["cache"].items() if isinstance(v, bool)},
                "stages": [str(r["stage"]) for r in embedded],
                "stamps": tuple(sorted(stamps)),
                "ladder": [a for a in ladder if isinstance(a, dict)] if isinstance(ladder, list) else [],
                "audit": doc.get("fallback_audit") if isinstance(doc.get("fallback_audit"), dict) else None,
                "order": (max(times), rel),
            }
        )
    return matched


def _invocations(matched: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group matching logs per shot; logs describing the same receipts form one invocation."""
    groups: list[list[dict[str, Any]]] = []
    for shot_id in sorted({m["shot_id"] for m in matched}):
        clusters: dict[tuple[tuple[str, str], ...], list[dict[str, Any]]] = {}
        for m in sorted((m for m in matched if m["shot_id"] == shot_id), key=lambda m: m["order"]):
            clusters.setdefault(m["stamps"], []).append(m)
        groups.extend(clusters.values())
    return groups


def build_run_report(run_dir: str | Path) -> dict[str, Any]:
    """Summarize every StageReceipt and matching run log under ``run_dir``.

    The result holds ``total_stages``, ``cache_hits``, ``cache_misses``,
    ``cache_unknown``, ``cache_hit_rate`` (hits over stages with known cache
    status, 0.0 when none are known), ``total_duration_s``,
    ``stage_durations``, ``fallback_triggers``, ``total_spend_usd``,
    ``artifacts`` and per-stage detail in ``stages``. Every path is relative
    to ``run_dir``. Raises ``NotADirectoryError`` if ``run_dir`` is not a directory.
    """
    root = Path(run_dir)
    if not root.is_dir():
        raise NotADirectoryError(f"run_dir is not a directory: {root.name}")
    root = root.resolve()

    # Duplicate receipts (same shot_id + stage) are resolved deterministically:
    # JSON files are walked in sorted POSIX path order, the first valid receipt
    # for a shot+stage wins, and every later duplicate is listed (relative to
    # run_dir) under "invalid_receipts".
    receipts: dict[tuple[str, str], dict[str, Any]] = {}
    logs: list[tuple[str, dict[str, Any]]] = []
    invalid: list[str] = []
    for path in _walk_json(root):
        doc = _read_json(path)
        if path.name.endswith(RECEIPT_SUFFIX):
            if not _is_receipt(doc):
                invalid.append(_rel(path, root))
                continue
            key = _key(doc["shot_id"], doc["stage"])
            if key in receipts:
                invalid.append(_rel(path, root))
                continue
            receipts[key] = {"path": path, "doc": doc}
        elif _is_run_log(doc):
            logs.append((_rel(path, root), doc))

    invocations = _invocations(_matching_logs(logs, receipts))
    cache_status: dict[tuple[str, str], bool] = {}
    invocation_of: dict[tuple[str, str], int] = {}
    latest_logs: list[dict[str, Any]] = []
    for idx, cluster in enumerate(invocations):
        latest = cluster[-1]
        latest_logs.append(latest)
        for m in cluster:
            for stage in m["stages"]:
                if _key(m["shot_id"], stage) in receipts:
                    invocation_of.setdefault(_key(m["shot_id"], stage), idx)
        for stage, hit in latest["cache"].items():
            if _key(latest["shot_id"], stage) in receipts:
                cache_status[_key(latest["shot_id"], stage)] = hit

    # Deterministic order: shots that carry pipeline stages first (by shot_id), then
    # assemble/dailies-only groups; within a shot by canonical stage rank. Wall-clock
    # timestamps (1-second resolution) never decide the order, so stages that finish in
    # the same second cannot flip ("post" before "puppet_2d").
    shot_groups = {shot for shot, _stage in receipts}
    pipeline_shots = {
        shot for shot, stage in receipts if _stage_rank(stage) < _STAGE_RANK_ASSEMBLE
    }

    def _order_key(kv: tuple[tuple[str, str], Any]) -> tuple[int, str, int, str]:
        shot, stage = kv[0]
        group = 0 if shot in pipeline_shots or shot not in shot_groups else 1
        return (group, shot, _stage_rank(stage), stage)

    ordered = sorted(receipts.items(), key=_order_key)

    stages: list[dict[str, Any]] = []
    artifacts: set[str] = set()
    external_artifacts = 0
    total_spend = 0.0
    # Durations are estimated along wall-clock order within each invocation (ties broken
    # by canonical stage rank, never by stage name), independent of the display order.
    durations: dict[tuple[str, str], float] = {}
    prev_in_invocation: dict[int, float] = {}
    chrono = sorted(
        receipts.items(),
        key=lambda kv: (
            _parse_ts(kv[1]["doc"].get("timestamp_utc")),
            _stage_rank(kv[0][1]),
            kv[0][0],
            kv[0][1],
        ),
    )
    for key, rec in chrono:
        ts = _parse_ts(rec["doc"].get("timestamp_utc"))
        inv = invocation_of.get(key, key[0])
        duration = ts - prev_in_invocation[inv] if inv in prev_in_invocation else 0.0
        durations[key] = round(max(0.0, duration), 3)
        prev_in_invocation[inv] = ts

    for key, rec in ordered:
        doc = rec["doc"]
        duration = durations[key]

        stage_artifacts: list[str] = []
        for raw in doc["output_paths"]:
            portable = _portable_output(raw, rec["path"], doc, root)
            if portable is None:
                continue
            if portable == _EXTERNAL:
                external_artifacts += 1
                continue
            stage_artifacts.append(portable)
            artifacts.add(portable)

        hit = cache_status.get(key)
        cost = _num(doc.get("cost_usd"))
        total_spend += cost
        errors = doc.get("errors") if isinstance(doc.get("errors"), list) else []
        stages.append(
            {
                "shot_id": key[0],
                "stage": key[1],
                "receipt": _rel(rec["path"], root),
                "passed": bool(doc.get("passed")),
                "stochastic": bool(doc.get("stochastic", False)),
                "cache": "hit" if hit is True else ("miss" if hit is False else "unknown"),
                "duration_s": duration,
                "cost_usd": round(cost, 6),
                "timestamp_utc": str(doc.get("timestamp_utc", "")),
                "artifacts": sorted(set(stage_artifacts)),
                "errors": [_portable_text(e, root) for e in errors if isinstance(e, str)],
            }
        )

    triggers: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add_trigger(shot_id: str, stage: str | None, audit: Any, source: str) -> None:
        if not isinstance(audit, dict):
            return
        entry = {
            "shot_id": shot_id,
            "stage": stage,
            "rung": audit.get("rung"),
            "action": _scrub(audit.get("action"), root),
            "reason": _scrub(audit.get("reason"), root),
            "trigger_hash": audit.get("trigger_hash"),
            "source": source,
        }
        ident = json.dumps(
            [shot_id, entry["rung"], entry["action"], entry["reason"], entry["trigger_hash"]],
            sort_keys=True,
            default=str,
        )
        if ident not in seen:
            seen.add(ident)
            triggers.append(entry)

    for key, rec in ordered:
        add_trigger(key[0], key[1], rec["doc"].get("fallback_audit"), _rel(rec["path"], root))
    for latest in sorted(latest_logs, key=lambda m: m["log"]):
        for audit in latest["ladder"]:
            add_trigger(latest["shot_id"], None, audit, latest["log"])
        add_trigger(latest["shot_id"], None, latest["audit"], latest["log"])
    triggers.sort(key=lambda t: (t["shot_id"], _num(t["rung"]), str(t["action"])))

    total = len(stages)
    hits = sum(1 for s in stages if s["cache"] == "hit")
    misses = sum(1 for s in stages if s["cache"] == "miss")
    known = hits + misses
    return {
        "run_dir": ".",
        "total_stages": total,
        "passed_stages": sum(1 for s in stages if s["passed"]),
        "failed_stages": sum(1 for s in stages if not s["passed"]),
        "cache_hits": hits,
        "cache_misses": misses,
        "cache_unknown": total - known,
        "cache_hit_rate": round(hits / known, 6) if known else 0.0,
        "total_duration_s": round(sum(s["duration_s"] for s in stages), 3),
        "duration_source": "receipt_timestamp_estimate",
        "stage_durations": [
            {"shot_id": s["shot_id"], "stage": s["stage"], "duration_s": s["duration_s"]} for s in stages
        ],
        "fallback_triggers": triggers,
        "total_spend_usd": round(total_spend, 6),
        "artifacts": sorted(artifacts),
        "external_artifacts": external_artifacts,
        "stages": stages,
        "run_logs": sorted(m["log"] for m in latest_logs),
        "invalid_receipts": sorted(invalid),
    }


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_run_report_md(report: dict[str, Any]) -> str:
    """Render a report dict from ``build_run_report`` as Markdown."""
    lines = [
        "# Run Report",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Total stages | {int(_num(report.get('total_stages')))} |",
        f"| Passed stages | {int(_num(report.get('passed_stages')))} |",
        f"| Failed stages | {int(_num(report.get('failed_stages')))} |",
        f"| Cache hits | {int(_num(report.get('cache_hits')))} |",
        f"| Cache misses | {int(_num(report.get('cache_misses')))} |",
        f"| Cache unknown | {int(_num(report.get('cache_unknown')))} |",
        f"| Cache hit rate | {_num(report.get('cache_hit_rate')) * 100:.1f}% |",
        f"| Total duration (s, estimated) | {_num(report.get('total_duration_s')):.3f} |",
        f"| Total spend (USD) | {_num(report.get('total_spend_usd')):.4f} |",
        f"| Fallback triggers | {len(report.get('fallback_triggers') or [])} |",
        "",
        "## Stages",
        "",
        "| Shot | Stage | Passed | Cache | Duration (s) | Cost (USD) | Receipt |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in report.get("stages") or []:
        lines.append(
            f"| {_cell(s.get('shot_id', ''))} | {_cell(s.get('stage', ''))} | "
            f"{'yes' if s.get('passed') else 'no'} | {_cell(s.get('cache', 'unknown'))} | "
            f"{_num(s.get('duration_s')):.3f} | {_num(s.get('cost_usd')):.4f} | {_cell(s.get('receipt', ''))} |"
        )
    lines.extend(["", "## Fallback Triggers", ""])
    triggers = report.get("fallback_triggers") or []
    if triggers:
        lines.extend(["| Shot | Rung | Action | Reason |", "| --- | --- | --- | --- |"])
        for t in triggers:
            lines.append(
                f"| {_cell(t.get('shot_id', ''))} | {_cell(t.get('rung', ''))} | "
                f"{_cell(t.get('action', ''))} | {_cell(t.get('reason', ''))} |"
            )
    else:
        lines.append("None.")
    lines.extend(["", "## Artifacts", ""])
    artifacts = report.get("artifacts") or []
    lines.extend([f"- {_cell(a)}" for a in artifacts] or ["None."])
    external = int(_num(report.get("external_artifacts")))
    if external:
        lines.extend(["", f"{external} artifact(s) outside the run directory omitted."])
    invalid = report.get("invalid_receipts") or []
    if invalid:
        lines.extend(["", "## Invalid or Duplicate Receipts", ""])
        lines.extend(f"- {_cell(p)}" for p in invalid)
    return "\n".join(lines) + "\n"
