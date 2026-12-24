# How to direct performance beats

This guide shows how to direct non-combat dramatic performance beats with the
`animepipe/performance/` library: pick an emotion recipe, check the emotional arc
between beats, check expression and timing conflicts, map lip-sync mouths for
`PuppetRoute`, and add acting cues to a `BeatSheet` beat or a `SkinProvider` prompt.

All the codes, tables, and helper signatures are listed in the
[performance vocabulary reference](../reference/performance-vocabulary.md). The 12
canonical terms are defined in the [glossary](../reference/glossary-12-terms.md).

Run the snippets below from the repository root with the project Python environment.
The library uses only the Python standard library and makes no network or paid calls.

## 1. Choose a performance recipe

List the available recipe IDs, then load the one that matches the beat:

```python
from animepipe.performance.registry import list_recipes, get_recipe, validate_recipe_id

print(list_recipes())
# ['admiration', 'awe', 'bittersweet_joy', 'contemplation', 'fear', ...]

if not validate_recipe_id("wonder"):
    raise SystemExit("unknown recipe")

recipe = get_recipe("wonder")
print(recipe["label"], recipe["cadence"], recipe["gaze_pattern"])
# Wonder on_2s pupil_dilation_wonder
```

- Use the recipe IDs exactly as `list_recipes()` returns them (lowercase, underscores).
- `get_recipe` raises `KeyError` for an unknown ID, so a typo stops the run instead of
  silently picking a wrong emotion.
- Read `recipe["prompt_directives"]`, `recipe["posture_cues"]`, and `recipe["breath_cue"]`
  to confirm the recipe fits the beat before using it.

## 2. Check the emotional arc between beats

Big emotional changes read better when they are given time (a `Ma` hold) or are staged
as a deliberate snap. Measure the jump between two recipes:

```python
from animepipe.performance.enrich import arc_transition

arc = arc_transition("wonder", "grief", steps=4, curve="ease")
print(arc["distance"], arc["requires_ma_or_snap"], arc["jump_warning"])
# 1.4431 True True
```

- `distance` is the straight-line distance in PAD space. If it is greater than
  `pad_jump_threshold` (`0.9`), `requires_ma_or_snap` is `True`.
- `jump_warning` is `True` when the jump is large and you have not declared how it is
  handled.

Decide how to handle a warned jump:

1. **Give it a `Ma` hold.** Pass `include_ma=True` and place a held pause of about
   0.5-2.0 s with only breathing between the two beats:

   ```python
   arc = arc_transition("wonder", "grief", steps=4, curve="ease", include_ma=True)
   print(arc["requires_ma_or_snap"], arc["jump_warning"])
   # True False
   ```

2. **Make it a deliberate snap.** Pass `allow_snap=True` when the sudden change is the
   point of the beat (for example a shock reveal), and use `on_1s` cadence for it.

3. **Add an in-between beat.** Insert a recipe that sits between the two emotions, so
   each step stays under the threshold.

Pick `curve` from `linear`, `ease` (default), `ease_in`, and `ease_out`. `steps` must be at
least 2. The returned `keyframes` give the PAD position at each step, which helps plan
in-between expressions.

## 3. Check VRM blink conflicts

Closed or blinking eyes can clash with automatic blinks on a VRM model. Check each
recipe before it is used on a VRM rig:

```python
from animepipe.performance.enrich import check_blink_conflict

warnings = check_blink_conflict("serene_trust")
if warnings:
    for w in warnings:
        print("warning:", w)
```

- An empty list means no conflict was found.
- If a warning appears, set the recipe's `overrideBlink` to `block` (eyes stay closed) or
  `blend` (blinks are reduced) on the rig.
- Pass `eyes_closed=True` when the shot closes the eyes even if the recipe itself does not.

For a raw VRM expression and its overrides, use the lower-level check:

```python
from animepipe.performance.registry import check_vrm_overrides

print(check_vrm_overrides("aa", {}))
# warns: set overrideMouth to 'block' or 'blend'
print(check_vrm_overrides("lookLeft", {"overrideLookAt": "block"}))
# []
```

## 4. Check BML sync timing

When a gesture or facial move has timed sync points, check that they are in order:

```python
from animepipe.performance.registry import validate_sync_points

errors = validate_sync_points({
    "start": 0.0,
    "ready": 0.2,
    "strokeStart": 0.4,
    "stroke": 0.6,
    "attackPeak": 0.6,
    "strokeEnd": 0.8,
    "relax": 1.0,
    "end": 1.2,
})
print(errors)  # [] means valid
```

The ordered points are `start`, `ready`, `strokeStart`, `stroke`, `strokeEnd`, `relax`,
`end`. Times must never go backward. `attackPeak` is optional and must sit between
`strokeStart` and `strokeEnd`. Align `stroke` with the stressed syllable of the line.

## 5. Map Rhubarb visemes to the PuppetRoute 3-shape mouth

A `PuppetRoute` puppet with a simple three-mouth set uses `closed`, `half`, and `open`.
Convert each Rhubarb viseme from the lip-sync track:

```python
from animepipe.performance.registry import viseme_to_puppet

for code in "ABCDEFGHX":
    print(code, viseme_to_puppet(code))
# A closed / B half / C half / D open / E half / F half / G half / H half / X closed
```

Lowercase codes also work. Any other code raises `KeyError`.

## 6. Enrich a BeatSheet beat or SkinProvider prompt

Add the recipe's acting cues to beat text:

```python
from animepipe.performance.enrich import enrich_prompt, enrich_label

text = enrich_prompt("She looks up at the ruined gate", "wonder")
print(text)
# She looks up at the ruined gate. Acting: eyes widen ... Timing: stagger eyes and brows -> breath -> mouth; cadence on_2s.

text_with_codes = enrich_prompt(
    "She looks up at the ruined gate", "wonder", include_codes=True
)
print(enrich_label("wonder"))
```

- Use the plain result for a `SkinProvider` prompt. It adds the acting directives, breath
  cue, gaze pattern, stagger order, and cadence as readable sentences.
- Use `include_codes=True` or `enrich_label` when you want the AU codes, Laban effort, and
  cadence visible in a `BeatSheet` label or a review note.
- The output is deterministic: the same beat text and recipe always give the same text.

## 7. Keep BeatSheet hooks backward-compatible

The optional `performance_recipe` hook on `BeatSheet` beats is designed to stay
backward-compatible with the `ValidationGate`: a `BeatSheet` that does not use it must
keep validating exactly as before, and a hook that is present must name a recipe ID from
`list_recipes()`.

The `BeatSheet` schema accepts an optional `performance_recipe` string on each beat
(unknown keys are still rejected). When a beat has `performance_recipe`, the
`ValidationGate` rejects it with `beat_sheet: beat ... has unknown performance_recipe ...`
unless it names a recipe ID from `list_recipes()`. You can also put the recipe into the
beat `label` (for example with `enrich_label`).

## 8. Structure multi-beat prompts with the 4-block + tail `CONSTRAINTS` format

When compiling a `ShotContract` into a creator-facing video prompt, organize the
text into four deterministic blocks followed by a deduplicated tail `CONSTRAINTS`
list (12 clauses maximum, zero cross-section repetition):

1. `[Asset Roles]` — named subjects, reference bindings, scale ratios,
   and an `Entity Cardinality Lock` whenever two or more named characters share
   the shot.
2. `[Overall Settings]` — medium (`2d_anime`), aspect/lighting, and persistent
   landmarks (far, mid, ground) that stay anchored across the take.
3. `[Sequence of Events]` — gapless, non-overlapping timestamped beats carrying
   acting cues, camera movement, and `Periodic Anchor Re-Injection`.
4. `[Audio]` — `Diegetic Foley Default` (beat-mapped physical sound effects with
   explicit music exclusion when `audio_mode` is `diegetic_foley_only`).
5. `CONSTRAINTS:` — tail-placed visual/entity invariants only; audio exclusions
   stay inside `[Audio]`.

Key continuity and performance fields carried from `ShotContract` / `AssetPack`:

| Field | Values / Format | Purpose |
| --- | --- | --- |
| `camera_continuity_mode` | `continuous_single_take` or `hard_cut_multi_shot` | Locks whether the take stays unbroken or cuts across angles; never mix `HARD CUT` into `continuous_single_take`. |
| `screen_direction_lock` | `L_to_R` / `R_to_L` axis mapping | Keeps opposing characters on their locked sides across `hard_cut_multi_shot` clashes. |
| `kinetic_signature` | Character/prop motion profile | Preserves repeatable weight, follow-through, and weapon/prop velocity across shots. |
| `acoustic_signature` | Diegetic foley palette | Binds consistent material-specific sound cues (leather, stone, steel, cloth) to beats. |

**Periodic Anchor Re-Injection:** On long single takes (>10 s) or multi-beat
sequences, re-state each subject's defining silhouette/prop anchor and at least
one persistent environmental landmark every 10–12s or at every hard cut so appearance tokens do not
drift under motion blur or occlusion.

## Checklist before handoff

- Every beat uses a recipe ID returned by `list_recipes()`.
- Every large emotional jump has a `Ma` hold, a deliberate snap, or an in-between beat.
- `check_blink_conflict` and `check_vrm_overrides` return no warnings for VRM shots.
- `validate_sync_points` returns no errors for timed gestures.
- Lip-sync mouths on `PuppetRoute` map to `closed`, `half`, or `open`.
- The `ValidationGate` passes on the `BeatSheet` and its `ShotContract`s.
