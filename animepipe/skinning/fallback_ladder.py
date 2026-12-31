"""Hierarchical Fallback Ladder & Prompt Triage split (animepipe v0 / Phase 3).

Separates two distinct failure domains:

* **Prompt Triage** (``prompt_triage``): creative, lint, anchor, cardinality,
  or constraint defects. Never blindly swaps providers or descends the
  execution ladder — returns the contract unchanged for prompt repair.
* **Execution Fallback** (``execution_fallback``): provider outages, timeouts,
  429/5xx, unsupported model capability, or manual-handoff/budget blocks.
  Routes cleanly across the provider ladder (including ``grok_imagine``) and
  then descends the 4-rung structural ladder:

  * Rung 1: ``BlueprintRoute`` (full action)
  * Rung 2: Surgical 1-2s ``gap_bridge`` (``BlueprintRoute`` shortened to <= 2.0 s
    between two ``HeroFrame``s)
  * Rung 3: ``PuppetRoute`` (``parallax`` / ``dialogue`` 2D motion + ``PostRecipe`` impact punch)
  * Rung 4: Zero-credit ``harmony_hold`` (``PuppetRoute`` dramatic still hold + camera drift)
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Sequence
from typing import Any

from animepipe.cache.dag_cache import hash_bytes

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

RUNG_BLUEPRINT = 1
RUNG_GAP_BRIDGE = 2
RUNG_PUPPET = 3
RUNG_HARMONY_HOLD = 4
MAX_RUNG = 4

GAP_BRIDGE_MAX_S = 2.0
GAP_BRIDGE_MIN_S = 1.0

FAILURE_CATEGORY_PROMPT_TRIAGE = "prompt_triage"
FAILURE_CATEGORY_EXECUTION_FALLBACK = "execution_fallback"
VALID_FAILURE_CATEGORIES: tuple[str, ...] = (
    FAILURE_CATEGORY_PROMPT_TRIAGE,
    FAILURE_CATEGORY_EXECUTION_FALLBACK,
)

PROVIDER_CONTROL_DEFAULTS: dict[str, str] = {
    "grok_imagine": "pinned_keyframes",
    "kling": "start_end_frame",
    "seedance": "first_last_frame",
    "runway": "first_last_frame",
}

EXECUTION_PROVIDER_ORDER: tuple[str, ...] = (
    "kling",
    "grok_imagine",
    "seedance",
    "runway",
)

_PROMPT_TRIAGE_TOKENS: tuple[str, ...] = (
    "preroll_",
    "pre-roll",
    "lint",
    "missing anchor",
    "anchor",
    "cardinality",
    "constraint",
    "prompt_brief",
    "screen_direction",
    "scale_lock",
    "reference_board",
    "banned",
    "slop",
    "timeline",
    "audio_exclusion",
    "beat_repair",
    "prompt_triage",
)

# Infrastructure / provider failures take precedence over incidental triage words.
_EXECUTION_TOKENS: tuple[str, ...] = (
    "timeout",
    "timed out",
    "connection reset",
    "connection refused",
    "connection error",
    "network",
    "download fail",
    "download error",
    "rate limit",
    "rate-limit",
    "429",
    "500",
    "502",
    "503",
    "504",
    "5xx",
    "outage",
    "unavailable",
    "server error",
    "internal error",
    "unsupported model",
    "unsupported capability",
    "provider error",
    "provider failed",
    "manual_handoff",
    "budget",
)

# Prompt / policy rejections that carry no triage keyword.
_PROMPT_REJECTION_TOKENS: tuple[str, ...] = (
    "invalid prompt",
    "prompt rejected",
    "prompt error",
    "safety filter",
    "content policy",
    "policy violation",
    "moderation",
    "prompt_triage",
)

RUNG_ACTIONS = {
    RUNG_BLUEPRINT: "BlueprintRoute full action (pinned_keyframes / image_to_video)",
    RUNG_GAP_BRIDGE: "BlueprintRoute surgical gap_bridge (<= 2.0s between two HeroFrames)",
    RUNG_PUPPET: "PuppetRoute 2D motion (parallax / dialogue) with PostRecipe impact punch",
    RUNG_HARMONY_HOLD: "PuppetRoute harmony_hold dramatic still hold with camera drift",
}


def _puppet(contract: dict) -> dict:
    cfg = contract.get("puppet")
    return cfg if isinstance(cfg, dict) else {}


def current_rung(contract: dict) -> int:
    """Infer which ladder rung a ShotContract is currently assigned to."""
    _require_contract(contract)
    route = contract.get("route")
    bp = contract.get("blueprint") if isinstance(contract.get("blueprint"), dict) else {}
    mode = _puppet(contract).get("mode")
    if route == "PuppetRoute" or (route is None and mode is not None and not bp):
        return RUNG_HARMONY_HOLD if mode == "harmony_hold" else RUNG_PUPPET
    if bp.get("gap_bridge_s") is not None or contract.get("gap_bridge_s") is not None:
        return RUNG_GAP_BRIDGE
    return RUNG_BLUEPRINT


def classify_failure(failure_reason: str) -> str:
    """Classify a failure reason into ``prompt_triage`` or ``execution_fallback``.

    Execution/infrastructure signals win over incidental triage keywords; prompt and
    policy rejections route to ``prompt_triage``; empty or unrecognized reasons fail
    closed to ``prompt_triage`` so providers are never swapped blindly.
    """
    lowered = str(failure_reason or "").strip().lower()
    if not lowered:
        return FAILURE_CATEGORY_PROMPT_TRIAGE
    if any(token in lowered for token in _EXECUTION_TOKENS):
        return FAILURE_CATEGORY_EXECUTION_FALLBACK
    return FAILURE_CATEGORY_PROMPT_TRIAGE


def route_execution_provider(
    current_provider: str,
    *,
    excluded: Sequence[str] = (),
) -> str | None:
    """Return the next available execution provider strictly down the ladder, or None if exhausted."""
    cur = str(current_provider or "").strip().lower()
    blocked = {cur} | {str(p).strip().lower() for p in excluded if str(p).strip()}
    start = EXECUTION_PROVIDER_ORDER.index(cur) + 1 if cur in EXECUTION_PROVIDER_ORDER else 0
    for candidate in EXECUTION_PROVIDER_ORDER[start:]:
        if candidate not in blocked:
            return candidate
    return None


def _is_dialogue(contract: dict) -> bool:
    if _puppet(contract).get("mode") == "dialogue":
        return True
    if contract.get("shot_type") == "dialogue" or contract.get("beat_type") == "dialogue":
        return True
    audio = contract.get("audio")
    return isinstance(audio, dict) and bool(audio.get("path")) and audio.get("is_voice", True) is not False


def _finite_positive(value: Any, default: float) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return num if math.isfinite(num) and num > 0 else default


def _normalize_trigger(trigger_hash: Any) -> str:
    if trigger_hash is None:
        trigger_hash = ""
    if not isinstance(trigger_hash, str):
        raise ValueError("trigger_hash must be a string")
    try:
        encoded = trigger_hash.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("trigger_hash must not contain lone surrogate characters") from exc
    if _SHA256_RE.match(trigger_hash):
        return trigger_hash
    return hash_bytes(encoded)


def _require_contract(contract: Any) -> dict:
    if not isinstance(contract, dict):
        raise ValueError(f"contract must be a mapping, got {type(contract).__name__}")
    return contract


def _apply_rung(contract: dict, rung: int) -> dict:
    c = copy.deepcopy(contract)
    bp = c.get("blueprint") if isinstance(c.get("blueprint"), dict) else {}
    puppet = dict(_puppet(c))

    if rung in (RUNG_BLUEPRINT, RUNG_GAP_BRIDGE):
        c["route"] = "BlueprintRoute"
        from animepipe.skinning.ingest import resolve_provider, validate_provider_control_mode

        provider = resolve_provider(c)
        mode = bp.get("control_mode") or c.get("control_mode")
        if mode is not None:
            mode_error = validate_provider_control_mode(provider, str(mode))
            if mode_error is not None:
                raise ValueError(mode_error)
        bp["provider"] = provider
        bp.setdefault("execution_mode", "manual_handoff")
        bp.setdefault("control_mode", PROVIDER_CONTROL_DEFAULTS.get(provider, "pinned_keyframes"))
        if isinstance(c.get("post"), dict):
            c["post"] = dict(c["post"])
            c["post"]["upscale"] = "none" if bp["control_mode"] == "image_to_video" else "ffmpeg_lanczos"
    if rung == RUNG_BLUEPRINT:
        bp.pop("gap_bridge_s", None)
    elif rung == RUNG_GAP_BRIDGE:
        gap = bp.get("gap_bridge_s", c.get("gap_bridge_s"))
        if gap is None:
            duration = _finite_positive(c.get("duration_s"), GAP_BRIDGE_MAX_S)
            gap = min(GAP_BRIDGE_MAX_S, max(GAP_BRIDGE_MIN_S, duration))
        else:
            gap = _finite_positive(gap, GAP_BRIDGE_MAX_S)
        bp["gap_bridge_s"] = min(GAP_BRIDGE_MAX_S, gap)
    elif rung == RUNG_PUPPET:
        c["route"] = "PuppetRoute"
        c.pop("blueprint", None)
        bp = {}
        puppet["mode"] = "dialogue" if _is_dialogue(c) else "parallax"
        if isinstance(c.get("post"), dict):
            post = dict(c["post"])
            if post.get("impact_flash") is None:
                duration = _finite_positive(c.get("duration_s"), 1.0)
                post["impact_flash"] = {"timestamp_s": round(duration / 2.0, 6)}
            c["post"] = post
    else:
        c["route"] = "PuppetRoute"
        c.pop("blueprint", None)
        bp = {}
        puppet["mode"] = "harmony_hold"

    if bp and c.get("route") == "BlueprintRoute":
        c["blueprint"] = bp
    if c.get("route") == "PuppetRoute":
        c["puppet"] = puppet
    elif c.get("route") == "BlueprintRoute":
        c.pop("puppet", None)
    return c


class FallbackLadder:
    """4-step Hierarchical Fallback Ladder with Prompt Triage / Execution Fallback split."""

    rungs = (RUNG_BLUEPRINT, RUNG_GAP_BRIDGE, RUNG_PUPPET, RUNG_HARMONY_HOLD)

    def select(
        self, contract: dict, failure_reason: str | None = None, trigger_hash: str = ""
    ) -> tuple[dict, dict]:
        return select_fallback_rung(contract, failure_reason, trigger_hash)

    def escalate(
        self, contract: dict, failure_reason: str, trigger_hash: str = ""
    ) -> tuple[dict, dict]:
        """Move exactly one rung down from the contract's current rung."""
        return select_fallback_rung(contract, failure_reason or "unspecified failure", trigger_hash)

    def triage_or_fallback(
        self,
        contract: dict,
        failure_reason: str,
        trigger_hash: str = "",
        *,
        category: str | None = None,
        allow_provider_swap: bool = True,
        excluded_providers: Sequence[str] = (),
    ) -> tuple[dict, dict]:
        return triage_or_fallback(
            contract,
            failure_reason,
            trigger_hash,
            category=category,
            allow_provider_swap=allow_provider_swap,
            excluded_providers=excluded_providers,
        )


def select_fallback_rung(
    contract: dict, failure_reason: str | None = None, trigger_hash: str = ""
) -> tuple[dict, dict]:
    """Select or escalate the ladder rung.

    * ``failure_reason is None``: assign the rung the contract currently describes
      (no escalation).
    * ``failure_reason`` given: the current rung failed (or is blocked by budget /
      manual-handoff policy), so escalate exactly one rung (1 -> 2 -> 3 -> 4).
      Rung 4 is terminal and stays at rung 4.
    """
    _require_contract(contract)
    rung = current_rung(contract)
    if failure_reason is None:
        reason = "initial rung selection"
    elif rung >= MAX_RUNG:
        reason = f"rung {MAX_RUNG} is terminal; {failure_reason}"
    else:
        reason = f"escalated from rung {rung}: {failure_reason}"
        rung += 1
    updated = _apply_rung(contract, rung)
    audit = {
        "rung": rung,
        "action": RUNG_ACTIONS[rung],
        "reason": reason,
        "trigger_hash": _normalize_trigger(trigger_hash),
    }
    return updated, audit


def triage_or_fallback(
    contract: dict,
    failure_reason: str,
    trigger_hash: str = "",
    *,
    category: str | None = None,
    allow_provider_swap: bool = True,
    excluded_providers: Sequence[str] = (),
) -> tuple[dict, dict]:
    """Route a failure cleanly to Prompt Triage or Execution Fallback.

    * ``prompt_triage``: returns a deep copy of ``contract`` unchanged (same
      provider and rung) so the caller repairs prompt/lint defects first.
    * ``execution_fallback``: swaps to the next available provider (including
      ``grok_imagine``) when ``allow_provider_swap`` is True on ``BlueprintRoute``;
      otherwise escalates one rung down via ``select_fallback_rung``.
    """
    _require_contract(contract)
    if failure_reason is not None and not isinstance(failure_reason, str):
        raise ValueError("failure_reason must be a string")
    resolved = classify_failure(failure_reason) if category is None else category
    if resolved not in VALID_FAILURE_CATEGORIES:
        raise ValueError(f"unsupported failure category {resolved!r}")
    trigger = _normalize_trigger(trigger_hash)
    from animepipe.skinning.ingest import resolve_provider

    cur_provider = resolve_provider(contract)

    if resolved == FAILURE_CATEGORY_PROMPT_TRIAGE:
        return copy.deepcopy(contract), {
            "category": FAILURE_CATEGORY_PROMPT_TRIAGE,
            "action_type": "repair_prompt",
            "provider_swapped": False,
            "escalated": False,
            "rung": current_rung(contract),
            "provider": cur_provider,
            "action": "Prompt Triage: repair prompt/lint/anchor defect before re-rolling",
            "reason": failure_reason,
            "trigger_hash": trigger,
        }

    if not isinstance(allow_provider_swap, bool):
        raise ValueError("allow_provider_swap must be a boolean")
    if allow_provider_swap and contract.get("route") == "BlueprintRoute":
        next_provider = route_execution_provider(cur_provider, excluded=excluded_providers)
        if next_provider is not None:
            updated = copy.deepcopy(contract)
            raw_bp = updated.get("blueprint")
            if raw_bp is not None and not isinstance(raw_bp, dict):
                raise ValueError("blueprint must be an object for execution fallback provider swap")
            upd_bp = dict(raw_bp or {})
            upd_bp["provider"] = next_provider
            upd_bp.setdefault("execution_mode", "manual_handoff")
            upd_bp["control_mode"] = PROVIDER_CONTROL_DEFAULTS[next_provider]
            updated["blueprint"] = upd_bp
            return updated, {
                "category": FAILURE_CATEGORY_EXECUTION_FALLBACK,
                "action_type": "provider_fallback",
                "provider_swapped": True,
                "escalated": False,
                "from_provider": cur_provider,
                "to_provider": next_provider,
                "rung": current_rung(updated),
                "action": f"Execution Fallback: rerouted provider {cur_provider} -> {next_provider}",
                "reason": failure_reason,
                "trigger_hash": trigger,
            }

    updated, audit = select_fallback_rung(contract, failure_reason, trigger)
    audit = {
        **audit,
        "category": FAILURE_CATEGORY_EXECUTION_FALLBACK,
        "action_type": "rung_escalation",
        "provider_swapped": False,
        "escalated": True,
    }
    return updated, audit
