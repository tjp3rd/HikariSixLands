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
