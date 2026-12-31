# Reference: `SkinProvider` matrix

`SkinProvider` is the pluggable protocol every `Skinning` backend implements for
`BlueprintRoute`. This page compares the provider targets, their control modes, the
`$0` default guardrails, and the Fallback Ladder used when a clip cannot be produced.

## Provider targets

| Target | Adapter | Role | Default execution | Handoff output |
| --- | --- | --- | --- | --- |
| `grok_imagine` | `GrokImagineProvider` | Low-cost image and video testing | `manual_handoff` (`$0`) | `handoff_spec.json` |
| `kling` | `KlingProvider` | Default video provider | `manual_handoff` (`$0`) | `kling_handoff_spec.json` |
| `seedance` | `SeedanceProvider` | Clean-room comparator | `manual_handoff` (`$0`) | `prompt.txt` and `handoff_manifest.json` |
| `runway` | `RunwayProvider` | Clean-room comparator | `manual_handoff` (`$0`) | `prompt.txt` and `handoff_manifest.json` |

The `ShotContract` schema accepts `blueprint.provider` values `grok_imagine`, `kling`,
`seedance`, and `runway`, and restricts each provider to its own control modes.

A `BlueprintRoute` shot that names no provider uses `kling`, except that a shot
whose `control_mode` only Grok Imagine accepts (`image_to_video` or `pinned_keyframes`),
or whose `duration_s` is under the Kling minimum of 3 s, stays
`grok_imagine`, so older contracts keep working. A shot that names a provider keeps it.

## Control modes

| Target | Control modes | Notes |
| --- | --- | --- |
| `grok_imagine` | `image_to_video`, `pinned_keyframes` | `image_to_video` uses `image` alone at native 1080p. `pinned_keyframes` adds `last_frame`, `keyframes`, or `reference_images` and has a 720p ceiling, finished by `ffmpeg_lanczos`. |
| `kling` | `ref_image`, `start_end_frame`, `video_to_video`, `motion_control` | The mode must be declared; any other mode raises `ValueError`. |
| `seedance` | `text_to_video`, `image_to_video`, `first_last_frame`, `reference_guided` | When no mode is declared it is inferred from the inputs: last frame or two or more `HeroFrame`s gives `first_last_frame`, reference images give `reference_guided`, a start image gives `image_to_video`, otherwise `text_to_video`. Free-tier defaults: up to 10 s at 480p to 768p. |
| `runway` | `text_to_video`, `image_to_video`, `first_last_frame`, `reference_guided` | Same mode inference as `seedance`. Model-agnostic (`blueprint.model` optional); up to 15 s; `api_live` is always blocked (`supports_api_live=False`). |

The `ControlPass` is the declared control mode together with its start image, last
frame, keyframes, and reference images.


## Kling 4.0 Native Omni & Kling 4.5 Preview

`KlingProvider` consumes compiled 4-block + tail `CONSTRAINTS` prompts from
`prompt_compiler.py` while keeping `$0` `manual_handoff` and `allow_paid: false`
as the default:

| Model Target | Role & Capabilities | Guardrails |
| --- | --- | --- |
| **Kling 4.0 Native Omni** (`kling-4.0`) | Default production control target (3–30 s): `contents[]` payload with up to 15 Omni references, up to 10 keyframes, multi-image 2D anime character Elements, `feature_video` (depth/white-model), and `base_video` surgical edits. | Zero deprecated fields (`negative_prompt`, `cfg_scale`, `seed`, `camera_control`, `mode`). |
| **Kling 4.5 Preview** (`kling-4.5-preview`) | `480p` Draft -> 14-day no-reprompt `1080p` conversion, long single takes (3–45 s), and first-frame `Reference Board Policy` (`<= 6` panels @ `480p`, `<= 8` @ `1080p+`, `+1 s` pad + `trim_reference_board_head`). | **Mandatory explicit `duration` guard** (prevents the 30 s default billing trap); zero deprecated fields. |
| **Kling 3.0 / 2.6** (`kling-3.0`, `kling-2.6`) | Legacy motion-control fallback only when explicit `motion_control` transfer is required. | Same `$0` `manual_handoff` and `allow_paid: false` gate. |

## `$0` default guardrails

| Rule | Behaviour |
| --- | --- |
| Default execution mode | `manual_handoff`: the adapter writes a deterministic handoff file with portable relative paths. No network call, no spend. |
| Missing manual clip | The run reports `awaiting_manual_handoff`. Supply the clip, or use `--fallback-on-missing-manual` to descend the Fallback Ladder. |
| Budget defaults | `allow_paid: false`, `max_cost_usd: 0`, `estimated_cost_usd: 0`. |
| `api_live` | Explicit opt-in only. The `ValidationGate` rejects it with a `budget_gate:` error unless `budget.allow_paid` is `true`. Each adapter raises `PermissionError` when `allow_paid` is false or the estimate is unknown or above `max_cost_usd`. |
| Live transport | None ships. No provider makes a paid request. |
| Spend | Spending money requires explicit user authorization. |

See [Manual handoff](../how-to/manual-handoff-grok-imagine.md).

## Fallback Ladder

When a `BlueprintRoute` shot cannot be produced, the ladder moves one rung down toward
cheaper, fully deterministic rendering:

| Rung | Route | Action |
| --- | --- | --- |
| 1 | `BlueprintRoute` | Full action (`pinned_keyframes` / `image_to_video`) |
| 2 | `BlueprintRoute` | Surgical `gap_bridge`, 1.0 to 2.0 s between two `HeroFrame`s |
| 3 | `PuppetRoute` | 2D motion (`parallax` / `dialogue`) with `PostRecipe` impact punch |
| 4 | `PuppetRoute` | Zero-credit `harmony_hold` dramatic still hold with camera drift |

Each step records an audit entry `{"rung", "action", "reason", "trigger_hash"}`. See
[Troubleshoot fallback and GC](../how-to/troubleshoot-fallback-and-gc.md).


### Prompt Triage vs Execution Fallback

`animepipe/skinning/fallback_ladder.py` separates creative/lint repair from
infrastructure fallback (`triage_or_fallback` / `classify_failure`):

- **Prompt Triage (`prompt_triage`):** Pre-Roll Lint failures, missing anchors,
  entity cardinality or `CONSTRAINTS` violations, and timeline gaps. Never
  blindly swaps providers or descends the rung ladder — returns the contract
  unchanged so the prompt is repaired before re-rolling.
- **Execution Fallback (`execution_fallback`):** Provider outages, timeouts,
  `429`/`5xx` errors, unsupported model capabilities, or budget/handoff blocks.
  Routes cleanly across the provider ladder (`kling` -> `grok_imagine` ->
  `seedance` -> `runway`, preserving valid provider-specific `control_mode`
  defaults) before descending Rungs 1 -> 4.

## Related

- [Glossary](glossary-12-terms.md)
- [CLI reference](cli-reference.md)
