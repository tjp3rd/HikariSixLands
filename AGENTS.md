# AGENTS.md: HikariSixLands

This repo is the public evidence repo for the 30Tics multi-agent anime production pipeline
(Hikari Six Lands). It holds the owner's project pages, agent prompts, workflow configs,
run notes, scripts and docs. It is a work in progress. Agents are actively running the beta.

## Repo map
- README.md: owner's project page (series, pipeline summary, status, Ultra ask). Do not replace it.
- PIPELINE.md: the video, image and music-video flows the owner published.
- stills/: six published PNGs. Do not delete them. New media stays out until rights are cleared.
- docs/OVERVIEW.md: live beta status, team map, token constraint, repo map.
- docs/architecture.md: roles, handoffs, the file-based message bus.
- docs/REPO-AUDIT.md: inventory of main on 2026-12-10, before this package.
- docs/howto/START-HERE.md: living how-to pages. Search with `python3 scripts/howto.py search "<question>"`.
- docs/lore-gate.md: reusable lore keeper and verifier stage, between a keeper pick and QC or release. Empty scaffold in lore/.
- preferences/: taste-memory scripts, templates and an empty TAGS.md. No sessions are published. Run `bash preferences/scripts/selftest.sh`.
- agents/: one prompt file per agent (scrubbed).
- configs/agents.yaml: roster (slug, role, reports_to, status, prompt file).
- workflows/: governance, LEARNINGS ledgers, decision-record samples.
- runs/: dated run notes and prompt diffs.
- scripts/: scripts the agents ran, plus repo checks (validate_agents.py, check_links.py).
- LICENSE: MIT for code, scripts, configs and docs (copyright 2026 tjp3rd). Story, characters, names, artwork, stills and generated media stay All Rights Reserved (LICENSE-NOTE.md).
- .github/workflows/verify.yml: CI for the checks below.

## Before you change anything
1. List the tree on main and read git log --oneline -30. Check open PRs.
2. Write a short inventory: present, missing, misplaced, unexpected.
3. If a file looks odd, check its history (git log --follow, git blame) before editing or moving it.
4. Only touch this repository. Never touch other repos.

## How to change things
- Work on a branch off main. Open a pull request. Never push to main directly.
- One concern per PR. Keep commits small and ordered so the history reads as a story.
- Never force-push and never rewrite history.
- To undo a merged change, open a PR with git revert <sha>.
- Merging needs the producer's approval.
- Do not delete or overwrite README.md, PIPELINE.md or stills/. Add to the README; do not replace it.
- When you change how something is done, update its how-to page in the same pull request: `python3 scripts/howto.py update <slug> "<what changed>" --by <name>`.

## Verify (run from the repo root before opening a PR)
- python3 scripts/validate_agents.py
- python3 scripts/check_links.py
- python3 scripts/howto.py lint
- bash preferences/scripts/selftest.sh
- python3 -m py_compile on every scripts/**/*.py file
- shellcheck -S error on scripts/**/*.sh (warnings, info and style do not fail CI)
- gitleaks detect --source . --redact

These are what `.github/workflows/verify.yml` runs. Paste the commands and their output in the PR body.
If a check could not run, say so.
A change is verified by an agent that did not write it whenever one is available.

## Fix loop
1. The verifier reports PASS, ISSUES or BLOCKED with evidence.
2. The author fixes each ISSUES item at its root cause, not the symptom.
3. The verifier re-runs. Repeat until PASS or until two rounds make no progress, then stop and report.

## Turn repeats into checks
- If the same mistake or review comment happens twice, add a CI check (lint, validator, secret scan)
  instead of adding a sentence here.
- Prove the new check fails on the real past mistake before adding it.
- Record the rule and its check in the table below.

## Rules and what enforces them
| Rule | Enforced by |
|---|---|
| No secrets, tokens, emails or internal ids in new files | gitleaks in `.github/workflows/verify.yml` |
| Roster entries point to real prompt files | scripts/validate_agents.py |
| Relative Markdown links resolve | scripts/check_links.py |
| How-to pages stay in the library format | scripts/howto.py lint |
| Python scripts compile | python3 -m py_compile in CI |
| Shell errors are caught; warnings are allowed on WIP scripts | shellcheck -S error |
| Published stills stay; new media stays out | `.gitignore` (`*.png` with `!stills/*.png`) |
| No merge without the producer | pull request only; never push to main |

## Never
- Never commit credentials, tokens, private paths, personal data or unreleased media.
- Never invent results, links or citations. Link only files that exist in this repo.
- Never add unrequested Markdown docs. Update an existing doc instead.
