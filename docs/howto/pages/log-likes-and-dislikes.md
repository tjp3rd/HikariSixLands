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
version: 1.0
updated: 2026-12-10
related: [preference-sessions-save-new-switch, get-approval-from-leo]
---

## Purpose
Capture LEO's clear yes or no on an image, clip or track, with his reason, so the shared profile learns his taste and fewer corrections are needed.

## When to use
- LEO clearly approves or rejects an image, clip, track, prompt or review.
- You receive his words relayed verbatim by Orin.

## Steps
1. Log it immediately: `python3 preferences/scripts/prefs.py log --medium image|video|music --verdict like|dislike --bot <you> --asset <path or description> --quote "<his exact words>" --why "<his reason>" --tags a,b`.
2. No reason given? Ask once ("what made it work / not work?"). If none comes, omit `--why`; it is stored as "why: not given" and counts half.
3. Mixed feedback (likes the light, dislikes the pose) is two entries.
4. Reuse existing tags (`prefs.py stats` lists them) so patterns can be counted.
5. Tell the Art Director a batch is ready. The Art Director reads likes and dislikes together and rewrites `PROFILE.md` (a pattern needs 2 or more entries).
6. Before generating or reviewing, read the profile's Apply first section (`prefs.py profile-prompt`) and cite the bullets you used.

## Checks
- `prefs.py check` passes; the entry has LEO's exact quote.

## Gotchas
- Only LEO's own words count: no paraphrase in the quote, no bot opinions, no second-hand feedback without a verbatim quote.
- Vague replies ("it's ok", "maybe") are not a verdict: ask yes or no.
- The profile describes taste in the work, not a personality assessment.
- The preferences folder is not part of the GitHub sync unless LEO says so; scripts and templates are safe to share, sessions are LEO's call.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
