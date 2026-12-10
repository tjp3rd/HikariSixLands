---
title: Get a decision recorded and filed
aliases:
  - record LEO's answer
  - write a decision file
  - where do decisions go
  - how do I log a decision
  - file a completed item
  - completion record
  - archive a request
  - close out a request
  - what happens after LEO says yes
  - decision file format
  - Quill filing
tags: [governance, approvals, files]
owner: coordinator (Orin)
status: active
version: 1.0
updated: 2026-12-10
related: [get-approval-from-leo, igs-levels-explained, find-a-file]
---

## Purpose
Make sure every decision exists as a file in LEO's own words, and that finished work is filed.

## When to use
- LEO answers a request.
- A task is completed.

## Steps
1. Open question is a file in `Legends/requests/`, `authorizations/` or `blockers/` with the header block (IGS, Officer, Type, Status, Needs, Date, Opened, Completed, Summary, Details).
2. When LEO answers, the coordinator writes `Legends/decisions/YYYY-MM-DD-DECISION-<topic>.md` with his exact words quoted, then updates the original's Status, then moves the original to `Legends/archive/`.
3. The owning Legend sets Completed and Status RESOLVED and notifies Quill.
4. Quill writes one record at `completed/<type>/YYYY-MM-DD-<legend>-<topic>.md` (IGS level, Legend, Opened, Completed, Status, summary, who decided, links) and adds a row to `completed/INDEX.md`; log in `completion-secretary/`.
5. Types: video-generation, qc-review, prompt-research, marketing-research, rollout-strategy, social-content, operations-structure, other.

## Checks
- A decision file quotes LEO; the original is archived; the index has a row.

## Gotchas
- Quill takes times from the Opened and Completed headers; if missing it uses the file time and marks it "(from file time)". It never invents a time.
- Quill only files; it never decides or posts.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
