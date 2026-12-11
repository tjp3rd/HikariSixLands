---
title: Social posting flow: draft to published
aliases:
  - how do posts get approved
  - post to X or YouTube
  - draft review approve post
  - who presses send
  - review queue
  - approved folder
  - published log
  - can a bot post
  - posting workflow
  - how to publish a clip
  - directions for posting a video
  - social approval path
tags: [social, posting, approvals]
owner: marketing officer (Lyra)
status: active
version: 1.3
updated: 2026-12-10
related: [lore-review-of-fan-content, get-approval-from-leo, social-voice-and-safety-rules, export-sizes-per-platform]
---
## Purpose
One path every post takes, so nothing goes public without LEO.

## When to use
- Any caption, post, reply, thumbnail or upload is drafted.

## Steps
1. Draft: the responsible bot writes one file per post or reply batch in `social-content/drafts/<x|youtube|replies|discord>/`, named `YYYY-MM-DD-<bot>-<platform>-<topic>.md`, and sends it through the lore gate (step 2) before submitting a copy to `review-queue/`. Use only stills and clips already in `social-content/clips/`.
2. Lore gate: everything Wren, Kaze, Hikari or Tsumugi picks or creates to post or share goes to Elowen every time, and Tashika (the lore verifier) re-checks her review, before it goes to `review-queue/`. LEO confirmed this for all four on 2026-12-10: "yes Kaze, Hikari, and Tsumugi get the same lore check as wren". Only PASS plus AGREE moves on, with both card paths attached (see lore-review-of-fan-content).
3. QC: Seren scores it PASS or FAIL into `reviewed/passed/` or `reviewed/failed/`. Every reply is reviewed individually (no batching). A FAIL goes back with one clear fix; PASS is a quality gate, not a publish order.
4. Authorization: the exact item is filed in `Legends/authorizations/` or `requests/` and waits for an APPROVED decision from LEO (see get-approval-from-leo), except the narrow Level 2 categories LEO has set (the X posting rules are kept in the team's internal notes).
5. Approved: final copy goes to `social-content/approved/`. LEO sends the X post or reply or uploads the YouTube package; a human posts to Discord. The bot never presses send.
6. LEO or the marketing officer logs what went out in `published-log/`; never post the same thing twice (check the log first).

## Checks
- Every published item has a draft, lore cards, a PASS card, a decision and a log line.

## Gotchas
- Bots do not post, reply, like, follow or DM on their own.
- Rights clearance and AI-labelling come before upload (see rights-clearance-check).
- Only the cold open is approved story material today; there is no official spoiler list.

## Change log
- 2026-12-10 v1.0: page created from existing files (source in front matter).
- 2026-12-10 v1.1: reworded the reference to the internal X posting rules so it reads naturally in the library and in the export (by LOO executor)
- 2026-12-10 v1.2: added the lore gate (Elowen, then the lore verifier) before the Social Reviewer (by repo-steward)
- 2026-12-10 v1.3: Lore gate step now names Wren, Kaze, Hikari and Tsumugi, confirmed by LEO on 2026-12-10, replacing the working-default wording (by LOO executor)
