<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

## Reviewer notes (Vesper)
_Source of truth for the reviewer side. It gets merged into generator-runs/LEARNINGS-what-works-what-doesnt.md and is updated after every card._

### Checks that caught real problems (keep doing these)
- **Head crops every 0.125 s through any head turn** (ffmpeg fps=8 on a head crop). This is what finally caught the plait on the side of her head and under the flower (rolls 6, 6b, 7), and it confirmed the braid fix from roll 8 on.
- **Cloth crops at 4-6 fps from ~1.5 to 6 s.** These caught the reversed cloth hands, with the cloth in his LEFT hand (frame right), three times: rolls 6, 9 and 10. They also caught the cloth vanishing or merging into his coat instead of visibly dropping behind her back (6b at ~3.0-3.5 s, roll 9 at ~4.5-5 s, roll 10 dropping out of frame bottom-right at ~5.75 s).
- **Mouth crops at 6 fps from 8 to 12 s.** These caught teeth in the smile on rolls 8, 9 and 10.
- **Face/eye crops at 4 fps.** These caught the late eye-open (roll 10 at 6.75 s vs the 4.5 s target) and confirmed there was no look-around.
- **Audio silencedetect (-35 dB, 0.25 s)** gives the speech windows to time each line. There's no transcription, so phrases are labeled by order.
- **Pixel diff of the last frame vs the pin** (PIL ImageChops mean). It proved roll 9 ended on the re-composed pin (2.71, vs 12.15 for the roll 8 pin).
- **scdet** over the frame range around a splice seam.

### Calls I got wrong, and why
- **Missed plait on roll 6 / 6b (LEO caught it).** I judged the braid from a single last frame and a 1 fps sheet, and the plait shows only mid-turn. Fix: 0.125 s head sheets over the whole turn, every time.
- **"Push-in" on rolls 7, 8 and 9, and correction 2 on roll 6. All wrong.** I measured how big the figures were between 11 and 15 s, but the figures lean toward the camera during the turn while the camera stays still. The moon-crop diffs from 11 to 15 s were 6.13 / 6.19 / 5.76 / 5.72 (rolls 6/7/8/9), which means locked. Only roll 6c had a slight drift (~16). Fix: judge the camera only from background-only crops (moon/sky, rail), never from figure size.
- **Roll 9 "end frame doesn't match the pin". Wrong.** I eyeballed a side-by-side. The pixel diff showed the pin was applied. Fix: always do the pin check numerically.
- **Roll 8 blindfold marked pass.** Its frames 0-95 came from 6b, which had already failed on the cloth merging into his coat. Fix: in a spliced take, carry over any earlier fail from the reused frames.
- **The video-analysis subagent's descriptions were unreliable** on braid and hands. Fix: score only from my own ffmpeg frame grabs.

### What fails, so it's never reused
- Prompt wording alone doesn't fix the cloth hand. Three identical reversals, so it needs a method change (cloth beat as its own clip with a keyframe of the correct hands), or LEO accepts the mirrored choreography.
- Re-describing the braid in prose didn't stop the side plait. Fixing it in the end-frame/pin image did (roll 8 on).

### What works, to build on
- Pinning the end frame (roll 8's braid-fixed pin, roll 9's re-composed pin) holds the hair and framing.
- A locked camera: it has held in every roll except 6c.
- Roll 9 is the emotion gold standard (serene under the blindfold, soft wonder). Keep it, minus the teeth. Not roll 10: LEO said "the emotion got lost in this one".

### Every review from now on
1. Read the ledger first.
2. Make a 1 fps overview sheet.
3. Make head crops every 0.125 s across every head turn (braid and side plait).
4. Make cloth crops at 4-6 fps (which hand, intact, exit path).
5. Make face, eye and mouth crops (eye-open time, teeth, tears, glints, held wonder).
6. Check the camera with a background-only crop diff (~4-6 = locked).
7. Check the seam with scdet and a side-by-side of the frames around it.
8. Diff the last frame against the pin numerically.
9. In a splice, carry over any failure from the reused frames.
10. Add this card's lessons to the ledger.
11. **Inner-eye shadows / eye area (LEO, 2026-12-07; corrected per LEO):** check Madeline's whole eye area, including any dark patches above her inner eyes, between the brow and the upper lid. Judge it against Legends/assets/2026-12-04-LEO-references/madeline-character-sheet.jpg and the RIGHT panel of generator-runs/2026-12-07-imagine-take/leo-ref-armor-v2-with-fringe-and-hair-profile.png (LEO's latest example). Do NOT judge it against the start image or earlier rolls. Put matching reference crops first in each 4 fps eye-crop sheet, from eye-open through 15 s. Any darkening or eye-area shape not in those references is a Wonder/gaze (face) fail.

### A/B 2026-12-07 (Vesper)
- **Side plait came back in both A and B.** A's 9-15 s section redo (meant to remove it) still shows the thin braided strand along the side of her head from about 10 s, same as LEO's take. B (new hair-profile ref) has it too. Lesson: a section redo with the same prompt doesn't remove the side plait. Pin the hair in a frame image (roll 8 method). Check it with side-by-side head crops against the source take (`2026-12-07-LEO-A-B-sidehead-10-15-v1.png`).
- **"Push-in" in B was wrong as a description.** The moon changes from a huge edge-cut moon (0-6 s) to a smaller full moon (8-15 s) while the figures get bigger. A zoom would scale both the same way, so this is a background redraw. New check: track the moon's limb position and size over time, and check whether the background and figures scale in the same direction before calling a camera move.
- **A's seam at 9 s is soft** (a 3-frame crossfade, about 4.6 vs 2.3 normal diff). No visible jump.
- **Cloth in A and B comes down in front of her face** and across the front of her body, not behind her right shoulder and back. In B a long tail streams to frame right. New cloth fail type to add to the cloth checklist: the cloth passing across the face.
- **Splice carry-over:** A's teeth (about 7.5-8 s, near 9 s) and cloth path are LEO's 0-9 s frames, so they're carried into A. Score reused frames against the source.
- **B armor meets LEO's armor rule** (epaulet shape, gold rim and fringe kept; filigree on the silver top). A armor is LEO's take, as intended.
- **End of both:** eyes closed, foreheads/faces almost touching (near-kiss), not eyes meeting.

