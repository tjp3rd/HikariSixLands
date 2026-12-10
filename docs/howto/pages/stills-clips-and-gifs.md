---
title: Make stills, thumbnails, GIFs and short clips
aliases:
  - how does Koma work
  - make a thumbnail
  - cut a short clip
  - make a GIF
  - still from a video
  - timecode naming for exports
  - size sheet for stills
  - crop for vertical
  - cover image for Shorts
  - asset log
tags: [images, video, social]
owner: stills and clips desk (Koma)
status: active
version: 1.0
updated: 2026-12-10
related: [export-sizes-per-platform, social-posting-flow]
---

## Purpose
Cut stills, covers, GIFs and clips from finished footage at each platform's size.

## When to use
- The social team or LEO asks for a still, cover, GIF or clip.

## Steps
1. Check the source with ffprobe (the picture is usually 16:9).
2. Pick the destination row in the look-and-size sheet; the export specs file wins if they disagree.
3. Cut with ffmpeg or Pillow. Tall versions: reframe or crop, flagging crops that cut a face or key action.
4. Name `YYYY-MM-DD_<source>_<HHMMSSmmm>_<destination>_<WxH>.<ext>` (clips use start-end) in `stills-clips/<source-name>/`.
5. Never overwrite originals; each export is a new dated file.
6. Social-bound assets go to Seren through `social-content/review-queue/`.
7. Never show platform watermarks or spoilers in a published frame.

## Checks
- Run an asset check (dimensions, aspect, alpha) before each export.

## Gotchas
- GIF caps and YouTube long-form thumbnail size are unverified in the sheet; default GIFs to a silent MP4 loop at X sizes.
- Koma never posts.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
