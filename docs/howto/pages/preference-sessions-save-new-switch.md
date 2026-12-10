---
title: Save, start or switch a preference session
aliases:
  - start a clean preference session
  - save a taste profile
  - name a session
  - new session open source style
  - switch preference profile
  - reset taste profile
  - archive a session
  - start fresh creative profile
  - session new
  - load an old profile
tags: [preferences, creative]
owner: art-director (Iroha) with coordinator (Orin)
status: active
version: 1.0
updated: 2026-12-10
related: [log-likes-and-dislikes]
---

## Purpose
Keep taste profiles named and separate, so a new project or vibe can start clean without losing the old one.

## When to use
- LEO wants to keep today's taste as a named snapshot.
- A new project or mood needs a clean start.

## Steps
1. Save: `python3 preferences/scripts/prefs.py session save <name>` (snapshot to `preferences/archive/<name>-<date>/`; the live session is unchanged).
2. New and clean: `prefs.py session new <name> --brief "..."` (empty folders, blank profile, becomes active).
3. Switch back: `prefs.py session switch <name>`. List: `prefs.py session list`.
4. Starting or switching for a new project goes through Orin and LEO.

## Checks
- `session list` shows the active session with `*`; `prefs.py check` passes.

## Gotchas
- Bots only read the active session (the `ACTIVE_SESSION` file). Never mix entries between sessions.
- To reopen an archived snapshot, copy it into `preferences/sessions/<new-name>/` and switch to it.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
