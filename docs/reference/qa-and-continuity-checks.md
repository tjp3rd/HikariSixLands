# Reference: QA and continuity checks

This page lists the checks that guard `animepipe` inputs and outputs: the
`ValidationGate`, clip and audio metrics, the profile-based QA gate, sequence
continuity, `Keeper` regression comparison, `AssetPack` audits, and the action
timing plan used by impact checks.

## 1. `ValidationGate` (inputs)

```bash
animepipe validate --contract WS/shots/shot_a.json --check-files
animepipe validate --beat-sheet WS/beats.json --contracts WS/shots/shot_a.json WS/shots/shot_b.json
```

The `ValidationGate` checks the JSON Schema first, then pipeline rules: resolution,
budget (`allow_paid` defaults to `false`), audio format and license, `PostRecipe`
bounds, files on disk (with `--check-files`), and 180-degree axis continuity in a
`BeatSheet`. Output is JSON with `passed`, `errors`, and `warnings`; the exit code
is `1` on failure. `animepipe run` runs the same gate before any render, so an
invalid `ShotContract` never reaches a `SkinProvider`.

Use `WS/` as a placeholder for your local working folder.

## 2. Clip and audio metrics

| Check | Metrics |
| --- | --- |
| Clip (`animepipe qa --clip`) | `black_frame_ratio`, `frozen_dup_max_run`, `luminance_clipping_ratio`, width, height, fps, pixel format, duration, and decoded frame count. |
| Audio (`animepipe qa --audio`) | Sample rate (must be 48 kHz), channels (1 or 2), peak and RMS level, clipped samples, leading and trailing silence, and empty or silent files. |
| A/V drift (`--clip` with `--audio`) | Audio and video duration difference. |

## 3. QA gate profiles

```bash
animepipe qa-gate --clip WS/runs/shot_a/post/shot_a_post.mp4 --profile dailies
animepipe qa-gate --clip WS/runs/shot_a/post/shot_a_post.mp4 --profile strict --reference-clip WS/keepers/shot_a_keeper.mp4
```

`qa-gate` judges clip metrics against one of three named profiles. Each check has a
status of `PASS`, `WARN`, or `FAIL`. The report status is the worst check status,
and `passed` is true unless the status is `FAIL`. The exit code is `0` on pass and
`1` on failure. `--reference-clip` adds a comparison with a reference clip.

| Profile | Black frame ratio warn / fail | Frozen duplicate run warn / fail | Luminance clipping ratio warn / fail | Long silence warn | A/V drift warn / fail | Continuity warnings fail |
| --- | --- | --- | --- | --- | --- | --- |
| `strict` | 0.01 / 0.20 | 3 / 12 | 0.10 / 0.50 | 1.0 s | 0.04 s / 0.08 s | Yes |
| `dailies` (default) | 0.05 / 0.50 | 6 / 24 | 0.25 / 0.90 | 2.0 s | 0.10 s / 0.10 s | No |
| `draft` | 0.10 / 0.75 | 12 / 48 | 0.40 / 0.95 | 4.0 s | 0.25 s / 0.50 s | No |

Every path in the report is portable and relative to the base directory.

## 4. Sequence continuity

```bash
animepipe qa --sequence WS/shots/shot_a.json WS/shots/shot_b.json --beat-sheet WS/beats.json
```

| Check | Input fields | Result |
| --- | --- | --- |
| 180-degree axis side | `screen_direction` (`L_to_R`, `R_to_L`, `neutral`), or `axis_side` / `camera_side` (`left`, `right`, `neutral`) | A flip is an error unless the incoming transition is `whip_pan` or `camera_cross`, or a neutral entry sits in between. |
| Emotional jumps | `performance_recipe`, or beats carrying `performance_recipe` | An unbridged jump is an error. A beat flagged `transition_beat`, `pause_beat`, `ma_hold`, `allow_snap`, or `include_ma`, or with `beat_type` or `kind` of `transition`, `pause`, `ma`, `ma_hold`, or `snap`, bridges the jump. |
| Cut-boundary look | Optional `--frame-pairs OUT IN ...` boundary frames | A look jump across a cut is a warning. |

Nested `shot_contract` and `beat_sheet` dictionaries are read transparently.

## 5. `Keeper` regression comparison

```bash
animepipe diff-keeper --baseline WS/keepers/shot_a_keeper_handoff.json --candidate WS/runs/shot_a/qa.json
```

`diff-keeper` compares a candidate with a pinned `Keeper` baseline. Inputs can be a
`Keeper` handoff receipt, `qa` command output, or a flat clip or audio report. A
metric is compared only when both sides provide a value. A numeric metric regresses
when the absolute difference is greater than its tolerance; a difference exactly
equal to the tolerance passes. Shot status regresses when the baseline passed but
the candidate did not. Only the user decides whether a candidate replaces a
`Keeper`.

## 6. `AssetPack` audit

```bash
animepipe audit-pack --pack WS/packs/pack_a
```

The audit checks hash drift against `manifest.json`, image uniformity, alpha,
turnaround coverage, and license tags. Findings have severity `error` (the report
fails) or `warning` (for example a missing hash manifest). Every path in the report
is relative to the pack directory.

## 7. Action timing plan

`animepipe.performance.action_compiler` compiles action beats from a `BeatSheet` or
`ShotContract` into a deterministic frame timeline. Phases are `anticipation`,
`action`, `smear`, `impact`, `follow_through`, and `settle`, with cadences `on_1s`,
`on_2s`, and `on_3s`. Impact beats can add hit-stop holds of 2 or 3 frames, an
impact flash, and a camera-shake impulse. `post_recipe_hints` returns `PostRecipe`
hints for the first impact that carries a hit-stop. Use the timeline to confirm
that impact frames and hit-stop holds land where the `BeatSheet` places them.

## Related

- [Run the QA gate and regression checks](../how-to/run-qa-gate-and-regression.md)
- [Run an episode sequence](../how-to/run-episode-sequence.md)
- [Master delivery exports](../how-to/master-delivery-exports.md)
- [Glossary](glossary-12-terms.md)
- [CLI reference](cli-reference.md)
