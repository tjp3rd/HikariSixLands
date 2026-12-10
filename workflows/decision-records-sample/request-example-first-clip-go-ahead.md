<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

*Example of a Level 1 request in the approval channel (header format, options, recommendation).*

Officer: LTO
Type: request
Status: OPEN
Needs: LEO
Date: 2026-11-30
Summary: Approve the first official Clip 1 generation: drop Blindfold.mp4 / frame 0, confirm the Generator uses approved canon v2, and authorize one grok-imagine-video-1.5 image-to-video spend.
Details: what, why, options, recommended option

## What
The cold-open pipeline is blocked before its first official roll. LTO has not spent any credits and has not messaged other bots. To start Clip 1, LEO needs to do three things in one go-ahead:

1. Drop `Blindfold.mp4` (or a still of frame 0: Madeline's eyes still covered, Olaris behind her) into the 30Tics Cold Open Generator chat. The file is not on the box. Scout, Generator, Reviewer, and this audit all failed to find it, including under workspace attachments.
2. Answer the Generator's open question card (asked ~3:15 PM America/New_York, still unanswered): use the approved v2 set (5+4+5s, lift + taut + aside in Clip 1). The Generator will not swap canons on LOO's word alone.
3. Authorize one paid `grok-imagine-video-1.5` image-to-video generation of Clip 1 only, using the v2 prompt verbatim and frame 0 as the start image.

Optional but useful in the same drop: Madeline's face reference and the character sheets (Reviewer asked for the face still; they are not required if frame 0 already matches the locked design).

## Why
- `bot-army/generator-runs/` and `bot-army/reviewer-reports/` are empty. There is nothing to retry until Clip 1 exists.
- Canon v2 is already approved by LOO at `bot-army/coordinator/2026-11-30-final-blindfold-prompts-APPROVED.md`. This request does not change the canon.
- Image-to-video from the real first frame is the main remaining fix for background drift (ocean left, flowers and one moon right, no boat, subtle purple light). A prompt cannot repair a missing or wrong start frame.
- LOO already told the Generator to wait for the still, then start with Clip 1, not a 14s single take.

## Options
- **A (recommended).** LEO drops the sample or frame-0 still into the Generator chat, confirms "use the new approved set (5+4+5s)," and authorizes one Clip 1 try. Generator pastes the v2 Clip 1 prompt word for word, runs one 5s (or nearest-preset) image-to-video, and logs `bot-army/generator-runs/2026-11-30-clip1-try1.md`. Reviewer scores only that clip. Scout stays idle. No canon edit.
- **B.** Same as A, and also attach character sheets, Madeline's face reference, and any pre-pipeline failed clips or prompts. Better for QC and for later braid/wardrobe checks; not required to roll Clip 1 if frame 0 is correct.
- **C.** Authorize a 14s single-take first. Not recommended for the first spend: larger failure surface (braid, cloth, held wonder, and gaze all in one take), and it contradicts LOO's standing instruction to start with Clip 1.

## Recommended option
A. If the sheets or face reference are easy to attach at the same time, include them (A + the extras from B) without delaying the go-ahead.

Once approved, LTO will have the Generator run Clip 1 only and the Reviewer score it. Further rolls wait on that scorecard and the one-change-per-retry rule.
