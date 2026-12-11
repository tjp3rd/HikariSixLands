<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# APPROVED CANON v2 (The Coordinator - Orin, Nov 30 2026) - supersedes the canon in cold-open-workflow/30Tics-blindfold-workflow.md

Coordinator decisions on Prompt Scout's 5 conflicts:
1. Positive phrasing only (no 'no boat', 'no pan'); Grok Imagine has no negative field. ADOPTED.
2. Blindfold sentence moved OUT of the canon and into the Clip 1 / single-take BEAT line, so it can't reappear in Clips 2-3. CHANGED.
3. Canon identical in every clip; Clip 3 braid note lives in its continuity line. ADOPTED.
4. Lift, taut and aside all in Clip 1; first fallback if the blindfold fails is the old split (aside moves to start of Clip 2). ADOPTED.
5. No clothing sentence; clothing comes from the start frame. ADOPTED.

# 30Tics Cold Open: Blindfold Removal, Final Prompt Set (Prompt Scout, Nov 30, 2026)

Target model: Grok Imagine (grok-imagine-video-1.5 image-to-video). Grok Imagine has no negative-prompt field, so every line here is phrased positively. Research and sources are in `2026-11-30-prompt-research.md` in this folder.

**Sample status:** I could not find Blindfold.mp4 or a still from it on the box. I checked the workspace, the home directory, a full-disk search and the bot-files attachments path, which does not exist. So I extracted no frames, and nothing below describes the sample beyond the profile canon. The Generator has to supply the frame-0 still.

---

## 1. Canon block (paste word for word, unchanged, in every clip)

```
Anime style, night. A wooden pier at night, with the open ocean on the left and a dense field of purple flowers on the right. Above, a swirling purple galaxy sky with one large moon on the right. Olaris stands behind Madeline; he has long brown hair, blue eyes, and an ornate blue and gold coat with epaulets and a cape. Madeline has long blonde hair with purple flowers clustered on the right side of her head, and a single thick blonde braid hanging down her back behind her right shoulder; the left side of her hair falls loose and unbraided. Warm moonlight with only an extremely subtle purple tint. Locked camera; the framing stays exactly as in the first frame. Warm, intimate tone.
```

---

## 2. Three-clip set (default)

Total length is 5 + 4 + 5 = 14 s, against the sample's ~14.1 s. If the Grok app only offers preset lengths (third parties report 6 / 10 / 15 s), generate 6 s clips and trim them in the edit.

To grab a last frame: `ffmpeg -sseof -0.1 -i clipN.mp4 -frames:v 1 -q:v 2 clipN-last.png`

### CLIP 1: lift, taut, aside (5 s)
**Start image:** frame 0 of Blindfold.mp4 (Madeline blindfolded, Olaris behind her). Grab it with `ffmpeg -i Blindfold.mp4 -frames:v 1 -q:v 2 frame0.png`.
```
[CANON BLOCK]

BEAT: Madeline's eyes are closed beneath a blindfold of one intact piece of solid black cloth. 0-2s: Olaris raises both hands to the blindfold and slowly, deliberately lifts the cloth straight up off her eyes. 2-3.5s: he draws the cloth taut between his two hands, the black fabric pulled smooth and straight. 3.5-5s: he carries it aside in one gentle, unhurried arc and out of frame. Her eyes stay softly closed. The movement feels gentle and quietly magical.

PHYSICS: The cloth has soft weight and stays one continuous piece; it bends gently at his fingertips and runs straight when taut. His fingers keep a light, steady grip on both ends. Her hair and her single braid settle naturally as the cloth lifts.

CONTINUITY: The pier, the ocean on the left, and the flower field and moon on the right stay exactly where they are; the ocean and flowers move only with a gentle breeze.

Sound: soft ocean waves, a faint breeze through the flowers, the quiet rustle of cloth; ambient sound only.
```

### CLIP 2: held face beat, wonder (4 s)
**Start image:** last frame of the passed Clip 1 (cloth out of frame, eyes still closed).
```
[CANON BLOCK]

BEAT: The shot holds steady on Madeline. 0-1s: her eyelids flutter, then slowly open. 1-2s: her eyes adjust to the moonlight with one soft blink, and small bright catchlights appear in them. 2-4s: her lips part softly and her brows lift slightly; she stays still, held in quiet, open-mouthed wonder. Olaris stands calmly behind her.

EMOTION: Quiet wonder, carried by small physical changes: eyelids, catchlights, softly parted lips, slightly lifted brows. Her face stays gentle and calm.

CONTINUITY: The pier, the ocean on the left, and the flower field and moon on the right stay exactly where they are; the ocean and flowers move only with a gentle breeze.

Sound: soft ocean waves and a faint breeze; ambient sound only.
```

### CLIP 3: gaze turns, eyes meet (5 s)
**Start image:** last frame of the passed Clip 2 (eyes open, wonder already on her face).
```
[CANON BLOCK]

BEAT: 0-1.5s: still in soft wonder, Madeline's eyes move first, glancing upward and to the side toward Olaris. 1.5-3s: her head turns slightly to follow her eyes. 3-5s: her gaze meets Olaris's eyes and they hold the look, both still and calm. Olaris looks down into her eyes with a gentle, steady gaze.

EMOTION: Her lips stay softly parted and her brows slightly lifted; moonlight catchlights shine in both their eyes. Quiet, tender recognition.

CONTINUITY: Her single braid stays behind her right shoulder as her head turns. The pier, the ocean on the left, and the flower field and moon on the right stay exactly where they are; the ocean and flowers move only with a gentle breeze.

Sound: soft ocean waves and a faint breeze; ambient sound only.
```

---

## 3. Single-take version (14 s)

Use this only when the model accepts a start frame and can run 14 s. grok-imagine-video-1.5 does both: duration 1-15 s, and the image becomes the first frame. Try it once or twice. If the lift, the held face beat, the braid or the background slips, go back to the 3-clip set, as the workflow's Rule 2 says.

**Start image:** frame 0 of Blindfold.mp4. **Duration:** 14.
```
[CANON BLOCK]

ONE CONTINUOUS SHOT.

BEAT: Madeline's eyes are closed beneath a blindfold of one intact piece of solid black cloth. 0-2s: Olaris raises both hands to the blindfold and slowly, deliberately lifts the cloth straight up off her eyes. 2-3.5s: he draws the cloth taut between his two hands, the black fabric pulled smooth and straight. 3.5-5s: he carries it aside in one gentle, unhurried arc and out of frame. 5-6s: her eyelids flutter, then slowly open. 6-7s: her eyes adjust to the moonlight with one soft blink, and small bright catchlights appear in them. 7-9s: her lips part softly and her brows lift slightly; she stays still, held in quiet, open-mouthed wonder. 9-10.5s: her eyes move first, glancing upward and to the side toward Olaris. 10.5-12s: her head turns slightly to follow. 12-14s: her gaze meets Olaris's eyes and they hold the look, both still and calm.

PHYSICS: The cloth has soft weight and stays one continuous piece; it bends gently at his fingertips and runs straight when taut. His fingers keep a light, steady grip on both ends. Her hair and her single braid settle naturally and the braid stays behind her right shoulder.

CONTINUITY: The pier, the ocean on the left, and the flower field and moon on the right stay exactly where they are; the ocean and flowers move only with a gentle breeze.

Sound: soft ocean waves, a faint breeze through the flowers, the quiet rustle of cloth; ambient sound only.
```
API option (1.5 only, from the official docs): you can pin mid-clip `keyframes` (up to 4, on a 1/3 s grid), for example a still with eyes open at ~7 s. Pins work best when they are made from the same still with image editing. Do this only if such a still exists. Never invent one.

---

## 4. What to change first when the Reviewer flags something

These follow the workflow rules: change the beat, emotion, physics or continuity line or the start frame, and never the canon block.

**Braid flagged** (second braid, braid on the left, pigtails)
1. Check frame 1 of the clip. If the braid is already wrong in the start image, fix the start frame. Prompts cannot repair it.
2. Clip 3 is the most likely to fail, because the head turn shows angles the start image doesn't. Make the turn smaller ("turns her head a few degrees") and keep the eyes-first wording.
3. API only: run 1.5 reference-to-video, with `image` as the pinned first frame plus one back-view reference of Madeline's hair, and refer to it in the continuity line ("her braid matches <IMAGE_1>"). The official docs support image + reference_images on 1.5.
4. If the braid still fails, shorten the clip to 4 s.

**Background flagged** (sides swapped, boat, extra moon, harsh purple)
1. Check that the start frame is correct and that it is the real last frame of the passed clip, not a re-render.
2. Remove any motion word that could read as a camera move ("follows", "turns toward us"). Leave the Locked-camera sentence and the continuity line in place.
3. Shorten the prompt. Cut the Sound and Physics lines first. The official Grok Imagine guide says: "If a prompt fails, make it shorter."
4. If purple reads harsh, check the start frame's grade. The canon already says "extremely subtle purple tint", so leave it alone.

**Blindfold physics flagged** (tears, vanishes, one hand, drifts sideways first)
1. Split the beat: lift-and-taut only in Clip 1 (5 s), then "carries it aside and out of frame" at the start of Clip 2. This is the current workflow export's split.
2. Give each hand an end: "his left hand holds the left end, his right hand holds the right end."
3. Slow the beat down with more seconds per action. Keep "lifts straight up" as its own sentence before "taut".
4. Never use the words remove, vanish or disappear (workflow rule).

**Expression flagged** (blank face, grin, over-acting)
1. Over-acted: delete the word "wonder" from the BEAT line and keep only the physical cues ("lips part slightly", "brows lift slightly").
2. Blank or fading: shorten Clip 2 to 3-4 s, and add one late event so the face has something to arrive at ("at 3s, a single slow blink").
3. Grin: replace "lips part softly" with "lips part softly, mouth relaxed and open."
4. Eye contact misses in Clip 3: name the target ("toward Olaris's eyes, above and behind her") rather than a direction alone.

---

## 5. Open risks and tips for the Generator
- **Long canon versus motion.** Runway and the Grok Imagine model readme both say re-describing the image can reduce motion. If the lift comes out timid, the canon is not the problem. Make the BEAT verbs stronger and more specific.
- **The blindfold sentence in Clips 2-3.** "The blindfold is one intact piece of solid black cloth" stays in the canon even after the cloth has left the frame. Watch for the blindfold reappearing over her eyes or in Olaris's hands. If it does, report it to The Coordinator - Orin; don't edit the canon yourself.
- **Wrong character doing the action.** In a Grok Imagine side-by-side, a trait from one subject was given to another (Frieren "grows the fangs"). Check that Olaris's hands, not Madeline's, hold the cloth.
- **Face drift across takes.** The Grok Imagine team reports occasional face drift even with a character prompt. Compare takes side by side.
- **Extend versus fresh image-to-video.** Extend continues from the last frame without a seam, but it runs on the older grok-imagine-video at 720p max. Fresh 1.5 image-to-video from the last frame gives 1080p but can leave a seam. Pick one method and use it for all three clips.
- **The app is not the API.** Durations and 1080p differ between the app and the API. Confirm what the Generator's surface offers before timing the beats.
- **Clothing.** The profile canon does not describe Madeline's clothing, so the prompt relies on the start image. Check that it matches the character sheets.

---

## 6. Short rationale
See section 5 of `2026-11-30-prompt-research.md` for the full phrase-to-evidence map. In brief:
- **Positive "Locked camera" wording.** Runway Gen-4 guide (verified) and Replicate grok-imagine-video readme, "Negative prompts don't work" (verified).
- **Timestamped beats.** Sora 2 guide (Oct 6, 2025, verified) and a Grok anime image-to-video prompt + result (an X post, Nov 5, 2026).
- **Physics line for the cloth.** Official imagine Odyssey guide (Oct 27, 2026, verified) and Blurbly Kling tests (Oct 19, 2026, verified).
- **Physical face cues and eyes-before-head.** Versely (Aug 20, 2026, anecdotal) and Google Veo guide (verified).
- **Continuity line and canon word for word.** DreamBench (Nov 1, 2026, secondary) and the Odyssey fixed character prompt (verified).
- **14 s single take.** xAI docs, 1-15 s on 1.5 (Nov 23, 2026, verified).

## 7. Workflow conflicts flagged (not resolved here)
See section 0 of the research file. In short:
- The workflow canon uses negative phrasing.
- The blindfold is missing from the workflow canon.
- The Clip 3 canon text differs from the other clips.
- The beat split differs from the brief.
- The workflow canon adds a clothing line that is not in the profile.

The Coordinator - Orin should decide which canon is authoritative.

---

## ADDENDUM 2026-12-04 (LTO, IGS Level 2): hair corrected to match LEO's start image
Decision: `Legends/decisions/2026-12-04-LTO-L2-canon-v2-hair-per-start-image.md` (basis: LEO A4, `Legends/decisions/2026-12-04-DECISION-15s-take-questions.md`).
The text above is left as approved. Where it describes Madeline's hair, read it as follows:
- Canon block hair sentence → "Madeline has long platinum-blonde hair with purple flowers on both sides of her head, and a single thick braid falling forward over her left shoulder; the hair on her right side falls loose to her shoulder."
- "behind her right shoulder" in the Clip 3 continuity line and the single-take physics line → "forward over her left shoulder".
- §4 "Braid flagged": a braid forward over her left shoulder is now correct; fail a second braid or a braid behind her / on her right shoulder.
Current 15 s single-take prompt (LEO-approved length and beats): `lto/2026-12-04-15s-take-prompt-and-run-plan.md`.
