"""Performance cue enrichment helpers for beat labels and prompts.

Pure standard-library module. It builds on `animepipe.performance.registry`
to measure emotional distance between recipes in PAD space, interpolate
emotional arcs, check blink/closed-eye override conflicts, and compile
lore-free acting cues into beat labels and prompt text.
"""

from __future__ import annotations

import math
from typing import Any

from animepipe.performance.registry import (
    check_vrm_overrides,
    emotion_coords,
    get_recipe,
    load_recipes_data,
)

_CURVES: frozenset[str] = frozenset({"linear", "ease", "ease_in", "ease_out"})
_CLOSED_EYE_AUS: frozenset[str] = frozenset({"AU43", "AU45"})
_DEFAULT_PAD_JUMP_THRESHOLD: float = 0.9


def _curve_value(curve: str, u: float) -> float:
    if curve == "linear":
        return u
    if curve == "ease":
        return u * u * (3.0 - 2.0 * u)
    if curve == "ease_in":
        return u * u
    return 1.0 - (1.0 - u) * (1.0 - u)


def _humanize(token: Any) -> str:
    return str(token).replace("_", " ").strip()


def _ensure_period(text: str) -> str:
    text = text.strip()
    if text and text[-1] not in ".!?":
        return text + "."
    return text


def pad_distance(recipe_a: str, recipe_b: str) -> float:
    """Return the Euclidean distance between two recipes in 3D PAD space."""
    return math.dist(emotion_coords(recipe_a), emotion_coords(recipe_b))


def arc_transition(
    recipe_a: str,
    recipe_b: str,
    steps: int = 3,
    curve: str = "ease",
    *,
    allow_snap: bool = False,
    include_ma: bool = False,
) -> dict[str, Any]:
    """Interpolate PAD keyframes from `recipe_a` to `recipe_b` along a curve.

    Flags sudden emotional jumps (distance above `pad_jump_threshold`) that
    need either a declared snap or a Ma hold.
    """
    if isinstance(steps, bool) or not isinstance(steps, int) or steps < 2:
        raise ValueError(f"steps must be an integer >= 2, got {steps!r}")
    if curve not in _CURVES:
        raise ValueError(f"Unknown curve: {curve!r}")

    start = emotion_coords(recipe_a)
    end = emotion_coords(recipe_b)

    keyframes: list[dict[str, Any]] = []
    for i in range(steps):
        u = i / (steps - 1)
        t = _curve_value(curve, u)
        keyframes.append(
            {
                "step": i,
                "t": round(t, 4),
                "pad": {
                    "pleasure": round(start[0] + (end[0] - start[0]) * t, 4),
                    "arousal": round(start[1] + (end[1] - start[1]) * t, 4),
                    "dominance": round(start[2] + (end[2] - start[2]) * t, 4),
                },
            }
        )

    threshold = float(
        load_recipes_data().get("pad_jump_threshold", _DEFAULT_PAD_JUMP_THRESHOLD)
    )
    distance = round(pad_distance(recipe_a, recipe_b), 4)
    requires_ma_or_snap = distance > threshold
    jump_warning = requires_ma_or_snap and not (allow_snap or include_ma)

    return {
        "from": recipe_a,
        "to": recipe_b,
        "distance": distance,
        "jump_warning": jump_warning,
        "requires_ma_or_snap": requires_ma_or_snap,
        "curve": curve,
        "keyframes": keyframes,
    }


def check_blink_conflict(recipe_id: str, *, eyes_closed: bool = False) -> list[str]:
    """Return VRM override warnings for a recipe, treating closed-eye AUs as closed eyes."""
    recipe = get_recipe(recipe_id)
    has_closed_au = any(
        isinstance(item, dict) and item.get("au") in _CLOSED_EYE_AUS
        for item in recipe.get("facs_aus", [])
    )
    closed = eyes_closed or has_closed_au
    return check_vrm_overrides(
        recipe["vrm_expression"], recipe["vrm_overrides"], eyes_closed=closed
    )


def enrich_label(recipe_id: str) -> str:
    """Return a compact deterministic performance label for a recipe."""
    recipe = get_recipe(recipe_id)
    aus = "+".join(f"{item['au']}({item['intensity']})" for item in recipe["facs_aus"])
    return (
        f"{recipe_id} [{aus} | Laban: {recipe['laban_effort']} "
        f"| cadence: {recipe['cadence']}]"
    )


def _acting_block(recipe: dict[str, Any]) -> str:
    parts: list[str] = []

    directives = [
        _ensure_period(str(d)) for d in recipe.get("prompt_directives", []) if str(d).strip()
    ]
    if directives:
        parts.append("Acting: " + " ".join(directives))

    breath = str(recipe.get("breath_cue", "") or "").strip()
    if breath:
        parts.append(_ensure_period(f"Breath: {breath}"))

    gaze = str(recipe.get("gaze_pattern", "") or "").strip()
    if gaze:
        parts.append(_ensure_period(f"Gaze: {_humanize(gaze)}"))

    timing: list[str] = []
    stagger = [_humanize(s) for s in recipe.get("stagger_order", []) if str(s).strip()]
    if stagger:
        timing.append("stagger " + " -> ".join(stagger))
    cadence = str(recipe.get("cadence", "") or "").strip()
    if cadence:
        timing.append(f"cadence {cadence}")
    if timing:
        parts.append(_ensure_period("Timing: " + "; ".join(timing)))

    return " ".join(parts)


def enrich_prompt(beat_text: str, recipe_id: str, *, include_codes: bool = False) -> str:
    """Append a deterministic acting block for `recipe_id` to `beat_text`."""
    if not isinstance(beat_text, str):
        raise TypeError(f"beat_text must be a str, got {type(beat_text).__name__}")
    recipe = get_recipe(recipe_id)
    acting = _acting_block(recipe)
    beat = beat_text.strip()

    if beat and acting:
        result = f"{_ensure_period(beat)} {acting}"
    else:
        result = beat or acting

    if include_codes:
        codes = f"[Performance: {enrich_label(recipe_id)}]"
        result = f"{result} {codes}" if result else codes
    return result
