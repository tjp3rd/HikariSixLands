# Glossary: the 12 canonical animepipe terms

Only the 12 canonical terms below are valid names for these concepts in `animepipe`
documentation, schemas, and code. Older names that were used before the terminology was
locked are retired and must not appear in `docs/`. The drift check
`tests/test_docs_sync.py` holds the list of retired strings and fails if any reappears.

| Term | Definition |
| --- | --- |
| `ShotContract` | The single validated JSON document that defines one shot end to end: route, timing, resolution, assets, audio, `PostRecipe`, and budget. Schema: [shot_contract.schema.json](../../animepipe/contract/schemas/shot_contract.schema.json). |
| `AssetPack` | A directory of reference images (angles, expressions, props, deltas) with a compiled `sheet.json`, referenced by a `ShotContract`. Schema: [asset_pack.schema.json](../../animepipe/contract/schemas/asset_pack.schema.json). |
| `PuppetRoute` | The `route` rendered locally by the deterministic 2D renderer in `dialogue`, `parallax`, or `harmony_hold` mode. Receipts are `stochastic: false`. |
| `BlueprintRoute` | The `route` produced by `Skinning` through a `SkinProvider`, guided by a `ControlPass` and pinned `HeroFrame`s, by default via `$0` `manual_handoff`. |
| `ControlPass` | The control inputs that steer `BlueprintRoute` `Skinning`: the `blueprint.control_mode` (`image_to_video` or `pinned_keyframes`) together with the start image, last frame, keyframes, and reference images. |
| `HeroFrame` | A pinned key image that anchors a `BlueprintRoute` shot, such as `blueprint.image` (start), `blueprint.last_frame` (end), or a `blueprint.keyframes` entry. |
| `BeatSheet` | An ordered list of beats, each naming a `shot_id`, validated together with the `ShotContract`s, including 180-degree axis continuity. Schema: [beat_sheet.schema.json](../../animepipe/contract/schemas/beat_sheet.schema.json). |
| `Skinning` | The `BlueprintRoute` stage that turns a `ControlPass` into a video clip through a `SkinProvider`. Its `StageReceipt` stage name is `skinning` and it is `stochastic: true`. |
| `SkinProvider` | The pluggable protocol every `Skinning` backend implements (`name`, `supported_control_modes`, `execute`). v0 ships `GrokImagineProvider`. |
| `PostRecipe` | The deterministic shared finishing pass declared in `post`: AI audio strip, duplicate-frame cleanup, `hit_stop` and `impact_flash`, upscale, `camera_shake`, grade, audio mux with `loudnorm`, and `ffprobe` verification. |
| `ValidationGate` | The deterministic gate that checks `ShotContract`s and `BeatSheet`s against their JSON Schemas plus pipeline rules (resolution, budget, audio, `PostRecipe` bounds, files on disk, axis continuity). |
| `Keeper` | A finished shot the user selected to keep. `animepipe mark-keeper` pins a copy in `keepers/` and writes `<shot_id>_keeper_handoff.json`. |

## Phase 3 canonical prompting & routing terms (8 locked terms)

The 12 core pipeline terms above remain unchanged. The 8 locked terms below
govern provider-agnostic prompt compilation, model routing, reference boards,
and pre-roll verification:

| Term | Definition |
| --- | --- |
| `Prompt Brief` | The provider-agnostic sidecar JSON artifact (`<shot_id>.prompt_brief.json`) compiled from a validated `ShotContract`, `BeatSheet`, and `AssetPack` before any provider adapter formats it. |
| `Model Routing Matrix` | The deterministic table mapping shot duration, reference density, and control requirements to the target `SkinProvider` model (for example Kling 4.0 Native Omni vs Kling 4.5 Preview). |
| `Pre-Roll Lint Pack` | The deterministic 18-check gate (12 Fail + 6 Warn) run in `ValidationGate` / `prompt_compiler.py` before any roll to block structural, timeline, cardinality, and audio defects. |
| `Reference Board Policy` | The first-frame multi-panel grid specification (`<= 6` panels at `480p`, `<= 8` at `1080p+`, solid black gutters >= 6 px, clean header-free PNG default, `<board_stem>.panel_map.json` sidecar, `+1 s` pad + `trim_reference_board_head`). |
| `Periodic Anchor Re-Injection` | Re-stating key subject silhouette/prop anchors and persistent environmental landmarks across beats in long takes so appearance tokens do not drift under motion blur or occlusion. |
| `Prompt-vs-PostRecipe Split` | Keeping optical finishing (`film grain`, `chromatic aberration`, `halation`, `vignette`, `hit_stop`, `impact_flash`, `camera_shake`, grade, LUFS mastering) in deterministic `PostRecipe` instead of spending prompt tokens on post effects. |
| `Diegetic Foley Default` | Defaulting `[Audio]` prompts to beat-mapped physical sound effects with explicit music exclusion (`diegetic_foley_only`) so generative video models do not hallucinate background scores. |
| `Entity Cardinality Lock` | An affirmative count and attribute-binding invariant (for example, exactly one subject A with prop X and one subject B with prop Y) required whenever two or more named characters appear in a shot. |
