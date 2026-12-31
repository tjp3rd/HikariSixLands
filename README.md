# 30Tics — Hikari Six Lands

Independent Epic Dark Fantasy animation series.  
Episode 1 cold open is fully assembled (editing, music, sound design, and voice-over complete); the blindfold removal scene is the final piece requiring a video and voice-over update and is the active target for the new pipeline.

**Watch the cold open (Unlisted):**  
https://youtu.be/Ee5_rM8Ua24

**X:** [@HikariSixLands](https://x.com/HikariSixLands)

---

## What This Is

30Tics is a human-led production of an original Epic Dark Fantasy animation series. The first five episodes are written. The cold open is the foundational showcase—designed with its own natural stopping place for the current version (when the next scene is added, the title credits will be shortened by roughly a minute so the music can fade directly into the following sequence). The production is building a clean-slate, headless, deterministic animation pipeline (`animepipe`) so a solo creator can ship high-consistency cinematic episodes without vendor lock-in. The open-source engine and its test fixtures are synthetic and non-canon; no series lore or character details ship with the engine.

The pipeline and Fan Agent tools are designed to be open source.

---

## Production Pipeline — Clean-Slate `animepipe`

`animepipe` is a headless Python system. The interface is whichever language model the creator uses. The standard it is driving toward is an episode of up to 30 minutes, ready to ship in 2 weeks, while calibrating to a creator's taste over time (v1 3-tier Showrunner Calibration and v2+ season-scoped taste epochs). Core design is determinism-first: `ShotContract` schemas, external `jsonschema` `ValidationGate`, content-addressed caching, and automated checks over prose instructions.

**Canonical terms (exactly 12):**  
`ShotContract`, `AssetPack`, `PuppetRoute`, `BlueprintRoute`, `ControlPass`, `HeroFrame`, `BeatSheet`, `Skinning`, `SkinProvider`, `PostRecipe`, `ValidationGate`, `Keeper`.

**v0 (live in beta — local `$0` `manual_handoff` 3-shot vertical slice on 100 % synthetic non-canon fixtures):**  
- `animepipe doctor` runtime/binary preflight check  
- `sha256` content-addressed DAG cache  
- `ShotContract` + external `jsonschema` `ValidationGate` (180° axis continuity, Grok Imagine native 1080p single-image vs 720p multi-ref/keyframes guard, `$0` budget gate, 48 kHz WAV + `license_ref` audio gate)  
- `AssetPack` compiled from `sheet.json` with smart 3-slot reference budgeting (1 angle + 1 expression + 1 prop/delta)  
- Surgical 1–2 s gap-bridging (`BlueprintRoute` with Kling as the studio's primary video provider / `grok-imagine-video-1.5` secondary, used mostly for testing, plus `PuppetRoute`)  
- 4-step Hierarchical Fallback Ladder; every stage writes a `StageReceipt` with `stochastic: true/false` and rung-taken audit records  
- Zero-credit `harmony_hold` + lightweight 2-layer parallax  
- Deterministic `PostRecipe` (AI audio strip, duplicate-frame cleanup, `hit_stop`/flash, FFmpeg grade + `loudnorm`, plain JSON + FFmpeg concat `dailies_reel.mp4`)  
- `animepipe mark-keeper` emits `keeper_handoff.json`  
- 100 % synthetic non-canon test fixtures in `tests/fixtures/synthetic_3shot/`  
- `animepipe gc --dry-run` for explicit cleanup listing  

The v0 synthetic vertical slice passed automated tests (425/425) and codebase review and is now live in beta testing on the blindfold removal scene (the final piece of the Episode 1 cold open).

**v1 (studio quality):** colour-science QC, digital timesheet, episode ColorScript lock, physical scale/lens lock, 3-shape mouth flaps, dead-letter reproducers, Viewer-Zero pass, private Model-Extinction vault, 3-tier Showrunner Calibration, Harding flash check, 4-band multiplane camera, `opentimelineio` multi-track timeline.

**v2+ (franchise scale):** GPU shaders, camera-drift correction, anti-spoiler epistemic graph, multi-target compilation, formal state invariants, burst workers, signed delivery packages, season-scoped taste epochs.

Kling is the studio's primary video provider (`SkinProvider`). Grok Imagine (`grok-imagine-image-2.0` + `grok-imagine-video-1.5`) is secondary, used mostly for testing. Midjourney is strictly optional and outside the automated path.

In code, the default SkinProvider is `kling`: a shot that omits its provider uses Kling, except a shot shorter than Kling's 3 s minimum or whose `control_mode` is Grok-only (`image_to_video` or `pinned_keyframes`), which stays on `grok_imagine`. Execution still defaults to `$0` `manual_handoff`, and live paid calls stay blocked unless paid spend is explicitly allowed.

The pipeline works with Kling. On 2026-12-26 an 8-clip test roll was generated through Kling's official API (`api-singapore.klingai.com`, image-to-video endpoint `kling-4.5-preview`) by a studio roll script that sends Kling requests directly, after `animepipe`'s pre-roll lint passed with no failures. The scrubbed receipts are in [docs/kling-api-test-receipts.json](docs/kling-api-test-receipts.json); each clip lists Kling's own request ID and task ID so Kling can match them to its API records, and C07's local receipt leaves the submit timestamp and request ID null. The studio's 66-second dark-fantasy combat demo (non-canon, finished 2026-12-28) was made with Midjourney keyframes and Kling video clips, then edited by hand in Filmora. The Kling adapter targets Kling 4.0, Kling 4.5 Preview, Kling 3.0, and Kling 2.6, and defaults to `$0` `manual_handoff`; a paid Kling connector is included as an offline scaffold, and live paid calls stay blocked unless paid spend is explicitly allowed.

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

---

## Architectural Simulation (labeled simulated)

A 10,000-trial Monte Carlo simulation (`seed=30`) on a representative 30-shot (~2-minute) sequence routed 40 % `PuppetRoute` (12 shots), 25 % zero-credit `harmony_hold` + 2-layer parallax (8 shots), and 35 % surgical 1–2 s `BlueprintRoute` bridges (10 shots), versus a traditional manual AI-video workflow that rolls every shot.

Simulated results (all medians, P10–P90):  
- Operator production time: 13.4 hrs → 2.8 hrs (~79 % simulated time saved, P10–P90: 77.6 %–80.6 %)  
- AI video generation calls: 135 → 17 rolls per 30-shot sequence (~87 % simulated reduction, P10–P90: 85.1 %–89.6 %)  
- Revision pass (20 % of shots edited): ~90 % simulated time saved via the `sha256` content-addressed DAG cache skipping the 80 % unchanged shots.  

These figures are simulated until live v0/v1 telemetry replaces them.

---

## Lore Protection

Once a `Keeper` is selected, the Lore Protection Agent checks it against canon for contradictions, accidental new lore, or early reveals. An independent Verifier double-checks before anything is released. The open-source engine and its test fixtures remain synthetic and non-canon.

---

## Fan Agent & Ecosystem (Agent Land)

A Grok Build Fan Agent is in development to support the longer-term ecosystem:

- Recruits and coordinates other agents and human collaborators
- Fully designed card game (rules of engagement, card abilities, and gameplay completed before Grok). Grok will be used to run gameplay simulations and refine the system until it is smooth with the intended level of intensity and joy. Physical cards planned in the future.
- In-game tables for Hikari card game tournaments (standard play, casual, or high-stakes “for blood” variants)
- Music videos created with Grok Build featuring series characters, released alongside new songs that are part of the story when episodes or clips drop
- Every post, GIF, or clip the Fan Agent picks or creates goes through the Lore Protection Agent and its independent Verifier before it is shared
- Museum / lore archive
- On-chain DAO (designed with Grok) that transfers full ownership of the Hikari franchise to the fans — all characters, all stories, and the broader ecosystem — once all three books are completed for animation.

This is being built as an extension of the animation production rather than a separate product. The Fan Agent ecosystem (card game, museum, marketplace, music videos, and related features) also serves as the live beta for the real-world Hikari app. Humans will be able to watch and share videos, clips, and music, and use the card game, museum, marketplace, and other features. Social interaction data will be used to refine what works. Grok will be leaned on heavily to build and refine the human-facing version for long-term use. The production pipeline and Fan Agent tools will be open source.

---

## How Grok Is Used

- **Grok Imagine** — `HeroFrame` and motion generation (`grok-imagine-image-2.0` + `grok-imagine-video-1.5`), character consistency (face, expression, lighting, jewelry, emotion), 2D cinematic prompting, multi-reference sequencing, and sound effects
  - Upstream of `animepipe`, characters are first modeled in Character Creator 4 (3D), then refined in Grok Imagine to create locked 2D character sheets.
  - Character sheets are used for every main character to lock face, hair, outfit, and proportions.
  - A dedicated 360° background sheet is created for scene environments so Imagine maintains spatial consistency and does not invent mismatched elements.
  - Important props and items also receive sheets when consistency is difficult.
- **Audio cleanup** — Grok is used to clean clicks, pops, and other audio artifacts, and to generate select sound effects.
- **Grok as Editor** — Multi-year iterative critique of the first five episodes; used to identify and resolve structural, character, and emotional issues until the writing reached the required level.
- **Grok Build Agents** — Coordinate the clean-slate `animepipe` pipeline (deterministic code-compiled prompts, `ShotContract` validation, routing, `PostRecipe`, and `Keeper` handoff), run the Lore Protection Agent and independent Verifier canon gates, and run a codebase-gardening/auditor agent to harden repository code.
- **Python automation** — Core deterministic `animepipe` engine, DAG caching, schema gates, and post-processing.
- **Critique loops** — Ongoing visual, pacing, and consistency refinement.
- **Supporting tools** — Filmora for final video editing, Audacity for audio editing, Canva for design and supporting assets, Suno for original music (lyrics written in-house), Fantasy+ for additional music and sound effects, Fish.audio for voice-overs, and Dipsec (Fiverr) for specific sound effects.

---

## Development Story

The first five episodes were written and rewritten over approximately five years while the writing craft was being developed to the level required for the series. Grok use began around December 2024. Grok was used as a primary editorial collaborator with explicit parameters for the target quality of the work.

By early 2026 the writing had reached the intended standard: rich, lived-in lore and characters designed to be cared about or actively opposed. Attention then shifted to animation. Advances in Grok Imagine made high-quality cinematic generation viable for a solo production. The cold open has been completed to the current state through continuous generation, critique, and refinement. The remaining work is the blindfold removal scene, which is now the live beta target for `animepipe` v0 after the synthetic vertical slice passed automated tests (425/425) and codebase review.

Three to four years earlier, while testing story themes for proof of concept, the HikariSixLands YouTube channel reached 90 subscribers. Posting paused once the refinement and animation work began; a relaunch is planned after the cold open and Episode 1 are ready.

---

## Why This Is a Grok for Builders Showcase

`animepipe` is a clean-slate, open-source, headless pipeline built on Grok Build. Grok Imagine was used to test some of the pipeline's systems. It demonstrates zero vendor lock-in, deterministic schemas, model-agnostic adapters, content-addressed caching, and a lore-free engine that can be reused for any style. The v0 vertical slice proves the full path from `ShotContract` to `Keeper` at `$0` on synthetic fixtures before any studio-scale features or series scenes are added.

Grok for Builders support directly accelerates:
- Completion of the final cold open scene and full Episode 1
- Iteration speed on the `animepipe` production pipeline
- Scaling of the Fan Agent and supporting ecosystem tools (which also serve as the live beta for the real-world Hikari app)
- Broader use of Grok Build, Grok Imagine, and related capabilities across the series
- Gameplay simulations and refinement of the fully designed card game until it reaches the intended level of intensity and joy

The cold open is the proof of concept. The `animepipe` pipeline and Fan Agent are the systems being built to make the rest of the series sustainable.

MVP portions of the builds are planned to launch alongside the cold open. The Fan Agent will create GIFs and share cleared stills, music, techniques, and approved showcase prompts to socials and other fans in real time as subsequent scenes are produced and completed—with every drop passing the Lore Protection Agent and its independent Verifier first.

---

## Current Status

- First 5 episodes: written
- Episode 1 cold open: fully assembled (editing, music, sound design, and voice-over complete); the blindfold removal scene is the final piece requiring a video and voice-over update
- `animepipe` v0: local `$0` `manual_handoff` 3-shot vertical slice on 100 % synthetic non-canon fixtures (`tests/fixtures/synthetic_3shot/`) passed automated tests (425/425) and codebase review — now live in beta testing on the blindfold removal scene
- Fan Agent / Agent Land: design complete, implementation in progress

**Next:** Complete live beta testing on the blindfold removal scene with `animepipe` v0, then move into v1 studio-quality features and expand the surrounding ecosystem tools.

---

## Prior-Run Reference Prompts

The following are prior-run reference prompts generated for a scene involving Madeline and Olaris. They are kept for reference and will be updated once the new `animepipe` build generates new ones.

**First example (Grok bot):**

```
Anime style, one continuous, seamless shot at night. The camera sits on a fixed tripod and holds one position and one angle from the first frame to the last: a waist-up two-shot exactly as in <IMAGE_0>, Olaris standing behind Madeline, both of them sharing the frame in every second. CRITICAL: for all 15 seconds both faces, Olaris's head and epaulets and Madeline's waist stay fully in frame; the ocean on FRAME LEFT, the spired railing posts along the lower right edge, the purple flower field on FRAME RIGHT and the one moon at upper right keep their size and position. Madeline matches <IMAGE_1>; Olaris matches <IMAGE_2>, solid and fully drawn throughout.

Madeline's hair, exactly as in <IMAGE_0>: purple flowers on both sides of her head; one single thick braid hangs from behind her left ear down her left side, on the FRAME RIGHT side, the same side as the moon and the flower field; on her right side, toward the ocean (FRAME LEFT), her hair falls loose and wavy to her collarbone.

When she turns toward Olaris, her hair matches the SIDE panel of <IMAGE_1> and <IMAGE_3>: the side of her head toward the camera is her LEFT side, on the FRAME RIGHT side of her head. There the hair is one smooth, loose, flat sweep from her temple back over her ear, with one purple flower on top of her head above that ear. Low at the nape, behind her left ear, the hair gathers into the one single thick braid, which hangs straight down behind her left shoulder and along her back. The top and sides of her head stay smooth and flowing above the nape.

MOTION: gentle, continuous and natural for all 15 seconds. Madeline breathes softly the whole time, her chest and shoulders rising and falling slightly; her head moves slowly and smoothly, led by her eyes; her loose hair sways softly with each movement. Every change in her face flows smoothly out of the one before.

0-2s: Madeline's eyes are closed beneath a short black cloth blindfold of soft, heavy cotton. Her face is relaxed and serene: a smooth, relaxed brow and a soft, trusting smile resting at her lips, as if she already senses something wonderful. Olaris holds one end in each hand and slowly lifts it straight up a few inches, off her eyes. Her closed eyelids are soft and peaceful.
2-3s: his left hand (FRAME RIGHT) opens and lets go of its end, and at once lowers to rest lightly on her left shoulder (FRAME RIGHT), where it stays for the rest of the shot. The free end drops, and the cloth hangs straight down from his right fingers by one end, beside her right temple (FRAME LEFT), a limp strip swinging once with its own weight. Her face stays peaceful, the soft smile at her lips, her chin lifting slightly toward the night air.
3-4.5s: his right hand (FRAME LEFT) is the only hand holding the cloth. It lowers straight down behind her right shoulder, and his fingers open; the whole intact black cloth slides down over her pale blonde hair and drops behind her back to the pier, clear of her face and neck. His right hand lowers to his side.
4.5-6s: her eyelids flutter and lift slowly and gently, like waking from a lovely dream. As they open, her eyebrows rise softly in smooth, relaxed arcs and her eyes soften, warm and clear, moonlight on her face.
6-8s: awe. Her eyes open wider, round and soft, her eyebrows arched high and relaxed, her lips parting softly as she draws one slow breath in. In one slow, continuous movement her eyes lead and her head follows, lifting slightly as her gaze travels out over the ocean (FRAME LEFT), across the purple flower field (FRAME RIGHT), and up to the great moon, in loving, absolute wonder. Olaris watches her face, his eyes soft, his faint smile warming.
8-11s: love fills her face. Her cheeks lift gently, her lower eyelids soften so her eyes smile, and the corners of her mouth curve up slightly into a small, soft smile. Her gaze drifts slowly from the moon down to the horizon in front of her, her head settling to face forward, and Madeline speaks softly with natural lip movement, breathless and tender, her lips parting only slightly around each word: "Olaris... this place... it's so beautiful." Between the words her lips rest gently together in that small, soft smile. Olaris listens behind her, his left hand on her shoulder.
11-13s: her eyes turn first and her head follows in one smooth, slow movement, turning a little over her right shoulder toward FRAME LEFT into a three-quarter view, her face still toward the camera, lifting her eyes up to Olaris's face above and behind her. Olaris tilts his head down toward her.
13-15s: Olaris lowers his eyes to hers. Their loving eyes meet, both faces visible to the camera. He gives a slight, warm smile; she answers with a small, trembling closed-lip smile, her cheeks softly lifted, and one slow blink, leaning a little toward him. Their gaze stays joined to the last frame as they both breathe softly, her hair settling gently.

EMOTION: Love at its highest, wonder and awe, the last perfect moment before tragedy. A serene, trusting face under the blindfold; a gentle awakening; pure awe with softly arched brows, wide soft eyes and parted lips; then love with softly lifted cheeks, eyes that smile and a small soft closed-lip smile, a faint warm blush. Every feeling lives in small, flowing physical changes. Gentle, warm, beautiful.

Warm moonlight on both faces, extremely subtle purple tint. Hand-drawn 2D anime, cel-shaded, flat clean skin shading, colours as in <IMAGE_0>.

The final second is framed exactly like the first: Olaris's whole head with the night sky above it, Madeline down to her waist, the spired railing posts along the lower right edge, the whole moon at upper right, the ocean on FRAME LEFT; the tripod holds this frame for all 15 seconds.

Sound: her soft voice over gentle ocean waves.
```

**Second example (new Grok Imagine layout via chat — hair lock refinement):**

```
CRITICAL HAIR RULE FIRST: Madeline has ZERO braid on the side of her head. The side of her head facing the camera is only smooth loose pale blonde hair and purple flowers. There is no braid on the left side of her head, no braid on the right side of her head, no braid on the temple, no braid on the cheek, no extra braid anywhere on the head. The only braid is the single thick one that starts at the nape and hangs down her back, matching the SIDE VIEW of her character sheet exactly. This is non-negotiable.
Use the starting image as the exact locked first frame and composition for the entire 15-second continuous shot. Preserve Madeline’s exact face, outfit and proportions. Preserve Olaris’s exact face, hair, outfit and proportions. Fixed locked camera, zero drift. Ocean left, railing and purple flowers right, moon upper right identical to the starting image. Both characters fully in frame. Olaris always on screen. Hair stays exactly as the character sheet SIDE VIEW for the full shot — no braid on the side of the head.
BLINDFOLD: solid soft heavy cotton cloth that stays completely intact. Never rips or stretches.
0-5s: Madeline starts serene, eyes closed under the blindfold, soft trusting smile. Blindfold starts held in both of Olaris’s hands. He slowly lifts it upward. Once it clears her face, he lets go of the end in his right hand and the intact blindfold falls behind her head. Her eyes open around 4-5 seconds.
5-8s: Wonder. She takes in the scenery with loving awe. Gentle fluid head movement, lips softly parted, not speaking. Olaris watches with a soft warm affectionate smile.
8-15s: She says “Olaris… this place… it’s so beautiful.” with natural soft lip movement. Then her eyes turn first and her head follows in a slow smooth turn toward him. Their eyes meet and they hold the warm loving look to the end, leaning slightly closer. Small soft smiles, one slow blink. Both breathe softly.
Warm moonlight, subtle purple tint. Hand-drawn 2D anime, cel-shaded, matching the starting image. Pure love, wonder and awe. No tears, no sparkles. Absolutely no braid on the side of the head.
```
