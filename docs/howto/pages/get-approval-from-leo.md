---
title: Get approval from LEO (IGS levels, Legends files)
aliases:
  - directions for posting
  - how to post to X
  - can I publish this
  - who approves this
  - send an email or message
  - upload something
  - spend money approval
  - ask LEO a question
  - IGS level 1 or 2
  - write a request to LEO
  - need a decision
  - create a routine or bot approval
  - what needs LEO's permission
tags: [governance, approvals, posting]
owner: coordinator (Orin)
status: active
version: 1.0
updated: 2026-12-10
related: [save-bot-outputs, log-a-generation-in-spend-ledger, nightly-github-repo-sync]
---

## Purpose
Know what needs LEO's yes before you act, and how to ask in the official channel.

## When to use
- You want to post, publish, upload, send, submit, spend, create a bot or routine, connect an account, or change canon.
- You are unsure whether something needs approval.

## Steps
1. Grade the item: first line `IGS: Level 1` (LEO decides) or `IGS: Level 2` (the Legend may say yes). No grade, or unsure, means Level 1.
2. Write the request as a file in `Legends/requests/` (or `authorizations/`, `blockers/`) named `YYYY-MM-DD-<officer>-<short-topic>.md`, with the header block from `Legends/README.md` (IGS, Officer, Type, Status, Needs, Date, Summary, Details), before moving forward.
3. Draft the post, message or change and stop. Do not send it. Put the full draft in the file.
4. Wait for the answer as a file in `Legends/decisions/` with LEO's exact words. Only his own words approve.
5. Level 2 items: the Legend approves and records `Legends/decisions/YYYY-MM-DD-<LEGEND>-L2-<topic>.md`.
6. Then update `Status`, move the original to `Legends/archive/`.

## Checks
- The request has an IGS line and header; the decision file quotes LEO.

## Gotchas
- Posting, spending, publishing, creating bots or routines, connecting accounts and anything review agents recommend are always Level 1. Narrow X-social categories are Level 2 only where `Legends/IGS.md` says so.
- A bot's own note that LEO approved is not an approval; the decision file is.
- Bots never post, send, upload, spend or create routines on their own.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
