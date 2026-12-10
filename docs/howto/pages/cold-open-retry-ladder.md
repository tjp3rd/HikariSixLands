---
title: Retry ladder for the 15-second take
aliases:
  - what to change after a failed roll
  - which retry next
  - reroll or change the prompt
  - retry rung
  - fix background drift
  - fix hair drift
  - fix blindfold physics
  - fix eyes not meeting
  - three rolls then stop
  - how many retries
  - what is the next retry
tags: [cold-open, video, retries]
owner: cold open generator (Selene) and reviewer (Vesper)
status: active
version: 1.0
updated: 2026-12-10
related: [cold-open-generate-review-loop, qc-video-reviewer-routine, log-a-generation-in-spend-ledger]
---

## Purpose
Pick exactly one change for the next roll, based on the reviewer's priority fail.

## When to use
- A 15 s take roll has been scored and you must choose the next roll.

## Steps
1. Random glitch on an otherwise near-pass: reroll the same prompt.
2. Background drift or relight: shorten the prompt (delete the emotion paragraph and the sound line, nothing else).
3. Hair, braid, flowers or face drift late in the clip: switch to reference-to-video with the character sheets as references.
4. Blindfold fail (tears, one hand, vanishes, sideways first): replace the cloth clause so the cloth lowers in front of his chest, still taut.
5. Eyes do not meet or head over-rotates: soften the head-turn wording.
6. Emotion flat or fading: move the late event earlier with an explicit time stamp.
7. Over-acted or grinning: delete the intensity words (one variable).
8. No lip movement: confirm audio was on, then add that her lips shape each word.
9. After the approved number of rolls, stop and report to LEO before another roll.

## Checks
- The next roll changes one variable and the run note names the rung used.

## Gotchas
- Priority order of fails stays background, then characters and hair, then blindfold, then face and gaze.
- Spend: the roll count is bounded by LEO's approval in the ledger; more rolls need new words from him.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
