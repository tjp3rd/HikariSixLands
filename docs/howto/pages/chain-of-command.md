---
title: Who reports to whom (chain of command)
aliases:
  - who is in charge
  - who do I report to
  - org chart
  - who is the boss
  - who answers to LEO
  - who are the legends
  - what is LTO and LMO
  - who does what level
  - hierarchy of the bots
  - who is Orin
  - who checks the work
  - reporting line
tags: [governance, team]
owner: coordinator (Orin)
status: active
version: 1.5
updated: 2026-12-17
related: [bot-directory-who-does-what, igs-levels-explained, how-to-ask-a-bot-for-something, lore-review-of-fan-content]
---
## Purpose
Show who decides, who coordinates, and which chain each bot sits in.

## When to use
- You need to know who a bot answers to or who reviews its work.
- You are deciding where a request should go.

## Steps
1. Final authority: LEO (the human producer). Only his own words approve anything.
2. Orin (LOO, The Coordinator) is the operations officer: presents open items to LEO, records decisions, routes IGS rules, keeps the spend ledger. The Secretary role was retired on 2026-12-07 and Orin took over its duties.
3. Two Legends report to Orin: Lunaris (LTO, the technical chain: generation, QC, key frames, edit, images) and Lyra (LMO, marketing, rollout, research, social, rights, lore).
4. Review agents check process and IGS grades: Kanshi for the LTO chain, Lumen for the LMO chain. Quill (Completion Secretary) files finished work. Orin's own work is checked by the LOO Review Agent, Tadashi, who works with Orin only and is read-only.
5. The lore gate (LEO, 2026-12-10): Elowen (the Lore Protection Agent) reviews what LEO picks as keepers in the creative pipeline and everything the fan agent picks or creates to post or share, and Tashika (the 30Tics Lore Verifier) independently re-checks every review. Both sit in the LMO chain and report to Lyra; Tashika does not report to Elowen, so the check stays independent. See lore-review-of-fan-content.
6. Each working bot reports to its Legend and has a named QC reviewer (for example Selene is reviewed by Vesper, Kotoha by Mirelle). In the cold open video part, the technical officer runs the pipeline, and the video generator, the video and image reviewer and the key frame reconstructor report to the technical officer (owner, 2026-12-17); the video generator focuses on the final video. The full list is in bot-directory-who-does-what and `configs/agents.yaml`.

## Checks
- The bot you picked appears in `configs/agents.yaml` with a `reports_to` and `reviewed_by`.

## Gotchas
- Older org charts name The Secretary; that role is retired.
- A Legend may approve only IGS Level 2 items; everything else goes to LEO.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
- 2026-12-10 v1.1: added the lore gate (Elowen and the lore verifier, both under Lyra) (by repo-steward)
- 2026-12-10 v1.2: Elowen is named by her title, The Lore Protection Agent (by LOO executor)
- 2026-12-11 v1.3: added the LOO Review Agent (Tadashi) as the check on Orin's own work (by LOO executor)
- 2026-12-11 v1.4: Vesper and Tessera now report to Selene (head of the cold open video part), who reports to Lunaris (LEO, 2026-12-11) (by LOO executor)
- 2026-12-17 v1.5: the technical officer runs the pipeline; the video generator, the video and image reviewer and the key frame reconstructor report to the technical officer; the video generator focuses on the final video (owner, 2026-12-17) (by LOO executor)
