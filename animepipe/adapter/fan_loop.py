"""adapter/fan_loop: audience/community prompt triage, local safety/rate-limit gate and response-pack seam.

Pure standard library, offline ($0) and deterministic. An audience prompt (FanPrompt)
is checked by a local safety gate (length, control characters, contact details, links,
blocked terms, paid-spend requests) and a local rate-limit gate (per-author and global
sliding windows plus duplicate detection over a caller-supplied history). The result is
a FanTriageDecision ("accept", "review" or "reject") that build_fan_response_pack turns
into a deterministic JSON FanResponsePack for the human review seam.

No clock is read: time comes from the prompt's own submitted_at_s and the history.
Every pack carries budget {"allow_paid": false, "max_cost_usd": 0, "estimated_cost_usd": 0}.

FanPrompt shape (plain dict or FanPrompt):

    {
      "prompt_id": "p_0001",          # required, [A-Za-z0-9][A-Za-z0-9._-]*
      "author_id": "viewer_42",       # required, same id rule (pseudonymous handle)
      "text": "show a sunrise over the valley",   # required
      "submitted_at_s": 1700000000.0, # required, finite number >= 0 (epoch seconds)
      "channel": "community",         # optional generic label, default "community"
      "locale": "en",                 # optional, default "en"
      "allow_paid": false,            # optional; true is rejected by the safety gate
      "budget": {...}                 # optional; any paid budget is rejected
    }

History entries are {"prompt_id", "author_id", "submitted_at_s", "text" (optional)}.
Policy overrides (all optional): max_text_chars, min_text_chars, window_s,
max_per_author, max_global, blocked_terms (list of strings), review_terms (list).
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "FanPrompt",
    "FanResponsePack",
    "FanTriageDecision",
    "build_fan_response_pack",
    "triage_fan_prompt",
]

PACK_SCHEMA = "fan_response_pack"
PACK_VERSION = "1.0"

DECISION_ACCEPT = "accept"
DECISION_REVIEW = "review"
DECISION_REJECT = "reject"
DECISIONS: tuple[str, ...] = (DECISION_ACCEPT, DECISION_REJECT, DECISION_REVIEW)

DEFAULT_POLICY: dict[str, Any] = {
    "max_text_chars": 500,
    "min_text_chars": 3,
    "window_s": 3600.0,
    "max_per_author": 3,
    "max_global": 200,
    "blocked_terms": (),
    "review_terms": (),
}

_ZERO_BUDGET: dict[str, Any] = {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*$")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?:\+?\d[\s().-]*){7,}")
_LINK_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")

_PROMPT_KEYS = frozenset({
    "prompt_id", "author_id", "text", "submitted_at_s", "channel", "locale", "allow_paid", "budget",
})
_HISTORY_KEYS = frozenset({"prompt_id", "author_id", "submitted_at_s", "text"})
_POLICY_KEYS = frozenset(DEFAULT_POLICY)


_UNSET: object = object()


class FanLoopError(ValueError):
    """Raised when a decision or response-pack input is malformed beyond triage."""


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def normalize_text(text: str) -> str:
    """NFC-normalize, collapse whitespace and strip (case preserved)."""
    return _WS_RE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def _fold(text: str) -> str:
    return normalize_text(text).casefold()


def _paid_requested(data: Mapping[str, Any]) -> bool:
    if data.get("allow_paid") is True:
        return True
    budget = data.get("budget")
    if isinstance(budget, Mapping):
        if budget.get("allow_paid") is True:
            return True
        for key in ("max_cost_usd", "estimated_cost_usd"):
            v = budget.get(key)
            if _is_number(v) and float(v) > 0:
                return True
    return False


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FanPrompt:
    """One normalized audience/community prompt."""

    prompt_id: str
    author_id: str
    text: str
    submitted_at_s: float
    channel: str = "community"
    locale: str = "en"

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_id": self.prompt_id,
            "author_id": self.author_id,
            "text": self.text,
            "submitted_at_s": self.submitted_at_s,
            "channel": self.channel,
            "locale": self.locale,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FanPrompt:
        prompt, errors, _flags = _parse_prompt(data)
        if prompt is None or errors:
            raise FanLoopError("; ".join(errors) or "invalid fan prompt")
        return prompt


@dataclass(frozen=True)
class FanTriageDecision:
    """Outcome of the local safety and rate-limit gates for one prompt."""

    prompt_id: str
    author_id: str
    decision: str
    reasons: tuple[str, ...] = ()
    safety_flags: tuple[str, ...] = ()
    rate_limit: dict[str, Any] = field(default_factory=dict)
    normalized_text: str = ""
    channel: str = "community"
    locale: str = "en"

    @property
    def accepted(self) -> bool:
        return self.decision == DECISION_ACCEPT

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_id": self.prompt_id,
            "author_id": self.author_id,
            "decision": self.decision,
            "reasons": list(self.reasons),
            "safety_flags": list(self.safety_flags),
            "rate_limit": dict(self.rate_limit),
            "normalized_text": self.normalized_text,
            "channel": self.channel,
            "locale": self.locale,
        }


@dataclass(frozen=True)
class FanResponsePack:
    """Deterministic response-pack seam handed to human review or reply drafting."""

    pack_id: str
    prompt_id: str
    author_id: str
    decision: str
    status: str
    reply_text: str
    reasons: tuple[str, ...] = ()
    request_text: str = ""
    channel: str = "community"
    locale: str = "en"
    budget: dict[str, Any] = field(default_factory=lambda: dict(_ZERO_BUDGET))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PACK_SCHEMA,
            "version": PACK_VERSION,
            "pack_id": self.pack_id,
            "prompt_id": self.prompt_id,
            "author_id": self.author_id,
            "decision": self.decision,
            "status": self.status,
            "reply_text": self.reply_text,
            "reasons": list(self.reasons),
            "request_text": self.request_text,
            "channel": self.channel,
            "locale": self.locale,
            "budget": dict(self.budget),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2, ensure_ascii=True) + "\n"


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def _parse_prompt(data: object) -> tuple[FanPrompt | None, list[str], list[str]]:
    """Return (prompt or None, structural errors, safety flags)."""
    errors: list[str] = []
    flags: list[str] = []
    if isinstance(data, FanPrompt):
        data = {**data.to_dict()}
    if not isinstance(data, Mapping):
        return None, ["prompt must be an object"], []
    unknown = sorted(str(k) for k in data if k not in _PROMPT_KEYS)
    if unknown:
        errors.append(f"unknown prompt keys: {', '.join(unknown)}")
    if _paid_requested(data):
        flags.append("paid_requested")

    ids: dict[str, str] = {}
    for key in ("prompt_id", "author_id"):
        v = data.get(key)
        if not isinstance(v, str) or not _ID_RE.match(v):
            errors.append(f"{key} must be an id of [A-Za-z0-9._-], got {v!r}")
            ids[key] = "invalid"
        else:
            ids[key] = v

    text = data.get("text")
    if not isinstance(text, str):
        errors.append(f"text must be a string, got {type(text).__name__}")
        text = ""

    ts = data.get("submitted_at_s")
    if not _is_number(ts) or float(ts) < 0:
        errors.append(f"submitted_at_s must be a finite number >= 0, got {ts!r}")
        ts = 0.0

    channel = data.get("channel", "community")
    if not isinstance(channel, str) or not _LABEL_RE.match(channel.strip().lower()):
        errors.append(f"channel must be a label of [a-z0-9_-], got {channel!r}")
        channel = "community"
    locale = data.get("locale", "en")
    if not isinstance(locale, str) or not _LOCALE_RE.match(locale.strip()):
        errors.append(f"locale must be a language tag like 'en' or 'en-US', got {locale!r}")
        locale = "en"

    prompt = FanPrompt(
        prompt_id=ids["prompt_id"],
        author_id=ids["author_id"],
        text=text,
        submitted_at_s=float(ts),
        channel=channel.strip().lower(),
        locale=locale.strip(),
    )
    return prompt, errors, flags


def _parse_policy(policy: object) -> tuple[dict[str, Any], list[str]]:
    out = dict(DEFAULT_POLICY)
    errors: list[str] = []
    if policy is None:
        return out, errors
    if not isinstance(policy, Mapping):
        return out, ["policy must be an object"]
    unknown = sorted(str(k) for k in policy if k not in _POLICY_KEYS)
    if unknown:
        errors.append(f"unknown policy keys: {', '.join(unknown)}")
    for key in ("max_text_chars", "min_text_chars", "max_per_author", "max_global"):
        if key in policy:
            v = policy[key]
            if not _is_int(v) or v < (0 if key == "min_text_chars" else 1):
                errors.append(f"policy.{key} must be an integer >= {'0' if key == 'min_text_chars' else '1'}")
            else:
                out[key] = v
    if "window_s" in policy:
        v = policy["window_s"]
        if not _is_number(v) or float(v) <= 0:
            errors.append("policy.window_s must be a number > 0")
        else:
            out["window_s"] = float(v)
    for key in ("blocked_terms", "review_terms"):
        if key in policy:
            v = policy[key]
            if isinstance(v, str) or not isinstance(v, Sequence):
                errors.append(f"policy.{key} must be a list of strings")
                continue
            terms: list[str] = []
            for t in v:
                if not isinstance(t, str) or not normalize_text(t):
                    errors.append(f"policy.{key} entries must be non-empty strings")
                    continue
                folded = _fold(t)
                if folded not in terms:
                    terms.append(folded)
            out[key] = tuple(sorted(terms))
    if out["min_text_chars"] > out["max_text_chars"]:
        errors.append("policy.min_text_chars must not exceed policy.max_text_chars")
    return out, errors


def _parse_history(history: object) -> tuple[list[dict[str, Any]], list[str]]:
    entries: list[dict[str, Any]] = []
    errors: list[str] = []
    if history is None:
        return entries, errors
    if isinstance(history, (str, bytes)) or not isinstance(history, Sequence):
        return entries, ["history must be a list"]
    for i, raw in enumerate(history):
        label = f"history[{i}]"
        if isinstance(raw, FanPrompt):
            raw = {k: v for k, v in raw.to_dict().items() if k in _HISTORY_KEYS}
        if not isinstance(raw, Mapping):
            errors.append(f"{label} must be an object")
            continue
        unknown = sorted(str(k) for k in raw if k not in _HISTORY_KEYS)
        if unknown:
            errors.append(f"{label} unknown keys: {', '.join(unknown)}")
        pid, aid, ts = raw.get("prompt_id"), raw.get("author_id"), raw.get("submitted_at_s")
        ok = True
        if not isinstance(pid, str) or not _ID_RE.match(pid):
            errors.append(f"{label}.prompt_id must be a valid id")
            ok = False
        if not isinstance(aid, str) or not _ID_RE.match(aid):
            errors.append(f"{label}.author_id must be a valid id")
            ok = False
        if not _is_number(ts) or float(ts) < 0:
            errors.append(f"{label}.submitted_at_s must be a finite number >= 0")
            ok = False
        text = raw.get("text", "")
        if not isinstance(text, str):
            errors.append(f"{label}.text must be a string")
            ok = False
        if ok:
            entries.append({
                "prompt_id": pid,
                "author_id": aid,
                "submitted_at_s": float(ts),
                "text": text,
            })
    return entries, errors


# --------------------------------------------------------------------------- #
# Gates
# --------------------------------------------------------------------------- #
def _safety_flags(text: str, policy: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Return (reject flags, review flags) for prompt text."""
    reject: list[str] = []
    review: list[str] = []
    norm = normalize_text(text)
    if any(unicodedata.category(ch) == "Cc" and ch not in "\n\t\r" for ch in text):
        reject.append("control_characters")
    if len(norm) < policy["min_text_chars"]:
        reject.append("text_too_short")
    if len(norm) > policy["max_text_chars"]:
        reject.append("text_too_long")
    if _EMAIL_RE.search(norm) or _PHONE_RE.search(norm):
        reject.append("contact_details")
    if _LINK_RE.search(norm):
        reject.append("external_link")
    folded = norm.casefold()
    if any(term in folded for term in policy["blocked_terms"]):
        reject.append("blocked_term")
    if any(term in folded for term in policy["review_terms"]):
        review.append("review_term")
    return reject, review


def _rate_limit(
    prompt: FanPrompt, history: Sequence[Mapping[str, Any]], policy: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str], list[str]]:
    window = float(policy["window_s"])
    t = prompt.submitted_at_s
    in_window = [
        h for h in history
        if h["prompt_id"] != prompt.prompt_id and 0 <= t - h["submitted_at_s"] <= window
    ]
    author_count = sum(1 for h in in_window if h["author_id"] == prompt.author_id)
    global_count = len(in_window)
    folded = _fold(prompt.text)
    duplicate = any(
        h["author_id"] == prompt.author_id and h["text"] and _fold(h["text"]) == folded
        for h in in_window
    )
    reject: list[str] = []
    review: list[str] = []
    if author_count >= policy["max_per_author"]:
        reject.append("rate_limit_author")
    if global_count >= policy["max_global"]:
        reject.append("rate_limit_global")
    if duplicate:
        review.append("duplicate_prompt")
    info = {
        "window_s": window,
        "max_per_author": policy["max_per_author"],
        "max_global": policy["max_global"],
        "author_count_in_window": author_count,
        "global_count_in_window": global_count,
        "author_remaining": max(0, policy["max_per_author"] - author_count - 1),
        "duplicate": duplicate,
    }
    return info, reject, review


def triage_fan_prompt(
    prompt: object,
    history: object = None,
    policy: object = None,
) -> FanTriageDecision:
    """Triage one audience prompt through the local safety and rate-limit gates.

    Never raises for bad input: malformed prompts, history or policy produce a
    "reject" decision with reason codes. Precedence: structural/safety/rate-limit
    rejects > review flags > accept.
    """
    parsed, errors, flags = _parse_prompt(prompt)
    pol, pol_errors = _parse_policy(policy)
    hist, hist_errors = _parse_history(history)
    assert parsed is not None or errors
    if parsed is None:
        parsed = FanPrompt("invalid", "invalid", "", 0.0)

    reject = list(errors)
    if errors:
        reject = [f"invalid_prompt: {e}" for e in errors]
    reject += [f"invalid_policy: {e}" for e in pol_errors]
    reject += [f"invalid_history: {e}" for e in hist_errors]

    safety_reject: list[str] = []
    review: list[str] = []
    if not errors:
        safety_reject, review = _safety_flags(parsed.text, pol)
    paid = list(flags)
    rate_info, rl_reject, rl_review = _rate_limit(parsed, hist, pol)

    all_reject = reject + paid + safety_reject + rl_reject
    all_review = review + rl_review
    if all_reject:
        decision = DECISION_REJECT
        reasons = all_reject
    elif all_review:
        decision = DECISION_REVIEW
        reasons = all_review
    else:
        decision = DECISION_ACCEPT
        reasons = []
    safety_flags = sorted(set(paid + safety_reject))
    return FanTriageDecision(
        prompt_id=parsed.prompt_id,
        author_id=parsed.author_id,
        decision=decision,
        reasons=tuple(reasons),
        safety_flags=tuple(safety_flags),
        rate_limit=rate_info,
        normalized_text=normalize_text(parsed.text),
        channel=parsed.channel,
        locale=parsed.locale,
    )


# --------------------------------------------------------------------------- #
# Response pack
# --------------------------------------------------------------------------- #
_STATUS = {DECISION_ACCEPT: "queued_for_production", DECISION_REVIEW: "held_for_review",
           DECISION_REJECT: "declined"}
_REPLY = {
    DECISION_ACCEPT: "Thanks for your prompt. It has been queued for the production team.",
    DECISION_REVIEW: "Thanks for your prompt. It is held for a quick check by the team.",
    DECISION_REJECT: "Thanks for your prompt. We are unable to take it this time.",
}


def _coerce_decision(decision: object) -> FanTriageDecision:
    if isinstance(decision, FanTriageDecision):
        d = decision.to_dict()
    elif isinstance(decision, Mapping):
        d = dict(decision)
    else:
        raise FanLoopError("decision must be a FanTriageDecision or object")
    for key in ("prompt_id", "author_id"):
        v = d.get(key)
        if not isinstance(v, str) or not _ID_RE.match(v):
            raise FanLoopError(f"decision.{key} must be a valid id, got {v!r}")
    if d.get("decision") not in DECISIONS:
        raise FanLoopError(f"decision.decision must be one of {', '.join(DECISIONS)}")
    reasons = d.get("reasons", [])
    if isinstance(reasons, str) or not isinstance(reasons, Sequence) or not all(
        isinstance(r, str) for r in reasons
    ):
        raise FanLoopError("decision.reasons must be a list of strings")
    text = d.get("normalized_text", "")
    if not isinstance(text, str):
        raise FanLoopError("decision.normalized_text must be a string")
    channel = d.get("channel", "community")
    locale = d.get("locale", "en")
    if not isinstance(channel, str) or not isinstance(locale, str):
        raise FanLoopError("decision.channel and decision.locale must be strings")
    return FanTriageDecision(
        prompt_id=d["prompt_id"],
        author_id=d["author_id"],
        decision=d["decision"],
        reasons=tuple(reasons),
        normalized_text=text,
        channel=channel,
        locale=locale,
    )


def build_fan_response_pack(
    decision: object, reply_text: object = _UNSET
) -> FanResponsePack:
    """Build the deterministic response pack for a triage decision.

    reply_text optionally overrides the default status reply (non-empty string).
    Rejected prompts never carry the request text forward into the pack.
    """
    d = _coerce_decision(decision)
    if reply_text is not _UNSET:
        if not isinstance(reply_text, str) or not normalize_text(reply_text):
            raise FanLoopError("reply_text must be a non-empty string")
        reply = normalize_text(reply_text)
    else:
        reply = _REPLY[d.decision]
    return FanResponsePack(
        pack_id=f"fan_response_{d.prompt_id}",
        prompt_id=d.prompt_id,
        author_id=d.author_id,
        decision=d.decision,
        status=_STATUS[d.decision],
        reply_text=reply,
        reasons=d.reasons,
        request_text="" if d.decision == DECISION_REJECT else d.normalized_text,
        channel=d.channel,
        locale=d.locale,
        budget=dict(_ZERO_BUDGET),
    )
