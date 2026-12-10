---
title: How the GitHub repo and pull requests work
aliases:
  - how do we update the repo
  - open a pull request
  - who merges
  - can the bot push to main
  - HikariSixLands repo workflow
  - repo rules
  - what does AGENTS.md say
  - verify before PR
  - revert a change
  - CI check
  - work only with the repository
tags: [github, publishing]
owner: coordinator (Orin)
status: draft
version: 1.0
updated: 2026-12-10
related: [nightly-github-repo-sync, publish-to-github-scrub-checklist, validate-repo-scripts]
---

## Purpose
Describe how pipeline changes reach the public repository safely.

## When to use
- You want to change what the repo shows, or review a pull request.

## Steps
1. Only the HikariSixLands repository is touched. Never any other repo.
2. Repo work is done by a cloud coding agent launched by Orin, never by cloning locally.
3. Before adding anything, the agent lists the repo tree and reads recent history so it knows what is there.
4. Work on a branch and open a pull request. Never push to main, never force-push, never rewrite history. To undo a merged change, open a PR with a revert commit.
5. Run the verify commands from the repo root and paste the output in the PR: `python3 scripts/validate_agents.py`, `python3 scripts/check_links.py`, `python3 scripts/howto.py lint`.
6. The agent that checks a change should not be the one that wrote it.
7. A mistake that happens twice becomes a CI check rather than a new sentence (turn repeats into checks).
8. The producer reviews and merges.

## Checks
- The PR's CI check is green.

## Gotchas
- The nightly sync follows the same rules (see nightly-github-repo-sync).
- Licence and what may be public are in publish-to-github-scrub-checklist.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter); status draft, needs confirmation.
