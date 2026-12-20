# How to run a PostRecipe

A `PostRecipe` is the deterministic finishing pass declared in the `post` block of every
`ShotContract`. `animepipe run` applies it after the render stage and writes
`<runs-dir>/<shot_id>/post/<shot_id>_post.mp4`.

## Locked stage order

1. **Decode and strip AI audio.** Frames are decoded; when `strip_ai_audio` is `true`,
   audio generated with the clip is never carried forward.
2. **Duplicate-frame cleanup.** When `dedup_frames` is `true`, accidental identical
   leading or trailing frames are dropped. Interior repeats from `on_2s`/`on_3s` cadence
   holds are kept.
3. **Temporal punch at native resolution.** `hit_stop` repeats the contact frame for
   `hold_frames` (2 or 3). `impact_flash` turns its frame into a high-contrast silhouette.
4. **Upscale.** `none` keeps native size. `ffmpeg_lanczos` scales to 1920x1080 with
   Lanczos and a light unsharp mask. Any other mode, including `realesrgan`, is rejected in v0.
5. **Final finish.** Seeded `camera_shake` (deterministic from `camera_shake.seed`,
   needs `crop_margin_px >= max_shake_px`), the `elden_dark_fantasy` grade or `none`,
   and audio mux. The contract's `audio` stem is muxed, with `loudnorm=I=-16:TP=-1.5:LRA=11`
   when `loudnorm` is `true`. Output audio is AAC at 48 kHz.
6. **`ffprobe` verification.** Checks the output exists, has frames, matches the expected
   resolution, has positive duration, and has audio exactly when expected.

## Example

```json
"post": {
  "strip_ai_audio": true,
  "dedup_frames": true,
  "hit_stop": {"timestamp_s": 0.75, "hold_frames": 2},
  "impact_flash": {"timestamp_s": 0.75},
  "camera_shake": {"max_shake_px": 6, "crop_margin_px": 12, "seed": 202},
  "upscale": "ffmpeg_lanczos",
  "grade": "elden_dark_fantasy",
  "loudnorm": false
}
```

## Inspect the result

```bash
animepipe run --contract path/to/shot.json --runs-dir WS/runs
cat WS/runs/<shot_id>/post/<shot_id>_post_audit.json
ffprobe -v error -show_streams WS/runs/<shot_id>/post/<shot_id>_post.mp4
```

The audit file lists the stages that ran, dedup and punch details, and the `ffprobe`
verification. It sits beside the output because a `StageReceipt` allows no extra fields.
The `post` receipt is `stochastic: false`.

## Assemble dailies

```bash
animepipe assemble --shots WS/runs/<a>/post/<a>_post.mp4 WS/runs/<b>/post/<b>_post.mp4 --output-dir WS/dailies
```

Writes `sequence.json` (order, sha256, start time, duration per clip),
`dailies_reel.mp4`, and `dailies.receipt.json`.
