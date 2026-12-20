"""Hierarchical Fallback Ladder (animepipe v0).

When a shot cannot be produced on its current rung, the ladder escalates one step
down toward cheaper, fully deterministic rendering:

* Rung 1: ``BlueprintRoute`` (``pinned_keyframes`` / ``image_to_video`` full action)
* Rung 2: Surgical 1-2s ``gap_bridge`` (``BlueprintRoute`` shortened to <= 2.0 s
  between two ``HeroFrame``s)
* Rung 3: ``PuppetRoute`` (``parallax`` / ``dialogue`` 2D motion + ``PostRecipe`` impact punch)
* Rung 4: Zero-credit ``harmony_hold`` (``PuppetRoute`` dramatic still hold + camera drift)

Every step returns an explicit audit record
``{"rung", "action", "reason", "trigger_hash"}`` for the ``ValidationGate`` receipt.
"""

from __future__ import annotations

import copy
import re

from animepipe.cache.dag_cache import hash_bytes

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

RUNG_BLUEPRINT = 1
RUNG_GAP_BRIDGE = 2
RUNG_PUPPET = 3
RUNG_HARMONY_HOLD = 4
MAX_RUNG = 4

GAP_BRIDGE_MAX_S = 2.0
GAP_BRIDGE_MIN_S = 1.0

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
    # The ShotContract schema forbids extra top-level keys, so the rung is inferred
    # from schema fields only: route, puppet.mode and blueprint.gap_bridge_s.
    route = contract.get("route")
    bp = contract.get("blueprint") if isinstance(contract.get("blueprint"), dict) else {}
    mode = _puppet(contract).get("mode")
    if route == "PuppetRoute" or (route is None and mode is not None and not bp):
        return RUNG_HARMONY_HOLD if mode == "harmony_hold" else RUNG_PUPPET
    if bp.get("gap_bridge_s") is not None or contract.get("gap_bridge_s") is not None:
        return RUNG_GAP_BRIDGE
    return RUNG_BLUEPRINT


def _is_dialogue(contract: dict) -> bool:
    if _puppet(contract).get("mode") == "dialogue":
        return True
    if contract.get("shot_type") == "dialogue" or contract.get("beat_type") == "dialogue":
        return True
    audio = contract.get("audio")
    return isinstance(audio, dict) and bool(audio.get("path")) and audio.get("is_voice", True) is not False


def _apply_rung(contract: dict, rung: int) -> dict:
    c = copy.deepcopy(contract)
    bp = c.get("blueprint") if isinstance(c.get("blueprint"), dict) else {}
    puppet = dict(_puppet(c))

    if rung in (RUNG_BLUEPRINT, RUNG_GAP_BRIDGE):
        c["route"] = "BlueprintRoute"
        bp.setdefault("provider", "grok_imagine")
        bp.setdefault("execution_mode", "manual_handoff")
        bp.setdefault("control_mode", "pinned_keyframes")
        if isinstance(c.get("post"), dict):
            c["post"] = dict(c["post"])
            c["post"]["upscale"] = "none" if bp["control_mode"] == "image_to_video" else "ffmpeg_lanczos"
    if rung == RUNG_BLUEPRINT:
        bp.pop("gap_bridge_s", None)
    elif rung == RUNG_GAP_BRIDGE:
        gap = bp.get("gap_bridge_s", c.get("gap_bridge_s"))
        if gap is None:
            duration = float(c.get("duration_s", GAP_BRIDGE_MAX_S) or GAP_BRIDGE_MAX_S)
            gap = min(GAP_BRIDGE_MAX_S, max(GAP_BRIDGE_MIN_S, duration))
        bp["gap_bridge_s"] = min(GAP_BRIDGE_MAX_S, float(gap))
    elif rung == RUNG_PUPPET:
        c["route"] = "PuppetRoute"
        c.pop("blueprint", None)
        bp = {}
        puppet["mode"] = "dialogue" if _is_dialogue(c) else "parallax"
        if isinstance(c.get("post"), dict):
            post = dict(c["post"])
            if post.get("impact_flash") is None:
                duration = float(c.get("duration_s", 1.0) or 1.0)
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
    """4-step Hierarchical Fallback Ladder."""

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
    rung = current_rung(contract)
    if failure_reason is None:
        reason = "initial rung selection"
    elif rung >= MAX_RUNG:
        reason = f"rung {MAX_RUNG} is terminal; {failure_reason}"
    else:
        reason = f"escalated from rung {rung}: {failure_reason}"
        rung += 1
    updated = _apply_rung(contract, rung)
    trigger = str(trigger_hash or "")
    if not _SHA256_RE.match(trigger):
        # StageReceipt fallback_audit requires a 64-hex sha256 (or the sha256 of ""
        # when no trigger hash was supplied); hash any other label deterministically.
        trigger = hash_bytes(trigger.encode("utf-8"))
    audit = {
        "rung": rung,
        "action": RUNG_ACTIONS[rung],
        "reason": reason,
        "trigger_hash": trigger,
    }
    # The audit record is returned separately so the caller can log it in the
    # StageReceipt via ValidationGate.record_fallback_audit (contract stays schema-valid).
    return updated, audit
