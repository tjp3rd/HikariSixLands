"""Deterministic cost ledger built from StageReceipt files or in-memory receipts.

The ledger compares estimated and actual spend per receipt, groups spend by
provider, and evaluates a budget gate. It reads only local files and never
calls a network or paid API.

Receipt sources accepted by :func:`build_cost_ledger`:

- a directory: every ``*.receipt.json`` below it is read in sorted POSIX path
  order. When the directory is an outer run directory that nests
  ``runs/receipts/``, that canonical store plus the sibling ``dailies/``
  assemble receipts are used, and copies elsewhere under the directory are
  ignored;
- a single ``*.receipt.json`` file;
- one receipt mapping, or a sequence of receipt mappings and/or file paths.

Cost fields: ``actual_cost_usd`` (alias ``actual_usd``) is the actual spend and
falls back to the StageReceipt ``cost_usd``; ``estimated_cost_usd`` (alias
``estimated_usd``) is the estimate and falls back to the actual spend when no
estimate was recorded, so a plain StageReceipt has zero variance. The provider
is read from ``provider`` and defaults to ``"unknown"``.

Every path in the ledger is relative to the scanned directory (or the file
name for a single file); receipts given in memory carry no path.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

__all__ = ["CostEntry", "CostLedgerReport", "build_cost_ledger"]

RECEIPT_SUFFIX = ".receipt.json"
RECEIPTS_DIR_NAME = "receipts"
RUNS_DIR_NAME = "runs"
DAILIES_DIR_NAME = "dailies"
UNKNOWN_PROVIDER = "unknown"
_RECEIPT_KEYS = ("shot_id", "stage")
_SKIP_DIR_NAMES = {"__pycache__", ".git"}
_QUANTUM = Decimal("0.0001")
_ABS_TOKEN = re.compile(r"(?:[A-Za-z]:[\\/]|/)[^\s'\"()\[\]<>,;]*")
_EXTERNAL = "<external>"


def _money(value: Decimal) -> float:
    """Round to 4 decimal places (hundredths of a cent), half away from zero."""
    return float(value.quantize(_QUANTUM, rounding=ROUND_HALF_UP))


def _to_decimal(value: Any) -> Decimal | None:
    """Finite non-negative Decimal from a JSON number, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value < 0:
        return None
    return Decimal(str(value))


def _portable(text: Any) -> str:
    """Replace absolute path tokens in a label with ``<external>``."""
    s = str(text)

    def repl(m: re.Match[str]) -> str:
        token = m.group(0)
        start = m.start()
        if start > 0 and (s[start - 1].isalnum() or s[start - 1] in "._\\-"):
            return token
        return _EXTERNAL

    return _ABS_TOKEN.sub(repl, s)


def _cell(text: Any) -> str:
    return _portable(text).replace("|", "\\|").replace("\n", " ")


def _usd(value: float) -> str:
    return f"{value:.4f}"


@dataclass
class CostEntry:
    """One receipt's estimated and actual spend."""

    shot_id: str
    stage: str
    provider: str
    estimated_usd: float
    actual_usd: float
    variance_usd: float
    receipt: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "stage": self.stage,
            "provider": self.provider,
            "estimated_usd": self.estimated_usd,
            "actual_usd": self.actual_usd,
            "variance_usd": self.variance_usd,
            "receipt": self.receipt,
        }


@dataclass
class CostLedgerReport:
    """Aggregated estimated vs. actual spend and the budget gate result."""

    total_estimated_usd: float
    total_actual_usd: float
    variance_usd: float
    allow_paid: bool
    budget_cap_usd: float
    passed_budget_gate: bool
    violations: list[str] = field(default_factory=list)
    by_provider: dict[str, dict[str, Any]] = field(default_factory=dict)
    entries: list[CostEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable ledger; ``json.dumps(..., sort_keys=True)`` is deterministic."""
        return {
            "total_estimated_usd": self.total_estimated_usd,
            "total_actual_usd": self.total_actual_usd,
            "variance_usd": self.variance_usd,
            "allow_paid": bool(self.allow_paid),
            "budget_cap_usd": self.budget_cap_usd,
            "passed_budget_gate": bool(self.passed_budget_gate),
            "entry_count": len(self.entries),
            "violations": list(self.violations),
            "by_provider": {k: dict(v) for k, v in self.by_provider.items()},
            "entries": [e.to_dict() for e in self.entries],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"

    def to_markdown(self) -> str:
        verdict = "PASS" if self.passed_budget_gate else "FAIL"
        lines = [
            "# Cost Ledger",
            "",
            f"- Budget gate: **{verdict}**",
            f"- Paid spend allowed: {'yes' if self.allow_paid else 'no'}",
            f"- Budget cap (USD): {_usd(self.budget_cap_usd)}",
            f"- Total estimated (USD): {_usd(self.total_estimated_usd)}",
            f"- Total actual (USD): {_usd(self.total_actual_usd)}",
            f"- Variance, actual minus estimated (USD): {_usd(self.variance_usd)}",
            f"- Receipts counted: {len(self.entries)}",
            "",
            "## By Provider",
            "",
        ]
        if self.by_provider:
            lines.extend(
                [
                    "| Provider | Receipts | Estimated (USD) | Actual (USD) | Variance (USD) |",
                    "| --- | --- | --- | --- | --- |",
                ]
            )
            for name, p in self.by_provider.items():
                lines.append(
                    f"| {_cell(name)} | {p['entry_count']} | {_usd(p['estimated_usd'])} | "
                    f"{_usd(p['actual_usd'])} | {_usd(p['variance_usd'])} |"
                )
        else:
            lines.append("None.")
        lines.extend(["", "## Entries", ""])
        if self.entries:
            lines.extend(
                [
                    "| Shot | Stage | Provider | Estimated (USD) | Actual (USD) | Variance (USD) | Receipt |",
                    "| --- | --- | --- | --- | --- | --- | --- |",
                ]
            )
            for e in self.entries:
                lines.append(
                    f"| {_cell(e.shot_id)} | {_cell(e.stage)} | {_cell(e.provider)} | {_usd(e.estimated_usd)} | "
                    f"{_usd(e.actual_usd)} | {_usd(e.variance_usd)} | {_cell(e.receipt)} |"
                )
        else:
            lines.append("None.")
        lines.extend(["", "## Violations", ""])
        lines.extend([f"- {_cell(v)}" for v in self.violations] or ["None."])
        return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Receipt loading
# --------------------------------------------------------------------------- #
def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _is_receipt(doc: Any) -> bool:
    return isinstance(doc, dict) and all(isinstance(doc.get(k), str) and doc.get(k) for k in _RECEIPT_KEYS)


def _walk_receipts(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES and not Path(dirpath, d).is_symlink())
        for name in sorted(filenames):
            p = Path(dirpath, name)
            if name.endswith(RECEIPT_SUFFIX) and p.is_file() and not p.is_symlink():
                found.append(p)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def _scan_root_files(root: Path) -> list[Path]:
    """Receipt files under ``root``, applying ``runs/receipts/`` canonical precedence."""
    files = _walk_receipts(root)
    nested = root / RUNS_DIR_NAME / RECEIPTS_DIR_NAME
    if root.name != RECEIPTS_DIR_NAME and nested.is_dir():
        keep_roots = (nested, root / DAILIES_DIR_NAME)
        files = [f for f in files if any(f.is_relative_to(k) for k in keep_roots if k.is_dir())]
    return files


def _load_sources(source: Any) -> tuple[list[tuple[str, Any]], Path | None]:
    """Return ``(label, document)`` pairs in deterministic order and the scan root."""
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


def _pick(doc: dict[str, Any], keys: tuple[str, ...]) -> tuple[bool, Any]:
    for k in keys:
        if k in doc and doc[k] is not None:
            return True, doc[k]
    return False, None


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #
def build_cost_ledger(
    receipts_or_dir: Any,
    *,
    allow_paid: bool = False,
    budget_cap_usd: float = 0.0,
) -> CostLedgerReport:
    """Aggregate estimated vs. actual spend and evaluate the budget gate.

    Duplicate receipts for the same ``(shot_id, stage)`` are counted once: the
    copy under ``runs/receipts/`` wins, then one under ``receipts/``, then the
    first in discovery order.

    Budget gate:

    - ``allow_paid=False`` hard-enforces $0.00: any receipt with a non-zero
      estimated or actual cost is a violation;
    - ``allow_paid=True``: total actual and total estimated spend must each be
      at most ``budget_cap_usd``;
    - malformed receipts, invalid cost values, and an invalid
      ``budget_cap_usd`` are violations.

    ``passed_budget_gate`` is true only when there are no violations.
    """
    allow_paid = allow_paid is True
    violations: list[str] = []
    cap = _to_decimal(budget_cap_usd)
    if cap is None:
        violations.append("invalid budget_cap_usd: must be a finite non-negative number; treated as 0.0")
        cap = Decimal(0)

    sources, root = _load_sources(receipts_or_dir)

    # Choose one receipt per (shot_id, stage): lowest precedence rank, then order.
    chosen: dict[tuple[str, str], tuple[int, int, str, dict[str, Any]]] = {}
    for order, (label, doc) in enumerate(sources):
        if not _is_receipt(doc):
            violations.append(f"invalid receipt skipped: {label or f'item {order}'}")
            continue
        key = (doc["shot_id"], doc["stage"])
        rank = _priority(label) if root is not None else 2
        prev = chosen.get(key)
        if prev is None or rank < prev[0]:
            chosen[key] = (rank, order, label, doc)

    rows: list[tuple[CostEntry, Decimal, Decimal]] = []
    for (shot_id, stage), (_, _, label, doc) in chosen.items():
        where = f"{_portable(shot_id)}/{_portable(stage)}"
        has_actual, raw_actual = _pick(doc, ("actual_cost_usd", "actual_usd", "cost_usd"))
        actual = _to_decimal(raw_actual) if has_actual else Decimal(0)
        if actual is None:
            violations.append(f"invalid actual cost in receipt {where}: treated as 0.0")
            actual = Decimal(0)
        has_est, raw_est = _pick(doc, ("estimated_cost_usd", "estimated_usd"))
        if has_est:
            estimated = _to_decimal(raw_est)
            if estimated is None:
                violations.append(f"invalid estimated cost in receipt {where}: treated as 0.0")
                estimated = Decimal(0)
        else:
            estimated = actual
        provider = doc.get("provider")
        provider = _portable(provider) if isinstance(provider, str) and provider else UNKNOWN_PROVIDER
        entry = CostEntry(
            shot_id=_portable(shot_id),
            stage=_portable(stage),
            provider=provider,
            estimated_usd=_money(estimated),
            actual_usd=_money(actual),
            variance_usd=_money(actual - estimated),
            receipt=label,
        )
        rows.append((entry, estimated, actual))

    rows.sort(key=lambda r: (r[0].shot_id, r[0].stage, r[0].provider, r[0].receipt))
    entries = [r[0] for r in rows]

    total_est = sum((r[1] for r in rows), Decimal(0))
    total_act = sum((r[2] for r in rows), Decimal(0))

    by_provider: dict[str, dict[str, Any]] = {}
    for name in sorted({e.provider for e in entries}):
        group = [r for r in rows if r[0].provider == name]
        est = sum((r[1] for r in group), Decimal(0))
        act = sum((r[2] for r in group), Decimal(0))
        by_provider[name] = {
            "entry_count": len(group),
            "estimated_usd": _money(est),
            "actual_usd": _money(act),
            "variance_usd": _money(act - est),
        }

    if not allow_paid:
        for e, est, act in rows:
            if est != 0 or act != 0:
                violations.append(
                    f"paid spend while allow_paid is false: {e.shot_id}/{e.stage} "
                    f"estimated {_usd(_money(est))} actual {_usd(_money(act))} USD"
                )
    else:
        if total_act > cap:
            violations.append(
                f"total actual spend {_usd(_money(total_act))} USD exceeds budget cap {_usd(_money(cap))} USD"
            )
        if total_est > cap:
            violations.append(
                f"total estimated spend {_usd(_money(total_est))} USD exceeds budget cap {_usd(_money(cap))} USD"
            )

    return CostLedgerReport(
        total_estimated_usd=_money(total_est),
        total_actual_usd=_money(total_act),
        variance_usd=_money(total_act - total_est),
        allow_paid=allow_paid,
        budget_cap_usd=_money(cap),
        passed_budget_gate=not violations,
        violations=violations,
        by_provider=by_provider,
        entries=entries,
    )
