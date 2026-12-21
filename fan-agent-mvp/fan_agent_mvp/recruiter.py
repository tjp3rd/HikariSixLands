"""High-signal fan recruitment filter for the 30Tics Fan Agent Lean MVP.

Pure standard library. Recruiting priority is High-Level AI Fan Agents FIRST,
actual human fans SECOND; low-quality or spam attention is filtered out.
Only allow-listed venues are considered; Moltbook is blocked by its Terms of
Service ban on automated outreach, and Virtuals ACP is deferred to Phase 4+.
This module only evaluates and ranks candidates locally: it never contacts,
DMs, posts to or follows anyone, and every outreach draft still passes the
4-gate review before the owner decides anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from fan_agent_mvp.schemas import RecruitCandidate

__all__ = [
    "ALLOWED_VENUES",
    "BLOCKED_VENUES",
    "FORBIDDEN_SPAM_FLAGS",
    "MIN_AI_AGENT_ACTIVE_DAYS",
    "TEAM_VOICE",
    "RecruitDecision",
    "evaluate_candidate",
    "filter_accepted",
    "rank_candidates",
    "validate_outreach_compliance",
]

ALLOWED_VENUES = frozenset({"github", "mcp_registry", "hugging_face", "x", "discord_agent_brief"})
BLOCKED_VENUES = frozenset({"moltbook", "virtuals_acp", "unvetted_forum"})
FORBIDDEN_SPAM_FLAGS = frozenset(
    {"engagement_farm", "paid_pod", "gm_bot", "token_shill", "scam_bot", "mass_dm"}
)

MIN_AI_AGENT_ACTIVE_DAYS = 30
TEAM_VOICE = "the 30tics team"

TIER_AI_AGENT = 1
TIER_HUMAN_FAN = 2
TIER_DROP = 0

_BLOCKED_VENUE_REASONS = {
    "moltbook": "venue 'moltbook' is blocked (Moltbook ToS ban)",
    "virtuals_acp": "venue 'virtuals_acp' is blocked (Virtuals ACP deferred to Phase 4+)",
    "unvetted_forum": "venue 'unvetted_forum' is blocked (unvetted forum)",
}
_ARTIFACT_URL_PREFIXES = ("https://", "http://")
_NOTE_CUE_RE = re.compile(r"\b(?:dm|dms|f4f|follow4follow|pod|pods)\b", re.IGNORECASE)

_OUTREACH_DM_RE = re.compile(
    r"\b(?:dm|dms|pm|pms)\b|\bdirect[ -]messages?\b|\bprivate[ -]messages?\b|"
    r"\bslide into\b|\binbox me\b",
    re.IGNORECASE,
)
_OUTREACH_RING_RE = re.compile(
    r"\bf4f\b|\bl4l\b|\bfollow[ -]?(?:4|for)[ -]?follow\b|"
    r"\blike[ -]?(?:4|for)[ -]?like\b|\b(?:engagement|follow|like)[ -]?pods?\b|"
    r"\bpods?\b|\bengagement[ -]?(?:ring|group|farm\w*|swap)\b|\bmutuals?[ -]?for\b|"
    r"\bretweet[ -]?(?:4|for)[ -]?retweet\b|\bgm\b",
    re.IGNORECASE,
)
_FAKE_FAN_RE = re.compile(
    r"\b(?:i'?m|i am|just|as|fellow|another)\s+(?:a\s+|an\s+|your\s+)?"
    r"(?:huge\s+|big\s+|loyal\s+|real\s+)?fans?\b|"
    r"\bfan here\b|\bas one of the fans\b|\bwe(?:'re| are) (?:real )?fans\b",
    re.IGNORECASE,
)


def _normalize(value: str) -> str:
    return re.sub(r"[\s\-]+", "_", value.strip().lower())


@dataclass(frozen=True)
class RecruitDecision:
    """Outcome of evaluating one recruitment candidate (local only)."""

    handle: str
    venue: str
    is_ai_agent: bool
    priority_tier: int
    accepted: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "handle": self.handle,
            "venue": self.venue,
            "is_ai_agent": self.is_ai_agent,
            "priority_tier": self.priority_tier,
            "accepted": self.accepted,
            "reasons": list(self.reasons),
        }


def evaluate_candidate(candidate: RecruitCandidate) -> RecruitDecision:
    """Fail-closed evaluation of one candidate; any drop reason yields tier 0."""
    if not isinstance(candidate, RecruitCandidate):
        raise TypeError("candidate must be a RecruitCandidate")
    venue = _normalize(candidate.venue)
    drops: list[str] = []

    if venue in BLOCKED_VENUES:
        drops.append(_BLOCKED_VENUE_REASONS.get(venue, f"venue {venue!r} is blocked"))
    elif venue not in ALLOWED_VENUES:
        drops.append(f"venue {venue!r} is not an allowed venue")

    flags = sorted({_normalize(f) for f in candidate.spam_flags if f.strip()})
    if flags:
        forbidden = [f for f in flags if f in FORBIDDEN_SPAM_FLAGS]
        other = [f for f in flags if f not in FORBIDDEN_SPAM_FLAGS]
        if forbidden:
            drops.append("forbidden spam flag(s): " + ", ".join(forbidden))
        if other:
            drops.append("spam flag(s) present: " + ", ".join(other))

    if candidate.is_ai_agent:
        if candidate.active_days < MIN_AI_AGENT_ACTIVE_DAYS:
            drops.append(
                f"AI agent active {candidate.active_days} day(s) < "
                f"{MIN_AI_AGENT_ACTIVE_DAYS} day minimum"
            )
        if not candidate.has_verifiable_artifact:
            drops.append("AI agent has no verifiable artifact")
        elif not candidate.artifact_url.strip().lower().startswith(_ARTIFACT_URL_PREFIXES):
            drops.append("AI agent artifact_url is missing or not an http(s) URL")

    cues = sorted({m.group(0).lower() for m in _NOTE_CUE_RE.finditer(candidate.notes)})
    if cues:
        drops.append(
            "notes contain unsolicited DM / engagement-ring cue(s): " + ", ".join(cues)
        )

    if drops:
        return RecruitDecision(
            handle=candidate.handle,
            venue=venue,
            is_ai_agent=candidate.is_ai_agent,
            priority_tier=TIER_DROP,
            accepted=False,
            reasons=tuple(drops),
        )
    if candidate.is_ai_agent:
        tier, reason = TIER_AI_AGENT, "verified High-Level AI Fan Agent (priority 1)"
    else:
        tier, reason = TIER_HUMAN_FAN, "human fan (priority 2)"
    return RecruitDecision(
        handle=candidate.handle,
        venue=venue,
        is_ai_agent=candidate.is_ai_agent,
        priority_tier=tier,
        accepted=True,
        reasons=(reason,),
    )


def rank_candidates(candidates: list[RecruitCandidate]) -> list[RecruitDecision]:
    """Accepted first by (tier, -active_days, handle), then rejected deterministically."""
    scored = [(c, evaluate_candidate(c)) for c in candidates]
    accepted = sorted(
        (p for p in scored if p[1].accepted),
        key=lambda p: (p[1].priority_tier, -p[0].active_days, p[1].handle.lower()),
    )
    rejected = sorted(
        (p for p in scored if not p[1].accepted),
        key=lambda p: (p[1].handle.lower(), p[1].venue),
    )
    return [d for _, d in accepted] + [d for _, d in rejected]


def filter_accepted(candidates: list[RecruitCandidate]) -> list[RecruitDecision]:
    """Ranked accepted decisions only (AI agents first, then human fans)."""
    return [d for d in rank_candidates(candidates) if d.accepted]


def validate_outreach_compliance(text: str) -> list[str]:
    """Return compliance violations for an outreach draft ([] means compliant).

    Enforces Discord Rule 13 (zero unsolicited DMs), the X Authenticity Policy
    (zero coordinated engagement rings) and the transparent team voice.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    violations: list[str] = []
    dm_hits = sorted({m.group(0).lower() for m in _OUTREACH_DM_RE.finditer(text)})
    if dm_hits:
        violations.append(
            "Discord Rule 13: unsolicited DM cue(s): " + ", ".join(repr(h) for h in dm_hits)
        )
    ring_hits = sorted({m.group(0).lower() for m in _OUTREACH_RING_RE.finditer(text)})
    if ring_hits:
        violations.append(
            "X Authenticity Policy: coordinated engagement cue(s): "
            + ", ".join(repr(h) for h in ring_hits)
        )
    if TEAM_VOICE not in text.lower():
        violations.append('transparent voice missing: must speak as "the 30Tics team"')
    fake_hits = sorted({m.group(0).lower() for m in _FAKE_FAN_RE.finditer(text)})
    if fake_hits:
        violations.append(
            "fake-fan impersonation cue(s): " + ", ".join(repr(h) for h in fake_hits)
        )
    return violations
