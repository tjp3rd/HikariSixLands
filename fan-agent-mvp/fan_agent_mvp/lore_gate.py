"""Lore Gate for the 30Tics Fan Agent Lean MVP (Elowen -> Tashika, fail-closed).

Pure standard library. Provides an automated, case-insensitive text pre-screen
for spoiler / policy / partner-copy leaks, plus the dual-reviewer decision
logic that only approves a drop when the visual AND caption checks were done,
Elowen returned ``PASS``, Tashika returned ``AGREE``, no issues are flagged and
the caption text itself pre-screens clean.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from fan_agent_mvp.config import ConfigError, validate_durable_path
from fan_agent_mvp.schemas import (
    GateDecision,
    LoreGateReceipt,
    LoreVerdict,
    SchemaError,
    VerifierVerdict,
)

__all__ = [
    "LoreGateError",
    "scan_text_for_lore_violations",
    "evaluate_lore_gate",
    "create_pending_lore_receipt",
    "save_lore_receipt",
    "load_lore_receipt",
]


class LoreGateError(ValueError):
    """Raised when Lore Gate inputs or receipt files are invalid."""


# ---------------------------------------------------------------------------
# Automated pre-screen rules
# ---------------------------------------------------------------------------

_SEP = r"[\s_\-]+"
_OPT_SEP = r"[\s_\-]*"

# (compiled pattern, human-readable description). Order is the report order.
_PHRASE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(rf"\bagent{_SEP}co{_OPT_SEP}authored\b", re.IGNORECASE),
        "forbidden phrase 'agent-co-authored' (the human-written story stays sacred)",
    ),
    (
        re.compile(rf"\btrilogy{_SEP}ending\b", re.IGNORECASE),
        "unapproved future-arc spoiler 'trilogy ending'",
    ),
    (
        re.compile(rf"\bfree{_SEP}fan{_OPT_SEP}use{_SEP}licen[cs]e\b", re.IGNORECASE),
        "premature fan-use promise 'free fan-use license' (fan-use policy is on HOLD)",
    ),
    (
        re.compile(rf"\bstory{_SEP}nfts?\b", re.IGNORECASE),
        "premature NFT promise 'story NFT'",
    ),
    (
        re.compile(rf"\bguaranteed{_SEP}nfts?\b", re.IGNORECASE),
        "premature NFT promise 'guaranteed NFT'",
    ),
    (
        re.compile(rf"\btoken{_SEP}drops?\b", re.IGNORECASE),
        "premature token promise 'token drop'",
    ),
    (
        re.compile(rf"\bgovernance{_SEP}tokens?\b", re.IGNORECASE),
        "premature token promise 'governance token'",
    ),
    (
        re.compile(rf"\bsolana{_SEP}foundation{_SEP}grants?\b", re.IGNORECASE),
        "grant/partner copy 'Solana Foundation grant' is out of scope for MVP public drafts",
    ),
    (
        re.compile(r"\bkling\s*\.\s*ai\b", re.IGNORECASE),
        "grant/partner copy 'Kling.ai' is out of scope for MVP public drafts",
    ),
    (
        re.compile(r"\bfairgrounds?\s*\.\s*tv\b", re.IGNORECASE),
        "grant/partner copy 'Fairground.tv' is out of scope for MVP public drafts",
    ),
)

# Episode 6 or later: "episode 6", "Episode #06", "ep 6", "ep.6", "ep6", "ep-7".
_EPISODE_RE = re.compile(
    rf"\b(?P<kind>episode|ep)(?:{_SEP}|\.\s*|\s*#\s*)?(?P<num>\d+)\b", re.IGNORECASE
)
# Book 2 or later: "book 2", "Book II", "book-3".
_BOOK_RE = re.compile(rf"\bbook(?:{_SEP}|\.\s*|\s*#\s*)?(?P<num>\d+|iii|ii)\b", re.IGNORECASE)
_ROMAN = {"ii": 2, "iii": 3}
_FIRST_SPOILER_EPISODE = 6
_FIRST_SPOILER_BOOK = 2


def _require_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise LoreGateError(f"{name} must be a string")
    return value


def scan_text_for_lore_violations(text: str) -> list[str]:
    """Return human-readable lore/policy violations found in ``text``.

    Matching is case-insensitive. The result is empty when ``text`` is clean;
    each rule reports at most once, in a stable order.
    """
    _require_text(text, "text")
    violations: list[str] = []

    agent_rule = _PHRASE_RULES[0]
    if agent_rule[0].search(text):
        violations.append(agent_rule[1])

    seen_episodes: set[int] = set()
    for match in _EPISODE_RE.finditer(text):
        number = int(match.group("num"))
        if number >= _FIRST_SPOILER_EPISODE and number not in seen_episodes:
            seen_episodes.add(number)
            violations.append(
                f"unapproved future-arc spoiler: episode {number} "
                f"(matched {match.group(0).strip()!r}; episode 6+ is not cleared)"
            )

    seen_books: set[int] = set()
    for match in _BOOK_RE.finditer(text):
        raw = match.group("num").lower()
        number = _ROMAN.get(raw) or int(raw)
        if number >= _FIRST_SPOILER_BOOK and number not in seen_books:
            seen_books.add(number)
            violations.append(
                f"unapproved future-arc spoiler: book {number} "
                f"(matched {match.group(0).strip()!r}; book 2+ is not cleared)"
            )

    for pattern, description in _PHRASE_RULES[1:]:
        if pattern.search(text):
            violations.append(description)
    return violations


# ---------------------------------------------------------------------------
# Dual-reviewer decision
# ---------------------------------------------------------------------------


def evaluate_lore_gate(
    receipt: LoreGateReceipt, *, caption_text: str = ""
) -> tuple[GateDecision, list[str]]:
    """Fail-closed Elowen -> Tashika Lore Gate decision for ``receipt``.

    Returns ``(GateDecision.BLOCKED, reasons)`` on any hard failure (caption
    pre-screen violation, flagged issues, Elowen ``FAIL`` or Tashika
    ``DISAGREE``), ``(GateDecision.PENDING, reasons)`` when reviews are merely
    incomplete, and ``(GateDecision.APPROVED, [])`` only when every check
    passes.
    """
    if not isinstance(receipt, LoreGateReceipt):
        raise LoreGateError("receipt must be a LoreGateReceipt")
    _require_text(caption_text, "caption_text")

    hard: list[str] = []
    incomplete: list[str] = []

    for violation in scan_text_for_lore_violations(caption_text):
        hard.append(f"caption pre-screen: {violation}")
    for issue in receipt.flagged_issues:
        hard.append(f"flagged issue on receipt: {issue}")

    if receipt.elowen_verdict == LoreVerdict.FAIL:
        hard.append("Elowen lore verdict is FAIL")
    elif receipt.elowen_verdict != LoreVerdict.PASS:
        incomplete.append("Elowen lore verdict is PENDING (PASS required)")

    if receipt.tashika_verdict == VerifierVerdict.DISAGREE:
        hard.append("Tashika verifier verdict is DISAGREE")
    elif receipt.tashika_verdict != VerifierVerdict.AGREE:
        incomplete.append("Tashika verifier verdict is PENDING (AGREE required)")

    if receipt.visual_reviewed is not True:
        incomplete.append(
            "visual not reviewed: Elowen must visually check the clip/GIF for background spoilers"
        )
    if receipt.caption_reviewed is not True:
        incomplete.append("caption not reviewed: caption/recruiting copy must be checked")

    if hard:
        return GateDecision.BLOCKED, hard + incomplete
    if incomplete:
        return GateDecision.PENDING, incomplete
    return GateDecision.APPROVED, []


def create_pending_lore_receipt(drop_id: str, *, caption_text: str = "") -> LoreGateReceipt:
    """Create a fresh PENDING receipt pre-populated with pre-screen findings."""
    _require_text(drop_id, "drop_id")
    issues = scan_text_for_lore_violations(caption_text)
    try:
        return LoreGateReceipt(
            drop_id=drop_id,
            visual_reviewed=False,
            caption_reviewed=False,
            elowen_verdict=LoreVerdict.PENDING,
            tashika_verdict=VerifierVerdict.PENDING,
            flagged_issues=tuple(issues),
            reviewed_at_utc="",
        )
    except SchemaError as exc:
        raise LoreGateError(f"invalid drop_id for lore receipt: {exc}") from exc


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def _coerce_path(path: Path | str) -> Path:
    if isinstance(path, Path):
        raw = path
    elif isinstance(path, str) and path:
        raw = Path(path)
    else:
        raise LoreGateError("path must be a pathlib.Path or non-empty string")
    try:
        return validate_durable_path(raw)
    except ConfigError as exc:
        raise LoreGateError(f"unsafe lore receipt path: {exc}") from exc


def save_lore_receipt(receipt: LoreGateReceipt, path: Path) -> Path:
    """Write ``receipt`` as deterministic JSON to ``path`` and return ``path``."""
    if not isinstance(receipt, LoreGateReceipt):
        raise LoreGateError("receipt must be a LoreGateReceipt")
    target = _coerce_path(path)
    payload = json.dumps(receipt.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload, encoding="utf-8")
    except OSError as exc:
        raise LoreGateError(f"could not write lore receipt to {target}: {exc}") from exc
    return target


def load_lore_receipt(path: Path) -> LoreGateReceipt:
    """Load and validate a ``LoreGateReceipt`` JSON file from ``path``."""
    source = _coerce_path(path)
    try:
        raw = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise LoreGateError(f"could not read lore receipt from {source}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LoreGateError(f"lore receipt {source} is not valid JSON: {exc}") from exc
    try:
        return LoreGateReceipt.from_dict(data)
    except SchemaError as exc:
        raise LoreGateError(f"lore receipt {source} is invalid: {exc}") from exc
