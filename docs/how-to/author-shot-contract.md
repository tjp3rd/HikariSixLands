# How to author a ShotContract

A `ShotContract` is one JSON document that defines one shot end to end. The authoritative
field list is [shot_contract.schema.json](../../animepipe/contract/schemas/shot_contract.schema.json).
The synthetic examples are in `tests/fixtures/synthetic_3shot/`.

## 1. Start from the required fields

Every `ShotContract` needs `shot_id`, `route`, `duration_s`, `resolution`, `cadence`,
`screen_direction`, `transition`, `asset_pack`, `seed`, `post`, and `budget`.
Unknown keys are rejected.

- `duration_s`: greater than 0 and at most 15.
- `resolution`: `width` and `height` must be even (`multipleOf: 2`) for yuv420p encoding.
- `cadence`: `on_1s`, `on_2s`, or `on_3s`.
- `screen_direction`: `L_to_R`, `R_to_L`, or `neutral`.
- `transition`: `cut`, `whip_pan`, or `camera_cross`.
- `budget`: required by the schema. Keep `allow_paid: false` (the default for any omitted
  `budget` key) for the `$0` default.

## 2. Choose the route

| | `PuppetRoute` | `BlueprintRoute` |
| --- | --- | --- |
| Requires | `puppet` block; no `blueprint` | `blueprint` block |
| Engine | deterministic local 2D renderer | `Skinning` through a `SkinProvider` |
| Modes | `dialogue`, `parallax`, `harmony_hold` | `control_mode`: `image_to_video` or `pinned_keyframes` (`grok_imagine`); `ref_image`, `start_end_frame`, `video_to_video`, or `motion_control` (`kling`) |
| Cost | `$0` | `$0` in `manual_handoff` (default) |

Use `PuppetRoute` for dialogue, holds, and simple pans. Use `BlueprintRoute` for
generated action that needs a `ControlPass` with pinned `HeroFrame`s.

For `BlueprintRoute`:

- `image_to_video` uses `blueprint.image` alone, renders native 1080p, and requires
  `post.upscale: "none"`. A non-empty `last_frame`, `keyframes`, or `reference_images`
  is rejected because it would switch to Reference-to-Video at 720p.
- `pinned_keyframes` renders at a 720p ceiling and requires `post.upscale: "ffmpeg_lanczos"`.
  Limits: at most 14 `reference_images`, at most 4 `keyframes`, `duration_s <= 15`.
- `gap_bridge_s`, when set, must be within `[0.5, 2.0]`.
- `blueprint.provider` is `kling` by default for new shots, or `grok_imagine` for
  low-cost image and video testing. Each provider accepts only its own
  `control_mode` values (see the table above). A shot that names a provider keeps it.
  A shot that omits the provider uses `kling`, except that a Grok-only
  `control_mode` (`image_to_video` or `pinned_keyframes`), or a duration under
  the Kling minimum of 3 s, stays `grok_imagine`.
  Kling contracts may also carry the optional
  inputs `hero_frame`, `hero_frames`, `source_video`, `reference_video`, `motion_video`,
  and `control_video`. The `$0` budget gate applies to both providers.

## 3. Set PostRecipe bounds

- `post.upscale`: `none` or `ffmpeg_lanczos` only in v0.
- `hit_stop.hold_frames`: 2 or 3.
- `hit_stop.timestamp_s` and `impact_flash.timestamp_s`: must satisfy `0 <= ts < duration_s`.
- `camera_shake`: `crop_margin_px` must be at least `max_shake_px`.

## 4. Keep 180-degree axis continuity in the BeatSheet

A `BeatSheet` ([beat_sheet.schema.json](../../animepipe/contract/schemas/beat_sheet.schema.json))
lists ordered beats, each with `beat_id` and `shot_id`. When validated with its contracts,
the `ValidationGate` rejects a shot that flips `screen_direction` from the previous
non-neutral shot unless a `neutral` shot sits between them or the incoming shot's
`transition` is `whip_pan` or `camera_cross`. The error starts with `axis_180:`.

## 5. Validate

```bash
animepipe validate --contract path/to/shot.json --check-files
animepipe validate --beat-sheet path/to/beat_sheet.json --contracts path/to/shot_*.json --check-files
```

Relative paths inside the contract (`asset_pack`, `audio.path`, `blueprint` images and
`manual_clip_path`, and `puppet` layer paths) resolve against the directory that holds
the `ShotContract` file. Exit code `0` means every check passed.

See [Troubleshoot fallback and GC](troubleshoot-fallback-and-gc.md) for common errors.
