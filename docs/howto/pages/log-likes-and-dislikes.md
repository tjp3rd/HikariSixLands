---
title: Log a like or dislike in the preference system
aliases:
  - steps to log a dislike
  - how to log a like
  - record LEO's yes or no
  - log feedback
  - save a rejection and the reason
  - log an approval with why
  - thumbs up thumbs down
  - preference entry
  - record taste feedback
  - log yes no and why
  - creative preference learning
tags: [preferences, feedback, creative]
owner: art-director (Iroha) with coordinator (Orin)
status: active
version: 1.2
updated: 2026-12-10
related: [preference-sessions-save-new-switch, get-approval-from-leo]
---
## Purpose
Capture LEO's clear yes or no on an image, clip or track, with his reason, so the shared profile learns his taste and fewer corrections are needed.

## When to use
- LEO clearly approves or rejects an image, clip, track, prompt or review.
- You receive his words relayed verbatim by Orin.
- LEO gives the feedback in a creative bot's own chat: that bot logs it itself (LEO, 2026-12-10: "yes that bot can log it").

## Steps
1. Log it immediately: `python3 preferences/scripts/prefs.py log --medium image|video|music --verdict like|dislike --bot <you> --asset <path or description> --quote "<his exact words>" --why "<his reason>" --tags a,b`.
2. No reason given? Ask once ("what made it work / not work?"). If none comes, omit `--why`; it is stored as "why: not given" and counts half.
3. Mixed feedback (likes the light, dislikes the pose) is two entries.
4. Style tags grow freely (LEO, 2026-12-10): you may create a new tag when you log, or reuse an existing one when it fits (`prefs.py stats` and `prefs.py tags` list them). Duplicates are fine; Iroha, the profile keeper, merges them.
5. Tag merges (Iroha, when she updates the profile): merge duplicate tags and near-synonyms (for example `rainy-light` and `rain-lighting`) into one canonical tag in `preferences/TAGS.md` (Glossary + Alias map). Never rewrite old entries to rename a tag; `prefs.py stats` counts every alias under its canonical tag, and `prefs.py check` flags a broken alias map.
6. Tell the Art Director a batch is ready. The Art Director reads likes and dislikes together and rewrites `PROFILE.md` (a pattern needs 2 or more entries).
7. Before generating or reviewing, read the profile's Apply first section (`prefs.py profile-prompt`) and cite the bullets you used.

## Checks
- `prefs.py check` passes; the entry has LEO's exact quote.

## Gotchas
- Only LEO's own words count: no paraphrase in the quote, no bot opinions, no second-hand feedback without a verbatim quote.
- Vague replies ("it's ok", "maybe") are not a verdict: ask yes or no.
- The profile describes taste in the work, not a personality assessment.
- Publishing (LEO, 2026-12-10: "yes"): the repo carries the preference scripts and templates only; sessions stay private and are not part of the GitHub sync.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
- 2026-12-10 v1.1: added: a creative bot that hears LEO's feedback in its own chat logs it itself with his exact words (LEO, 2026-12-10, yes that bot can log it); publishing: the repo carries the preference scripts and templates only, sessions stay private (LEO, 2026-12-10, yes) (by LOO executor)
- 2026-12-10 v1.2: style tags grow freely: any bot may create a tag when logging; Iroha merges duplicates and near-synonyms into one canonical tag in preferences/TAGS.md (glossary + alias map); merges never rewrite old entries, prefs.py stats counts aliases under the canonical tag (LEO, 2026-12-10) (by LOO executor)
