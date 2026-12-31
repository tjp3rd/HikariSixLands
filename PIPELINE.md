# 30Tics `animepipe` — Clean-Slate Production Pipeline

## Purpose

`animepipe` is a headless, deterministic-first Python system that turns a `ShotContract` into a finished, validated shot with minimal per-frame AI cost and zero vendor lock-in. The standard it is driving toward is an episode of up to 30 minutes, ready to ship in 2 weeks. Because the engine starts empty, it works with any style and customizes to an individual artist's needs and creative personality without carrying series lore. The open-source engine and its test fixtures are synthetic and non-canon; no series lore is present in the engine or its fixtures.

Canonical terms used throughout (exactly 12):  
`ShotContract`, `AssetPack`, `PuppetRoute`, `BlueprintRoute`, `ControlPass`, `HeroFrame`, `BeatSheet`, `Skinning`, `SkinProvider`, `PostRecipe`, `ValidationGate`, `Keeper`.

## Pipeline Flow

```mermaid
flowchart TD
  DOC["animepipe doctor: separate offline check"]
  BS["BeatSheet"]
  SC["ShotContract JSON"]
  AP["AssetPack from sheet.json: sources recorded, approved"]
  HF["HeroFrames hash-locked"]
  VG["animepipe validate: ValidationGate, jsonschema and rule checks"]
  RUN["animepipe run: PuppetRoute and BlueprintRoute rendering, PostRecipe, --fallback-on-missing-manual"]
  PR["PuppetRoute / puppet_2d: 2D puppet, dialogue, parallax, or zero-credit harmony_hold"]
  BP["BlueprintRoute"]
  PB["animepipe prompt-batch: $0 manual_handoff spec"]
  MH["Manual handoff: a person runs the generation and brings the clip back"]
  IC["animepipe ingest-clip"]
  SK["skinning stage"]
  SP["SkinProvider: Kling (primary and code default), Grok Imagine (secondary, testing), Seedance, Runway"]
  FL["Fallback Ladder: 4 rungs, audit record"]
  POST["PostRecipe: deterministic cleanup, grade, loudnorm"]
  ASM["animepipe assemble: sequence.json and dailies_reel.mp4"]
  MK["animepipe mark-keeper: keeper_handoff.json"]
  LPA["Lore Protection Agent, then independent Verifier"]
  SR["StageReceipt per stage and sha256 DAG cache"]
  GC["animepipe gc --dry-run: retention report"]
  DOC -.-> VG
  BS --> SC
  AP --> HF
  HF --> SC
  SC --> VG
  VG --> RUN
  RUN --> PR
  RUN --> BP
  BP --> PB
  PB --> MH
  MH --> IC
  IC --> SK
  SK --> SP
  PR --> POST
  SP --> POST
  RUN -->|"clip missing and --fallback-on-missing-manual"| FL
  FL --> POST
  RUN --> POST
  POST --> ASM
  ASM --> MK
  MK --> LPA
  VG --> SR
  RUN --> SR
  POST --> SR
  SR --> GC
```

## v0 Architecture (live in beta — local `$0` `manual_handoff` 3-shot vertical slice on 100 % synthetic non-canon fixtures)

1. **Environment & Preflight (`animepipe doctor`)**  
   Verifies required local runtimes and binaries (Python, FFmpeg/ffprobe, schema validators) before any stage runs.

2. **AssetPack & Source Provenance**  
   Compiled from `sheet.json`. Smart 3-slot reference budget: 1 angle + 1 expression + 1 prop/delta. Creator source uploads and instructions are preserved verbatim, every source is recorded, any source outside the approved list is refused, and approved `HeroFrame`s and `AssetPack`s are `sha256` hash-locked before `Skinning` runs.

3. **ShotContract + ValidationGate + Code-Compiled Prompts**  
   Single JSON document. Prompts are compiled by deterministic Python code from structured inputs rather than hand-edited prose. External `jsonschema` enforces:  
   - 180° axis / `screen_direction` continuity across sequential shots  
   - For Grok Imagine, native 1080p path for single-image `image_to_video` vs required upscale for multi-ref / pinned-keyframe paths  
   - `$0` budget gate  
   - 48 kHz WAV + `license_ref` audio gate  
   All checks are code, not prose.

4. **Routing**  
   - `PuppetRoute`: code-driven 2D modular sprite/puppet (zero per-frame AI cost, 100 % temporal consistency).  
   - `BlueprintRoute`: surgical 1–2 s gap-bridging. Kling is the studio's primary video provider (`SkinProvider`); `grok-imagine-video-1.5` is secondary, used mostly for testing. For Grok Imagine, single-image Image-to-Video stays native 1080p; any use of last-frame / keyframes / reference images switches to 720p Reference-to-Video and requires `PostRecipe` upscale.  
   - Zero-credit `harmony_hold` + lightweight 2-layer parallax for static or slow moments.

5. **Hierarchical Fallback Ladder & StageReceipt**  
   Four deterministic rungs. Every stage writes a `StageReceipt` recording whether the step was deterministic or generative (`stochastic: true/false`) and, when a fallback triggers, the rung-taken audit record (without mutating the `ShotContract`). After the final rung, escalate rather than re-prompt.

6. **PostRecipe**  
   Deterministic steps only: AI audio strip, duplicate-frame cleanup, `hit_stop` / high-contrast flash, FFmpeg grade + `loudnorm`, plain JSON + FFmpeg concat `dailies_reel.mp4`. No new routes.

7. **Keeper & Handoff**  
   `animepipe mark-keeper` writes `keeper_handoff.json`, which packages the `Keeper` output path, hash, and the creator’s exact keeper-selection words for the Lore Protection Agent and Lore Verifier.

8. **Cache, GC & Fixtures**  
   `sha256` content-addressed DAG cache. v0 ships `animepipe gc --dry-run`, an explicit cleanup that lists what would be removed; `keepers/` and `quarantine/` are always kept, and non-keeper intermediates are only removed after the run closes. 100 % synthetic non-canon 3-shot fixture lives at `tests/fixtures/synthetic_3shot/` (one `PuppetRoute` dialogue, one `BlueprintRoute` action bridge, one `harmony_hold`). No series lore is present in the engine or its fixtures.

The v0 synthetic vertical slice has passed automated tests (425/425) and codebase review and is now live in beta testing on the blindfold removal scene (the final piece of the Episode 1 cold open).

## Skinning & SkinProvider

`Skinning` is the call to the chosen `SkinProvider`. Kling is the studio's primary video provider. Grok Imagine (`grok-imagine-image-2.0` for HeroFrames, `grok-imagine-video-1.5` for motion) is secondary, used mostly for testing. Reference images and pinned keyframes are supplied exactly as defined in the `ShotContract`. Midjourney is never called by the automated path.

In code, the default SkinProvider is `kling`: a shot that omits its provider uses Kling, except a shot shorter than Kling's 3 s minimum or whose `control_mode` is Grok-only (`image_to_video` or `pinned_keyframes`), which stays on `grok_imagine`. Execution still defaults to `$0` `manual_handoff`, and live paid calls stay blocked unless paid spend is explicitly allowed.

The pipeline works with Kling. On 2026-12-26 an 8-clip test roll was generated through Kling's official API (`api-singapore.klingai.com`, image-to-video endpoint `kling-4.5-preview`) by a studio roll script that sends Kling requests directly, after `animepipe`'s pre-roll lint passed with no failures. The scrubbed receipts are in [docs/kling-api-test-receipts.json](docs/kling-api-test-receipts.json); each clip lists Kling's own request ID and task ID so Kling can match them to its API records, and C07's local receipt leaves the submit timestamp and request ID null. The studio's 66-second dark-fantasy combat demo (non-canon, finished 2026-12-28) was made with Midjourney keyframes and Kling video clips, then edited by hand in Filmora. The Kling adapter (`KlingProvider`) targets `kling-4.0`, `kling-4.5-preview`, `kling-3.0`, and `kling-2.6`, with control modes `ref_image`, `start_end_frame`, `video_to_video`, and `motion_control`; default execution is `$0` `manual_handoff`, the paid Kling connector (`animepipe/connectors/kling_paid/`) validates requests and dry-runs offline, and live paid calls stay blocked unless paid spend is explicitly allowed.

## Simulated Architectural Benefits (labeled simulated)

A reproducible 10,000-trial Monte Carlo simulation (`seed=30`) on a representative 30-shot (~2-minute) sequence routed 40 % `PuppetRoute` (12 shots), 25 % zero-credit `harmony_hold` + 2-layer parallax (8 shots), and 35 % surgical 1–2 s `BlueprintRoute` bridges (10 shots), versus a traditional manual AI-video workflow that rolls every shot:

- Operator production time: 13.4 hrs → 2.8 hrs (~79 % simulated time saved, P10–P90: 77.6 %–80.6 %)
- AI video generation calls: 135 → 17 rolls per 30-shot sequence (~87 % simulated reduction, P10–P90: 85.1 %–89.6 %)
- Revision pass (20 % of shots edited): ~90 % simulated time saved via the `sha256` content-addressed DAG cache skipping the 80 % unchanged shots

These figures are simulated until live v0/v1 telemetry replaces them.

## Lore Protection Gate

After a `Keeper` is marked, the Lore Protection Agent checks for canon contradictions, accidental new lore, or early reveals. The Lore Verifier performs an independent second check. Nothing is released until both pass. The open-source engine and its fixtures remain synthetic and non-canon.

## Roadmap

- **v0** (live in beta): the 3-shot local `$0` vertical slice on synthetic fixtures described above (`animepipe doctor`, `stochastic: true/false` receipts, lightweight 2-layer parallax, plain JSON + FFmpeg concat `dailies_reel.mp4`), now in live beta testing on the blindfold removal scene.  
- **v1**: colour-science QC, digital timesheet, episode ColorScript lock, physical scale/lens lock, 3-shape mouth flaps, dead-letter reproducers, Viewer-Zero pass, private Model-Extinction vault, 3-tier Showrunner Calibration, Harding flash check, 4-band multiplane camera, `opentimelineio` multi-track timeline.  
- **v2+**: GPU shaders, camera-drift correction, anti-spoiler epistemic graph, multi-target compilation, formal state invariants, burst workers, signed delivery packages, season-scoped taste epochs.

## Integration Notes

The system is headless. The creator’s language model is the interface via a thin model-agnostic adapter. All generation, routing, and post-processing decisions are driven by the `ShotContract` and `ValidationGate`.

- **Upstream Asset Prep:** Upstream of `animepipe` (not hard-coupled to the engine), creators can model 3D character bases (for example in Character Creator 4) and refine them in Grok Imagine into locked 2D character sheets, alongside dedicated 360° background sheets, key prop sheets, and Grok-cleaned audio stems before compiling them into an `AssetPack`.
- **Cross-Format & Music-Video Reuse:** Episodes, stills, character sheets, and music videos draw from the same unified `AssetPack` pool so approved elements move cleanly between formats. v1 adds 3-shape mouth flaps for lip-sync, and v2+ adds beat-locked music-video assembly without separate agent loops.

The production pipeline and Fan Agent tools will be open source.
