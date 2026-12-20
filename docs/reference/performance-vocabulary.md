# Performance vocabulary reference

This page is the reference for `animepipe/performance/`, the clean-room library of
non-combat acting, facial, gaze, lip-sync, body, and staging vocabulary. It lists the
tables the library ships, the codes and identifiers each table uses, and the sources the
library deliberately excludes. For step-by-step use, see
[Direct performance beats](../how-to/direct-performance-beats.md).

The 12 canonical pipeline terms used here are defined in the
[glossary](glossary-12-terms.md). The docs home is the [INDEX](../INDEX.md).

## Overview

`animepipe/performance/` gives every `BeatSheet` beat and every `SkinProvider` prompt a
shared, lore-free acting vocabulary. A director names an emotion recipe, and the library
returns the facial action units, gaze pattern, breath cue, body effort, cadence, and
timing that go with it. The result can be pasted into a `BeatSheet` label or a
`SkinProvider` prompt, checked for timing and expression conflicts, and reused across
`PuppetRoute` and `BlueprintRoute` shots.

| Property | Value |
| --- | --- |
| Runtime dependencies | Python standard library only; no external packages |
| Network or paid calls | None. The library never calls a model, API, or `SkinProvider` |
| License posture | Commercially clean: public identifiers and standard names only, with all prose written for this pipeline |
| Lore | None. No story, character, or setting content |
| Determinism | Same inputs always give the same outputs |

### Files

| File | Contents |
| --- | --- |
| `animepipe/performance/data/facs_and_blendshapes.json` | FACS action units, A-E intensity scale, ARKit 52 blendshape names, VRM 1.0 expression presets and override rules |
| `animepipe/performance/data/visemes_and_sync.json` | Rhubarb visemes, the 3-shape `PuppetRoute` mouth fallback, BML sync points, the `attackPeak` rule |
| `animepipe/performance/data/body_and_staging.json` | Laban effort factors, basic efforts and shape modes, BAP posture cues, Hall proxemics zones |
| `animepipe/performance/data/anime_acting_and_gaze.json` | Cadence modes, acting principles, oculomotor gaze patterns, eye detail stages |
| `animepipe/performance/data/emotion_recipes.json` | 26 hand-authored emotion recipes and `pad_jump_threshold` |
| `animepipe/performance/registry.py` | Read-only loaders and lookup/validation helpers |
| `animepipe/performance/enrich.py` | PAD arc helpers, blink conflict check, label and prompt enrichment |

Each data file carries `schema_version` (`"1.0"`) and a `clean_room_notice`.

### Public helpers

| Helper | Module | Purpose |
| --- | --- | --- |
| `list_recipes()` | `registry` | Sorted list of the 26 recipe IDs |
| `validate_recipe_id(recipe_id)` | `registry` | `True` if the ID names a known recipe |
| `get_recipe(recipe_id)` | `registry` | The full recipe dict; raises `KeyError` if unknown |
| `emotion_coords(recipe_id)` | `registry` | `(pleasure, arousal, dominance)` for a recipe |
| `viseme_to_puppet(viseme_code)` | `registry` | Rhubarb viseme to `closed`, `half`, or `open` |
| `validate_au_codes(au_codes)` | `registry` | AU codes not found in the FACS table, in input order |
| `check_vrm_overrides(vrm_expression, vrm_overrides, *, eyes_closed=False)` | `registry` | Warning strings for VRM override conflicts |
| `validate_sync_points(sync_times)` | `registry` | Error strings for BML sync-point timing (empty means valid) |
| `pad_distance(recipe_a, recipe_b)` | `enrich` | Euclidean distance between two recipes in PAD space |
| `arc_transition(recipe_a, recipe_b, steps=3, curve="ease", *, allow_snap=False, include_ma=False)` | `enrich` | PAD keyframes between two recipes, with a jump check |
| `check_blink_conflict(recipe_id, *, eyes_closed=False)` | `enrich` | VRM override warnings for a recipe |
| `enrich_label(recipe_id)` | `enrich` | Compact deterministic label for a `BeatSheet` beat |
| `enrich_prompt(beat_text, recipe_id, *, include_codes=False)` | `enrich` | Beat text plus a deterministic acting block |

## FACS action units, intensity scale, and gaze codes

The Facial Action Coding System (FACS) names visible facial movements as Action Units
(AUs). The library stores AU codes and standard names, with its own short descriptions
and the matching ARKit blendshape names.

### Intensity scale

| Level | Label | Weight range | Meaning |
| --- | --- | --- | --- |
| `A` | trace | 0.01-0.20 | Barely visible onset |
| `B` | slight | 0.20-0.40 | Present but small; a subtle cue |
| `C` | marked | 0.40-0.60 | Obvious, moderate movement |
| `D` | severe | 0.60-0.80 | Strong movement near the upper range |
| `E` | maximum | 0.80-1.00 | The fullest movement for this action |

### Action units

| AU | Name | Region | ARKit equivalents |
| --- | --- | --- | --- |
| `AU1` | Inner Brow Raiser | upper face | `browInnerUp` |
| `AU2` | Outer Brow Raiser | upper face | `browOuterUpLeft`, `browOuterUpRight` |
| `AU4` | Brow Lowerer | upper face | `browDownLeft`, `browDownRight` |
| `AU5` | Upper Lid Raiser | upper face | `eyeWideLeft`, `eyeWideRight` |
| `AU6` | Cheek Raiser | upper face | `cheekSquintLeft`, `cheekSquintRight` |
| `AU7` | Lid Tightener | upper face | `eyeSquintLeft`, `eyeSquintRight` |
| `AU9` | Nose Wrinkler | lower face | `noseSneerLeft`, `noseSneerRight` |
| `AU10` | Upper Lip Raiser | lower face | `mouthUpperUpLeft`, `mouthUpperUpRight` |
| `AU12` | Lip Corner Puller | lower face | `mouthSmileLeft`, `mouthSmileRight` |
| `AU14` | Dimpler | lower face | `mouthDimpleLeft`, `mouthDimpleRight` |
| `AU15` | Lip Corner Depressor | lower face | `mouthFrownLeft`, `mouthFrownRight` |
| `AU16` | Lower Lip Depressor | lower face | `mouthLowerDownLeft`, `mouthLowerDownRight` |
| `AU17` | Chin Raiser | lower face | `mouthShrugLower` |
| `AU18` | Lip Puckerer | lower face | `mouthPucker` |
| `AU20` | Lip Stretcher | lower face | `mouthStretchLeft`, `mouthStretchRight` |
| `AU22` | Lip Funneler | lower face | `mouthFunnel` |
| `AU23` | Lip Tightener | lower face | `mouthPressLeft`, `mouthPressRight`, `mouthRollUpper`, `mouthRollLower` |
| `AU24` | Lip Pressor | lower face | `mouthPressLeft`, `mouthPressRight` |
| `AU25` | Lips Part | lower face | `mouthClose` |
| `AU26` | Jaw Drop | lower face | `jawOpen` |
| `AU27` | Mouth Stretch | lower face | `jawOpen` |
| `AU38` | Nostril Dilator | lower face | `noseSneerLeft`, `noseSneerRight` |
| `AU41` | Lid Droop | eyes | `eyeBlinkLeft`, `eyeBlinkRight` |
| `AU42` | Slit | eyes | `eyeSquintLeft`, `eyeSquintRight`, `eyeBlinkLeft`, `eyeBlinkRight` |
| `AU43` | Eyes Closed | eyes | `eyeBlinkLeft`, `eyeBlinkRight` |
| `AU44` | Squint | eyes | `eyeSquintLeft`, `eyeSquintRight` |
| `AU45` | Blink | eyes | `eyeBlinkLeft`, `eyeBlinkRight` |
| `AU46` | Wink | eyes | `eyeBlinkLeft`, `eyeBlinkRight` |
| `AU51` | Head Turn Left | head | none |
| `AU52` | Head Turn Right | head | none |
| `AU53` | Head Up | head | none |
| `AU54` | Head Down | head | none |
| `AU55` | Head Tilt Left | head | none |
| `AU56` | Head Tilt Right | head | none |
| `AU57` | Head Forward | head | none |
| `AU58` | Head Back | head | none |

### Gaze codes (AU61-AU69)

| Code | Name | ARKit equivalents |
| --- | --- | --- |
| `AU61` | Eyes Turn Left | `eyeLookOutLeft`, `eyeLookInRight` |
| `AU62` | Eyes Turn Right | `eyeLookInLeft`, `eyeLookOutRight` |
| `AU63` | Eyes Up | `eyeLookUpLeft`, `eyeLookUpRight` |
| `AU64` | Eyes Down | `eyeLookDownLeft`, `eyeLookDownRight` |
| `AU65` | Walleye | `eyeLookOutLeft`, `eyeLookOutRight` |
| `AU66` | Cross-eye | `eyeLookInLeft`, `eyeLookInRight` |
| `AU68` | Upward Rolling of Eyes | `eyeLookUpLeft`, `eyeLookUpRight` |
| `AU69` | Eyes Positioned to Look at Other Person | none |

`AU67` is not part of the registered table. `validate_au_codes` returns any code that is
not in the tables above.

## ARKit 52 blendshapes

The library stores the 52 Apple ARKit blendshape identifiers as names only:

| Group | Names |
| --- | --- |
| Brows | `browDownLeft`, `browDownRight`, `browInnerUp`, `browOuterUpLeft`, `browOuterUpRight` |
| Cheeks | `cheekPuff`, `cheekSquintLeft`, `cheekSquintRight` |
| Eyes | `eyeBlinkLeft`, `eyeBlinkRight`, `eyeLookDownLeft`, `eyeLookDownRight`, `eyeLookInLeft`, `eyeLookInRight`, `eyeLookOutLeft`, `eyeLookOutRight`, `eyeLookUpLeft`, `eyeLookUpRight`, `eyeSquintLeft`, `eyeSquintRight`, `eyeWideLeft`, `eyeWideRight` |
| Jaw | `jawForward`, `jawLeft`, `jawOpen`, `jawRight` |
| Mouth | `mouthClose`, `mouthDimpleLeft`, `mouthDimpleRight`, `mouthFrownLeft`, `mouthFrownRight`, `mouthFunnel`, `mouthLeft`, `mouthLowerDownLeft`, `mouthLowerDownRight`, `mouthPressLeft`, `mouthPressRight`, `mouthPucker`, `mouthRight`, `mouthRollLower`, `mouthRollUpper`, `mouthShrugLower`, `mouthShrugUpper`, `mouthSmileLeft`, `mouthSmileRight`, `mouthStretchLeft`, `mouthStretchRight`, `mouthUpperUpLeft`, `mouthUpperUpRight` |
| Nose | `noseSneerLeft`, `noseSneerRight` |
| Tongue | `tongueOut` |

## VRM 1.0 expressions and override rules

| Group | Presets |
| --- | --- |
| Emotions | `happy`, `angry`, `sad`, `relaxed`, `surprised` |
| Mouth (visemes) | `aa`, `ih`, `ou`, `ee`, `oh` |
| Blink | `blink`, `blinkLeft`, `blinkRight` |
| Gaze | `lookUp`, `lookDown`, `lookLeft`, `lookRight` |
| Neutral | `neutral` |

Each expression can set three override fields: `overrideBlink`, `overrideMouth`, and
`overrideLookAt`. Each field takes one of three modes: `none`, `block`, or `blend`.

| Rule | Expression group | Field | Recommended mode |
| --- | --- | --- | --- |
| `closed_eye_blocks_blink` | Closed-eye expressions (for example `happy`, `relaxed`, `sad`, `blink`, `blinkLeft`, `blinkRight`) | `overrideBlink` | `block` |
| `partial_eye_expression_blends_blink` | Partly closed or squinting eyes | `overrideBlink` | `blend` |
| `viseme_blocks_mouth_override` | Mouth visemes `aa`, `ih`, `ou`, `ee`, `oh` | `overrideMouth` | `block` |
| `emotional_mouth_blends_visemes` | Emotions with a mouth component (`happy`, `angry`, `sad`, `surprised`) | `overrideMouth` | `blend` |
| `gaze_expression_blocks_lookat` | Gaze expressions `lookUp`, `lookDown`, `lookLeft`, `lookRight` | `overrideLookAt` | `block` |
| `gaze_expression_blends_lookat` | A gaze expression used as an offset on top of tracking | `overrideLookAt` | `blend` |

`check_vrm_overrides` warns when:

- the expression is `blink`, `blinkLeft`, or `blinkRight`, or `eyes_closed` is true, and `overrideBlink` is `none` (or missing);
- the expression is a mouth viseme and `overrideMouth` is `none`;
- the expression is a gaze expression and `overrideLookAt` is `none`;
- a field name is not one of the three override fields, or a mode is not `none`, `block`, or `blend`.

`check_blink_conflict` runs the same check on a recipe, and also treats a recipe that
contains `AU43` (eyes closed) or `AU45` (blink) as closed eyes.

## Rhubarb visemes and the PuppetRoute 3-shape fallback

Viseme codes follow the Rhubarb Lip Sync (MIT) `A`-`H`, `X` mouth-shape set. Each code maps
to a VRM mouth preset and to one of the three `PuppetRoute` mouth shapes `closed`,
`half`, and `open`.

| Viseme | Shape | Example phonemes | VRM mouth preset | `PuppetRoute` shape |
| --- | --- | --- | --- | --- |
| `A` | Closed bilabial, lips pressed | P, B, M | `neutral` | `closed` |
| `B` | Slightly open, teeth together | K, S, T, EE | `ee` | `half` |
| `C` | Open mid vowel | EH, AE | `aa` | `half` |
| `D` | Wide open vowel | AA | `aa` | `open` |
| `E` | Slightly rounded | AO, ER | `oh` | `half` |
| `F` | Puckered lips | UW, OW, W | `ou` | `half` |
| `G` | Upper teeth on lower lip (extended) | F, V | `ih` | `half` |
| `H` | Long L, tongue raised (extended) | L | `aa` | `half` |
| `X` | Relaxed idle, silence or pause (extended) | SIL, PAUSE | `neutral` | `closed` |

`viseme_to_puppet` accepts the code in upper or lower case and raises `KeyError` for any
other code. Codes `G`, `H`, and `X` are extended shapes; a `PuppetRoute` puppet that only
has the three basic shapes still gets a valid `closed`, `half`, or `open` mouth.

## PAD emotional coordinates

Each emotion recipe has hand-authored Pleasure-Arousal-Dominance (PAD) coordinates, in
the spirit of the W3C EmotionML dimension model. Each axis runs from `-1.0` to `1.0`.

- **Pleasure**: unpleasant (`-1.0`) to pleasant (`1.0`).
- **Arousal**: calm (`-1.0`) to excited (`1.0`).
- **Dominance**: overpowered or submissive (`-1.0`) to in control (`1.0`).

`pad_distance` is the straight-line distance between two recipes in this 3D space.
`pad_jump_threshold` is `0.9`: a transition whose distance is greater than `0.9` is a
sudden emotional jump that needs either a `Ma` hold or a deliberate snap.

### Emotion recipes

| Recipe ID | Label | P | A | D | VRM expression | Laban effort | Cadence | Gaze pattern |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `admiration` | Admiration | 0.60 | 0.30 | -0.30 | `happy` | `glide` | `on_2s` | `highlight_catchlight_bloom` |
| `awe` | Awe | 0.45 | 0.65 | -0.65 | `surprised` | `float` | `on_3s` | `pupil_dilation_wonder` |
| `bittersweet_joy` | Bittersweet Joy | 0.35 | 0.10 | -0.15 | `happy` | `float` | `on_2s` | `tear_well_progression` |
| `contemplation` | Contemplation | 0.05 | -0.30 | 0.20 | `neutral` | `glide` | `on_3s` | `slow_pan_scan` |
| `fear` | Fear | -0.75 | 0.80 | -0.70 | `surprised` | `flick` | `on_1s` | `saccade_snap` |
| `grief` | Grief | -0.80 | 0.25 | -0.75 | `sad` | `wring` | `on_3s` | `tear_well_progression` |
| `guarded_suspicion` | Guarded Suspicion | -0.30 | 0.40 | 0.35 | `neutral` | `dab` | `on_2s` | `gaze_aversion_side` |
| `hesitation` | Hesitation | -0.20 | 0.20 | -0.40 | `neutral` | `dab` | `on_2s` | `gaze_aversion_side` |
| `hope` | Hope | 0.55 | 0.30 | 0.25 | `happy` | `glide` | `on_2s` | `highlight_catchlight_bloom` |
| `melancholy` | Melancholy | -0.50 | -0.45 | -0.40 | `sad` | `float` | `on_3s` | `gaze_aversion_down` |
| `nostalgia` | Nostalgia | 0.20 | -0.35 | -0.20 | `relaxed` | `float` | `on_3s` | `soft_unfocused_memory` |
| `quiet_anger` | Quiet Anger | -0.60 | 0.45 | 0.55 | `angry` | `press` | `on_2s` | `mutual_lock` |
| `quiet_devastation` | Quiet Devastation | -0.85 | -0.40 | -0.80 | `sad` | `press` | `moving_hold` | `gaze_aversion_down` |
| `relief` | Relief | 0.65 | -0.30 | 0.15 | `relaxed` | `float` | `on_2s` | `mutual_lock` |
| `remorse` | Remorse | -0.60 | -0.20 | -0.55 | `sad` | `wring` | `on_3s` | `gaze_aversion_down` |
| `resolve` | Resolve | 0.20 | 0.45 | 0.70 | `neutral` | `press` | `on_2s` | `mutual_lock` |
| `reverence` | Reverence | 0.40 | -0.20 | -0.60 | `relaxed` | `glide` | `on_3s` | `gaze_aversion_down` |
| `righteous_fury` | Righteous Fury | -0.70 | 0.85 | 0.80 | `angry` | `slash` | `on_1s` | `mutual_lock` |
| `serene_trust` | Serene Trust | 0.65 | -0.45 | 0.10 | `relaxed` | `glide` | `on_3s` | `mutual_lock` |
| `shock` | Shock | -0.40 | 0.90 | -0.60 | `surprised` | `punch` | `on_1s` | `saccade_snap` |
| `stunned_silence` | Stunned Silence | -0.25 | 0.15 | -0.50 | `surprised` | `float` | `moving_hold` | `mutual_lock` |
| `tender_warmth` | Tender Warmth | 0.75 | -0.15 | -0.10 | `happy` | `glide` | `on_2s` | `highlight_catchlight_bloom` |
| `triumph` | Triumph | 0.85 | 0.75 | 0.85 | `happy` | `punch` | `on_1s` | `highlight_catchlight_bloom` |
| `vulnerability` | Vulnerability | -0.35 | 0.30 | -0.80 | `sad` | `float` | `on_2s` | `gaze_aversion_side` |
| `wonder` | Wonder | 0.55 | 0.35 | -0.25 | `surprised` | `float` | `on_2s` | `pupil_dilation_wonder` |
| `yearning` | Yearning | -0.15 | 0.25 | -0.45 | `sad` | `float` | `on_2s` | `gaze_aversion_side` |

Every recipe also carries `facs_aus` (AU code plus intensity letter), `vrm_overrides`,
`posture_cues`, `breath_cue`, `stagger_order`, and `prompt_directives`.

### Arc curves

`arc_transition` interpolates `steps` keyframes (`steps >= 2`) from one recipe to another.
The `t` value of each keyframe follows one curve:

| Curve | Shape |
| --- | --- |
| `linear` | Even pace |
| `ease` | Slow start, faster middle, slow end (smoothstep; default) |
| `ease_in` | Slow start |
| `ease_out` | Slow end |

The result contains `from`, `to`, `distance`, `requires_ma_or_snap`, `jump_warning`,
`curve`, and `keyframes`. `jump_warning` is true only when the distance is above
`pad_jump_threshold` and neither `allow_snap` nor `include_ma` was set.

## Body, effort, and staging

### Laban effort factors

| Factor | Indulging | Fighting | Visual reading |
| --- | --- | --- | --- |
| Weight | light | strong | Light: buoyant, delicate, soft landings. Strong: grounded, heavy, planted |
| Time | sustained | sudden | Sustained: stretched, lingering. Sudden: snapping, abrupt, urgent |
| Space | indirect | direct | Indirect: wandering, curving, scanning. Direct: one straight line to a target |
| Flow | free | bound | Free: loose, hard to stop mid-way. Bound: controlled, ready to stop, restrained |

### Laban 8 Basic Effort Actions

| Effort | Weight | Time | Space | Flow tendency | Dramatic use |
| --- | --- | --- | --- | --- | --- |
| `float` | light | sustained | indirect | free | Dreaminess, gentle wonder, faint hope, memory |
| `punch` | strong | sudden | direct | bound | Decisive declaration, burst of anger, firm resolve |
| `glide` | light | sustained | direct | free | Calm reassurance, tenderness, composed grace |
| `slash` | strong | sudden | indirect | free | Outburst of frustration, rejection, sweeping dismissal |
| `dab` | light | sudden | direct | bound | Small realization, delicate care, nervous adjustment |
| `wring` | strong | sustained | indirect | bound | Inner conflict, grief, anguish, twisting hands |
| `flick` | light | sudden | indirect | free | Playful teasing, breezy brush-off, fidgeting |
| `press` | strong | sustained | direct | bound | Solemn determination, earnest persuasion, acceptance |

### Laban 3 shape modes

| Mode | Meaning | Staging cue |
| --- | --- | --- |
| `shape_flow` | The body changes its own form (growing, shrinking, curling, opening) | Internal shifts: curling inward in shame or grief, chest opening in relief |
| `directional` | The body extends toward or away from a point | Reaching, turning away, pointing, offering |
| `carving` | The body shapes itself around the surrounding volume | Embracing, shielding, cradling, expansive gestures |

### BAP posture cues

Body Action and Posture (BAP) style cues describe head, shoulder, torso, arm, hand, and
whole-body poses. Each cue has a `prompt_phrase` ready for prompt text.

| Cue | Region |
| --- | --- |
| `head_tilt_curious` | head |
| `chin_tuck_guarded` | head |
| `chin_lift_defiant` | head |
| `head_slow_turn_scan` | head |
| `head_bow_grief` | head |
| `shoulder_drop_exhale` | shoulders |
| `shoulder_rise_tension` | shoulders |
| `spine_open_wonder` | torso |
| `torso_lean_forward_engaged` | torso |
| `torso_recoil_startled` | torso |
| `torso_turn_away_withdrawn` | torso |
| `arms_cross_closed` | arms |
| `hands_open_receptive` | hands |
| `hands_clenched_resolve` | hands |
| `posture_still_grounded` | whole body |
| `weight_shift_hesitant` | whole body |

### Hall's 4 proxemics zones

| Zone | Distance | Framing hint | Emotional effect |
| --- | --- | --- | --- |
| `intimate` | 0.0-0.45 m | Extreme close-up or tight two-shot | Deep trust, tenderness, secrecy, intense confrontation |
| `personal` | 0.45-1.2 m | Close-up to medium close-up | Warm conversation, quiet empathy, personal tension |
| `social` | 1.2-3.6 m | Medium to medium-wide | Polite, formal, or guarded interaction |
| `public` | 3.6-7.6 m and beyond | Wide or establishing shot | Isolation, awe at scale, authority, standing apart |

## BML / McNeill sync points

Gesture and facial timing follows the Behavior Markup Language (BML) sync-point names
and the McNeill/Kendon gesture phases. The seven ordered points are:

| Order | Sync point | Phase | Meaning |
| --- | --- | --- | --- |
| 0 | `start` | preparation | The behaviour begins to move out of rest |
| 1 | `ready` | prestroke hold | Poised and held briefly before the stroke |
| 2 | `strokeStart` | stroke | The stroke begins toward its target |
| 3 | `stroke` | stroke | Peak of effort, aligned with the stressed beat of speech |
| 4 | `strokeEnd` | poststroke hold | The stroke finishes and may be held |
| 5 | `relax` | retraction | Returning toward rest |
| 6 | `end` | retraction | Fully finished, back at rest |

`attackPeak` is an optional extra point for facial movements: the moment the facial
action reaches its strongest expression. It must fall between `strokeStart` and
`strokeEnd`.

`validate_sync_points` takes a mapping of sync-point name to time in seconds. It reports
errors for unknown names, times that are negative, non-numeric, boolean, or not finite,
ordered points that go backward in time, and an `attackPeak` outside
`strokeStart`-`strokeEnd`. Points may be left out, and equal times are allowed.

## Anime dramatic acting and oculomotor craft

### Cadence modes

| Mode | Effective rate at 24 fps | Use |
| --- | --- | --- |
| `on_1s` | 24 | Fast, fluid motion: quick eye shifts, micro-tremors, sharp head turns, sudden breaks |
| `on_2s` | 12 | Default dialogue and acting cadence |
| `on_3s` | 8 | Slow, heavy, or solemn motion; weight, hesitation, quiet grief |
| `moving_hold` | 8 | A held pose that stays faintly alive (breathing, tiny eye drift), never a frozen still |

### Acting principles

| Principle | Timing rule |
| --- | --- |
| `ma_hold` | Before or after a reveal or key line, hold the pose about 0.5-2.0 s with only breathing and a possible blink |
| `staggered_face_change` | Brows and eyes change first; the mouth follows about 2-6 frames later |
| `pre_line_inhale` | A visible inhale about 0.2-0.5 s before the first syllable |
| `exhale_shoulder_drop` | Shoulders drop and chest settles with the exhale over about 0.4-1.0 s |
| `eye_leads_head` | Eyes move to the new target first; the head follows about 2-6 frames later |
| `blink_on_head_turn` | Place a blink near the start of a large gaze or head turn |
| `micro_settle` | A small secondary settle (hair, clothing, slight head bob) over about 0.2-0.5 s after a move |
| `weight_before_motion` | A brief anticipation or weight shift about 0.2-0.5 s before a significant move |

### Oculomotor gaze patterns

| Pattern | Gaze codes | Use |
| --- | --- | --- |
| `mutual_lock` | `AU69` | Steady eye contact: connection, resolve, challenge |
| `gaze_aversion_down` | `AU64` | Eyes drop: shame, sadness, hesitation, vulnerability |
| `gaze_aversion_side` | `AU61`, `AU62` | Eyes slide aside: guardedness, discomfort |
| `slow_pan_scan` | `AU61`, `AU62` | Slow sweep across a scene, head following later |
| `saccade_snap` | `AU61`-`AU64` | Quick jump to a new target: alarm, realization |
| `pupil_dilation_wonder` | none | Pupils widen: wonder, awe, surprise |
| `highlight_catchlight_bloom` | none | Eye highlights brighten: hope, joy, warmth |
| `tear_well_progression` | none | Moisture builds along the lower lid: grief, tenderness |
| `soft_unfocused_memory` | none | Gaze drifts out of focus: nostalgia, recollection |

### Eye detail stages

| Stage | Name | Look |
| --- | --- | --- |
| 0 | `dry_neutral` | Dry eyes with normal small highlights |
| 1 | `catchlight_lift` | Highlights brighten slightly; alert and alive, still dry |
| 2 | `lower_lid_glisten` | Faint wet glisten along the lower lid line |
| 3 | `brimming_pool` | Tears pool and brim at the lower lids without falling |
| 4 | `single_track` | A single tear trails down the cheek |

## Excluded non-commercial or proprietary sources

The library is clean-room. It uses only public identifiers, code numbers, and standard
names, and writes all descriptions itself. The following sources are **not** used,
bundled, copied, or redistributed:

- **NRC-VAD Lexicon**: no lexicon values; all PAD coordinates are hand-authored.
- **Meta/Oculus LipSync SDK**: not used; no SDK viseme data.
- **Live2D Cubism SDK**: not used; no SDK parameters or data.
- **MPEG-4 Facial Animation Parameters (FAPs)**: not used.
- **AMASS, BABEL, and HumanML3D motion datasets**: no motion-capture data or annotations.
- **Bandai Namco Research Motion Dataset (CC BY-NC 4.0)**: non-commercial license; not bundled or redistributed.
- **OpenFace**: not used.
- **py-feat non-commercial model weights**: not used.
- **Copied FACS manual or VRM specification prose**: no manual or specification text is copied; descriptions are original wording.
