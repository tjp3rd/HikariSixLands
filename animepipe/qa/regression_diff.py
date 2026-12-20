"""qa/regression_diff: compare a candidate shot's QA metrics against a Keeper baseline.

Pure, offline, deterministic comparison of two receipt-like dictionaries (or two
JSON receipt files). The report lists one MetricDrift per compared metric and
never contains absolute machine-local workspace paths.

Accepted inputs (all fields optional):
  - Keeper handoff receipts (ops.keeper.mark_keeper): "shot_id", "output_path",
    "sha256", ... plus any QA metrics attached later.
  - "qa" command output: top-level "passed", nested "clip" (frame_metrics
    ClipQAReport) and "audio" (audio_metrics AudioQAReport).
  - Flat ClipQAReport / AudioQAReport dictionaries, or a nested "metrics" dict.

Metric lookup: each metric is searched by alias, in alias order, at the top
level first and then inside the nested containers "metrics", "qa", "clip",
"video", "frame_metrics", "audio", "audio_metrics", "keeper", "baseline",
"continuity". A metric is compared only when both sides provide a usable value.

Numeric metrics regress when abs(candidate - baseline) > tolerance (a delta
exactly equal to the tolerance passes). Shot status regresses when the baseline
passed but the candidate did not.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_TOLERANCES",
    "MetricDrift",
    "RegressionDiffError",
    "RegressionDiffReport",
    "diff_against_keeper",
    "diff_receipt_files",
]

# Default absolute tolerances.
#   luma: mean luma on the 0-255 scale (about 2 levels).
#   duration: seconds; matches audio_metrics.MAX_AV_DRIFT_S (0.1 s).
#   loudness: LU (LUFS difference).
#   palette: palette/chroma distance on a 0-1 scale.
DEFAULT_TOLERANCES: dict[str, float] = {
    "luma": 2.0,
    "duration": 0.1,
    "loudness": 1.0,
    "palette": 0.05,
}

_NUMERIC_METRICS: tuple[str, ...] = ("luma", "duration", "loudness", "palette")
_STATUS_METRIC = "status"
_ALL_METRICS: tuple[str, ...] = (*_NUMERIC_METRICS, _STATUS_METRIC)

_ALIASES: dict[str, tuple[str, ...]] = {
    "luma": ("mean_luma", "luma", "luminance", "mean_luminance", "avg_luma", "average_luma"),
    "duration": ("duration_s", "duration", "duration_seconds"),
    "loudness": ("loudness_lufs", "integrated_lufs", "lufs", "loudness"),
    "palette": (
        "palette_distance",
        "palette",
        "chroma",
        "mean_chroma",
        "chroma_distance",
        "saturation",
        "mean_saturation",
        "palette_jump",
    ),
}

_CONTAINERS: tuple[str, ...] = (
    "metrics",
    "qa",
    "clip",
    "video",
    "frame_metrics",
    "audio",
    "audio_metrics",
    "keeper",
    "baseline",
    "continuity",
)

_STATUS_KEYS: tuple[str, ...] = ("passed", "status")
_PASSING_STATUSES: frozenset[str] = frozenset(
    {"pass", "passed", "ok", "success", "succeeded", "keeper", "accepted", "true"}
)
_FAILING_STATUSES: frozenset[str] = frozenset(
    {"fail", "failed", "error", "rejected", "false", "blocked"}
)

_DECIMALS = 6
_SHOT_ID_KEYS: tuple[str, ...] = ("shot_id",)
_WORKSPACE_ABS_RE = re.compile(r"/workspace(?:/[^\s|,;'\")\]]*)?")


class RegressionDiffError(ValueError):
    """Raised when inputs to the regression diff are malformed."""


def _round(value: float) -> float:
    return round(float(value), _DECIMALS) + 0.0


def _scrub(text: str) -> str:
    """Replace absolute machine-local workspace paths with their final path component."""

    def _repl(match: re.Match[str]) -> str:
        tail = match.group(0).rstrip("/").rsplit("/", 1)[-1]
        return tail if tail and tail != "workspace" else "<path>"

    return _WORKSPACE_ABS_RE.sub(_repl, text)


def _clean_value(value: Any) -> Any:
    if isinstance(value, str):
        return _scrub(value)
    if isinstance(value, list):
        return [_clean_value(v) for v in value]
    return value


def _maps(data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    out: list[Mapping[str, Any]] = [data]
    for key in _CONTAINERS:
        nested = data.get(key)
        if isinstance(nested, Mapping):
            out.append(nested)
            for inner_key in _CONTAINERS:
                inner = nested.get(inner_key)
                if isinstance(inner, Mapping):
                    out.append(inner)
    return out


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _find_numeric(data: Mapping[str, Any], metric: str) -> float | list[float] | None:
    for alias in _ALIASES[metric]:
        for m in _maps(data):
            if alias not in m:
                continue
            value = m[alias]
            if value is None:
                continue
            if _is_number(value):
                return float(value)
            if (
                metric == "palette"
                and isinstance(value, (list, tuple))
                and value
                and all(_is_number(v) for v in value)
            ):
                return [float(v) for v in value]
            raise RegressionDiffError(
                f"{metric} metric {alias!r} must be a finite number, got {value!r}"
            )
    return None


def _status_to_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in _PASSING_STATUSES:
            return True
        if norm in _FAILING_STATUSES:
            return False
    return None


def _find_status(data: Mapping[str, Any]) -> tuple[bool, Any] | None:
    for key in _STATUS_KEYS:
        for m in _maps(data):
            if key in m and m[key] is not None:
                ok = _status_to_bool(m[key])
                if ok is not None:
                    return ok, m[key]
    # Fall back to nested clip/audio "passed" flags when no overall status exists.
    flags: list[bool] = []
    for m in _maps(data)[1:]:
        if isinstance(m.get("passed"), bool):
            flags.append(m["passed"])
    if flags:
        return all(flags), all(flags)
    return None


def _find_shot_id(data: Mapping[str, Any]) -> str | None:
    for key in _SHOT_ID_KEYS:
        for m in _maps(data):
            value = m.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _resolve_tolerances(tolerances: Mapping[str, float] | None) -> dict[str, float]:
    resolved = dict(DEFAULT_TOLERANCES)
    if tolerances is None:
        return resolved
    if not isinstance(tolerances, Mapping):
        raise RegressionDiffError("tolerances must be a dict or None")
    alias_to_metric = {a: metric for metric, aliases in _ALIASES.items() for a in aliases}
    for key, value in tolerances.items():
        metric = key if key in DEFAULT_TOLERANCES else alias_to_metric.get(str(key))
        if metric is None:
            raise RegressionDiffError(f"unknown tolerance key: {key!r}")
        if not _is_number(value) or float(value) < 0.0:
            raise RegressionDiffError(f"tolerance for {key!r} must be a finite number >= 0")
        resolved[metric] = float(value)
    return resolved


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "pass" if value else "fail"
    if isinstance(value, float):
        return f"{value:.6f}"
    if isinstance(value, list):
        return "[" + ", ".join(_fmt(v) if not isinstance(v, float) else f"{v:.6f}" for v in value) + "]"
    return _scrub(str(value)).replace("|", "\\|")


@dataclass
class MetricDrift:
    """Drift of one metric between the Keeper baseline and the candidate."""

    metric: str
    baseline_value: Any
    candidate_value: Any
    delta: float | None
    tolerance: float | None
    regressed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": str(self.metric),
            "baseline_value": _clean_value(self.baseline_value),
            "candidate_value": _clean_value(self.candidate_value),
            "delta": None if self.delta is None else _round(self.delta),
            "tolerance": None if self.tolerance is None else _round(self.tolerance),
            "regressed": bool(self.regressed),
        }


@dataclass
class RegressionDiffReport:
    """Deterministic regression comparison result for one shot."""

    shot_id: str
    passed: bool
    drifts: list[MetricDrift] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict with a fixed key order."""
        return {
            "shot_id": _scrub(str(self.shot_id)),
            "passed": bool(self.passed),
            "drifts": [d.to_dict() for d in self.drifts],
            "summary": _scrub(str(self.summary)),
        }

    def to_json(self) -> str:
        """Return deterministic JSON text (fixed key order, trailing newline)."""
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    def to_markdown(self) -> str:
        """Return a deterministic Markdown report."""
        verdict = "PASS" if self.passed else "FAIL"
        lines = [
            f"# Regression diff: {_fmt(self.shot_id) if self.shot_id else '(unknown shot)'}",
            "",
            f"Result: {verdict}",
            "",
            "| metric | baseline | candidate | delta | tolerance | regressed |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for d in self.drifts:
            lines.append(
                f"| {_fmt(d.metric)} | {_fmt(d.baseline_value)} | {_fmt(d.candidate_value)} | "
                f"{_fmt(None if d.delta is None else _round(d.delta))} | "
                f"{_fmt(None if d.tolerance is None else _round(d.tolerance))} | "
                f"{'yes' if d.regressed else 'no'} |"
            )
        if not self.drifts:
            lines.append("| - | - | - | - | - | - |")
        lines.extend(["", f"Summary: {_scrub(self.summary)}", ""])
        return "\n".join(lines)


def _numeric_drift(
    metric: str,
    base: float | list[float],
    cand: float | list[float],
    tolerance: float,
) -> MetricDrift:
    if isinstance(base, list) or isinstance(cand, list):
        if not (isinstance(base, list) and isinstance(cand, list)) or len(base) != len(cand):
            raise RegressionDiffError(f"{metric} values are not comparable: {base!r} vs {cand!r}")
        delta = math.sqrt(sum((c - b) ** 2 for b, c in zip(base, cand, strict=True)))
        base_out: Any = [_round(v) for v in base]
        cand_out: Any = [_round(v) for v in cand]
    else:
        delta = cand - base
        base_out = _round(base)
        cand_out = _round(cand)
    delta = _round(delta)
    return MetricDrift(
        metric=metric,
        baseline_value=base_out,
        candidate_value=cand_out,
        delta=delta,
        tolerance=_round(tolerance),
        regressed=abs(delta) > tolerance,
    )


def diff_against_keeper(
    baseline_data: dict,
    candidate_data: dict,
    *,
    tolerances: dict[str, float] | None = None,
) -> RegressionDiffReport:
    """Compare candidate QA metrics against a Keeper baseline receipt.

    Checks luma, duration, loudness (LUFS), and palette/chroma drift (absolute
    difference beyond tolerance) and shot status regression (baseline passed,
    candidate did not). Metrics missing on either side are skipped.
    """
    if not isinstance(baseline_data, Mapping):
        raise RegressionDiffError("baseline_data must be a dict")
    if not isinstance(candidate_data, Mapping):
        raise RegressionDiffError("candidate_data must be a dict")
    tol = _resolve_tolerances(tolerances)

    drifts: list[MetricDrift] = []
    for metric in _NUMERIC_METRICS:
        base = _find_numeric(baseline_data, metric)
        cand = _find_numeric(candidate_data, metric)
        if base is None or cand is None:
            continue
        drifts.append(_numeric_drift(metric, base, cand, tol[metric]))

    base_status = _find_status(baseline_data)
    cand_status = _find_status(candidate_data)
    if base_status is not None and cand_status is not None:
        regressed = base_status[0] and not cand_status[0]
        drifts.append(
            MetricDrift(
                metric=_STATUS_METRIC,
                baseline_value=_clean_value(base_status[1]),
                candidate_value=_clean_value(cand_status[1]),
                delta=float(int(cand_status[0]) - int(base_status[0])),
                tolerance=None,
                regressed=regressed,
            )
        )

    base_id = _find_shot_id(baseline_data)
    cand_id = _find_shot_id(candidate_data)
    notes: list[str] = []
    mismatch = base_id is not None and cand_id is not None and base_id != cand_id
    if mismatch:
        notes.append(f"shot_id mismatch: baseline {base_id!r} vs candidate {cand_id!r}")
    shot_id = base_id or cand_id or ""

    regressed_names = [d.metric for d in drifts if d.regressed]
    passed = not regressed_names and not mismatch
    verdict = "PASS" if passed else "FAIL"
    summary = (
        f"{verdict}: {len(drifts)} metric(s) compared, "
        f"{len(regressed_names)} regression(s)"
    )
    if regressed_names:
        summary += ": " + ", ".join(regressed_names)
    summary += "."
    if notes:
        summary += " " + "; ".join(notes) + "."

    return RegressionDiffReport(
        shot_id=_scrub(shot_id),
        passed=passed,
        drifts=drifts,
        summary=_scrub(summary),
    )


def _load_receipt(path: str | Path, label: str) -> dict[str, Any]:
    if not isinstance(path, (str, Path)):
        raise RegressionDiffError(f"{label} path must be a str or Path")
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"{label} receipt not found: {p.name}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RegressionDiffError(f"{label} receipt is not valid JSON: {p.name}") from exc
    if not isinstance(data, dict):
        raise RegressionDiffError(f"{label} receipt must be a JSON object: {p.name}")
    return data


def diff_receipt_files(
    baseline_path: str | Path,
    candidate_path: str | Path,
    *,
    tolerances: dict[str, float] | None = None,
) -> RegressionDiffReport:
    """Load two JSON receipt files and compare them with diff_against_keeper."""
    baseline = _load_receipt(baseline_path, "baseline")
    candidate = _load_receipt(candidate_path, "candidate")
    return diff_against_keeper(baseline, candidate, tolerances=tolerances)
