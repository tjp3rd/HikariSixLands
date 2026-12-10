---
title: Nightly GitHub repo sync
aliases:
  - how does the nightly sync work
  - github update every night
  - nightly pull request
  - sign off github update
  - repo sync routine
  - what happens at 3 AM
  - push scripts to GitHub
  - publish pipeline code to the repo
  - HikariSixLands sync
  - daily repo update
  - directions for the nightly PR
tags: [github, routine, publishing]
owner: coordinator (Orin)
status: active
version: 1.1
updated: 2026-12-10
related: [publish-to-github-scrub-checklist, get-approval-from-leo, validate-repo-scripts]
---
## Purpose
Keep the application repo current with real pipeline changes, one small scrubbed pull request at a time.

## When to use
- You change a script, a prompt or a workflow and want to know when it reaches GitHub.
- You need to check or change what the nightly routine does.

## Steps
1. Do nothing special: the routine "nightly-hikarisixlands-repo-sync" runs daily around 3 AM ET.
2. It checks whether scripts, prompts or workflows changed. If none changed, it opens nothing.
3. If something changed, it launches a cloud agent to open one pull request titled "Nightly sync YYYY-MM-DD", with private content scrubbed (see publish-to-github-scrub-checklist) and the verifier pass run first.
4. It logs each run to `LOO/repo-sync-log.md` and reports to the coordinator's chat only when a PR opens.
5. The repo owner reviews and merges; the routine never does.
6. To change the routine's scope or schedule, ask the coordinator. Creating or changing a routine is IGS Level 1 (needs LEO).

## Checks
- A new line in `LOO/repo-sync-log.md` for each night.
- An open PR named "Nightly sync <date>" only on nights with changes.

## Gotchas
- It never merges, never force-pushes, and touches only the HikariSixLands repository (LEO: work only with that repo).
- Preference sessions are not synced without LEO's say-so.
- Update the how-to pages in the same step as the change, so the next sync carries the new instructions.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter); status draft, needs confirmation.
- 2026-12-10 v1.1: Confirmed by LEO 2026-12-10 builder (by howto)
