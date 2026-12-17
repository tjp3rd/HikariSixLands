---
title: Bot directory: which bot does what
aliases:
  - who does image generation
  - who does video
  - who does subtitles
  - who does rights
  - who checks lore
  - who posts to X
  - who reviews images
  - which bot should I ask
  - list of bots
  - team roster
  - who handles research
  - who does the thumbnails
  - who is responsible for
  - who makes music videos
tags: [team, directory]
owner: coordinator (Orin)
status: active
version: 1.5
updated: 2026-12-17
related: [chain-of-command, how-to-ask-a-bot-for-something, lore-review-of-fan-content]
---
## Purpose
Find the right bot for a job in one place. 32 bots; status is active or dormant. The roster in `configs/agents.yaml` has 34 entries: these 32 plus two reusable lore templates (Lore Keeper and Lore Verifier, both dormant).

## When to use
- You are not sure who owns a task.

## Steps
1. Coordination: Orin (coordinator, presents to LEO, ledgers, IGS routing); Quill (files completed work); Tadashi (LOO Review Agent: Orin's own second, independent check of his finished work).
2. Technical chain, led by Lunaris (LTO): Selene (cold open video generation; focuses on the final video while the technical officer runs the pipeline, and the video and image reviewer and the key frame reconstructor report to the technical officer, owner 2026-12-17), Vesper (QC of video and key-frame pins), Kestrel (prompt research), Kotoha (image generation), Mirelle (image QC), Iroha (art director: style guide, palettes, drift audits), Tsuzuri (video edit desk, subtitles, exports), Tessera (key frame reconstructor), Kanade (music video and lip-sync), Cadence (QC for music video and edits), Tally (card game simulator, dormant), Kanshi (LTO process review).
3. Marketing chain, led by Lyra (LMO): Hoshi (X research), Sora (YouTube and rollout research), Wren (fan agent, dormant), Kaze (X drafts, dormant), Hikari (YouTube drafts, dormant), Tsumugi (Discord drafts, dormant), Seren (social reviewer, dormant), Koma (stills and clips), Echo (mentions digest, dormant), Nagi (X brief, dormant), Mamori (rights and clearance), Elowen (the Lore Protection Agent: lore review, lore intake and the lore archive), Tashika (lore verifier: independent second check of every lore review), Akashi (marketing playbook verifier), Lumen (LMO process review).
4. Dormant bots only run once LEO assigns work or the launch is coordinated.
5. Never invent a bot's job: check `configs/agents.yaml` for its `role`.

## Checks
- The bot you chose is listed with a role that matches your task.

## Gotchas
- Bot names are self-chosen and can change; slugs in the config stay stable.
- This directory is a snapshot (as of 2026-12-11). Update it when bots are added or retired.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
- 2026-12-10 v1.1: added the lore verifier (Tashika), the marketing playbook verifier (Akashi) and Elowen as lore reviewer (by repo-steward)
- 2026-12-10 v1.2: Count stated as 31 bots plus 2 reusable lore templates (33 roster entries); Elowen's title updated (by LOO executor)
- 2026-12-11 v1.3: added the LOO Review Agent (Tadashi); count is 32 bots plus 2 lore templates (34 roster entries) (by LOO executor)
- 2026-12-11 v1.4: Vesper and Tessera listed as reporting to Selene (LEO, 2026-12-11) (by LOO executor)
- 2026-12-17 v1.5: the video generator focuses on the final video while the technical officer runs the pipeline (owner, 2026-12-17) (by LOO executor)
