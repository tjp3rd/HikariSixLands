"""Deterministic A/B prompt variant generator and token-diff scorecard (animepipe v1.4).

generate_prompt_variants() turns one base prompt into an ordered set of
deterministic wording variants for A/B prompt tests:

* the baseline variant is always first and is the normalized base prompt;
* every other variant applies one named strategy from VARIANT_STRATEGIES
  (clause reordering or appending one fixed generic modifier phrase);
* variants whose text duplicates an earlier variant are dropped, so every
  returned variant is distinct;
* each variant carries its normalized token list and a SHA-256 fingerprint, so
  the same inputs always yield the same variants.

diff_prompt_variants() builds a PromptABReport token-diff scorecard: for every
variant it compares the variant's token multiset with the reference variant
(the baseline by default) and records shared, added and removed token counts
plus set-based Jaccard similarity and multiset overlap. Each pairwise
comparison between variants is recorded as well.

Pure standard library, $0, offline, no network imports, no timestamps, and no
file paths in results.
"""

from __future__ import annotations

import hashlib
import math
import json
import re
import unicodedata
from pathlib import Path
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from animepipe.provider_defaults import KLING_PROVIDER

__all__ = [
    "PromptVariant",
    "PromptABReport",
    "generate_prompt_variants",
    "diff_prompt_variants",
]

VARIANT_SCHEMA = "animepipe.prompt_variant.v1"
REPORT_SCHEMA = "animepipe.prompt_ab_report.v1"

BASELINE_STRATEGY = "baseline"
DEFAULT_MAX_VARIANTS = 4

# Fixed, generic modifier phrases appended by the append strategies.
APPEND_PHRASES: dict[str, str] = {
    "lighting_warm": "warm key light with soft shadows",
    "lighting_cool": "cool rim light with crisp shadows",
    "camera_wide": "wide establishing framing",
    "camera_close": "close framing on the subject",
    "detail_crisp": "crisp edges and readable silhouettes",
    "motion_smooth": "smooth continuous motion",
}

# Default strategy order; the baseline is always emitted first.
VARIANT_STRATEGIES: tuple[str, ...] = (
    BASELINE_STRATEGY,
    "clause_rotate",
    "clause_reverse",
    "lighting_warm",
    "lighting_cool",
    "camera_wide",
    "camera_close",
    "detail_crisp",
    "motion_smooth",
)

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\ufeff]")
_WS_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)*")
_TRAILING_PUNCT = " .,;:"


class PromptABError(ValueError):
    """Raised when prompt variants or a token-diff scorecard cannot be built."""


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def normalize_prompt_text(text: Any) -> str:
    """NFC-normalize, drop control/zero-width characters, collapse whitespace, strip."""
    if text is None:
        return ""
    value = unicodedata.normalize("NFC", str(text))
    value = _CONTROL_RE.sub(" ", value)
    return _WS_RE.sub(" ", value).strip()


def tokenize_prompt(text: str) -> tuple[str, ...]:
    """Return lowercase word tokens of text in order (punctuation removed)."""
    return tuple(match.group(0).lower() for match in _TOKEN_RE.finditer(normalize_prompt_text(text)))


def _fingerprint(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _variant_id(index: int) -> str:
    letters = ""
    n = index
    while True:
        letters = chr(ord("A") + n % 26) + letters
        n = n // 26 - 1
        if n < 0:
            return letters


def _split_clauses(prompt: str) -> list[str]:
    return [part.strip() for part in prompt.split(",") if part.strip()]


def _join_suffix(prompt: str, phrase: str) -> str:
    head = prompt.rstrip(_TRAILING_PUNCT).strip()
    if not head:
        return phrase
    return f"{head}, {phrase}"


def _apply_strategy(base: str, strategy: str, custom: Mapping[str, str]) -> str | None:
    """Return the variant text for strategy, or None when it does not apply."""
    if strategy == BASELINE_STRATEGY:
        return base
    if strategy in ("clause_rotate", "clause_reverse"):
        clauses = _split_clauses(base)
        if len(clauses) < 2:
            return None
        if strategy == "clause_rotate":
            ordered = clauses[1:] + clauses[:1]
        else:
            ordered = list(reversed(clauses))
        return ", ".join(ordered)
    if strategy in APPEND_PHRASES:
        return _join_suffix(base, APPEND_PHRASES[strategy])
    if strategy in custom:
        return _join_suffix(base, custom[strategy])
    return None


def _round6(value: float) -> float:
    return round(value, 6)


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PromptVariant:
    """One deterministic prompt variant."""

    variant_id: str
    strategy: str
    prompt: str
    tokens: tuple[str, ...]
    fingerprint: str
    is_baseline: bool = False

    @property
    def token_count(self) -> int:
        return len(self.tokens)

    @property
    def char_count(self) -> int:
        return len(self.prompt)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": VARIANT_SCHEMA,
            "variant_id": self.variant_id,
            "strategy": self.strategy,
            "prompt": self.prompt,
            "tokens": list(self.tokens),
            "token_count": self.token_count,
            "char_count": self.char_count,
            "is_baseline": self.is_baseline,
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True)
class TokenDiff:
    """Token-multiset comparison of one candidate against one reference text."""

    reference_id: str
    candidate_id: str
    shared_tokens: tuple[str, ...]
    added_tokens: tuple[str, ...]
    removed_tokens: tuple[str, ...]
    shared_count: int
    added_count: int
    removed_count: int
    jaccard: float
    overlap: float

    @property
    def identical(self) -> bool:
        return self.added_count == 0 and self.removed_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "reference_id": self.reference_id,
            "candidate_id": self.candidate_id,
            "shared_tokens": list(self.shared_tokens),
            "added_tokens": list(self.added_tokens),
            "removed_tokens": list(self.removed_tokens),
            "shared_count": self.shared_count,
            "added_count": self.added_count,
            "removed_count": self.removed_count,
            "jaccard": self.jaccard,
            "overlap": self.overlap,
            "identical": self.identical,
        }


@dataclass(frozen=True)
class PromptABReport:
    """Token-diff scorecard across a set of prompt variants."""

    reference_id: str
    variants: tuple[PromptVariant, ...]
    reference_diffs: tuple[TokenDiff, ...]
    pairwise_diffs: tuple[TokenDiff, ...]
    most_similar_id: str | None
    most_different_id: str | None
    fingerprint: str

    @property
    def variant_ids(self) -> tuple[str, ...]:
        return tuple(variant.variant_id for variant in self.variants)

    def diff_for(self, variant_id: str) -> TokenDiff | None:
        """Return the reference diff for variant_id (None for the reference itself)."""
        for diff in self.reference_diffs:
            if diff.candidate_id == variant_id:
                return diff
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": REPORT_SCHEMA,
            "reference_id": self.reference_id,
            "variant_ids": list(self.variant_ids),
            "variants": [variant.to_dict() for variant in self.variants],
            "reference_diffs": [diff.to_dict() for diff in self.reference_diffs],
            "pairwise_diffs": [diff.to_dict() for diff in self.pairwise_diffs],
            "most_similar_id": self.most_similar_id,
            "most_different_id": self.most_different_id,
            "fingerprint": self.fingerprint,
        }


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #
def _make_variant(index: int, strategy: str, prompt: str, *, baseline: bool) -> PromptVariant:
    tokens = tokenize_prompt(prompt)
    variant_id = _variant_id(index)
    payload = {"variant_id": variant_id, "strategy": strategy, "prompt": prompt, "tokens": list(tokens)}
    return PromptVariant(
        variant_id=variant_id,
        strategy=strategy,
        prompt=prompt,
        tokens=tokens,
        fingerprint=_fingerprint(payload),
        is_baseline=baseline,
    )


def generate_prompt_variants(
    base_prompt: str,
    *,
    strategies: Sequence[str] | None = None,
    custom_modifiers: Mapping[str, str] | None = None,
    max_variants: int = DEFAULT_MAX_VARIANTS,
) -> tuple[PromptVariant, ...]:
    """Build deterministic, distinct prompt variants from base_prompt.

    strategies selects and orders the strategies (default VARIANT_STRATEGIES);
    the baseline is always emitted first even when it is not listed.
    custom_modifiers maps extra strategy names to a phrase appended to the base
    prompt. At most max_variants variants are returned.
    """
    if not isinstance(base_prompt, str):
        raise PromptABError("base_prompt must be a string")
    base = normalize_prompt_text(base_prompt)
    if not base:
        raise PromptABError("base_prompt is empty after normalization")
    if isinstance(max_variants, bool) or not isinstance(max_variants, int) or max_variants < 1:
        raise PromptABError("max_variants must be an integer >= 1")

    custom: dict[str, str] = {}
    if custom_modifiers is not None:
        if not isinstance(custom_modifiers, Mapping):
            raise PromptABError("custom_modifiers must be a mapping of strategy name to phrase")
        for name, phrase in custom_modifiers.items():
            if not isinstance(name, str) or not name.strip():
                raise PromptABError("custom modifier names must be non-empty strings")
            if name in VARIANT_STRATEGIES:
                raise PromptABError(f"custom modifier {name!r} shadows a built-in strategy")
            if not isinstance(phrase, str) or not normalize_prompt_text(phrase):
                raise PromptABError(f"custom modifier {name!r} must have a non-empty phrase")
            custom[name] = normalize_prompt_text(phrase).rstrip(_TRAILING_PUNCT).strip()

    if strategies is None:
        chosen: list[str] = list(VARIANT_STRATEGIES) + sorted(custom)
    else:
        if isinstance(strategies, str) or not isinstance(strategies, Sequence):
            raise PromptABError("strategies must be a sequence of strategy names")
        chosen = []
        for name in strategies:
            if not isinstance(name, str):
                raise PromptABError("strategy names must be strings")
            if name not in VARIANT_STRATEGIES and name not in custom:
                raise PromptABError(f"unknown strategy {name!r}")
            if name not in chosen:
                chosen.append(name)
    ordered = [BASELINE_STRATEGY] + [name for name in chosen if name != BASELINE_STRATEGY]

    variants: list[PromptVariant] = []
    seen: set[str] = set()
    for strategy in ordered:
        if len(variants) >= max_variants:
            break
        text = _apply_strategy(base, strategy, custom)
        if text is None:
            continue
        text = normalize_prompt_text(text)
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        index = len(variants)
        variants.append(_make_variant(index, strategy, text, baseline=index == 0))
    return tuple(variants)


# --------------------------------------------------------------------------- #
# Diff scorecard
# --------------------------------------------------------------------------- #
def _coerce_variant(item: Any, index: int) -> PromptVariant:
    if isinstance(item, PromptVariant):
        return item
    if isinstance(item, str):
        text = normalize_prompt_text(item)
        if not text:
            raise PromptABError(f"variant at index {index} is empty")
        return _make_variant(index, "external", text, baseline=False)
    raise PromptABError(f"variant at index {index} must be a PromptVariant or a string")


def _token_diff(reference: PromptVariant, candidate: PromptVariant) -> TokenDiff:
    ref = Counter(reference.tokens)
    cand = Counter(candidate.tokens)
    shared_counter = ref & cand
    added_counter = cand - ref
    removed_counter = ref - cand
    shared_count = sum(shared_counter.values())
    added_count = sum(added_counter.values())
    removed_count = sum(removed_counter.values())
    ref_set, cand_set = set(ref), set(cand)
    union = ref_set | cand_set
    jaccard = 1.0 if not union else len(ref_set & cand_set) / len(union)
    total = sum(ref.values()) + sum(cand.values())
    overlap = 1.0 if total == 0 else 2.0 * shared_count / total
    return TokenDiff(
        reference_id=reference.variant_id,
        candidate_id=candidate.variant_id,
        shared_tokens=tuple(sorted(shared_counter)),
        added_tokens=tuple(sorted(added_counter)),
        removed_tokens=tuple(sorted(removed_counter)),
        shared_count=shared_count,
        added_count=added_count,
        removed_count=removed_count,
        jaccard=_round6(jaccard),
        overlap=_round6(overlap),
    )


def diff_prompt_variants(
    variants: Sequence[PromptVariant | str],
    *,
    reference_id: str | None = None,
) -> PromptABReport:
    """Build a token-diff scorecard for variants.

    Each item may be a PromptVariant or a plain prompt string (plain strings get
    ids A, B, ... by position). The reference is reference_id when given, else
    the baseline variant, else the first item.
    """
    if isinstance(variants, (str, bytes)) or not isinstance(variants, Sequence):
        raise PromptABError("variants must be a sequence of PromptVariant or prompt strings")
    if not variants:
        raise PromptABError("at least one variant is required")
    items = tuple(_coerce_variant(item, index) for index, item in enumerate(variants))
    ids = [item.variant_id for item in items]
    if len(set(ids)) != len(ids):
        raise PromptABError("variant ids must be unique")

    if reference_id is not None:
        if reference_id not in ids:
            raise PromptABError(f"reference_id {reference_id!r} is not among the variants")
        reference = items[ids.index(reference_id)]
    else:
        reference = next((item for item in items if item.is_baseline), items[0])

    reference_diffs = tuple(_token_diff(reference, item) for item in items if item is not reference)
    pairwise = tuple(
        _token_diff(items[i], items[j]) for i in range(len(items)) for j in range(i + 1, len(items))
    )

    most_similar: str | None = None
    most_different: str | None = None
    if reference_diffs:
        # Ties resolve to the earliest variant, keeping the result deterministic.
        most_similar = max(
            enumerate(reference_diffs), key=lambda pair: (pair[1].overlap, -pair[0])
        )[1].candidate_id
        most_different = min(
            enumerate(reference_diffs), key=lambda pair: (pair[1].overlap, pair[0])
        )[1].candidate_id

    payload = {
        "reference_id": reference.variant_id,
        "variants": [item.to_dict() for item in items],
        "reference_diffs": [diff.to_dict() for diff in reference_diffs],
        "pairwise_diffs": [diff.to_dict() for diff in pairwise],
        "most_similar_id": most_similar,
        "most_different_id": most_different,
    }
    return PromptABReport(
        reference_id=reference.variant_id,
        variants=items,
        reference_diffs=reference_diffs,
        pairwise_diffs=pairwise,
        most_similar_id=most_similar,
        most_different_id=most_different,
        fingerprint=_fingerprint(payload),
    )


# --------------------------------------------------------------------------- #
# Per-roll telemetry (JSONL persistence & summary)
# --------------------------------------------------------------------------- #
ROLL_TELEMETRY_SCHEMA = "animepipe.prompt_ab_roll_telemetry.v1"
VALID_ROLL_OUTCOMES: tuple[str, ...] = ("pass", "fail", "warn", "aborted", "manual_handoff")
VALID_TRIAGE_CATEGORIES: tuple[str, ...] = ("none", "prompt_triage", "execution_fallback")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _safe_name(path: Any) -> str:
    name = Path(str(path)).name
    return name if name else "<path>"


def _reject_unsafe_log_path(path: Any) -> Path:
    """Reject '..' segments and symlinks (file and every parent) before any I/O."""
    try:
        p = Path(path)
    except TypeError as exc:
        raise PromptABError("telemetry path must be a path") from exc
    if ".." in p.parts:
        raise PromptABError(f"telemetry path must not contain '..' segments: {_safe_name(p)}")
    probe = p if p.is_absolute() else Path.cwd() / p
    for component in (probe, *probe.parents):
        if component.is_symlink():
            raise PromptABError(f"telemetry path must not traverse a symlink: {_safe_name(component)}")
    return p


def _check_text(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise PromptABError(f"{label} must be a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PromptABError(f"{label} must not contain lone surrogate characters") from exc
    if not allow_empty and not value.strip():
        raise PromptABError(f"{label} must be non-empty")
    return value


def _check_count(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PromptABError(f"{label} must be an integer >= 0")
    return value


def _check_duration(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PromptABError("duration_s must be a positive finite number")
    try:
        dur = float(value)
    except (OverflowError, ValueError) as exc:
        raise PromptABError("duration_s is out of range") from exc
    if not math.isfinite(dur) or dur <= 0.0:
        raise PromptABError("duration_s must be a positive finite number")
    rounded = round(dur, 6)
    if rounded <= 0.0:
        raise PromptABError("duration_s rounds to 0.0 at microsecond precision")
    return rounded


@dataclass(frozen=True)
class RollTelemetryRecord:
    """Structured per-roll prompt A/B telemetry entry (validated on construction)."""

    shot_id: str
    variant_id: str
    prompt_sha256: str
    model_target: str
    lint_fail_count: int
    lint_warn_count: int
    duration_s: float
    triage_vs_fallback: str
    outcome: str
    provider: str = KLING_PROVIDER
    notes: str = ""

    def __post_init__(self) -> None:
        _check_text(self.shot_id, "shot_id")
        _check_text(self.variant_id, "variant_id")
        _check_text(self.model_target, "model_target")
        _check_text(self.provider, "provider")
        _check_text(self.notes, "notes", allow_empty=True)
        digest = _check_text(self.prompt_sha256, "prompt_sha256")
        if not _SHA256_HEX_RE.match(digest):
            raise PromptABError("prompt_sha256 must be 64 lowercase hex chars")
        _check_count(self.lint_fail_count, "lint_fail_count")
        _check_count(self.lint_warn_count, "lint_warn_count")
        dur = _check_duration(self.duration_s)
        if dur != self.duration_s:
            object.__setattr__(self, "duration_s", dur)
        if self.triage_vs_fallback not in VALID_TRIAGE_CATEGORIES:
            raise PromptABError(f"invalid triage_vs_fallback {self.triage_vs_fallback!r}")
        if self.outcome not in VALID_ROLL_OUTCOMES:
            raise PromptABError(f"invalid outcome {self.outcome!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": ROLL_TELEMETRY_SCHEMA,
            "shot_id": self.shot_id,
            "variant_id": self.variant_id,
            "prompt_sha256": self.prompt_sha256,
            "provider": self.provider,
            "model_target": self.model_target,
            "lint_fail_count": self.lint_fail_count,
            "lint_warn_count": self.lint_warn_count,
            "duration_s": self.duration_s,
            "triage_vs_fallback": self.triage_vs_fallback,
            "outcome": self.outcome,
            "notes": self.notes,
        }


def build_roll_telemetry(
    *,
    shot_id: str,
    variant_id: str,
    model_target: str,
    duration_s: float,
    outcome: str,
    compiled_prompt: str | None = None,
    prompt_sha256: str | None = None,
    lint_fail_count: int = 0,
    lint_warn_count: int = 0,
    triage_vs_fallback: str = "none",
    provider: str = KLING_PROVIDER,
    notes: str = "",
) -> RollTelemetryRecord:
    """Validate and construct one deterministic per-roll telemetry record."""
    sid = _check_text(shot_id, "shot_id").strip() if shot_id is not None else ""
    vid = _check_text(variant_id, "variant_id").strip() if variant_id is not None else ""
    model = _check_text(model_target, "model_target").strip() if model_target is not None else ""
    prov = (_check_text(provider, "provider", allow_empty=True).strip() or KLING_PROVIDER)
    if prompt_sha256 is not None:
        digest = _check_text(prompt_sha256, "prompt_sha256").strip().lower()
        if not _SHA256_HEX_RE.match(digest):
            raise PromptABError("prompt_sha256 must be 64 lowercase hex chars")
    elif compiled_prompt is not None:
        text = normalize_prompt_text(_check_text(compiled_prompt, "compiled_prompt", allow_empty=True))
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    else:
        raise PromptABError("either compiled_prompt or prompt_sha256 is required")
    return RollTelemetryRecord(
        shot_id=sid,
        variant_id=vid,
        prompt_sha256=digest,
        model_target=model,
        lint_fail_count=lint_fail_count,
        lint_warn_count=lint_warn_count,
        duration_s=_check_duration(duration_s),
        triage_vs_fallback=triage_vs_fallback,
        outcome=outcome,
        provider=prov,
        notes=normalize_prompt_text(_check_text(notes, "notes", allow_empty=True) if notes is not None else ""),
    )


def _coerce_roll_record(item: RollTelemetryRecord | Mapping[str, Any]) -> RollTelemetryRecord:
    if isinstance(item, RollTelemetryRecord):
        item.__post_init__()
        return item
    if not isinstance(item, Mapping):
        raise PromptABError("telemetry record must be RollTelemetryRecord or mapping")
    return build_roll_telemetry(
        shot_id=item.get("shot_id", ""),
        variant_id=item.get("variant_id", ""),
        model_target=item.get("model_target", ""),
        duration_s=item.get("duration_s", 0.0),
        outcome=item.get("outcome", ""),
        compiled_prompt=item.get("compiled_prompt"),
        prompt_sha256=item.get("prompt_sha256"),
        lint_fail_count=item.get("lint_fail_count", 0),
        lint_warn_count=item.get("lint_warn_count", 0),
        triage_vs_fallback=item.get("triage_vs_fallback", "none"),
        provider=item.get("provider", KLING_PROVIDER),
        notes=item.get("notes", ""),
    )


def append_roll_telemetry(
    path: str | Any,
    record: RollTelemetryRecord | Mapping[str, Any],
) -> dict[str, Any]:
    """Append one deterministic JSONL line to the per-roll telemetry log.

    The record and path are fully validated before the log file is created or opened.
    """
    rec = _coerce_roll_record(record)
    payload = rec.to_dict()
    line = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    dest = _reject_unsafe_log_path(path)
    if dest.exists() and not dest.is_file():
        raise PromptABError(f"telemetry path is not a regular file: {_safe_name(dest)}")
    try:
        prefix = ""
        if dest.is_file() and dest.stat().st_size > 0:
            with dest.open("rb") as fh:
                fh.seek(-1, 2)
                if fh.read(1) != b"\n":
                    prefix = "\n"
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("a", encoding="utf-8") as fh:
            fh.write(prefix + line + "\n")
    except OSError as exc:
        raise PromptABError(f"cannot write telemetry log: {_safe_name(dest)}") from exc
    return payload


def _reject_json_constant(name: str) -> Any:
    raise PromptABError(f"non-finite JSON constant {name} in telemetry log")


def load_roll_telemetry(path: str | Any) -> tuple[RollTelemetryRecord, ...]:
    """Read all per-roll telemetry records from a JSONL file (split strictly on '\\n')."""
    src = _reject_unsafe_log_path(path)
    if not src.exists():
        return ()
    if not src.is_file():
        raise PromptABError(f"telemetry path is not a regular file: {_safe_name(src)}")
    try:
        text = src.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PromptABError(f"cannot read telemetry log: {_safe_name(src)}") from exc
    records: list[RollTelemetryRecord] = []
    for idx, raw in enumerate(text.split("\n"), start=1):
        line = raw.strip(" \t\r")
        if not line:
            continue
        try:
            obj = json.loads(line, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, RecursionError, ValueError) as exc:
            if isinstance(exc, PromptABError):
                raise
            raise PromptABError(f"malformed JSONL telemetry at line {idx} in {_safe_name(src)}") from exc
        records.append(_coerce_roll_record(obj))
    return tuple(records)


def summarize_roll_telemetry(
    records: Sequence[RollTelemetryRecord | Mapping[str, Any]],
) -> dict[str, Any]:
    """Aggregate per-roll telemetry into a deterministic A/B scorecard summary."""
    items = tuple(_coerce_roll_record(r) for r in records)
    outcome_counts: Counter[str] = Counter(r.outcome for r in items)
    triage_counts: Counter[str] = Counter(r.triage_vs_fallback for r in items)
    by_variant: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    for rec in items:
        v_bucket = by_variant.setdefault(
            rec.variant_id, {"rolls": 0, "pass": 0, "fail": 0, "lint_fails": 0, "lint_warns": 0}
        )
        v_bucket["rolls"] += 1
        if rec.outcome == "pass":
            v_bucket["pass"] += 1
        elif rec.outcome == "fail":
            v_bucket["fail"] += 1
        v_bucket["lint_fails"] += rec.lint_fail_count
        v_bucket["lint_warns"] += rec.lint_warn_count

        m_bucket = by_model.setdefault(
            rec.model_target, {"rolls": 0, "pass": 0, "fail": 0, "duration_s": 0.0}
        )
        m_bucket["rolls"] += 1
        if rec.outcome == "pass":
            m_bucket["pass"] += 1
        elif rec.outcome == "fail":
            m_bucket["fail"] += 1
        m_bucket["duration_s"] = round(m_bucket["duration_s"] + rec.duration_s, 6)

    total = len(items)
    passed = outcome_counts.get("pass", 0)
    return {
        "schema": ROLL_TELEMETRY_SCHEMA,
        "total_rolls": total,
        "pass_rate": round(passed / total, 6) if total else 0.0,
        "outcomes": dict(sorted(outcome_counts.items())),
        "triage_vs_fallback": dict(sorted(triage_counts.items())),
        "total_lint_fails": sum(r.lint_fail_count for r in items),
        "total_lint_warns": sum(r.lint_warn_count for r in items),
        "total_duration_s": round(sum(r.duration_s for r in items), 6),
        "by_variant": dict(sorted(by_variant.items())),
        "by_model": dict(sorted(by_model.items())),
    }
