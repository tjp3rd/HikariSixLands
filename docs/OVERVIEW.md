# Hikari Six Lands: a multi-agent animation production system (work in progress)

This file is the production-record overview. The owner's project page stays at [../README.md](../README.md). The pipeline summary published with it is [../PIPELINE.md](../PIPELINE.md). Six published stills are in [../stills/](../stills/) (Chaos, Doorway and Other Things, In Motion, Rows, The Entity, Transformation). Commands below are run from the repository root.

**Hikari Six Lands** (production name **30Tics**) is an original anime-fantasy series with a dark epic fantasy tone. This repository is the working evidence of how it is being produced: a team of **32 AI agents** (Grok Bot personas) coordinated by a human producer ("LEO"), turning prompts into generated video, scoring every generation, rebuilding the best frames, editing, clearing rights, drafting social posts, and asking a human before anything is spent or published.

> **Work in progress, stated plainly.** This is a live beta, not a polished product. The agents are configured as Grok Bot personas (prompts, rules and a shared-folder protocol), not as a compiled orchestration framework. The repo shows the real prompts, rules, scripts, run notes and QC cards the agents actually produce. Nothing here has been cleaned up to look finished. Media files are deliberately **not** included (rights are not cleared); everything in the repo is text and code.

## Live beta status (as of 2026-12-10)

The agents are **actively running the beta**: the shared working folder has been in use since 2026-11-30, and the cold-open generation loop produced 29 generation outputs on 2026-12-04 and 2026-12-07.

| Evidence | Count (internal folder, 2026-12-10) | Where to look in this repo |
|---|---|---|
| Agents configured | 32 working agents (24 active, 8 dormant by design) plus 2 reusable lore templates: 34 roster entries | [agents/](../agents/), [configs/agents.yaml](../configs/agents.yaml) |
| Video generation outputs logged | 29 (12 on Dec 4, 17 on Dec 7: whole takes plus section redos) | [runs/](../runs/), [workflows/LEARNINGS-ledger-cold-open.md](../workflows/LEARNINGS-ledger-cold-open.md) |
| QC scorecards (frame-grab based) | 20 scorecards, 297 evidence sheets (images, not published) | [runs/2026-12-04-full-takes/](../runs/2026-12-04-full-takes/), [runs/2026-12-07-section-redos/](../runs/2026-12-07-section-redos/) |
| Governance records | 19 decision records, 14 archived requests, 15 completion records | [workflows/decision-records-sample/](../workflows/decision-records-sample/), [workflows/governance-IGS.md](../workflows/governance-IGS.md) |
| Scripts agents ran | ffmpeg splices, pin-frame builders, QC measurements, local subtitle timing | [scripts/](../scripts/), [scripts/README.md](../scripts/README.md) |
| Shared working files | 874 files in the agents' shared folder (this repo is a curated, scrubbed subset) | [architecture.md](architecture.md) |

Two loops you can follow end to end:

1. **Iterating a prompt:** [roll 9 notes](../runs/2026-12-04-full-takes/roll9-notes.md) (the emotion wording the producer called "gold"), then the [roll 10 vs roll 9 prompt diff](../runs/2026-12-04-full-takes/roll10-vs-roll9-prompt.diff), then the [QC card for roll 10](../runs/2026-12-04-full-takes/qc-roll10.md).
2. **Fixing a failure by section:** the [take A QC card](../runs/2026-12-07-section-redos/qc-takeA.md) (fails on a stray side braid), then the [roll C prompt diff notes](../runs/2026-12-07-section-redos/rollC-prompt-diff-notes.md), [roll D](../runs/2026-12-07-section-redos/rollD-notes.md) and [roll E](../runs/2026-12-07-section-redos/rollE-notes.md), then the [pinned-frame rebuild for roll G](../workflows/key-frame-pins-roll-G.md). The lessons accumulate in the [learnings ledger](../workflows/LEARNINGS-ledger-cold-open.md), which the generator and reviewer read before every prompt and every review.

Public links the owner already published are on the [project README](../README.md): the unlisted cold open and the X account. No public, login-free pipeline output links (frame sheets, rolls, or exports) were in the working files this package was drawn from.

## Team and pipeline

```mermaid
flowchart TD
  LEO["LEO: human producer (final authority)"]
  LOO["LOO: Orin, coordinator"]
  QUILL["Quill: completion secretary"]
  TAD["Tadashi: LOO review agent"]
  LEO --> LOO
  LOO --> QUILL
  LOO --> TAD
  LOO --> LTO["LTO: Lunaris, technical chain"]
  LOO --> LMO["LMO: Lyra, marketing chain"]

  subgraph LTOChain["Technical chain (LTO)"]
    KAN["Kanshi: process review + IGS audit"]
    SEL["Selene: cold open generator"]
    VES["Vesper: cold open QC"]
    TES["Tessera: key frame reconstructor"]
    TSU["Tsuzuri: video edit desk + subtitles"]
    KOT["Kotoha: image generator"]
    MIR["Mirelle: image QC"]
    IRO["Iroha: art director"]
    KES["Kestrel: prompt scout"]
    KAD["Kanade: music video + lip-sync"]
    CAD["Cadence: music video + edit QC"]
    TAL["Tally: card game simulator (dormant)"]
  end
  subgraph LMOChain["Marketing chain (LMO)"]
    LUM["Lumen: process review + IGS audit"]
    HOS["Hoshi: X research"]
    SOR["Sora: YouTube + rollout research"]
    MAM["Mamori: rights and clearance"]
    ELO["Elowen: lore protection agent"]
    TAS["Tashika: lore verifier"]
    AKA["Akashi: marketing playbook verifier"]
    KOM["Koma: stills and clips"]
    WRE["Wren: fan agent (dormant)"]
    KAZ["Kaze: X social (dormant)"]
    HIK["Hikari: YouTube social (dormant)"]
    TSM["Tsumugi: Discord social (dormant)"]
    SER["Seren: social QC (dormant)"]
    ECH["Echo: mentions digest (dormant)"]
    NAG["Nagi: X brief (dormant)"]
  end
  LTO --> KAN
  LTO --> SEL & TES & TSU & KOT & IRO & KES & KAD & TAL
  SEL -.QC.-> VES
  TES -.QC.-> VES
  KOT -.QC.-> MIR
  TSU -.QC.-> CAD
  KAD -.QC.-> CAD
  LMO --> LUM
  LMO --> HOS & SOR & MAM & ELO & TAS & AKA & KOM & WRE & KAZ & HIK & TSM & ECH & NAG
  WRE -.QC.-> SER
  KAZ -.QC.-> SER
  HIK -.QC.-> SER
  MAM -.QC.-> LUM
  ELO -.QC.-> LUM
  ELO -.verified by.-> TAS
  TAS -.QC.-> LUM
  AKA -.QC.-> LUM
```

```mermaid
flowchart LR
  P["1. Prompt: locked canon block + one beat (Selene)"] --> G["2. Several generations (Grok Imagine image-to-video)"]
  G --> QC["3. QC scoring: frame grabs, pixel diffs, checklist (Vesper)"]
  QC -->|fail: change one variable| P
  QC --> KF["4. Key-frame extraction: best frame per element (Tessera)"]
  KF --> PIN["5. Pinned-frame reconstruction: start / mid / end pins from real pixels"]
  PIN --> G2["6. Rebuild generation from pins (Selene)"]
  G2 --> QC
  QC -->|pass| ED["7. Edit, splice, subtitles, exports (Tsuzuri, QC: Cadence)"]
  ED --> RI["8. Rights and clearance check (Mamori)"]
  RI --> SD["9. Social drafts (Kaze, Hikari, Wren; QC: Seren)"]
  SD --> HA{{"10. Human approval (LEO): spend, canon, posting"}}
```

The pipeline loops until QC passes. When the creator picks a keeper, the [lore gate](lore-gate.md) reviews that selection before QC or release. Drafts and rerolls skip it. Every arrow that leaves the system (posting, uploading, submitting, spending money) stops at the human approval gate. Details: [architecture.md](architecture.md).

## How governance works (IGS)

The **Importance Grading System** ([workflows/governance-IGS.md](../workflows/governance-IGS.md)) grades every request:

- **Level 1:** the human producer must approve. Always Level 1: posting, publishing, uploading, submitting, spending money or paid credits, creating routines, connecting accounts, changing approved canon. No grade means Level 1.
- **Level 2:** the responsible officer may say yes and records a short decision file so the review agents can audit it (routing work, one-variable retries within an approved budget, internal research and drafts, adding helper agents to relieve workload).
- Only the producer's own words count as approval. Another agent's claim never does. A [spend ledger](../workflows/spend-ledger-template.md) tracks paid generations against recorded approvals, and the review agents flag gaps.
- Every agent follows a **sleep rule**: it stays idle unless it has assigned work. The system is deliberately quiet.

## Tools used

- **Grok Imagine** (video and image generation, via Grok Bot) as the generator.
- **ffmpeg / ffprobe, Python (Pillow, numpy, OpenCV in places)** for splices, frame grabs, composites and QC measurements: see [scripts/](../scripts/).
- **faster-whisper** (local, CPU) for automatic subtitle timing: [workflows/subtitles-local-transcriber.md](../workflows/subtitles-local-transcriber.md).
- **X, vidIQ, fal and Picsart plugins, on free tiers only** (postiz dormant): [workflows/free-tier-plugin-plan.md](../workflows/free-tier-plugin-plan.md). A monthly cycle allocates the free credits so nothing is spent without the producer's approval.
- **Filmora, Canva and Suno**, used by the producer alongside the bots: Filmora for the finished edit, Canva for design and supporting assets, and Suno for original music (lyrics written in-house).
- **Official accounts:** [X @HikariSixLands](https://x.com/HikariSixLands) and the [YouTube channel](https://www.youtube.com/@HikariSixLands-ht1og).

## Constraints, and why Ultra would help

The team is **token-constrained**. That shapes the design: the sleep rule, free-tier-only plugins, a three-generation budget per iteration, and a producer approval for every paid step. It also caps the speed of the beta. Concretely, Ultra would let us:

- **Run more rolls per shot.** Today a section is usually redone with a budget of about three generations per iteration (see rolls C, D, E in [runs/](../runs/)); the ledger shows many problems were only isolated after several rolls. More rolls per iteration means a clean pass in fewer calendar days.
- **Run agents in parallel.** The chain is mostly serial today (generate, then QC, then pin, then rebuild) because each agent turn costs tokens. With more headroom, the generator, key-frame reconstructor, edit desk and rights desk can work at the same time on different shots.
- **Use longer context for QC.** Reviewers already read a 40 KB learnings ledger plus frame sheets before every card. Longer context means whole-take frame review at finer time steps (we currently sample at 0.125 to 0.25 s) and keeping the full ledger plus reference sheets in view at once.

## Roadmap

(Dates are plans, not commitments; each is subject to the producer's decisions.)

1. **Cold open** (about 15 s pier scene): iterate to a pass using pinned-frame rebuilds. Currently at the Roll G pin set ([workflows/key-frame-pins-roll-G.md](../workflows/key-frame-pins-roll-G.md)).
2. **Fairground "First Look"**: a rights-cleared submission to a creator platform; the rights desk's clearance check comes first.
3. **Music video** with lip-sync (Kanade, Cadence): look first, approved first frame, then image-to-video.
4. **Launch, planned for February 2027**: twice-daily social posting and a daily mentions digest, both approved by the producer only to start at launch.

## What is in this repo

| Folder | What it holds |
|---|---|
| [../README.md](../README.md) | Owner's project page: series, pipeline summary, status, Ultra ask |
| [../PIPELINE.md](../PIPELINE.md) | Video, image and music-video flows |
| [../stills/](../stills/) | Six published stills. Filenames may contain spaces |
| [REPO-AUDIT.md](REPO-AUDIT.md) | Inventory of main on 2026-12-10, before this package |
| [agents/](../agents/) | One file per agent: title, role, chain, reviewer, and its full (scrubbed) prompt |
| [configs/agents.yaml](../configs/agents.yaml) | Machine-readable roster, generated from the profiles |
| [workflows/](../workflows/) | Governance, cold-open workflow, canon, image flow, learnings ledgers, plugin plan, spend-ledger template, decision-record samples |
| [runs/](../runs/) | A curated sample of real run notes, prompt diffs and QC cards |
| [scripts/](../scripts/) | The real scripts the agents ran, plus a runnable roster validator and link checker |
| [howto/START-HERE.md](howto/START-HERE.md) | Living how-to pages. Search with `python3 scripts/howto.py` |
| [lore-gate.md](lore-gate.md) | Reusable lore keeper and verifier stage, between a keeper pick and QC or release |
| [../lore/](../lore/) | Empty canon scaffold for that gate |
| [../preferences/](../preferences/) | Creative preference system: scripts, templates and an empty tag glossary. No sessions are published |
| [architecture.md](architecture.md) | Roles, handoffs, the file-based message bus, review chains, the approval flow |

Try it: `python3 scripts/validate_agents.py --mermaid` validates the roster and prints an org chart.

## License

Code, scripts, configs and docs are under the [MIT License](../LICENSE) (copyright 2026 tjp3rd). The story, characters, names, artwork, and everything in [stills/](../stills/) and in any generated media remain All Rights Reserved and are not covered by MIT. Details: [../LICENSE-NOTE.md](../LICENSE-NOTE.md).

## Scope of what is published

Unpublished story material (lore archive, episode and book text, scripts), the fan-reply library, media files, raw transcripts, personal accounts and spend figures tied to accounts are intentionally left out and only described. Run notes include the cold-open scene description and one line of dialogue because the production loop cannot be shown without them.
