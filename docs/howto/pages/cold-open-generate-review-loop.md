---
title: Cold open generate, review, retry loop
aliases:
  - how do we make a cold open roll
  - generate and review a take
  - QC scorecard format
  - retry rules for video generation
  - reroll or edit the prompt
  - blindfold scene workflow
  - one change per retry
  - how to run a roll
  - review a generated clip
  - 15 second take loop
  - cold open steps
tags: [cold-open, generation, qc]
owner: technical officer (LTO), generator (Selene), reviewer (Vesper)
status: active
version: 1.0
updated: 2026-12-10
related: [log-a-generation-in-spend-ledger, log-likes-and-dislikes, save-bot-outputs]
---

## Purpose
Produce the cold open clip by pasting the approved prompt, scoring the result against a locked checklist, and changing one thing per retry.

## When to use
- Starting or retrying a cold open roll or section redo.

## Steps
1. Prompt source is canon v2 (`coordinator/2026-11-30-final-blindfold-prompts-APPROVED.md`) or the current run plan in `lto/`. Paste it word for word. There is no negative-prompt field. Older prompt text in the workflow file is superseded.
2. Before any spend, log in `generator-runs/`: surface, model, duration and resolution options offered, and the values set. On the API pass `duration` and `resolution` explicitly (defaults are 8 s and 480p). If the surface cannot do the approved length or resolution, stop and report.
3. Check the approval (see log-a-generation-in-spend-ledger), then generate.
4. Save the run note as `generator-runs/YYYY-MM-DD-<take>-rollN.md`: approved by (LEO's words), change versus the last roll, exact prompt, result.
5. The reviewer replies in the fixed format: Beat; Background, Characters, Braid, Blindfold, Wonder/gaze each pass or fail; Priority fail; Next action. Score only the beats that clip contains.
6. Priority order: background, then character and braid, then blindfold physics, then face and gaze. Name one priority fail and exactly one next action: reroll same prompt, edit the beat or emotion line only, fix the start frame, or switch to the 3-clip split.
7. Retry rules: reroll a random glitch at most twice; the same miss twice means edit only the line that addresses it; a third miss on the same clip means change method, not more prose. One variable per retry. Never touch the canon block.
8. Report LEO's yes or no on the result to the preference system (log-likes-and-dislikes).

## Checks
- Run note exists; ledger row exists; QC card uses the fixed format.

## Gotchas
- Describe what is present; do not write "no second braid" in a positive prompt.
- A great face on a wrong background, or a second braid, is a fail.
- Madeline's hair follows the start image (canon v2 hair decision); hair lines in the old workflow are outdated.
- The 15 s single take uses the checklist in the LTO run plan, not the 3-clip checklist.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
