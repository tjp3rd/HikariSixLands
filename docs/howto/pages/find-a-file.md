---
title: Find a file in the project folder
aliases:
  - where is the file
  - where is the ledger
  - where are the reports
  - where do I find the prompt
  - what is in each folder
  - folder map
  - locate a document
  - find the QC card
  - where are the run notes
  - where are decisions stored
  - project folder layout
tags: [files, convention]
owner: coordinator (Orin)
status: active
version: 1.0
updated: 2026-12-10
related: [save-bot-outputs, search-the-howto-library]
---

## Purpose
Know which folder holds which kind of file.

## When to use
- You need a report, prompt, ledger, decision or asset.

## Steps
1. Approvals and decisions: `Legends/` (requests, authorizations, blockers, decisions, archive, assets) and `Legends/IGS.md`.
2. Approved canon prompts: `coordinator/`. Technical officer work: `lto/`. Marketing: `lmo/`.
3. Video: run notes and prompts in `generator-runs/`, QC cards in `reviewer-reports/`, pins in `key-frame-reconstructor/`, edits and subtitles in `video-edit/`, cold open workflow in `cold-open-workflow/`.
4. Images: `image-team/` (learnings), `art-director/`, `stills-clips/`.
5. Social: `social-content/` (drafts, review-queue, reviewed, approved, clips, captions, reply-library, brand-voice, published-log).
6. Research: `x-research/`, `youtube-rollout-research/`, `prompt-scout/`. Rights: `rights/`. Lore: `lore/`. Completed items: `completed/`.
7. Money and ledgers: `LOO/` (spend ledger, plans, audits). Taste profile: `preferences/`.
8. Still lost? Run `python3 scripts/howto.py search "<what you want>"` or `ls` the project folder.

## Checks
- You opened the file and noted its path.

## Gotchas
- `bot-army/README.md` lags behind the real folders; trust `ls`.
- Media files sit next to notes in some folders; do not move or rename originals.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
