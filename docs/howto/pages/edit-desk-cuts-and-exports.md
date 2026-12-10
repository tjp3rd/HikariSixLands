---
title: Trim, splice and export a video
aliases:
  - cut a clip
  - trim a video
  - splice two takes
  - platform export
  - make a 9:16 version
  - export for YouTube or X
  - cut log
  - media report
  - shot map
  - never overwrite the source
  - edit desk steps
  - how does Tsuzuri work
tags: [video, edit, exports]
owner: video edit desk (Tsuzuri), QC Cadence
status: active
version: 1.0
updated: 2026-12-10
related: [export-sizes-per-platform, make-subtitles-locally, qc-music-video-and-edit-review]
---

## Purpose
Turn finished footage into the cuts and platform versions the team needs, with an audit trail.

## When to use
- A trim, splice, section redo or platform version is requested.

## Steps
1. Intake: write a media report (duration, resolution, frame rate, codec, audio) and a shot map for each new file.
2. Cut from notes (timecodes HH:MM:SS.mmm from the start of the source) with ffmpeg; example splice scripts live in `generator-runs/`.
3. Every render is a new dated file; never modify, rename or delete a source file.
4. Every video variant ships with subtitles by default (see make-subtitles-locally).
5. Export to each destination using the export specs (see export-sizes-per-platform); check aspect, file size, sync and loudness.
6. Log every render in `video-edit/cut-log.md` with sources, segments, timecodes and the subtitle file.
7. Cadence reviews each cut and subtitle file; social-bound versions also go to Seren.

## Checks
- The cut log lists the render and its subtitle file.

## Gotchas
- Tsuzuri does not generate footage, grade a look or change canon.
- No speech means no subtitle file and a cut-log note.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
