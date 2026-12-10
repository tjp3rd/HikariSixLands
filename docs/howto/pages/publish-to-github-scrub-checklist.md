---
title: Scrub content before it goes to GitHub
aliases:
  - what can we publish
  - remove private content from the repo
  - scrub the package
  - check for secrets before a pull request
  - repo privacy checklist
  - sanitize files for GitHub
  - what to leave out of the public repo
  - prepare files for the application repo
  - safe to publish
  - redact ids and paths
tags: [github, publishing, privacy]
owner: coordinator (Orin)
status: active
version: 1.3
updated: 2026-12-10
related: [nightly-github-repo-sync, validate-repo-scripts, get-approval-from-leo]
---
## Purpose
Make sure nothing private reaches the public repository.

## When to use
- Preparing any file, script, prompt or page for the HikariSixLands repository (by hand or by the nightly sync).

## Steps
1. Owner decisions in force (LEO, 2026-12-10): the repo tone is "dark epic fantasy". Licence: MIT for code, scripts, configs and docs. The story, characters, names, artwork, stills and generated media stay All Rights Reserved. Preference sessions stay private.
2. Replace agent ids with slugs; keep any id map outside the package.
3. Remove or replace: links, emails, social handles, account names and balances, plan or billing details, personal tool names, chat-turn ids, box and store paths (use `bot-army/` and `work/` placeholders).
4. Leave out all media (video, images, audio), raw transcripts, lore and episode text, fan replies, full research reports, rights ledgers, the spend ledger (template only) and preference sessions.
5. ASK LEO (undecided, do not publish until he answers): scene text and one line of dialogue; character names; quotes from LEO in decision records; plugin prices and credit counts; vendor names.
6. Run a final search over the package for email and handle marks, web links, credential-like words, home or workspace paths and uuid-like strings. Review each hit.
7. Open a pull request only. Never push to the main branch, merge, or force-push. Touch only the HikariSixLands repository.

## Checks
- The final search shows no secrets, ids, links or private paths; `scripts/check_links.py` passes.

## Gotchas
- The five "ask LEO" items are still undecided; treat them as not publishable until he says so.
- Public output needs the producer's say-so; publishing is IGS Level 1.
- This page's own text must stay scrub-safe.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter); status draft, needs confirmation.
- 2026-12-10 v1.1: reworded step 4 and 2 so the page itself passes the scrub scan builder (by howto)
- 2026-12-10 v1.2: step 4 no longer lists credential words literally builder (by howto)
- 2026-12-10 v1.3: Confirmed by LEO 2026-12-10; added owner decisions (dark epic fantasy tone, MIT for code/docs, all rights reserved for story/art, sessions private) and marked scene text, names, LEO quotes, prices and vendor names as ask LEO builder (by howto)
