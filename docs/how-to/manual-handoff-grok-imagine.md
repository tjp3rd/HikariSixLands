# How to run a `$0` manual handoff to Grok Imagine

Grok Imagine is the low-cost testing `SkinProvider` for `BlueprintRoute` images and
video. Kling is the default video provider. A shot that names `grok_imagine` keeps
that provider. `GrokImagineProvider` defaults to `execution_mode` `manual_handoff`:
the pipeline compiles a spec, a person or agent runs it by hand in the Grok Imagine
UI, and the downloaded clip is ingested. No network call is made and `cost_usd` is `0.0`.

## 1. Compile the handoff spec

```bash
animepipe prompt-batch --contract path/to/shot_blueprint.json --output-dir WS/handoff
```

`prompt-batch` works only for `BlueprintRoute` contracts. It writes
`WS/handoff/handoff_spec.json`, a deterministic function of the contract, containing:

- `prompt`: the exact prompt text
- `images`: the ordered `<IMAGE_n>` list (first frame, last frame, mid keyframes, then references)
- `control_mode`, `target_resolution`, `duration_s`, `gap_bridge_s`, `seed`
- `execution_mode: "manual_handoff"` and `cost_usd: 0.0`
- `instructions` for ingesting the result

`run` also writes a `handoff_spec.json` into `<runs-dir>/<shot_id>/skinning/`.

## 2. Pick the right control mode and resolution

| `blueprint.control_mode` | Inputs | Native output | Required `post.upscale` |
| --- | --- | --- | --- |
| `image_to_video` | `image` alone | native 1080p | `none` |
| `pinned_keyframes` | `image` plus `last_frame`, `keyframes`, or `reference_images` | 720p ceiling | `ffmpeg_lanczos` (scales to 1920x1080) |

Adding a last frame, keyframe, or reference image to an `image_to_video` shot switches it
to Reference-to-Video at 720p, so the `ValidationGate` rejects that combination.

## 3. Run the spec by hand

Open the Grok Imagine UI, attach the listed images in `<IMAGE_n>` order, paste the prompt,
and generate one clip. Use single-roll discipline on stochastic `SkinProvider` calls:
generate once, review, and only regenerate deliberately. Download the clip.

## 4. Ingest the clip

Set `blueprint.manual_clip_path` in the `ShotContract` to the downloaded file (relative
to the contract directory is fine), then run:

```bash
animepipe run --contract path/to/shot_blueprint.json --runs-dir WS/runs
```

The provider copies the clip to `<shot_id>_skinned.mp4` and the `PostRecipe` finishes it.
The `skinning` `StageReceipt` is `stochastic: true`. It is reused from the cache on a
re-run only because the output is a byte copy of a clip whose hash is part of the input hash.

## 5. If the clip is missing

Without the clip, `run` stops with `"status": "awaiting_manual_handoff"`, `run_status.json`
becomes `blocked`, and the exit code is `1`. Either supply the clip, or add
`--fallback-on-missing-manual` to descend the Fallback Ladder. See
[Troubleshoot fallback and GC](troubleshoot-fallback-and-gc.md).

## 6. `api_live` is guarded

`blueprint.execution_mode: "api_live"` is rejected by the `ValidationGate` with a
`budget_gate:` error unless `budget.allow_paid` is `true`. The provider itself raises
`PermissionError` when `allow_paid` is false or the estimated cost exceeds
`max_cost_usd`. Even when allowed, v0 ships no live transport and reports
`api_live_not_implemented_v0`. Spending money requires explicit user authorization.
