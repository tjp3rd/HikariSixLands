# How to troubleshoot fallback and GC

## 1. Start with `doctor`

```bash
animepipe doctor
```

Required checks: `python` (>= 3.11), `jsonschema`, `numpy`, `PIL`, `ffmpeg`,
`ffprobe`, `libx264`, `yuv420p`. `rhubarb` is optional and only warns. Any failed
required check makes `"passed": false` with exit code `1`.

## 2. Common `ValidationGate` errors

Errors are prefixed by rule. Schema errors start with `schema:shot_contract:` and stop
further checks, so fix them first.

| Error prefix / text | Cause | Fix |
| --- | --- | --- |
| `schema:...` | Missing required field, unknown key, bad enum | Compare with the JSON Schema linked from the [receipt and cache spec](../reference/receipt-and-cache-spec.md) |
| `schema:shot_contract: resolution/<dim>: <n> is not a multiple of 2` | Odd width or height (caught first by the JSON Schema, which stops further checks) | Use even dimensions (`multipleOf: 2`) |
| `resolution_guard: resolution.<dim> must be even` | Odd width or height that passed the schema | Use even dimensions (`multipleOf: 2`) |
| `resolution_guard: image_to_video rejects non-empty ...` | Last frame, keyframes, or references on an `image_to_video` shot | Remove them, or switch to `pinned_keyframes` with `ffmpeg_lanczos` |
| `resolution_guard: ... requires post.upscale` | Upscale does not match the control mode | `none` for `image_to_video`, `ffmpeg_lanczos` for `pinned_keyframes` |
| `post_bounds: post.upscale ... not supported in v0` | Unsupported upscaler | Use `none` or `ffmpeg_lanczos` |
| `post_bounds: hit_stop...` / `impact_flash...` | `hold_frames` not 2 or 3, or timestamp outside `[0, duration_s)` | Correct the value |
| `post_bounds: camera_shake.crop_margin_px` | Margin smaller than `max_shake_px` | Increase the margin |
| `budget_gate:` | `api_live` or `estimated_cost_usd > 0` without `allow_paid: true` | Stay on `manual_handoff` |
| `audio_gate:` | Non-WAV, not 48 kHz, empty `license_ref`, missing file | See [Prepare audio stems](prepare-audio-stems.md) |
| `gap_bridge:` | `gap_bridge_s` outside `[0.5, 2.0]` | Correct the value |
| `asset_pack_files:`, `blueprint_files:`, `puppet_files:` | Referenced file missing (with `--check-files`) | Fix the path; relative paths resolve against the contract directory |
| `axis_180:` | Screen direction flips without a bridge | Add a `neutral` shot or use `whip_pan` / `camera_cross` |
| `beat_sheet: beat ... references unknown shot_id` | Beat points to a contract not passed in `--contracts` | Pass every referenced contract |

## 3. The 4-step Hierarchical Fallback Ladder

When a `BlueprintRoute` `manual_handoff` clip is missing, `run` stops with
`awaiting_manual_handoff`. With `--fallback-on-missing-manual`, the ladder descends one
rung at a time toward cheaper, fully deterministic rendering:

| Rung | Action |
| --- | --- |
| 1 | `BlueprintRoute` full action (`pinned_keyframes` / `image_to_video`) |
| 2 | `BlueprintRoute` surgical `gap_bridge` (<= 2.0 s between two `HeroFrame`s) |
| 3 | `PuppetRoute` 2D motion (`parallax` / `dialogue`) with `PostRecipe` impact punch |
| 4 | `PuppetRoute` `harmony_hold` dramatic still hold with camera drift (terminal) |

```bash
animepipe run --contract path/to/shot_blueprint.json --runs-dir WS/runs --fallback-on-missing-manual
```

Each step logs an audit record `{"rung", "action", "reason", "trigger_hash"}`. The
`trigger_hash` is a 64-character lowercase sha256 hex string; the CLI uses the failed
`skinning` `StageReceipt` `input_hash`, so a re-run produces the same audit and can hit
the cache. The `run` output lists every step in `fallback_ladder`, the rung taken in
`fallback_audit`, and the final `effective_route`. The effective contract is saved as
`<runs-dir>/<shot_id>/fallback_effective_contract.json`.

Rung 2 still needs a `manual_handoff` clip, so a missing clip usually lands on rung 3 or 4.

## 4. Retention with `gc`

```bash
animepipe gc --workspace WS             # dry-run (default)
animepipe gc --workspace WS --dry-run   # explicit dry-run
animepipe gc --workspace WS --apply     # delete eligible intermediates
```

- `gc` looks at `WS/runs/<shot_id>/` and only considers runs whose `run_status.json` says `"closed"`.
- It deletes only directories named `frames` or `intermediates` inside closed runs.
- `WS/runs/receipts/` is never pruned.
- `WS/keepers/` and `WS/quarantine/` are pinned and never deleted.
- `--dry-run` and `--apply` are mutually exclusive.

Durable output paths (`run --runs-dir`, `assemble --output-dir`, `mark-keeper --keepers-dir`,
`prompt-batch --output-dir`) are refused if any path component is `dist`, `build`,
`out`, `coverage`, or `target`. Pick another workspace name.
