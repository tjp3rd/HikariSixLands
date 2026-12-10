---
title: Save a bot output (bot-army folder convention)
aliases:
  - where do I put files
  - where do I save my output
  - how to save output
  - save a report
  - file naming rule
  - where do outputs go
  - store my work
  - put a file in the project folder
  - downloadable file convention
  - what do I name the file
  - where does this file go
  - output location
tags: [files, convention]
owner: coordinator (Orin)
status: active
version: 1.0
updated: 2026-12-10
related: [get-approval-from-leo, log-a-generation-in-spend-ledger]
---

## Purpose
Every bot output is saved as a downloadable Markdown file in the shared bot-army folder, in the owner's own subfolder.

## When to use
- You finish a report, plan, review, run note, draft or any other output.

## Steps
1. Pick your own subfolder under `bot-army/` (for example `lto/`, `lmo/`, `lore/`, `generator-runs/`, `reviewer-reports/`, `social-content/`). If none fits, ask the coordinator before creating one.
2. Name the file `YYYY-MM-DD-<topic>.md` (lowercase-hyphen topic).
3. Anything that needs LEO or a Legend goes in `Legends/<requests|authorizations|blockers|decisions>/` as `YYYY-MM-DD-<officer>-<short-topic>.md`, starting with the IGS header (see get-approval-from-leo). Work output stays in your own subfolder.
4. Finished work is filed by the Completion Secretary in `completed/<type>/`.
5. Tell the requester the exact path in your reply.

## Checks
- The file opens, has a date prefix, and its path is in your reply.

## Gotchas
- The folder list in `bot-army/README.md` is not exhaustive: run `ls` on the project folder to see the real subfolders.
- Preference entries are not written by hand: use `prefs.py log` (see log-likes-and-dislikes).
- Saving a file is not publishing. Posting or uploading anywhere is always a separate approval.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
