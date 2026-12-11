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
version: 1.6
updated: 2026-12-11
related: [nightly-github-repo-sync, validate-repo-scripts, get-approval-from-leo]
---
## Purpose
Make sure nothing private reaches the public repository.

## When to use
- Preparing any file, script, prompt or page for the HikariSixLands repository (by hand or by the nightly sync).

## Steps
1. Owner decisions in force (LEO, 2026-12-10): the repo tone is "Epic Dark Fantasy" (LEO changed it from "dark epic fantasy" on 2026-12-11). Licence: MIT for code, scripts, configs and docs. The story, characters, names, artwork, stills and generated media stay All Rights Reserved. Preference sessions stay private.
2. Replace agent ids with slugs; keep any id map outside the package.
3. Remove or replace: links, emails, social handles, account names and balances, your own plan or billing details (public plugin prices and free-tier limits are approved, see step 5), personal tool names, chat-turn ids, box and store paths (use `bot-army/` and `work/` placeholders).
4. Leave out all media (video, images, audio), raw transcripts, lore and episode text, fan replies, full research reports, rights ledgers, the spend ledger (template only) and preference sessions.
5. Approved by LEO for publishing (2026-12-10): the scene line "Sister?! You put me in chains! Why would I help you?"; the character names The Entity, Chaos, Madeline and Olaris; LEO's approval quotes; plugin prices and free-tier limits; vendor names, including Filmora, Canva and Suno, which LEO uses alongside the bots. Account balances, billing details and account names stay out.
6. Run a final search over the package for email and handle marks, web links, credential-like words, home or workspace paths and uuid-like strings. Review each hit.
7. Open a pull request only. Never push to the main branch, merge, or force-push. Touch only the HikariSixLands repository.

## Checks
- The final search shows no secrets, ids, links or private paths; `scripts/check_links.py` passes.

## Gotchas
- Still never published: secrets, credentials, agent ids, personal contact details, box and store paths, media, and preference sessions (the repo carries the preference scripts and templates only).
- Public output needs the producer's say-so; publishing is IGS Level 1.
- This page's own text must stay scrub-safe.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter); status draft, needs confirmation.
- 2026-12-10 v1.1: reworded step 4 and 2 so the page itself passes the scrub scan builder (by howto)
- 2026-12-10 v1.2: step 4 no longer lists credential words literally builder (by howto)
- 2026-12-10 v1.3: Confirmed by LEO 2026-12-10; added owner decisions (dark epic fantasy tone, MIT for code/docs, all rights reserved for story/art, sessions private) and marked scene text, names, LEO quotes, prices and vendor names as ask LEO builder (by howto)
- 2026-12-10 v1.4: removed the ASK LEO items; recorded LEO's 2026-12-10 approvals to publish the scene line, the character names The Entity, Chaos, Madeline and Olaris, LEO's approval quotes, plugin prices and free-tier limits, and vendor names including Filmora, Canva and Suno (by LOO executor)
- 2026-12-10 v1.5: step 3 clarified: your own plan or billing details stay out, while public plugin prices and free-tier limits are approved for publishing (LEO, 2026-12-10) (by LOO executor)
- 2026-12-11 v1.6: step 1: repo tone is now Epic Dark Fantasy (LEO, 2026-12-11) (by LOO executor)
