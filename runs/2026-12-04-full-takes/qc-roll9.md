<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# QC: roll 9 full 15 s take (Vesper, 2026-12-04)
Scored from ffmpeg frame grabs: 1 fps sheet; face crops at 2 fps over 0-11 s (r9-face08 / face811) and full-res at 7.5-9.5 s (r9-smile); cloth at 4 fps over 1.5-5.5 s and full-res at 1.5/2.5/3/3.5/4/4.5/5/5.5 s (r9-cloth / cloth-full); head crops every 0.125 s over 10.5-15 s (r9-head); full-res 11.0 vs 15.0 s (r9-1115); the pinned end frame vs the actual last frame (r9-end-vs-last); gaze at 13.0/14.2/15.0 s; scdet over 10.6-11.5 s and 14.2-15 s.

Clip: 2026-12-04-15s-take-roll9.mp4
Background: fail - layout correct, no boat, and no jump at either pin (scdet flat). But 11→15 s still pushes in and reframes right. The actual last frame does NOT match the re-composed end pin (2026-12-04-roll9-endframe-15.0s-recomposed.png): it matches the old tight roll 6 15.0 s framing (r9-end-vs-last.png, left = pin, right = clip). The re-composed end frame wasn't applied, or the old file was sent.
Characters: pass - Olaris is solid and in frame throughout; Madeline on-model.
Braid: pass - the side of her head is smooth with no plait under the flower through 10.5-15 s, and one braid shows down her back on frame right at 13-15 s.
Blindfold: fail - both hands lift it off at ~1.5-2.5 s, intact and clear of her face. But the hands are reversed again: at ~3.5-4 s his RIGHT hand (frame left) goes to her shoulder and the cloth hangs from his LEFT hand (frame right) beside her left shoulder. Then between ~4.5 and 5 s it's simply gone, with no visible drop behind her back. While lifted it's pulled into a very long, wide strip, but it doesn't look elastic.
Wonder / gaze: fail - nothing reads annoyed, stern, deadpan or shocked. She's serene with a soft smile while her eyes are closed (0-7.5 s), and the motion steps evenly between frames with no freeze visible in the grabs. But her eyes stay closed until ~7.5-8 s, so there's no wonder beat after the cloth leaves (~4.5-5 s). When they open, it goes straight to an open smile with her upper teeth showing at ~8.5-9.5 s (r9-smile.png). No awe "oh" this time. No tears, no glints, and the eyes truly meet at 13-15 s.
Priority fail: Background - push-in at 11-15 s; the clip ends on the old tight frame, not the re-composed pin.
Next action: fix start frame

Why: the framing error is in the pinned end keyframe input, not random motion. Check that the run actually used 2026-12-04-roll9-endframe-15.0s-recomposed.png as the 15 s pin. The clip's last frame equals the old tight framing, which points to the wrong file or the pin being ignored. Secondary misses for after that: the hand side repeats roll 6, and the teeth repeat roll 8.
Note: I can't judge how fluid or stiff the motion is from stills beyond "no freezes". LEO's eye at full speed is the real test for stiffness.
Last frame extracted: generator-runs/2026-12-04-15s-take-roll9-lastframe.png

## Correction (2026-12-04, after Selene's check)
Background should be PASS. The clip does end on the re-composed pin: the mean abs diff of the last frame is 2.71 vs 2026-12-04-roll9-endframe-15.0s-recomposed.png and 12.15 vs the old roll 8 pin. I misread my side-by-side. The camera is also locked from 11 to 15 s: the moon and pier rail are identical (r9-moon-11v15.png, r9-lower-11v15.png), and the "push-in" was the figures leaning in during the turn. Revised priority fail: Blindfold - hands reversed and the cloth vanishes ~4.5-5 s. Revised next action: edit beat or emotion line only (the same hand swap as roll 6, a second miss).
