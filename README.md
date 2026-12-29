30Tics — Hikari Six Lands
This repository contains free, open-source tools that help solo creators and small studios run an animation production workflow on their own computers with the AI tools they choose. It also includes tools for drafting social posts and for preparing and checking digital collectibles on Solana's test network.

These tools come from the production of Hikari Six Lands, an independent Epic Dark Fantasy animation series.
Watch the cold open (Unlisted): [youtu.be/Ee5_rM8Ua24](https://youtu.be/Ee5_rM8Ua24)
X: [@HikariSixLands](https://x.com/HikariSixLands)

Solana Tooling
The Solana tools are offline and work only with Solana Devnet, the public test network; nothing here runs on Solana mainnet. They prepare draft collectibles, which are ready for a person to create on the network only after four approval gates are recorded. Nothing in this repository creates a collectible on the network. A separate read-only connector checks recorded proof bundles offline. See Solana details [blocked].

Three test collectibles, named "Example Studio Collectible #1" to "#3", were created on Solana Devnet on 2026-12-24 with Metaplex Core: [Collectible 1](https://explorer.solana.com/tx/5rHpXgsPb55rBUdBC3nfV2dBm6EgzNEppQYv2gpFkFkXL7MgNfkqGkaUw4T4SvJ6yPDNekQ7r6cGYuRWgnvcPNRh?cluster=devnet), [Collectible 2](https://explorer.solana.com/tx/2EQVYvmbX8D2PkZ2TGGPNP6D6VQjb8pWc473PocTa5DXAwdk7uKQvvCAzuxtGh8sL3HWNPAg9qbKJ3eiGfcZuvM6?cluster=devnet), [Collectible 3](https://explorer.solana.com/tx/3oQQZH5BxrXWcnu9FqW51C9jCpebu1w7nFvgawApE3ihfainU6vRkCDq8AUPuj7N23Uqgx4UtmrEjeoec9fRr3QV?cluster=devnet). These are test-network proofs only; their metadata links are example.com placeholders, not finished artwork or metadata.

Open-Source Tools in This Repository
Mermaid
The open-source engine and its test fixtures are synthetic and non-canon; no series lore or character details ship with the engine. Both the production pipeline and the Fan Agent tools are open source. See License.

Quick Start
Requires Python 3.11 or newer and FFmpeg (ffmpeg and ffprobe) with libx264. Downloading the repository and installing dependencies uses the network.

Follow the Quick Start guide [blocked] to install the tools, generate the sample files, and render a three-shot sample.
The same guide also covers the Fan Agent toolkit and the tests. For a fuller walkthrough, see the quickstart v0 tutorial [blocked].
What This Is
30Tics is a human-led production of an original Epic Dark Fantasy animation series, building a clean-slate, headless, deterministic animation pipeline (animepipe) so a solo creator can ship high-consistency cinematic episodes without vendor lock-in. The cold open is the foundational showcase—designed with its own natural stopping place for the current version (when the next scene is added, the title credits will be shortened by roughly a minute so the music can fade directly into the following sequence).

Production Pipeline — Clean-Slate animepipe
animepipe is a headless Python system whose interface is whichever language model the creator uses. Its goal is an episode of up to 30 minutes, ready to ship in 2 weeks. In the code, the default primary provider is Kling.ai, with Grok Imagine as the secondary comparator; see providers in the code [blocked] and the provider matrix [blocked].

For the v0 features, the 12 canonical terms, planned releases, and the status of each part, see PIPELINE.md [blocked]. That document also gives simulated performance results [blocked].

Lore Protection
Once a Keeper is selected, the Lore Protection Agent checks it against canon for contradictions, accidental new lore, or early reveals. An independent Verifier double-checks before anything is released.

Fan Agent Toolkit
The Fan Agent toolkit [blocked] is a local, $0, pure-Python pipeline that turns media drops, including Keepers from animepipe, into draft social posts. It never posts on its own. Every draft must pass four gates (lore, rights, spend, and posting plus owner approval) before it can be approved. Its read-only Demo Kiosk for humans and bots, and its landing page, run only on localhost; the landing page is not publicly hosted.

How Grok Is Used
Kling.ai (primary) — HeroFrame and motion generation, character consistency (face, expression, lighting, jewelry, emotion), 2D cinematic prompting, multi-reference sequencing, and sound effects. Kling.ai is the default primary SkinProvider in the pipeline.
Upstream of animepipe, characters are first modeled in Character Creator 4 (3D), then refined in the chosen video provider to create locked 2D character sheets.
Character sheets are used for every main character to lock face, hair, outfit, and proportions.
A dedicated 360° background sheet is created for scene environments so the provider maintains spatial consistency and does not invent mismatched elements.
Important props and items also receive sheets when consistency is difficult.
Grok Imagine (secondary) — Available as the secondary comparator and fallback provider (grok-imagine-image-2.0 + grok-imagine-video-1.5). Used for character consistency work, 2D cinematic prompting, multi-reference sequencing, and sound effects when preferred.
Audio cleanup — Grok is used to clean clicks, pops, and other audio artifacts, and to generate select sound effects.
Grok as Editor — Multi-year iterative critique of the first five episodes; used to identify and resolve structural, character, and emotional issues until the writing reached the required level.
Grok Build Agents — Coordinate the clean-slate animepipe pipeline (deterministic code-compiled prompts, ShotContract validation, routing, PostRecipe, and Keeper handoff), run the Lore Protection Agent and independent Verifier canon gates, and run a codebase-gardening/auditor agent to harden repository code.
Python automation — Core deterministic animepipe engine, DAG caching, schema gates, and post-processing.
Critique loops — Ongoing visual, pacing, and consistency refinement.
Supporting tools — Filmora for final video editing, Audacity for audio editing, Canva for design and supporting assets, Suno for original music (lyrics written in-house), Fantasy+ for additional music and sound effects, Fish.audio for voice-overs, and Dipsec (Fiverr) for specific sound effects.
Other video providers — Seedance, Runway, and other company plugins/adapters are also available and can be used as needed.
In the pipeline code, Kling.ai is the default primary SkinProvider, Grok Imagine is the secondary comparator, and additional adapters (Seedance, Runway, and others) can be plugged in. See Providers in the code.

Development Story
The first five episodes were written and rewritten over approximately five years while the writing craft was being developed to the level required for the series. Grok use began around December 2024. Grok was used as a primary editorial collaborator with explicit parameters for the target quality of the work.

By early 2026 the writing had reached the intended standard: rich, lived-in lore and characters designed to be cared about or actively opposed. Attention then shifted to animation. Advances in video generation tools made high-quality cinematic generation viable for a solo production. The cold open has been completed to the current state through continuous generation, critique, and refinement. The remaining work is the blindfold removal scene, which is now the live beta target for animepipe v0 after the synthetic vertical slice passed automated tests (425/425) and codebase review.

Three to four years earlier, while testing story themes for proof of concept, the HikariSixLands YouTube channel reached 90 subscribers. Posting paused once the refinement and animation work began; a relaunch is planned after the cold open and Episode 1 are ready.

Why This Is a Grok for Builders Showcase
animepipe is a clean-slate, open-source, headless pipeline built on Grok Build with support for multiple video providers (Kling.ai as primary, Grok Imagine as secondary). It demonstrates zero vendor lock-in, deterministic schemas, model-agnostic adapters, content-addressed caching, and a lore-free engine that can be reused for any style. The v0 vertical slice proves the full path from ShotContract to Keeper at $0 on synthetic fixtures before any studio-scale features or series scenes are added.

Grok for Builders support directly accelerates:

Completion of the final cold open scene and full Episode 1
Iteration speed on the animepipe production pipeline
Scaling of the Fan Agent and supporting ecosystem tools (which also serve as the live beta for the real-world Hikari app)
Broader use of Grok Build and related capabilities across the series
Gameplay simulations and refinement of the fully designed card game until it reaches the intended level of intensity and joy
The cold open is the proof of concept. The animepipe pipeline and Fan Agent are the systems being built to make the rest of the series sustainable.

MVP portions of the builds are planned to launch alongside the cold open. The Fan Agent will create GIFs and share cleared stills, music, techniques, and approved showcase prompts to socials and other fans in real time as subsequent scenes are produced and completed—with every drop passing the Lore Protection Agent and its independent Verifier first.

Current Status
First 5 episodes: written.
Episode 1 cold open: fully assembled (editing, music, sound design, and voice-over complete); the blindfold removal scene is the final piece requiring a video and voice-over update. The original v0 synthetic vertical slice passed automated tests (425/425) and codebase review, and animepipe v0 is now live in beta testing on that scene.
Tests: the latest full animepipe suite count recorded in a pull request is 8,504 passed ([PR #19](https://github.com/tjp3rd/HikariSixLands/pull/19), merged 2026-12-26). The latest full Fan Agent count recorded is 2,114 passed ([PR #17](https://github.com/tjp3rd/HikariSixLands/pull/17) and [PR #18](https://github.com/tjp3rd/HikariSixLands/pull/18), 2026-12-24). Both CI checks (animepipe and verify) passed on commit [6bdbccc](https://github.com/tjp3rd/HikariSixLands/commit/6bdbccc46ec327268ac154e0c1bae610117ade78) ([animepipe CI run](https://github.com/tjp3rd/HikariSixLands/actions/runs/52142538166), 2026-12-27).
Next: Complete live beta testing on the blindfold removal scene with animepipe v0, then move into v1 studio-quality features and expand the surrounding ecosystem tools.
Prior-Run Reference Prompts
See the prior-run reference prompts [blocked], which will be updated once the new animepipe build generates new ones.

Studio Plans
Studio plans [blocked]: longer-term ideas for the studio and its community.

License
Code, scripts, configs, and docs in this repository are under the MIT License [blocked]. The story, characters, names, artwork, stills, and generated media remain All Rights Reserved and are not covered by the MIT License. See LICENSE-NOTE.md [blocked].
