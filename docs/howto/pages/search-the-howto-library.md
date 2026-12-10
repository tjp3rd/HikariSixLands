---
title: Search the how-to library
aliases:
  - how to find instructions
  - where are the directions
  - find a how-to
  - look up a procedure
  - search for how to
  - search the instructions
  - where do I find the steps
  - guide to finding a guide
  - help finding a process
  - search repository
  - find the right page
tags: [howto-library, meta]
owner: coordinator (Orin)
status: active
version: 1.0
updated: 2026-12-10
related: [add-or-update-a-howto]
---

## Purpose
Find the page that tells you how something is done, using any wording: "how to", "directions", "steps", "guide", or just the topic.

## When to use
- Before you do any procedure you are not 100% sure of.
- Before you write a new page (check it does not already exist).

## Steps
1. From the project root run: `python3 scripts/howto.py search "<what you want to do>"`. Intent words (how to, directions for, steps to, guide, where do I...) are stripped for you.
2. Read the top result's path and snippet, then open it with `python3 scripts/howto.py show <slug>` or open `docs/howto/pages/<slug>.md`.
3. To browse everything run `python3 scripts/howto.py search list` or open `docs/howto/INDEX.md` (grouped by tag, with aliases).
4. Typos are tolerated and synonyms are expanded from `docs/howto/SYNONYMS.yaml` (save = store = put = file).
5. No good match? That is a gap: add a page (see add-or-update-a-howto) or tell the coordinator.

## Checks
- The page you opened has status active. A draft is unverified; superseded points to its replacement.

## Gotchas
- A superseded page still appears in results (ranked lower and labelled). Follow its `superseded by` line.
- If your wording never finds a page, add that wording to the page's `aliases` and, for single words, to `SYNONYMS.yaml`.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
