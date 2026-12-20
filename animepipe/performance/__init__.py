"""Performance acting library: lore-free facial, gaze, lip-sync, body, staging, and action timing vocabulary.

Re-exports the public registry lookups (animepipe.performance.registry), the
cue-enrichment helpers (animepipe.performance.enrich), the rig compiler
(animepipe.performance.rig_compiler), and the action timing compiler
(animepipe.performance.action_compiler). Standard library only.
"""

from __future__ import annotations

from animepipe.performance.action_compiler import (
    ACTION_PHASES,
    CADENCES,
    ActionBeat,
    ActionFrame,
    ActionMarker,
    ActionTimeline,
    camera_shake_envelope_json,
    compile_action_timing,
    post_recipe_hints,
)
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
from animepipe.performance.rig_compiler import (
    CompiledRigTrack,
    RigKeyframe,
    compile_performance_to_rig,
)

__all__ = [
    "ACTION_PHASES",
    "CADENCES",
    "DATA_DIR",
    "ActionBeat",
    "ActionFrame",
    "ActionMarker",
    "ActionTimeline",
    "CompiledRigTrack",
    "RigKeyframe",
    "arc_transition",
    "camera_shake_envelope_json",
    "check_blink_conflict",
    "check_vrm_overrides",
    "compile_action_timing",
    "compile_performance_to_rig",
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
    "post_recipe_hints",
    "validate_au_codes",
    "validate_recipe_id",
    "validate_sync_points",
    "viseme_to_puppet",
]
