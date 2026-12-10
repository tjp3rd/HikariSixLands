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
status: draft
version: 1.2
updated: 2026-12-10
related: [nightly-github-repo-sync, validate-repo-scripts, get-approval-from-leo]
---
## Purpose
Make sure nothing private reaches the public repository.

## When to use
- Preparing any file, script, prompt or page for the HikariSixLands repository (by hand or by the nightly sync).

## Steps
1. Replace agent ids with slugs; keep any id map outside the package.
2. Remove or replace: links, emails, social handles, account names and balances, plan or billing details, personal tool names, chat-turn ids, box and store paths (use `bot-army/` and `work/` placeholders).
3. Leave out all media (video, images, audio), raw transcripts, lore and episode text, fan replies, full research reports, rights ledgers, the spend ledger (template only), and preference sessions.
4. Run a final search over the package for email and handle marks, web links, credential-like words, home or workspace paths and uuid-like strings. Review each hit.
5. Open a pull request only. Never push to the main branch, merge, or force-push. Touch only the HikariSixLands repository.
6. The repo owner confirms the open judgement calls (scene text and one dialogue line, character names, attributed producer quotes, vendor names).

## Checks
- The final search shows no secrets, ids, links or private paths; `scripts/check_links.py` passes.

## Gotchas
- Draft: the judgement calls were not yet answered by the owner when this was written.
- Public output needs the producer's say-so; publishing is IGS Level 1.
- This page's own text must stay scrub-safe.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter); status draft, needs confirmation.
- 2026-12-10 v1.1: reworded step 4 and 2 so the page itself passes the scrub scan builder (by howto)
- 2026-12-10 v1.2: step 4 no longer lists credential words literally builder (by howto)
