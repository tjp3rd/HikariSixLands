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
owner: technical officer
status: active
version: 1.5
updated: 2026-12-17
related: [lore-review-of-fan-content, write-the-cold-open-prompt, cold-open-generate-review-loop, key-frame-pins, edit-desk-cuts-and-exports, director-bot-order]
---
## Purpose
Show the order of the video chain so you know which page to open next.

## When to use
- You are new to the video work or need the whole path in one place.

## Steps
1. Canon first: the approved canon v2 prompts and LEO's references set what must appear (see write-the-cold-open-prompt).
2. Stills first: the stills are made before any video. For every new scene, they are made only from the source material the creator uploads (for example the starting image, character sheets and reference panels) plus the instructions uploaded with it, never from old takes, rolled frames or anything else. The image reviewer reads the uploaded images and instructions first and asks clarifying questions; the answers are saved with the instructions, and only then are the stills built. The scene's sequence uses five key stills per five-second section. Every still is reviewed and approved, anatomy included, before any video is rolled; no still is dropped, and a failed still is fixed. A code gate refuses any roll until every still in the sequence is included, approved and unchanged since its approval (see the [video toolkit playbook](../../../scripts/video-toolkit/PLAYBOOK.md)).
3. Research: the prompt scout distils prompts; it stays idle unless the reviewer names a miss not already on the fix-first list.
4. Roll: once the stills are approved, the video generator runs image-to-video from a prompt built by code script from the scene, canon and rules files (code script only, no hand-written wording prompts, owner 2026-12-17), with the canon pasted word for word, at 480p and 16:9, under the owner's spend approval (see write-the-cold-open-prompt, cold-open-generate-review-loop and log-a-generation-in-spend-ledger). The video generator never builds final pins or combines footage itself. The final video is one generation of the full scene, driven by all of the sequenced stills: the first frame and the last frame are pinned, and the remaining stills are supplied as up to 14 ordered reference images. The text prompt walks the stills in order and only fills the gaps between them. The scene is not assembled from spliced segments.
5. Select: the video and image reviewer scores every take with frame grabs and pixel diffs, names one priority fail and one next action (see qc-video-reviewer-routine).
6. Rebuild: when a take fails, the failed stills are fixed from the uploaded source material only (see step 2), and the generation is rolled again from the approved stills. Stills stay at 480p until the final set passes; then the key frame reconstructor upconverts it to 720p, and the final video generation waits for the owner's OK. The reviewer scores the result.
7. Retry: one variable per retry, at most two fix rounds per still and up to three rolls per generation, then escalate to the ladder (see cold-open-retry-ladder).
8. Pick and lore gate: LEO picks a keeper. Then the Lore Keeper reviews it and the Lore Verifier checks that review, before release. Drafts and rerolls skip it. See [the lore gate](../../lore-gate.md) and lore-review-of-fan-content.
9. Edit: the video edit desk trims, splices, adds subtitles and exports per platform (see edit-desk-cuts-and-exports).
10. Rights clearance and social packaging come before anything goes public (see rights-clearance-check and social-posting-flow).

## Checks
- The technical officer (LTO) runs the pipeline: routing between the roles, the gates and stills flow, the 720p step and the hold, and batched questions for the owner. The video generator focuses on the final video (owner, 2026-12-17).
- Every roll has a run note, a QC card and a ledger row.
- The order roll, select, rebuild, deliver is enforced in code by pipeline_gate.py; the full process is the [video toolkit playbook](../../../scripts/video-toolkit/PLAYBOOK.md).

## Gotchas
- Target model and surface are logged before any spend; defaults can silently differ from approved settings.
- Posting or uploading is never part of the pipeline's automatic steps.
- Stills first is the current flow: five key stills per five-second section are made and reviewed for what works and why before any video is rolled.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
- 2026-12-10 v1.1: Note the lore gate between a keeper pick and QC or release (by repo-steward)
- 2026-12-10 v1.2: linked the lore gate step to the lore review page (by repo-steward)
- 2026-12-11 v1.3: steps follow the new fixed order roll (Selene), select (Vesper), rebuild (Tessera), then LEO's pick and the lore gate, with the code gate and a link to the toolkit playbook (LEO, 2026-12-11) (by LOO executor)
- 2026-12-17 v1.4: code script only; the technical officer runs the pipeline; stills review, 480p-then-720p and the hold; retry caps; stills first listed as planned (owner, 2026-12-17) (by LOO executor)
- 2026-12-17 v1.5: stills first is the current flow, from uploaded source material only; one generation from all sequenced stills; caps of two fix rounds per still and up to three rolls per generation; owner attributions in place of the owner's name (2026-12-17) (by LOO executor)
