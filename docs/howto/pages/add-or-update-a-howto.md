---
title: Add or update a how-to page
aliases:
  - how to add a how-to
  - how to update instructions
  - change a procedure
  - edit the directions
  - write a new guide
  - evolve the instructions
  - keep instructions current
  - document a new process
  - update it when you change it
  - create a page
  - add a procedure to the library
tags: [howto-library, meta]
owner: coordinator (Orin)
status: active
version: 1.0
updated: 2026-12-10
related: [search-the-howto-library, get-approval-from-leo]
---

## Purpose
Keep instructions true while the pipeline changes. Rule: whenever any bot or LEO changes how something is done, the page is updated in the same step.

## When to use
- You change a procedure, a path, a tool, a rule or an owner.
- You find a step that was wrong or missing.
- A mistake happens a second time.

## Steps
1. Search first (`search "<topic>"`). Update the existing page rather than adding a near-duplicate.
2. Existing page: edit the Steps/Checks/Gotchas in `docs/howto/pages/<slug>.md`, then run `python3 scripts/howto.py update <slug> "<what changed>" --by <your name>`. This bumps the version, sets the date, adds a dated Change log line, appends to `docs/howto/CHANGELOG.md` and rebuilds `docs/howto/INDEX.md`.
3. New page: `python3 scripts/howto.py new <slug> "<Title>" --owner <role> --tags a,b`. Fill every section, add 4 or more aliases (the phrasings people would type), add related slugs.
4. Bots save new or changed pages with `status: draft`. Only LEO's own words make a rule change official; the coordinator then flips it with `update <slug> "approved by LEO (decision file ...)" --status active`.
5. Replacing a page: `supersede <old> <new>`. The old page is kept and marked.
6. Run `python3 scripts/howto.py lint` before you finish.

## Checks
- `lint` prints `lint: clean`.
- `search` with a typical phrasing returns your page first.

## Gotchas
- Edit the body and run `update` together; an edit without `update` leaves no version or change-log trail.
- A mistake that happens twice must become a Gotcha line, or a lint check in `howto.py`.
- Never delete a page; supersede it.
- Do not put secrets, ids or private paths in pages that are marked public (see publish-to-github-scrub-checklist).

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
