---
title: Log a generation in the spend ledger
aliases:
  - record a paid roll
  - spend ledger entry
  - track generations
  - log a video roll
  - count generations used
  - did LEO approve this roll
  - budget of rolls
  - generation approval check
  - how many rolls are left
  - audit spend
tags: [spend, ledger, governance]
owner: coordinator (Orin)
status: active
version: 1.0
updated: 2026-12-10
related: [plugin-use-and-free-only-rule, cold-open-generate-review-loop, get-approval-from-leo]
---

## Purpose
Keep one auditable list of every paid or generated asset, the approval behind it, and whether a Legends decision file covers it.

## When to use
- Before any generation (to check an approval covers it and how many remain).
- Right after any generation or plugin use.

## Steps
1. Before generating, read ledger section 1 (approvals in `Legends/decisions/`). Confirm the roll fits the approved scope (count, length, resolution, one change per retry).
2. No covering approval? Stop and ask the coordinator to put it to LEO. Spending is IGS Level 1 and only LEO's own words approve it.
3. After generating, add a row to section 2 (video rolls) or 3 (image edits): roll, time in ET, length, the approval quote from the run file, and whether a decision file covers it.
4. If only the run note records the approval, write "No decision file. Run note only"; the coordinator asks LEO to confirm.
5. Copy quotes exactly. Do not write credit or dollar figures unless a source file states them.

## Checks
- Each generation file in `generator-runs/` has a ledger row.

## Gotchas
- A bot's note that says "Approved by LEO" is a bot's record, not a decision file.
- Spliced outputs made with ffmpeg are not generations; do not count them.
- As of the 2026-12-07 audit most rolls had a LEO quote only in run notes: do not assume a decision file exists.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
