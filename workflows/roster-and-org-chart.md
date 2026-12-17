<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Legends — Approval Channel for LEO & LOO

This folder is the single official channel for anything that needs LEO (the human producer) or LOO (The Coordinator - Orin) approval.

## Hierarchy
- **LEO** — the user. Final authority.
- **LOO** — The Coordinator - Orin (id orin). Operations officer; also a specialized technical analyst under the LTO.
- **LTO** — Legendary Technical Officer (id lunaris). Runs the cold open pipeline since owner, 2026-12-17. Oversees 30Tics Cold Open Generator (Selene, who focuses on the final video), the Cold Open Reviewer and the Key Frame Reconstructor (both report to the technical officer since owner, 2026-12-17; to Selene from 2026-12-11), 30Tics Prompt Scout.
- **LMO** — Legendary Marketing Officer (id lyra). Oversees 30Tics X Researcher, 30Tics YouTube & Rollout Researcher.
- **LOO, The Coordinator - Orin** (id orin) — presents open items to LEO, records and routes decisions, and implements IGS rules. This took over from The Secretary role, which LEO retired on 2026-12-07.
- **30Tics Image Generator - Kotoha** (id kotoha) and **30Tics Image Reviewer** (id mirelle) — the image team under the LTO. Kotoha works directly with Orin.
- **The Completion Secretary** (id quill) — files completed work into bot-army/completed/<type>/.
- **LTO Review Agent** / **LMO Review Agent** (ids kanshi / lumen) — process reviews and IGS double-check.
- **New bots approved by LEO on 2026-12-07 (; each keeps its title and picks its own name):**
  - **30Tics Art Director** — under the LTO (Lunaris). Style guide, hex palettes, prompt sheets, and consistency audits for palette and layout drift across images and videos. Supports Kotoha, Mirelle, Selene and Vesper; does not replace Mirelle's or Vesper's QC. Process checked by Kanshi.
  - **30Tics Video Edit Desk** — under the LTO. Trims, splices, platform exports, cut log, and automatic subtitles on every video variant. QC by Vesper.
  - **30Tics Stills & Clips Desk** — under the LMO (Lyra). Stills, GIFs, thumbnails and clips from finished footage at each platform's size, plus a look-and-size sheet, for Wren, Hikari, Kaze and Tsumugi. Seren reviews social-bound output. Never posts.
  - **30Tics Mentions Digest** — under the LMO. Digest of outside mentions of 30Tics. Dormant until the launch is coordinated; no routines.
  - **30Tics X Brief** — under the LMO. Brief of what is new on an X watch list fed by Hoshi and Wren. Dormant until the launch is coordinated; no routines.
- Future fan/social "legendary" bots follow the same rules.

## IGS — Importance Grading System (ACTIVE)
Every item starts with `IGS: Level 1` (LEO approves) or `IGS: Level 2` (Legend may approve). Ungraded = Level 1. Full rules: `Legends/IGS.md`.

## Rules
1. Any request, authorization, blocker, or askable need is written as a downloadable Markdown file here BEFORE moving forward on it.
2. Don't wait on direct messages for routine needs — this folder is the official channel.
3. File name: `YYYY-MM-DD-<officer>-<short-topic>.md` (e.g. `2026-11-30-LTO-approve-canon-v2.md`).
4. Put files in the right subfolder:
   - `requests/` — asks for resources, files, or a go-ahead
   - `authorizations/` — anything needing explicit LEO/LOO sign-off (spend, publishing, posting, canon changes)
   - `blockers/` — anything stopping work
   - `decisions/` — LEO/LOO answers (written by LEO/LOO)
   - `archive/` — resolved items, moved here once closed
5. Every file starts with this header:

```
IGS: Level 1 | Level 2
Officer: LTO | LMO | <bot>
Type: request | authorization | blocker
Status: OPEN | APPROVED | DENIED | RESOLVED
Needs: LEO | LOO | either
Date: YYYY-MM-DD
Opened: YYYY-MM-DD HH:MM ET
Completed: YYYY-MM-DD HH:MM ET (filled when done)
Summary: one line
Details: what, why, options, recommended option
```

6. When a decision is made, update Status, add a decision file in `decisions/`, then move the original to `archive/`.
7. Officer work output (not approvals) still goes to the officer's own Bot Army subfolder (`lto/`, `lmo/`, etc.).
8. When a task is completed, the owning Legend sets Completed and Status RESOLVED and notifies The Completion Secretary, which files a completion record in `bot-army/completed/<type>/`.

## Bot naming rule
_(set by LEO, 2026-12-04 1:52 AM ET)_
Every bot keeps its current title and chooses its own personal name, shown as "<title> - <name>" (for example "30Tics Fan Agent - Wren"). Each bot sets its own name with UpdateProfile. Any bot created later picks its name the same way when it is created, and whoever creates it includes this rule in its profile.

## Version description rule
_(set by LEO, 2026-12-04 2:52 AM ET; source: decisions/2026-12-04-DECISION-lmo-review-recs-6.1-6.5.md, item 6.3)_
LEO's words: "anytime you give me a v2 option also describe what it is". Whenever any bot offers LEO a v2 (or v3 and later) of a document, plan, or option, it also says in plain words what that version is and how it differs from the earlier one.

## Sleep rule
_(set by LEO, 2026-12-04 2:52 AM ET; source: decisions/2026-12-04-DECISION-lmo-review-recs-6.1-6.5.md, item 6.4)_
LEO's words: "all bots sleep unless they have something to do". Every bot stays idle unless it has assigned work, a request, or an approved routine to run. No self-started research passes, check-ins, or busywork.
Social team (LEO's 2:58 AM picks for 6.4): every reply is reviewed individually, with no batching. There are no practice runs for now, so the social team stays asleep until real clips exist.


## Restructure (set by LEO, 2026-12-07)
- The Secretary role is retired. Kotoha is promoted to 30Tics Image Generator, which follows the Cold Open Generator's rules but makes images. A new 30Tics Image Reviewer assists Kotoha. Both sit under the LTO (Lunaris), and Kotoha's work is discussed directly with LOO (Orin).
- LOO (Orin) now presents open Legends items to LEO and routes decisions and IGS rules.
- Reviewer flexibility rule: every reviewer bot's review process is updated from one new video or image to the next, based on what each creation needs. Those updates go through LOO, who passes them down the right chain.


## New bots approved by LEO (2026-12-07)
_(source: LEO  and  2026-12-07; details in LOO/2026-12-07-team-efficiency-audit.md)_

Under the LTO (Lunaris):
- **30Tics Art Director** (template, ) — style guide, palette, prompt sheets, drift audits.
- **30Tics Video Edit Desk** (template, ) — splices, automatic subtitles for every video variant, platform exports.
- **30Tics Key Frame Reconstructor**  — pipeline steps 3-4: best frames from several takes, pinned start/mid/end frames for Selene. QC: Vesper.
- **30Tics Music Video & Lip-Sync Generator**  — music video flow and the blindfold voice-over update; uses the Director Bot order (set the look, approve the first frame, then image-to-video).
- **30Tics Card Game Simulator**  — simulations to tune intensity and joy; asleep until LEO gives the rules.
- **30Tics Music Video & Edit Reviewer** (recommended in the VFA-14 audit, not yet approved) — QC for music videos, lip-sync, edits and subtitles, so Vesper stays on the cold open and key-frame pins.

Under the LMO (Lyra):
- **30Tics Stills & Clips Desk** (template, ) — stills, covers, GIFs and short clips from finished footage. QC: Seren.
- **30Tics Mentions Digest** and **30Tics X Brief** (templates, ) — dormant; they run only on the current schedule once the overall launch is coordinated.
- **30Tics Rights & Clearance Desk**  — rights ledger and clearance checks before uploads and submissions; Fairground score-ownership check before Dec 14-17. QC: Lumen.
- **30Tics The Lore Protection Agent**  — continuity across 5 episodes and 3 books; lore and museum archive; lore review and intake; feeds Wren and the generators. QC: Lumen.

Under LOO (Orin):
- **Spend Ledger** — a file, not a bot: bot-army/LOO/SPEND-LEDGER.md.
- **LOO Review Agent** (Tadashi, created 2026-12-11, LEO: "create a verifier bot that works with you only to verify your work to ensure that we are running clean with our processes") — verifies Orin's finished work and returns PASS, FIX or ASK-LEO; read-only; works with Orin only; asleep until Orin sends work.

### Created 2026-12-07 (Orin, under LEO's  approvals; every bot sleeps until it has work; each keeps its title and picks its own name)
| Bot | Agent id | Reports to | Reviewed by |
|---|---|---|---|
| 30Tics Art Director | iroha | LTO Lunaris | Kanshi (process) |
| 30Tics Video Edit Desk | tsuzuri | LTO | Music Video & Edit Reviewer |
| 30Tics Key Frame Reconstructor | tessera | technical officer (LTO chain, since 2026-12-17; Selene from 2026-12-11) | Vesper |
| 30Tics Music Video & Lip-Sync Generator | kanade | LTO | Music Video & Edit Reviewer |
| 30Tics Music Video & Edit Reviewer | cadence | LTO | Kanshi (process) |
| 30Tics Card Game Simulator | tally | LTO | Kanshi |
| 30Tics Stills & Clips Desk | koma | LMO Lyra | Seren (social-bound) |
| 30Tics Mentions Digest (dormant until launch) | echo | LMO | Seren |
| 30Tics X Brief (dormant until launch) | nagi | LMO | Seren |
| 30Tics Rights & Clearance Desk | mamori | LMO | Lumen |
| 30Tics The Lore Protection Agent (first created as the Lore Keeper) | elowen | LMO | Lumen |


---

# Original org chart (2026-11-30, with later additions)

# 30Tics Bot Hierarchy — updated 2026-11-30 (fan/social team added)

LEO (user) — final authority
├── The Secretary (kotoha) — communication hub: presents Legends items to LEO, files decisions, routes answers
└── LOO — The Coordinator - Orin (orin) — operations; reviews Legends folder; technical analyst on call for LTO
    ├── LTO — Legendary Technical Officer (lunaris)
    │   ├── 30Tics Cold Open Generator (selene) — focuses on the final video; the technical officer runs the pipeline (owner, 2026-12-17)
    │   ├── 30Tics Cold Open Reviewer (vesper)
    │   └── 30Tics Key Frame Reconstructor (tessera)
    │   └── 30Tics Prompt Scout (kestrel)
    └── LMO — Legendary Marketing Officer (lyra)
        ├── Research
        │   ├── 30Tics X Researcher (hoshi)
        │   └── 30Tics YouTube & Rollout Researcher (sora)
        └── Fan/Social (DORMANT until deployment)
            ├── 30Tics Fan Agent — entry bot (wren)
            ├── 30Tics X Social (kaze)
            ├── 30Tics YouTube Social (hikari)
            └── 30Tics Social Reviewer — QC gate (seren)

Flow: platform bots read → Fan Agent drafts replies → Social Reviewer PASS/FAIL → LEO sign-off → approved/ → LEO sends → published-log/
Clips cross over: LTO clears final clips into social-content/clips/.
Approval channel: bot-army/Legends/ ; shared content: bot-army/social-content/

## Additions — 2026-11-30 10:30 PM ET (LEO, )
- **The Completion Secretary**: `quill`. Files completed Legends work into `bot-army/completed/<type>/`, recording the Legend, Opened and Completed date/time, and IGS. Log in `completion-secretary/`.
- **LTO Review Agent**: `kanshi`, under the LTO. Process reviews (video focus) and IGS audit. Output goes to `lto-review/`. Monthly on the 1st at 10 AM ET.
- **LMO Review Agent**: `lumen`, under the LMO. Process reviews (marketing and short-form video) and IGS audit. Output goes to `lmo-review/`. Monthly on the 1st at 11 AM ET.
- **IGS active** for all Legends. Rules are in `Legends/IGS.md`.

## Standing rules for Legend review bots (LEO, 2026-11-30 10:39 PM ET)
These apply to the LTO Review Agent, the LMO Review Agent, and any future Legend review bot.
1. Each review bot keeps its review tree current, in `<lto|lmo>-review/review-tree.md`, and updates it whenever a bot is added under its Legend.
2. A Legend may add assistant bots under its review bot. Each assistant reports to the Review Agent, and the Review Agent reports to the Legend. Adding helper bots is IGS Level 2 (the Legend approves); see IGS.md.
3. Core rule: no bot is ever overworked. When a workload gets heavy, bring in a new helper bot instead of overloading an existing one. The request is filed as IGS Level 2.
