30Tics animepipe — Clean-Slate Production PipelinePurposeanimepipe is a headless, deterministic-first Python system that turns a ShotContract into a finished, validated shot with minimal per-frame AI cost and zero vendor lock-in. The standard it is driving toward is an episode of up to 30 minutes, ready to ship in 2 weeks, while calibrating to a creator's taste over time (v1 3-tier Showrunner Calibration and v2+ season-scoped taste epochs). Because the engine starts empty, it works with any style and customizes to an individual artist's needs and creative personality without carrying series lore. The open-source engine and its test fixtures are synthetic and non-canon; no series lore is present in the engine or its fixtures.Canonical terms used throughout (exactly 12):

ShotContract, AssetPack, PuppetRoute, BlueprintRoute, ControlPass, HeroFrame, BeatSheet, Skinning, SkinProvider, PostRecipe, ValidationGate, Keeper.To try it, follow the Quick Start guide [blocked] or the quickstart v0 tutorial [blocked].Pipeline FlowMermaidSeparate offline check (no public module calls it directly)PuppetRouteBlueprintRouteBlueprintRoute clip missing and--fallback-on-missing-manualoptional keeper_idAssetPack from sheet.jsonsources recorded, approvedHeroFrames hash-lockedShotContract (JSON)BeatSheetValidationGatejsonschema and rule checkspuppet_2d stage2D puppet, dialogue, parallax,or zero-credit harmony_holdprompt-batch$0 manual_handoff specManual handoffa person runs the generationand brings the clip backskinning stageSkinProvider: kling (defaultprimary),grok_imagine, seedance,runwayFallback Ladder4 rungs, audit recordPostRecipe (post stage)deterministic cleanup, grade,loudnormassemblesequence.json anddailies_reel.mp4mark-keeperkeeper_handoff.jsonLore Protection Agent,then independent VerifierStageReceipt per stageand sha256 DAG cachegc --dry-runretention reportCollectible draft packageoffline, approval-gated, nomintingFan Agent Demo Kiosk andlanding pageshow recorded Devnet proofsRead-only Solana connectorand MCP serverchecks recorded proof bundlesoffline, Devnet onlyStatus






















































PartStatusNotesanimepipe doctor, validate, run, assemble, mark-keeper, gc --dry-run, prompt-batchBuilt, v0 in betaLocal $0 manual_handoff 3-shot slice on synthetic fixtures. In live beta testing on the blindfold removal scene.ShotContract schemas, ValidationGate, sha256 DAG cache, StageReceipt records, Fallback LadderBuilt, v0 in betaDeterministic checks in code.PuppetRoute, harmony_hold with 2-layer parallax, PostRecipeBuilt, v0 in betaSkinProvider adapters: kling (default primary), grok_imagine, seedance, runwayBuilt, $0 manual_handoffNo live paid transport ships. api_live is blocked unless paid spend is explicitly allowed.Collectible draft modules (animepipe/collectible_nft.py, fan-agent-mvp/fan_agent_mvp/collectible_nft.py)Built, offline draft-onlyFour approval gates; no automatic minting.Read-only Solana Devnet connector and MCP serverBuilt, Devnet-onlyChecks recorded proof bundles offline; refuses mainnet and writes.Fan Agent toolkit and localhost Demo Kiosk (fan-agent-mvp/)Built, local draft-onlyNever posts on its own; kiosk is a localhost preview.v1 studio-quality featuresPlannedListed under Roadmap.v2+ franchise-scale featuresPlannedListed under Roadmap.v0 Architecture (live in beta — local $0 manual_handoff 3-shot vertical slice on 100 % synthetic non-canon fixtures)
Environment & Preflight (animepipe doctor)

Verifies required local runtimes and binaries (Python, FFmpeg/ffprobe, schema validators) before any stage runs.
AssetPack & Source Provenance

Compiled from sheet.json. Smart 3-slot reference budget: 1 angle + 1 expression + 1 prop/delta. Creator source uploads and instructions are preserved verbatim, every source is recorded, any source outside the approved list is refused, and approved HeroFrames and AssetPacks are sha256 hash-locked before Skinning runs.
ShotContract + ValidationGate + Code-Compiled Prompts

Single JSON document. Prompts are compiled by deterministic Python code from structured inputs rather than hand-edited prose. External jsonschema enforces:
180° axis / screen_direction continuity across sequential shots
Native 1080p path for single-image image_to_video vs required upscale for multi-ref / pinned-keyframe paths
$0 budget gate
48 kHz WAV + license_ref audio gate
All checks are code, not prose.

Routing
PuppetRoute: code-driven 2D modular sprite/puppet (zero per-frame AI cost, 100 % temporal consistency).
BlueprintRoute: surgical 1–2 s gap-bridging. Kling.ai is primary (SkinProvider); Grok Imagine is secondary. Single-image Image-to-Video stays native 1080p; any use of last-frame / keyframes / reference images switches to 720p Reference-to-Video and requires PostRecipe upscale.
Zero-credit harmony_hold + lightweight 2-layer parallax for static or slow moments.

Hierarchical Fallback Ladder & StageReceipt

Four deterministic rungs. Every stage writes a StageReceipt recording whether the step was deterministic or generative (stochastic: true/false) and, when a fallback triggers, the rung-taken audit record (without mutating the ShotContract). After the final rung, escalate rather than re-prompt.
PostRecipe

Deterministic steps only: AI audio strip, duplicate-frame cleanup, hit_stop / high-contrast flash, FFmpeg grade + loudnorm, plain JSON + FFmpeg concat dailies_reel.mp4. No new routes.
Keeper & Handoff

animepipe mark-keeper writes keeper_handoff.json, which packages the Keeper output path, hash, and the creator’s exact keeper-selection words for the Lore Protection Agent and Lore Verifier.
Cache, GC & Fixtures

sha256 content-addressed DAG cache. v0 ships animepipe gc --dry-run, an explicit cleanup that lists what would be removed; keepers/ and quarantine/ are always kept, and non-keeper intermediates are only removed after the run closes. 100 % synthetic non-canon 3-shot fixture lives at tests/fixtures/synthetic_3shot/ (one PuppetRoute dialogue, one BlueprintRoute action bridge, one harmony_hold). No series lore is present in the engine or its fixtures.
The v0 synthetic vertical slice has passed automated tests and codebase review and is now live in beta testing on the blindfold removal scene (the final piece of the Episode 1 cold open).Skinning & SkinProviderSkinning is the call to the chosen SkinProvider. In the code, the default primary provider is Kling.ai. Grok Imagine is the secondary comparator (grok-imagine-image-2.0 for HeroFrames, grok-imagine-video-1.5 for motion). Kling’s adapter supports Kling 4.0 and Kling 4.5 Preview targets. Seedance and Runway adapters are registered as clean-room comparators. The ShotContract schema accepts kling, grok_imagine, seedance, and runway. Reference images and pinned keyframes are supplied exactly as defined in the ShotContract. Every adapter defaults to $0 manual_handoff: it writes a handoff file, and a person runs the generation and brings the clip back. Midjourney is never called by the automated path and is not a registered SkinProvider. See the provider matrix [blocked].Collectible Drafts & Solana Devnet ProofsAlongside the shot pipeline, the repository has offline tools for Solana collectibles:
animepipe/collectible_nft.py builds a deterministic, draft-only Metaplex Core collectible package from a local asset file. It can optionally record the shot_contract_id or keeper_id of the source shot. It imports no network, wallet, or signing library, and it never mints.
fan-agent-mvp/fan_agent_mvp/collectible_nft.py is the Fan Agent's draft-only collectible layer. The Demo Kiosk and landing-page code use it to show recorded Devnet proofs.
animepipe/connectors/solana_collectible/ checks recorded Devnet proof bundles offline and includes a read-only stdio MCP server. It refuses mainnet endpoints and any signing, minting, or transaction submission.
A draft is ready for a manual mint handoff only when four approval gates are recorded: lore review (two stages), rights clearance, platform conduct and AI disclosure, and owner sign-off. Three test collectibles were created on Solana Devnet; their metadata links are example.com placeholders. The proof links are in the README Solana Tooling section [blocked], and module details are in Solana Tooling [blocked].Simulated Architectural Benefits (labeled simulated)A reproducible 10,000-trial Monte Carlo simulation (seed=30) on a representative 30-shot (~2-minute) sequence routed 40 % PuppetRoute (12 shots), 25 % zero-credit harmony_hold + 2-layer parallax (8 shots), and 35 % surgical 1–2 s BlueprintRoute bridges (10 shots), versus a traditional manual AI-video workflow that rolls every shot:
Operator production time: 13.4 hrs → 2.8 hrs (~79 % simulated time saved, P10–P90: 77.6 %–80.6 %)
AI video generation calls: 135 → 17 rolls per 30-shot sequence (~87 % simulated reduction, P10–P90: 85.1 %–89.6 %)
Revision pass (20 % of shots edited): ~90 % simulated time saved via the sha256 content-addressed DAG cache skipping the 80 % unchanged shots
These figures are simulated until live v0/v1 telemetry replaces them.Lore Protection GateAfter a Keeper is marked, the Lore Protection Agent checks for canon contradictions, accidental new lore, or early reveals. The Lore Verifier performs an independent second check. Nothing is released until both pass. The open-source engine and its fixtures remain synthetic and non-canon.Roadmap
v0 (live in beta): the 3-shot local $0 vertical slice on synthetic fixtures described above (animepipe doctor, stochastic: true/false receipts, lightweight 2-layer parallax, plain JSON + FFmpeg concat dailies_reel.mp4), now in live beta testing on the blindfold removal scene.
v1: colour-science QC, digital timesheet, episode ColorScript lock, physical scale/lens lock, 3-shape mouth flaps, dead-letter reproducers, Viewer-Zero pass, private Model-Extinction vault, 3-tier Showrunner Calibration, Harding flash check, 4-band multiplane camera, opentimelineio multi-track timeline.
v2+: GPU shaders, camera-drift correction, anti-spoiler epistemic graph, multi-target compilation, formal state invariants, burst workers, signed delivery packages, season-scoped taste epochs.
Integration NotesThe system is headless. The creator’s language model is the interface via a thin model-agnostic adapter. All generation, routing, and post-processing decisions are driven by the ShotContract and ValidationGate.
Upstream Asset Prep: Upstream of animepipe (not hard-coupled to the engine), creators can model 3D character bases (for example in Character Creator 4) and refine them in their chosen video provider (Kling.ai as primary, Grok Imagine as secondary) into locked 2D character sheets, alongside dedicated 360° background sheets, key prop sheets, and cleaned audio stems before compiling them into an AssetPack.
Cross-Format & Music-Video Reuse: Episodes, stills, character sheets, and music videos draw from the same unified AssetPack pool so approved elements move cleanly between formats. v1 adds 3-shape mouth flaps for lip-sync, and v2+ adds beat-locked music-video assembly without separate agent loops.
The production pipeline and Fan Agent tools are open source.
