# Architecture

This document explains how the Hikari Six Lands production team is organised, how work moves between agents, and where humans stay in the loop. It is written to be honest about what is code and what is configuration.

The owner's project page is [../README.md](../README.md). The pipeline summary published with it is [../PIPELINE.md](../PIPELINE.md). Six stills already in the repository are in [../stills/](../stills/). This document does not replace those files.

## 1. What an "agent" is here

Each agent is a **Grok Bot persona**: a named assistant with a system prompt (its profile description), tools provided by the platform (video and image generation, web search, plugins) and access to a shared Linux box. There is no custom orchestration runtime. The "orchestration code" is:

1. **The prompts** in [agents/](../agents/): role, chain of command, job steps, rules, and hand-off instructions.
2. **A file-based message bus**: agents read and write Markdown files in one shared folder tree (called "Bot Army" internally, shown as `bot-army/` in this repo), with strict naming and header conventions.
3. **Scripts** in [scripts/](../scripts/) that agents write and run on the box: ffmpeg splices, frame-pin builders, QC measurements, local transcription.
4. **A human in the loop**: the producer (LEO) approves spend, canon changes and anything that leaves the system.

This keeps the system inspectable: every decision, prompt, roll, score and approval is a text file.

## 2. Roles and chains

[configs/agents.yaml](../configs/agents.yaml) is the machine-readable roster (name, role, chain, reporter, reviewer, plugins, status).

| Layer | Agents | Job |
|---|---|---|
| Authority | LEO (human) | Final say on spend, canon and publishing |
| Coordination | Orin (LOO), Quill, plus review agent Tadashi | Orin presents open items to the producer, records decisions in the producer's exact words, routes IGS rule changes, keeps the spend ledger. Quill files completed work into `completed/<type>/`. Tadashi is Orin's own second, independent check, read-only |
| Technical chain (LTO, Lunaris) | Selene (focuses on the final video; the technical officer runs the pipeline, and the video and image reviewer and the key frame reconstructor report to the technical officer since owner, 2026-12-17), Vesper, Tessera, Tsuzuri, Kotoha, Mirelle, Iroha, Kestrel, Kanade, Cadence, Tally, plus review agent Kanshi | Generation, QC, key frames, edit, images, music video |
| Marketing chain (LMO, Lyra) | Hoshi, Sora, Mamori, Elowen, Koma, Wren, Kaze, Hikari, Tsumugi, Seren, Echo, Nagi, plus review agent Lumen | Research, rights, lore, stills, social drafts |

Design rules that came from the producer, visible in the prompts:

- **Separation of making and checking.** Every maker has a named QC reviewer (see the reviewer column in `agents.yaml`). Reviewers never generate; generators never score.
- **No agent is overworked.** When workload grows, a helper agent is added instead of overloading one (IGS Level 2). Example: the Music Video & Edit Reviewer was added so the cold-open reviewer is not reviewing four kinds of producer ([team efficiency audit](../workflows/team-efficiency-audit.md)).
- **Sleep rule.** Agents stay idle unless they have assigned work. This is also a token-economy rule.
- **Self-chosen names.** Each agent keeps its title and chooses its own personal name.

## 3. The file-based message bus

All coordination happens in the shared folder. Conventions:

- **`Legends/`** is the single official channel for anything that needs approval. Subfolders: `requests/`, `authorizations/`, `blockers/`, `decisions/`, `archive/`.
- Every file starts with a header: `IGS: Level 1 | Level 2`, `Officer`, `Type`, `Status`, `Needs`, dates, a one-line summary, then details with options and a recommended option.
- File names are `YYYY-MM-DD-<officer>-<short-topic>.md`.
- Officer work goes to the officer's own subfolder (`lto/`, `lmo/`, `lto-review/`, `lmo-review/`); generation output to `generator-runs/`; QC cards to `reviewer-reports/`; rights to `rights/`; completed items to `completed/<type>/`.
- When a decision is made: update Status, write a decision file in `decisions/` quoting the producer's exact words, move the original to `archive/`, and notify the completion secretary, who files a completion record.
- Agents never rely on chat messages for approvals that matter: **the file is the record**.

See [workflows/governance-IGS.md](../workflows/governance-IGS.md) and [workflows/roster-and-org-chart.md](../workflows/roster-and-org-chart.md).

## 4. The production pipeline and hand-offs

1. **Prompt** (Selene): a locked "canon block" is pasted verbatim into every prompt, plus a camera line and one beat. Positive phrasing only (the generator has no negative-prompt field). Rules for retries: change one variable at a time; after a third miss, change method rather than prose. See [workflows/cold-open-workflow.md](../workflows/cold-open-workflow.md) and [workflows/canon-v2-and-approved-prompts.md](../workflows/canon-v2-and-approved-prompts.md).
2. **Generation** (Selene): image-to-video from a still, in whole takes or section redos. Output and a run note go to `generator-runs/`.
3. **Lore gate** (when the creator picks a keeper, and before QC or release): the Lore Keeper reviews that selection and the Lore Verifier checks the review. Drafts, prompts and rerolls skip this stage. Fan-facing posts and shares go through it every time. See [lore-gate.md](lore-gate.md).
4. **QC scoring** (Vesper): a scorecard per generation from the agent's own ffmpeg frame grabs and pixel diffs, against a locked checklist; one priority failure and one next action. Examples: [runs/](../runs/).
5. **Key-frame extraction** (Tessera): pull the strongest frame per element from many takes.
6. **Pinned-frame reconstruction** (Tessera): build start/mid/end pins from real pixels (composite only the corrected zone onto a real frame). Scripts: [scripts/pins/](../scripts/pins/). Method note: [workflows/key-frame-pins-roll-G.md](../workflows/key-frame-pins-roll-G.md).
7. **Rebuild generation** (Selene) from the pins, then back to QC. This is the loop.
8. **Edit and subtitles** (Tsuzuri; QC Cadence): splices with crossfades, platform exports, automatic subtitles from a local transcriber. Scripts: [scripts/splice/](../scripts/splice/), [scripts/subtitles/](../scripts/subtitles/).
9. **Rights check** (Mamori; QC Lumen): a ledger and a clearance check per cut before any upload or submission. She is not a lawyer and marks assets cleared, not cleared or unknown.
10. **Social drafts** (Kaze, Hikari, Wren, Tsumugi; QC Seren): drafts only; the social team stays dormant until the launch is coordinated.
11. **Human approval** (LEO): spend, canon, posting.

The Director Bot method (set the look, approve the first frame, then image-to-video) is borrowed for the generators; see [workflows/director-bot-method.md](../workflows/director-bot-method.md).

## 5. Learning loop

Two ledgers make the system improve rather than repeat itself:

- [workflows/LEARNINGS-ledger-cold-open.md](../workflows/LEARNINGS-ledger-cold-open.md): what works and what fails, with evidence ranked (producer's words, then frame checks, then reviewer cards, then notes, then labelled hypotheses). The generator and reviewer read it **before** every prompt and every review, and append **after** every roll.
- [workflows/image-flow-learnings.md](../workflows/image-flow-learnings.md) for the image team, and [workflows/reviewer-notes-vesper.md](../workflows/reviewer-notes-vesper.md) for the reviewer's own method notes.

Prompt changes are recorded as diffs ([example](../runs/2026-12-04-full-takes/roll10-vs-roll9-prompt.diff), [notes](../runs/2026-12-07-section-redos/rollC-prompt-diff-notes.md)).

## 6. Approval flow and spend control

- **Level 1** items are filed in `Legends/`, presented to the producer by Orin, and only the producer's own words approve them.
- Paid generations are tracked in a [spend ledger](../workflows/spend-ledger-template.md) (structure only here). Review agents flag any generation without a recorded approval.
- Plugins run on **free tiers only**, allocated month to month ([plan](../workflows/free-tier-plugin-plan.md)). Buying credits or plans, starting trials, creating routines, posting, and connecting accounts stay Level 1.
- Review agents run a monthly process review and an IGS audit; misgraded items are filed as blockers.

## 7. What is not here (yet)

- No single runnable orchestrator: coordination is by prompts, files and a human. [scripts/validate_agents.py](../scripts/validate_agents.py) is the first small runnable piece (roster validation and org-chart rendering).
- Most scripts were written by agents during a run, for one shot; they are real but not packaged.
- Media, lore and unpublished scripts are intentionally excluded.
