---
title: Make subtitles with the local transcriber
aliases:
  - automatic subtitles
  - create an SRT
  - transcribe a video
  - burn in captions
  - subtitles for every video variant
  - whisper
  - fix a misspelled name in subtitles
  - timing of captions
  - sidecar subtitle file
tags: [video, subtitles, tools]
owner: video edit desk (Tsuzuri)
status: active
version: 1.0
updated: 2026-12-10
related: [edit-desk-cuts-and-exports, qc-music-video-and-edit-review]
---

## Purpose
Produce accurate subtitle files for free on the box.

## When to use
- Any video variant is produced.

## Steps
1. Run the transcribe wrapper on the audio or video with an output .srt; it also writes word timings and a JSON file next to it.
2. When the script line is known use the medium model with the script line as a hint (prompt); otherwise start with the small model and check.
3. Add an offset if the file is a section of a longer cut.
4. Proofread against the script or LEO's audio; automatic transcripts misspell invented names and can drop words.
5. Check timing against silence detection if a cue looks off.
6. Save as `video-edit/subtitles/YYYY-MM-DD-<variant>.srt`, one per variant. Burn in only when asked, as a new file.

## Checks
- Text matches the approved line; cue times fit the audio.

## Gotchas
- It costs nothing and uses no plugin credits, so no ledger row is needed.
- Names such as the main characters are misheard without the hint.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
