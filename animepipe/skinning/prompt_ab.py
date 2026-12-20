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
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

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
