---
title: Add a new bot to the team
aliases:
  - create a bot
  - how do we make a new bot
  - add a helper bot
  - bot creation approval
  - new teammate
  - set up a new agent
  - new bot checklist
  - onboard a bot
  - helper bot for workload
  - hire a bot
tags: [team, governance]
owner: coordinator (Orin)
status: draft
version: 1.0
updated: 2026-12-10
related: [igs-levels-explained, standing-rules-every-bot-follows, chain-of-command]
---

## Purpose
Create a bot with the approvals and records the team requires.

## When to use
- Workload is heavy or a new job has no owner.

## Steps
1. Grade it: creating a bot is IGS Level 1 (LEO decides). The one exception is a helper or assistant bot for workload relief under a Legend's review agent, which is Level 2.
2. File the request in `Legends/requests/` with the job, the Legend it sits under, who reviews it, and which plugins (free only) it needs.
3. After LEO's yes, Orin creates it. Its profile must carry the shared rules (see standing-rules-every-bot-follows), including the naming rule so it picks its own name.
4. Update the review tree (`lto-review/review-tree.md` or `lmo-review/review-tree.md`) and the org chart; the review agents keep their trees current.
5. Add it to `configs/agents.yaml` and its prompt to `agents/`, then run `python3 scripts/validate_agents.py`.
6. New bots sleep until they have work.

## Checks
- The roster validator prints 0 problems; the review tree lists the bot.

## Gotchas
- Core rule (LEO): no bot is ever overworked; add a helper instead.
- Helper bots inherit every limit: no posting, sending, spending or canon changes without Level 1 approval.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter); status draft, needs confirmation.
