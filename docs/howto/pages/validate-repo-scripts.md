---
title: Run the repo's validation scripts
aliases:
  - validate the agent roster
  - check links in the repo
  - how to run validate_agents
  - print the org chart
  - check the pipeline config
  - run the repo checks
  - lint the repository
  - mermaid chart of agents
  - verify the package
  - is the repo healthy
tags: [github, scripts, verification]
owner: technical officer (LTO)
status: active
version: 1.1
updated: 2026-12-10
related: [nightly-github-repo-sync, publish-to-github-scrub-checklist]
---
## Purpose
Run the runnable checks for the roster, Markdown links and the how-to library.

## When to use
- Before opening a pull request.
- After editing `configs/agents.yaml`, an agent prompt or a docs link.

## Steps
1. From the repo root run `python3 scripts/validate_agents.py` (checks required fields, unique slugs, reports_to resolves, prompt files exist, no cycles).
2. Add `--mermaid` to print an org chart.
3. Run `python3 scripts/check_links.py` (relative Markdown links).
4. Run `python3 scripts/howto.py lint` for the how-to library.
5. Fix every problem; do not weaken a check to make it pass.

## Checks
- Each command exits 0 with no problems (the package validated 29 agents with 0 problems at last check).
- CI runs these checks from `.github/workflows/verify.yml`, including `python3 scripts/howto.py lint`.

## Gotchas
- Most other scripts in `scripts/` are evidence of method, not one-command tools.
- Run from the repo root so relative paths resolve.
- A mistake that happens twice should become a new check in these scripts.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
- 2026-12-10 v1.1: CI verify workflow now runs howto lint with the other repo checks (by repo-steward)
