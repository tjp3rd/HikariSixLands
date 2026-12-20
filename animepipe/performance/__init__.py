"""Performance acting library: lore-free facial, gaze, lip-sync, body and staging vocabulary.

Re-exports the public registry lookups (`animepipe.performance.registry`) and the
cue-enrichment helpers (`animepipe.performance.enrich`). Standard library only.
"""

from __future__ import annotations

from animepipe.performance.enrich import (
    arc_transition,
    check_blink_conflict,
    enrich_label,
    enrich_prompt,
    pad_distance,
)
from animepipe.performance.registry import (
    DATA_DIR,
    check_vrm_overrides,
    emotion_coords,
    get_recipe,
    list_recipes,
    load_acting_data,
    load_body_data,
    load_facs_data,
    load_recipes_data,
    load_visemes_data,
    validate_au_codes,
    validate_recipe_id,
    validate_sync_points,
    viseme_to_puppet,
)

__all__ = [
    "DATA_DIR",
    "arc_transition",
    "check_blink_conflict",
    "check_vrm_overrides",
    "emotion_coords",
    "enrich_label",
    "enrich_prompt",
    "get_recipe",
    "list_recipes",
    "load_acting_data",
    "load_body_data",
    "load_facs_data",
    "load_recipes_data",
    "load_visemes_data",
    "pad_distance",
    "validate_au_codes",
    "validate_recipe_id",
    "validate_sync_points",
    "viseme_to_puppet",
]
