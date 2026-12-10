<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# QC: roll 10 full 15 s take, timing pass (Vesper, 2026-12-04)
Scored from ffmpeg frame grabs: 1 fps sheet; face at 4 fps over 2.5-8.25 s (r10-face); eye direction at 4 fps over 6.5-11.25 s (r10-eyes2); mouth at 6 fps over 8-12 s (r10-mouth); cloth at 4 fps over 1.5-5.5 s and 6 fps over 4.75-6.75 s (r10-cloth / clothexit); head every 0.125 s over 11-15 s (r10-head); gaze at 13.0/14.2/15.0 s. Camera checked by pixel diff of the moon region (0 vs 11 s = 4.1, 11 vs 15 s = 5.9, i.e. static). Line timing from audio silencedetect (-35 dB, 0.25 s) plus mouth shapes. I have no transcription, so phrase labels are by order.

## Timing log (actual vs target)
| Beat | Target | Actual |
|---|---|---|
| Eyes open | by ~4.5 s | ~6.75 s (blink-open at 6.5 s); closed 0-6.5 s, so ~2.25 s late |
| Look at ocean | 4.5-5.5 s | not present: eyes closed |
| Look at flowers | 5.5-6.5 s | not present: eyes closed |
| Look at moon | 6.5-8 s | not readable: head stays frontal; only a small upward eye drift ~7.25-7.5 s |
| Gasp / "oh" | (n/a) | sound 6.95-7.26 s with an open "O" mouth, 6.75-7.5 s |
| "Olaris..." | ~8.5 s | speech 8.13-8.81 s: on time |
| "this place..." | ~9.5 s | speech 9.08-9.26 s + 9.77-10.50 s: on time |
| "it's so beautiful." | 10.5-11.5 s | speech 11.15-12.26 s: ~0.6 s late, runs into the turn |
| Turn | 11.5-13 s | ~12.0-13.0 s (eyes close 12.25 s, profile by 13.0 s) |
| Eyes meet | 13-15 s | ~13.3-15 s: on time |

## Scorecard
Clip: 2026-12-04-15s-take-roll10.mp4
Background: pass - pier, ocean on the left, flowers on the right, one moon on the right, no boat. The camera is locked: the moon and rail are static from 0 to 15 s. The figures lean in and drift right during the turn, but that's figure motion, not a push.
Characters: pass - Olaris is solid and in frame throughout; Madeline on-model.
Braid: pass - the side of her head is smooth with no plait under the flower (11-15 s); one braid shows down her back on frame right.
Blindfold: fail - both hands lift it off at ~1.5-2.5 s, intact and clear of her face, with no stretch. Then the hands are reversed again: his RIGHT hand (frame left) goes to her shoulder and the cloth hangs from his LEFT hand (frame right) beside her left hip (~3.5-5.6 s). At ~5.75 s it drops out the bottom-right of frame, not behind her back. This is the 3rd time with the same hand swap (rolls 6, 9, 10).
Wonder / gaze: fail - the emotion matches roll 9: serene with a soft smile while her eyes are closed, plus a gentle awe "oh" on eye-open (better than roll 9). There are no tears and no glints, and the eyes truly meet at 13.3-15 s. But her eyes open ~2.25 s late, she never looks around, and her upper teeth show in the smile at ~8.5-9.3 s (r10-mouth).
Priority fail: Blindfold - hands reversed (left carries, right to the shoulder) and the cloth drops out the bottom of frame, not behind her back. 3rd identical miss.
Next action: switch to 3-clip split

Why: per rule 4 this is the 3rd identical miss on the cloth hands, so it's a method change, not more prompt prose. The model keeps the cloth in his left hand regardless of the prompt. Make the cloth beat (0-~5 s) its own clip with a mid keyframe at ~3.5-4 s: his left hand on her left shoulder, the cloth in his right hand behind her right shoulder. Then the rest of the take starts from its end. The other option is for LEO to accept the model's mirrored choreography (left hand carries, drops out of frame right), which has been intact and clear of her face. That's LEO's call. The timing misses (late eye-open, no look-around, late last phrase) would be fixed inside the next section, not by rerolling the whole 15 s.
Last frame extracted: generator-runs/2026-12-04-15s-take-roll10-lastframe.png

## Note on rolls 7-9 framing (corrected today)
The 11→15 s "push-in" calls on rolls 7, 8 and 9 (and correction 2 on roll 6) were wrong. Moon and rail pixel diffs show the camera locked in all of them: the figures leaning in during the turn made them look bigger. Roll 6c had only a slight background drift. See the corrections appended to those cards.
