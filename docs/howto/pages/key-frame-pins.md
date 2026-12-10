---
title: Build key-frame pins for the next generation
aliases:
  - what is a pin frame
  - start middle end frames
  - fix the picture not the words
  - pinned frames
  - Tessera method
  - build an end pin
  - composite a corrected frame
  - scale figures to frame zero
  - frames before motion
  - roll G pins
tags: [video, key-frames, cold-open]
owner: key frame reconstructor (Tessera), QC Vesper
status: active
version: 1.0
updated: 2026-12-10
related: [director-bot-order, cold-open-pipeline-overview, qc-video-reviewer-routine]
---

## Purpose
Hold hair, framing and figure scale by fixing the actual frames that the next generation starts from or ends on.

## When to use
- A defect keeps coming back in generated video, or an end frame must hold.

## Steps
1. Pull the strongest real frames from several takes (face and upper bodies) and composite onto the start frame; no generative edits in the rebuild scripts.
2. Match scale: measure a fixed feature (Olaris's iris distance), fit the scaled layer so torsos align with the start frame (bounded range; wide ranges latched onto dark regions and were rejected).
3. Clean the eye zone against LEO's current reference panel and the character sheet.
4. Keep a build script that regenerates the pins (the roll G one uses PIL and numpy only).
5. Hand pins to Selene; Vesper checks them numerically before any paid roll.
6. Document known weaknesses with each pin set.

## Checks
- Last frame of a roll diffs close to its pin; scales match frame zero within about 10 percent.

## Gotchas
- Seams where the scaled layer ends can show on turned bodies.
- A defect left in the pin carries into the video.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
