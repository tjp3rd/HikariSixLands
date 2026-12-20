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
from animepipe.performance.dialogue_timing import (
    DialogueLine,
    TimedBeat,
    estimate_line_duration_s,
    build_dialogue_timeline,
)
from animepipe.performance.camera_blocking import (
    StageActor,
    CameraSetup,
    BlockingPlan,
    plan_dialogue_blocking,
    validate_blocking_plan,
)

from animepipe.performance.pose_tween import (
    PoseTweenError,
    TweenCurveKind,
    TweenCurve,
    PoseKeyframe,
    evaluate_curve,
    interpolate_pose,
    sample_pose_track,
)

__all__ = [
    "ACTION_PHASES",
    "ActionBeat",
    "ActionFrame",
    "ActionMarker",
    "ActionTimeline",
    "BlockingPlan",
    "CADENCES",
    "CameraSetup",
    "CompiledRigTrack",
    "DATA_DIR",
    "DialogueLine",
    "PoseKeyframe",
    "PoseTweenError",
    "RigKeyframe",
    "StageActor",
    "TimedBeat",
    "TweenCurve",
    "TweenCurveKind",
    "arc_transition",
    "build_dialogue_timeline",
    "camera_shake_envelope_json",
    "check_blink_conflict",
    "check_vrm_overrides",
    "compile_action_timing",
    "compile_performance_to_rig",
    "emotion_coords",
    "enrich_label",
    "enrich_prompt",
    "estimate_line_duration_s",
    "evaluate_curve",
    "get_recipe",
    "interpolate_pose",
    "list_recipes",
    "load_acting_data",
    "load_body_data",
    "load_facs_data",
    "load_recipes_data",
    "load_visemes_data",
    "pad_distance",
    "plan_dialogue_blocking",
    "post_recipe_hints",
    "sample_pose_track",
    "validate_au_codes",
    "validate_blocking_plan",
    "validate_recipe_id",
    "validate_sync_points",
    "viseme_to_puppet",
]
