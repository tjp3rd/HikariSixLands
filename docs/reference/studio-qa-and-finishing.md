# Reference: studio QA and finishing

This reference lists the v1.4 studio modules for continuity, staging, look
finishing, previews, QA audits and integrity checks. Each module is a Python
API, and key workflows are also wired into the `$0` `animepipe` CLI
(`cast-validate`, `gif-preview`, `end-card`, `audio-clipping`,
`flicker-detect`, `prompt-ab`, and `snapshot-verify`; see the
[CLI reference](cli-reference.md)). Every module runs locally and costs `$0`.

## 1. Shared rules

- Inputs are plain dicts or the dataclasses listed below, and outputs are
  deterministic for the same inputs and library versions.
- File paths in results are portable relative paths or file names, never
  absolute host paths.
- Modules that call FFmpeg or ffprobe pass an explicit timeout and guard each
  child process with a daemon deadline watchdog that is cancelled in a
  `finally` block.
- No module imports a network client, and any `allow_paid` flag must stay
  `False`.

## 2. Continuity sheet

Module: `animepipe.contract.cast_sheet`.

| API | Purpose |
| --- | --- |
| `build_cast_sheet(sheet_id, entries)` | Builds a validated `CastSheet` dict with entries sorted by kind (`character`, `prop`, `location`) and then `entry_id`. |
| `validate_cast_sheet(sheet)` | Returns a `CastSheetValidationResult` with `passed`, `errors`, `warnings` and counts. |
| `resolve_shot_cast(sheet, shot, strict=True)` | Resolves a shot's cast references (ids or aliases, optional variant) to canonical entries and their reference assets. |
| `cast_sheet_to_json(sheet)` | Serializes a valid sheet to deterministic JSON text. |

A `CastEntry` stores caller-supplied identifiers and relative asset
references, such as an `AssetPack` path; it holds no story content. Entry
ids and aliases must be unique so resolution is unambiguous.

## 3. Dialogue staging

Module: `animepipe.performance.camera_blocking`.

| API | Purpose |
| --- | --- |
| `plan_dialogue_blocking(actors, scene_id="scene", primary_pair=None, axis_side="left", coverage_style="over_the_shoulder", ...)` | Plans master and shot/reverse-shot coverage that keeps every camera on one side of the line of action. |
| `validate_blocking_plan(plan)` | Checks a `BlockingPlan` against the 180-degree rule and reverse-shot eyelines; returns `passed`, `errors`, `warnings` and `findings`. |

Each `StageActor` has a floor-plan position. `axis_side` is
`left` or `right` of the directed line from the first to the second
primary actor, and `coverage_style` is `over_the_shoulder` or
`single`. The plan's `screen_direction` (`L_to_R` or
`R_to_L`) uses the same axis vocabulary as the screen-direction check of a
`BeatSheet`.

## 4. 2D look finishing

| Module | API | Purpose |
| --- | --- | --- |
| `animepipe.puppet_2d.cel_shading` | `apply_cel_quantization(frame, spec=None)` | Flattens `PuppetRoute` shading into `levels` hard tone bands (2 to 16, default 3) while keeping hue. |
| `animepipe.puppet_2d.cel_shading` | `apply_rim_light(frame, spec=None)` | Paints a rim-light band on the lit side of a silhouette or luminance edge. |
| `animepipe.puppet_2d.motion_blur` | `apply_directional_blur(frame, spec)` | Smears one frame along a straight line of `length_px`. |
| `animepipe.puppet_2d.motion_blur` | `blend_shutter_frames(frames, spec)` | Blends neighbouring frames over the exposure window of `shutter_angle_deg`. |

Both modules take a `CelShadeSpec` or `MotionBlurSpec`, never modify
the input frames, and return new images.

## 5. 3D lighting and depth

| Module | API | Purpose |
| --- | --- | --- |
| `animepipe.blueprint_3d.lighting_rig` | `build_lighting_rig(preset="three_point", ...)` | Builds a `LightingRig` of `LightSpec` lights from a named preset, optionally scaled, rotated or re-aimed. |
| `animepipe.blueprint_3d.lighting_rig` | `export_blender_lighting_script(rig)` | Returns a deterministic Blender Python script that rebuilds the rig; it never saves the blend file. |
| `animepipe.blueprint_3d.depth_composite` | `apply_depth_fog(frame, depth, spec=None)` | Blends pixels toward a fog colour as depth increases. Fog is opt-in. |
| `animepipe.blueprint_3d.depth_composite` | `apply_depth_dof(frame, depth, spec=None)` | Blurs pixels by their depth distance from the focus band. |

| Lighting preset | Look |
| --- | --- |
| `three_point` | Balanced classic key, fill and rim lighting. |
| `three_point_soft` | Soft, large-source three-point lighting with gentle shadows. |
| `moody_low_key` | Low-key moody look: hard side key, minimal cool fill, dim world. |
| `moody_silhouette` | Backlit silhouette: strong rear rim, faint front bounce. |
| `moody_moonlit` | Cool moonlit night: high directional key, cold ambient world. |

Depth maps are normalized with 0 nearest and 1 farthest unless
`invert_depth=True`. `DepthCompSpec.fog_strength` defaults to
`0.0`, so the default look keeps clear air and crisp distance; turn fog on
only when a place calls for it. Lighting and depth work on
`BlueprintRoute` scenes; a pinned `HeroFrame` or `ControlPass`
still anchors the `Skinning` step of a `SkinProvider`.

## 6. Previews and end cards

| Module | API | Purpose |
| --- | --- | --- |
| `animepipe.post.gif_preview` | `render_gif_preview(spec, output_path)` | Writes a palette-optimized looping GIF preview with deterministic Bayer dithering. |
| `animepipe.post.gif_preview` | `render_webp_preview(spec, output_path)` | Writes a looping animated WebP preview at `quality`. |
| `animepipe.post.end_card` | `render_end_card_frame(spec)` | Draws the fully visible end-card frame as a PIL RGB image. |
| `animepipe.post.end_card` | `render_end_card_video(spec, out_path)` | Encodes a held or faded H.264 MP4 bumper. |

A `PreviewSpec` sets the source, optional trim, `fps` (12 by
default) and size; the `PreviewResult` carries the output SHA-256. An
`EndCardSpec` supports `16:9` (1920x1080) and `9:16`
(1080x1920), and lays out the title, subtitle, call-to-action pill and optional
logo inside the safe area for that aspect ratio. Both write to a temporary file
and move it into place only on success.

## 7. Audio and flicker audits

| Module | API | Purpose |
| --- | --- | --- |
| `animepipe.qa.audio_clipping` | `analyze_pcm_clipping(samples, sample_rate_hz)` | Audits decoded PCM samples. |
| `animepipe.qa.audio_clipping` | `audit_audio_clipping(audio_path)` | Decodes an audio file (or a video with audio) locally, then audits it. |
| `animepipe.qa.flicker_detect` | `measure_frame_flicker(frames)` | Measures temporal luma and chroma flicker over in-memory frames. |
| `animepipe.qa.flicker_detect` | `audit_video_flicker(video_path)` | Decodes a video with ffmpeg and returns a `FlickerReport`. |

A `ClippingReport` fails when any sample is clipped, the 4x-oversampled
true peak exceeds the ceiling, a channel's DC offset exceeds the limit, an
interior silence dropout is found, or the input is empty or entirely silent.

The flicker detector counts a reversal only when the change in a channel mean
flips sign and both changes are at least the channel threshold, and only inside
a run of at least `min_consecutive_reversals` reversals (2 by default).
Steady fades, steady colour shifts and hard cuts are not counted. A
`FlickerReport` passes when neither luma nor chroma flicker ratio exceeds
`max_flicker_ratio` (0.1 by default), and its `severity` is
`none`, `low` or `high`.

## 8. Prompt variants

Module: `animepipe.skinning.prompt_ab`.

| API | Purpose |
| --- | --- |
| `generate_prompt_variants(base_prompt, strategies=None, custom_modifiers=None, max_variants=4)` | Returns distinct, deterministic `PromptVariant` entries; the normalized baseline is always first. |
| `diff_prompt_variants(variants, reference_id=None)` | Builds a `PromptABReport` token-diff scorecard against the reference variant. |

Strategies reorder clauses or append one fixed generic modifier phrase.
Duplicate variants are dropped. The scorecard records shared, added and removed
token counts plus similarity scores. It compares wording only; it does not
generate or judge images.

## 9. Snapshot integrity

Module: `animepipe.ops.snapshot_verify`.

| API | Purpose |
| --- | --- |
| `build_snapshot_inventory(root, exclude_dir_names=None, exclude_suffixes=None)` | Records every regular file under a folder (or one file) by relative path, SHA-256 and size. |
| `compare_snapshot_inventories(baseline, current)` | Returns a `SnapshotDiffReport` of added, removed, changed and unchanged paths. |
| `write_snapshot_inventory(inventory, out_path)` / `load_snapshot_inventory(path)` | Store and read an inventory as deterministic JSON. |

Inventories record no absolute paths, timestamps or permissions, so copies of
the same tree give identical inventories. Symlinks are refused. Only the user
decides whether a candidate replaces a `Keeper`; a snapshot only reports
what changed. Finished shots still pass the `ValidationGate` and the
`PostRecipe` checks described in
[QA and continuity checks](qa-and-continuity-checks.md).

## Related

- [Localize and export stems](../how-to/localize-and-export-stems.md)
- [Triage fan prompts and build playbooks](../how-to/triage-fan-prompts-and-playbooks.md)
- [QA and continuity checks](qa-and-continuity-checks.md)
- [Glossary](glossary-12-terms.md)
