<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# QC: roll 8 spliced 15 s take (Vesper, 2026-12-04)
Scored from ffmpeg frame grabs: face crops at 2 fps over 4-11 s plus full-res at 7.1/8.3/9.6 s and 8.5-10.5 s (r8-face / facefull / smile); head crops every 0.125 s over 9-15 s (r8-head); full-res back-of-hair at 14.0/14.5/15.0 s (r8-back); framing at 4/7.9/11/12.5/13.75/15 s and full-res 11.0 vs 15.0 s for roll 8 and roll 6 (r8-1115, r8-r6-1115); gaze at 13.0/14.2/15.0 s; seam frames 90-102; scdet over 4.0 s, 11.0 s and 14.2-15 s.

Clip: 2026-12-04-15s-take-roll8-spliced.mp4 (section B = 2026-12-04-roll8-sectionB.mp4)
Background: fail - layout correct, with no boat, and no visible jump at either pin (scdet small: ~0.23 at 11 s, ~0.35 at ~14.3 s). But 11→15 s still pushes in and reframes right, and this time it's baked into the END pin. Roll 6's own 15.0 s frame is tighter and further right than its 11.0 s frame (r8-r6-1115.png), so pinning it forces the push.
Characters: pass - Olaris is solid and in frame throughout; Madeline on-model.
Braid: pass - no plait under the flower or on the side of her head anywhere in 11-15 s; the side is one smooth sweep. It reads as ONE braid hidden behind her: the plait shows from about shoulder-blade level down her back on frame right at 14-15 s (r8-back.png), not as none.
Blindfold: pass - frames 0-95 from 6b.
Wonder / gaze: fail - the awe is the best yet. Her eyes open wide with lifted inner brows and a soft "oh" at ~4.5-6.5 s. The love turn is warm, with lifted cheeks, no tears and no star glints, and the catchlights are natural. But at ~8.5-10.5 s the smile opens to show her upper teeth (r8-smile.png). It's small, not a grin, but it breaks LEO's "no teeth" note. It's more beautiful and more controlled than roll 1 (roll 1 is broader and toothier). Olaris lowers his eyes and they truly meet at 13-15 s.
Priority fail: Background - push-in at 11-15 s, built into the pinned end frame.
Next action: fix start frame

Why: the error is in a pinned keyframe, not random motion, so a reroll can't fix it. Re-compose the END frame (2026-12-04-roll8-endframe-15.0s-braid-fixed.png) to the 11.0 s framing: scale the figures down and shift them left until Olaris's head size, her shoulders and the moon edge match the 11.0 s frame. Keep the braid-fixed hair. Then re-run section B. The teeth miss is secondary and is a first occurrence under the new emotion direction.
Seam at 4.0 s: the 3-frame crossfade is clean.

Correction to my roll 6 card: its Background pass said 0/5/11/15 s held the same scale. At full res, roll 6 also pushes in from 11 to 15 s (r8-r6-1115.png).

## Correction (2026-12-04)
Background should be PASS. The moon-region diff from 11 to 15 s is 5.8 (static); the "push-in" was the figures leaning in. The same goes for roll 6. Correction 2 on the roll 6 card is withdrawn. Revised priority fail: Blindfold - frames 0-95 come from 6b, whose cloth merges into his coat at ~3.0-3.5 s (6b card). That should have been carried over here instead of "pass". The teeth at ~8.5-10.5 s remain the face miss.
