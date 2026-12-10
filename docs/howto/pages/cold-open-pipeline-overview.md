---
title: Cold open pipeline from start to finish
aliases:
  - how is the cold open made
  - video pipeline overview
  - from prompt to final clip
  - blindfold scene pipeline
  - video production steps
  - who does what in the video chain
  - big picture of video generation
  - production pipeline
  - how does a video get made
  - pipeline steps
tags: [cold-open, video, pipeline]
owner: technical officer (Lunaris)
status: active
version: 1.2
updated: 2026-12-10
related: [lore-review-of-fan-content, write-the-cold-open-prompt, cold-open-generate-review-loop, key-frame-pins, edit-desk-cuts-and-exports, director-bot-order]
---
## Purpose
Show the order of the video chain so you know which page to open next.

## When to use
- You are new to the video work or need the whole path in one place.

## Steps
1. Canon first: the approved canon v2 prompts and LEO's references set what must appear (see write-the-cold-open-prompt).
2. Research: Kestrel (Prompt Scout) distils prompts; it stays idle unless the reviewer names a miss not already on the fix-first list.
3. Frames before motion: Tessera builds start, mid and end pin frames from the strongest real frames (see key-frame-pins).
4. Generate: Selene runs image-to-video with the prompt pasted word for word, under LEO's spend approval (see cold-open-generate-review-loop and log-a-generation-in-spend-ledger).
5. Lore gate: when the creator picks a keeper, the Lore Keeper reviews it and the Lore Verifier checks that review, before QC or release. Drafts and rerolls skip it. See [the lore gate](../../lore-gate.md) and lore-review-of-fan-content.
6. Review: Vesper scores with frame grabs and pixel diffs and names one priority fail and one next action (see qc-video-reviewer-routine).
7. Retry: one variable per retry (see cold-open-retry-ladder).
8. Edit: Tsuzuri trims, splices, adds subtitles and exports per platform (see edit-desk-cuts-and-exports).
9. Rights clearance and social packaging come before anything goes public (see rights-clearance-check and social-posting-flow).

## Checks
- Every roll has a run note, a QC card and a ledger row.

## Gotchas
- Target model and surface are logged before any spend; defaults can silently differ from approved settings.
- Posting or uploading is never part of the pipeline's automatic steps.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
- 2026-12-10 v1.1: Note the lore gate between a keeper pick and QC or release (by repo-steward)
- 2026-12-10 v1.2: linked the lore gate step to the lore review page (by repo-steward)
