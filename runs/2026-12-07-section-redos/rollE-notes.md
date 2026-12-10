<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Roll E (2026-12-07, ~4:10-4:40 PM ET). LEO  (gaze) and  (emotional gravity). 3 generations used (budget 3).

## Choice of section
D's gaze across 4-12 s (`checks/D-gaze-4-11.75s.png`): eyes closed to 5.0 s, then looking UP and up-left from 5.5 s through ~10.5 s, which covers D3's line too. She faces forward only at ~11.0-11.5 s. An 8 s out point would start the line looking up, so the section is **4.5-11.5 s (7 s)**: in = D-final frame 108 (4.5 s, eyes closed, serene), out = frame 276 (11.5 s, facing forward, closed smile). Trade-off: the line is regenerated as well.

## Rolls
1. **E1** `2026-12-07-rollE1-section-4.5-11.5s.mp4`, prompt `roll-E1-section-4.5-11.5s-prompt.txt`. Built from D2/D3 section wording. The canon, CAMERA, framing, armor (REFERENCES), hair and MOTION lines are word for word from roll D. Changed only the gaze and the emotion, on LEO's explicit ask :
   - Gaze, added to the eye-open line: "As her eyelids lift, her gaze is level, looking straight out ahead at the ocean and the moonlit horizon in front of her, her chin level."
   - Gaze, new 1.5-4 s look-around: "Her gaze rests straight ahead on the moonlit horizon, then her head and eyes turn slowly and gently to one side across the ocean (FRAME LEFT), and then slowly across to the other side, over the purple flower field and the great moon glowing above it on FRAME RIGHT, her chin level the whole time."
   - Gaze, line: "her gaze settling straight ahead on the horizon in front of her, her chin level"; 6.5-7 s: "her eyes begin to turn toward Olaris".
   - Emotion (deepened from roll 9 gold, facial actions only): "pure awe after one soft breath in, her lips parting gently, her brows lifting in soft arcs, her eyes widening and softening with deep warmth; then love with softly lifted cheeks warming into a tender smile of awe… a quiet, overwhelming love and wonder at the beauty in front of her", plus the same words in the 1.5-4 s beat.
   - Result: gaze level and forward with a slight drift to frame left; line from ~7.5 s; small teeth hints at ~7.75-8.25 s and ~9.0 s.
2. **E2** `2026-12-07-rollE2-section-7.5-11.5s.mp4`. One variable: the line gets its own 4 s section (the D3 method), pinned E1 7.5 s to D f276, with gaze-forward wording. Result: gaze forward, but teeth at ~8.5-9.0 s and ~9.5-9.75 s. Not better.
3. **E3** `2026-12-07-rollE3-section-7.5-11.5s.mp4`. One variable: roll D's emotion line back in place of the deepened one, to test whether it caused the teeth. Result: the same teeth at ~8.5-9.75 s. So the emotion wording isn't the cause. (Hypothesis: a front-facing mouth shows teeth that the upward profile of D3 hid.)
- Final: `E-final-splice.sh` builds roll D with E1 over 4.5-11.5 s (fewest seams; teeth comparable to E2/E3). Output **`2026-12-07-rollE-FINAL.mp4`** (1088x720, 24 fps, 361 frames, 15.04 s; audio D + E1 + D) and `-silent.mp4`. Seams at 4.5 s and 11.375 s show frame diffs of 1.6-3.6, no spike.

## Frame check (final, 0.25 s steps: `checks/EF-gaze-4-12.75s.png`)
- Gaze not looking up at the reveal: PASS. Eyes level and forward from the opening (~6.0 s) through the line. They lift only at the turn toward Olaris, ~12.0-12.5 s.
- Side to side: PARTIAL/FAIL. There's only a slight drift toward frame left at ~6.5-7.5 s, and no clear second sweep to frame right.
- Eye-open timing: FAIL vs target. Closed to ~5.75 s, open by ~6.0 s. That's later than D (5.0-5.8 s) and the lift is quick.
- Emotion: parted-lip awe 6-7.5 s, then blush and tender smile 8.5-11 s. Comparable to D. Honestly, it isn't clearly stronger at the first look, where D had a blush and soft smile at ~5.5-6 s. LEO to judge.
- Teeth: small upper-teeth hints at ~7.75-8.25 s and ~9.0 s. PARTIAL (D's 7.5-11.5 s had none clearly visible).
- Tears or glints: none seen. PASS.
- Armor (5, 8, 10, 12.5 s crops): start-image epaulet with rim and fringe, filigree top. PASS.
- Braid and ending: unchanged from D (11.5-15 s are D frames). PASS.
