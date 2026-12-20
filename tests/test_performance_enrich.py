"""Performance enrichment checks (PAD distance, emotional arcs, blink conflicts, labels, prompts).

Checks:
1. `pad_distance`: zero for identical recipes, symmetric, and large for contrasting emotions.
2. `arc_transition`: keyframe count, endpoints, PAD endpoint coordinates for all four
   curves; rejects invalid step counts and unknown curves; flags sudden PAD jumps unless
   a Ma hold or a snap is declared.
3. `check_blink_conflict`: clean by default, catches closed-eye conflicts where
   `overrideBlink` is `none`, and no built-in recipe ships with an unresolved conflict.
4. `enrich_label`: deterministic label carrying the recipe id, Laban effort, and cadence.
5. `enrich_prompt`: keeps the beat text, appends acting, breath, gaze, and timing cues,
   honours `include_codes`, and handles empty beat text cleanly.
"""

from __future__ import annotations

from itertools import combinations

import pytest

from animepipe.performance.enrich import (
    arc_transition,
    check_blink_conflict,
    enrich_label,
    enrich_prompt,
    pad_distance,
)
from animepipe.performance.registry import (
    emotion_coords,
    get_recipe,
    list_recipes,
    load_recipes_data,
)

UNKNOWN_ID = "no_such_recipe"
CURVES = ["linear", "ease", "ease_in", "ease_out"]
PAD_AXES = ("pleasure", "arousal", "dominance")


def _jump_threshold() -> float:
    return float(load_recipes_data().get("pad_jump_threshold", 0.9))


def _largest_jump_pair() -> tuple[str, str]:
    """Return the recipe pair with the greatest PAD distance (deterministic tie-break)."""
    recipes = list_recipes()
    best = max(
        combinations(recipes, 2),
        key=lambda pair: (pad_distance(*pair), pair),
    )
    return best


def _pad_tuple(keyframe: dict) -> tuple[float, float, float]:
    pad = keyframe["pad"]
    return (float(pad["pleasure"]), float(pad["arousal"]), float(pad["dominance"]))


# ---------------------------------------------------------------------------
# 1. pad_distance
# ---------------------------------------------------------------------------


def test_pad_distance_identical_recipe_is_zero() -> None:
    assert pad_distance("wonder", "wonder") == pytest.approx(0.0)


@pytest.mark.parametrize("recipe_id", list_recipes())
def test_pad_distance_self_is_zero_for_every_recipe(recipe_id: str) -> None:
    assert pad_distance(recipe_id, recipe_id) == pytest.approx(0.0)


def test_pad_distance_is_symmetric() -> None:
    assert pad_distance("wonder", "grief") == pytest.approx(pad_distance("grief", "wonder"))


@pytest.mark.parametrize(
    ("recipe_a", "recipe_b"),
    [("wonder", "grief"), ("serene_trust", "righteous_fury")],
)
def test_pad_distance_contrasting_emotions_exceed_half(recipe_a: str, recipe_b: str) -> None:
    assert pad_distance(recipe_a, recipe_b) > 0.5


def test_pad_distance_unknown_recipe_raises_key_error() -> None:
    with pytest.raises(KeyError):
        pad_distance("wonder", UNKNOWN_ID)


# ---------------------------------------------------------------------------
# 2. arc_transition
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("curve", CURVES)
def test_arc_transition_keyframes_and_endpoints(curve: str) -> None:
    result = arc_transition("wonder", "grief", steps=5, curve=curve)
    keyframes = result["keyframes"]
    assert len(keyframes) == 5
    assert keyframes[0]["t"] == pytest.approx(0.0)
    assert keyframes[-1]["t"] == pytest.approx(1.0)
    assert _pad_tuple(keyframes[0]) == pytest.approx(emotion_coords("wonder"), abs=1e-4)
    assert _pad_tuple(keyframes[-1]) == pytest.approx(emotion_coords("grief"), abs=1e-4)


@pytest.mark.parametrize("curve", CURVES)
def test_arc_transition_keyframe_times_stay_in_unit_range(curve: str) -> None:
    keyframes = arc_transition("wonder", "grief", steps=5, curve=curve)["keyframes"]
    times = [frame["t"] for frame in keyframes]
    assert all(0.0 <= t <= 1.0 for t in times)
    assert times == sorted(times)


@pytest.mark.parametrize("steps", [1, 0, -3])
def test_arc_transition_rejects_steps_below_two(steps: int) -> None:
    with pytest.raises(ValueError):
        arc_transition("wonder", "grief", steps=steps)


def test_arc_transition_rejects_unknown_curve() -> None:
    with pytest.raises(ValueError):
        arc_transition("wonder", "grief", steps=5, curve="bogus")


def test_arc_transition_unknown_recipe_raises_key_error() -> None:
    with pytest.raises(KeyError):
        arc_transition("wonder", UNKNOWN_ID, steps=5)


def test_arc_transition_flags_sudden_jump_by_default() -> None:
    recipe_a, recipe_b = _largest_jump_pair()
    assert pad_distance(recipe_a, recipe_b) > _jump_threshold()
    result = arc_transition(recipe_a, recipe_b, steps=5)
    assert result["requires_ma_or_snap"] is True
    assert result["jump_warning"] is True


def test_arc_transition_wonder_to_grief_is_a_jump() -> None:
    assert pad_distance("wonder", "grief") > _jump_threshold()
    result = arc_transition("wonder", "grief", steps=5)
    assert result["requires_ma_or_snap"] is True
    assert result["jump_warning"] is True


def test_arc_transition_ma_hold_clears_jump_warning() -> None:
    result = arc_transition("wonder", "grief", steps=5, include_ma=True)
    assert result["requires_ma_or_snap"] is True
    assert result["jump_warning"] is False


def test_arc_transition_snap_clears_jump_warning() -> None:
    result = arc_transition("wonder", "grief", steps=5, allow_snap=True)
    assert result["requires_ma_or_snap"] is True
    assert result["jump_warning"] is False


def test_arc_transition_small_change_has_no_jump() -> None:
    result = arc_transition("wonder", "wonder", steps=5)
    assert result["requires_ma_or_snap"] is False
    assert result["jump_warning"] is False


# ---------------------------------------------------------------------------
# 3. check_blink_conflict
# ---------------------------------------------------------------------------


def test_check_blink_conflict_default_returns_clean_list() -> None:
    result = check_blink_conflict("wonder")
    assert isinstance(result, list)
    assert result == []


def test_check_blink_conflict_closed_eyes_caught_when_override_none() -> None:
    none_recipes = [
        rid
        for rid in list_recipes()
        if get_recipe(rid).get("vrm_overrides", {}).get("overrideBlink", "none") == "none"
    ]
    assert none_recipes, "expected at least one recipe with overrideBlink 'none'"
    recipe_id = "wonder" if "wonder" in none_recipes else none_recipes[0]
    assert check_blink_conflict(recipe_id, eyes_closed=True)


@pytest.mark.parametrize("recipe_id", list_recipes())
def test_check_blink_conflict_every_recipe_clean_by_default(recipe_id: str) -> None:
    assert check_blink_conflict(recipe_id) == []


def test_check_blink_conflict_unknown_recipe_raises_key_error() -> None:
    with pytest.raises(KeyError):
        check_blink_conflict(UNKNOWN_ID)


# ---------------------------------------------------------------------------
# 4. enrich_label
# ---------------------------------------------------------------------------


def test_enrich_label_is_deterministic_and_contains_fields() -> None:
    label = enrich_label("wonder")
    assert isinstance(label, str)
    assert label == enrich_label("wonder")
    assert "wonder" in label
    assert "Laban:" in label
    assert "cadence:" in label


@pytest.mark.parametrize("recipe_id", list_recipes())
def test_enrich_label_every_recipe(recipe_id: str) -> None:
    label = enrich_label(recipe_id)
    recipe = get_recipe(recipe_id)
    assert recipe_id in label
    assert "Laban:" in label and str(recipe["laban_effort"]) in label
    assert "cadence:" in label and str(recipe["cadence"]) in label


def test_enrich_label_unknown_recipe_raises_key_error() -> None:
    with pytest.raises(KeyError):
        enrich_label(UNKNOWN_ID)


# ---------------------------------------------------------------------------
# 5. enrich_prompt
# ---------------------------------------------------------------------------


def test_enrich_prompt_preserves_beat_text_verbatim() -> None:
    beat = "She turns toward the distant light."
    result = enrich_prompt(beat, "wonder")
    assert beat in result


def test_enrich_prompt_appends_acting_breath_gaze_and_timing() -> None:
    recipe = get_recipe("wonder")
    result = enrich_prompt("She turns toward the distant light.", "wonder")
    assert "Acting:" in result
    for directive in recipe["prompt_directives"]:
        assert directive.rstrip(".!?") in result
    assert "Breath:" in result
    assert recipe["breath_cue"].rstrip(".!?") in result
    assert "Gaze:" in result
    assert recipe["gaze_pattern"].replace("_", " ") in result
    assert "stagger" in result
    assert f"cadence {recipe['cadence']}" in result
    assert len(result) > len("She turns toward the distant light.")


def test_enrich_prompt_include_codes_true_adds_label() -> None:
    result = enrich_prompt("She turns toward the distant light.", "wonder", include_codes=True)
    assert enrich_label("wonder") in result
    assert "[Performance:" in result


def test_enrich_prompt_include_codes_false_omits_label() -> None:
    beat = "She turns toward the distant light."
    assert "[Performance:" not in enrich_prompt(beat, "wonder", include_codes=False)
    assert "[Performance:" not in enrich_prompt(beat, "wonder")


@pytest.mark.parametrize("beat", ["", "   ", "\n\t ", "\n"])
@pytest.mark.parametrize("include_codes", [False, True])
def test_enrich_prompt_empty_beat_is_clean(beat: str, include_codes: bool) -> None:
    result = enrich_prompt(beat, "wonder", include_codes=include_codes)
    assert isinstance(result, str)
    assert result.strip()
    assert not result.startswith(("\n", " ", "\t"))
    assert "Acting:" in result


def test_enrich_prompt_is_deterministic() -> None:
    beat = "She turns toward the distant light."
    assert enrich_prompt(beat, "grief") == enrich_prompt(beat, "grief")


def test_enrich_prompt_unknown_recipe_raises_key_error() -> None:
    with pytest.raises(KeyError):
        enrich_prompt("She turns toward the distant light.", UNKNOWN_ID)


# ---------------------------------------------------------------------------
# 6. Strict input types
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("steps", [2.0, 3.5, True, False, "3", None])
def test_arc_transition_rejects_non_int_steps_with_value_error(steps) -> None:
    with pytest.raises(ValueError):
        arc_transition("wonder", "grief", steps=steps)


@pytest.mark.parametrize("beat", [None, 5, ["beat"], {"beat": "x"}])
def test_enrich_prompt_rejects_non_string_beat_text(beat) -> None:
    with pytest.raises(TypeError):
        enrich_prompt(beat, "wonder")
