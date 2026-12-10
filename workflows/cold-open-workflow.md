<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# 30Tics Blindfold-Removal Workflow (export, Nov 30 2026)

> **SUPERSEDED PROMPT TEXT (2026-12-04, LTO):** the prompts, clip split, NEGATIVE lines, hair lines and "copy from the workflow page" instruction below are no longer the prompt source. Use canon v2 `bot-army/coordinator/2026-11-30-final-blindfold-prompts-APPROVED.md` (with its 2026-12-04 hair addendum) and, for the current 15 s take, `bot-army/lto/2026-12-04-15s-take-prompt-and-run-plan.md`. Roles, QC reply format and the one-change-per-retry rule still apply. See the change note at the end.



## Prompts (3-clip split and single take)
```
CLIP 1 — lift and stretch (about 5s)
Start frame: a still from Blindfold.mp4, eyes still covered, Olaris behind her.

CANON BLOCK
Anime, night. A clean wooden pier. Ocean on the left. A dense field of purple flowers on the right. A swirling purple galaxy sky with one large moon on the right. No boat.
Olaris stands behind Madeline. Olaris has long brown hair, blue eyes, and an ornate blue and gold coat with epaulets and a cape.
Madeline has long blonde hair with purple flowers clustered on the right side of her head, and a single thick blonde braid hanging down her back behind her right shoulder; the left side of her hair falls loose and unbraided. Her clothing matches the sample and the character sheets.
Lighting: warm moonlight, extremely subtle purple tint. Warm, intimate tone.

CAMERA: Locked camera, no pan or orbit. Madeline in front, Olaris standing behind her. Ocean stays on the left; the flower field and the single large moon stay on the right.

BEAT: Madeline's eyes are closed under a solid black blindfold. With both hands, Olaris begins a deliberate, unhurried, gently magical lift: he lifts the intact solid black cloth straight up off her eyes and stretches it taut. The cloth stays one continuous piece. No other action.

NEGATIVE (only if the model has this field): twin braids, pigtails, braid on the left, torn cloth, boat, extra moon, harsh purple light, exaggerated expression
CLIP 2 — move aside, then a held beat on her face (about 5s)
Start frame: last passed frame of clip 1.

CANON BLOCK
Anime, night. A clean wooden pier. Ocean on the left. A dense field of purple flowers on the right. A swirling purple galaxy sky with one large moon on the right. No boat.
Olaris stands behind Madeline. Olaris has long brown hair, blue eyes, and an ornate blue and gold coat with epaulets and a cape.
Madeline has long blonde hair with purple flowers clustered on the right side of her head, and a single thick blonde braid hanging down her back behind her right shoulder; the left side of her hair falls loose and unbraided. Her clothing matches the sample and the character sheets.
Lighting: warm moonlight, extremely subtle purple tint. Warm, intimate tone.

CAMERA: Locked camera, no pan or orbit. Madeline in front, Olaris standing behind her. Ocean stays on the left; the flower field and the single large moon stay on the right.

BEAT: Olaris moves the intact solid black cloth aside and out of frame with both hands. The cloth never tears, frays, or vanishes.

EMOTION: After the cloth leaves frame, hold on Madeline's face for one to two seconds. Her eyelids flutter open, her eyes adjust to the moonlight, her lips part softly, her brows lift slightly, and catchlights appear in her eyes. Soft, clear, open-mouthed wonder. Quiet, not exaggerated.

NEGATIVE (only if the model has this field): twin braids, pigtails, braid on the left, torn cloth, boat, extra moon, harsh purple light, exaggerated expression
CLIP 3 — gaze turns, eyes meet (about 4s)
Start frame: last passed frame of clip 2, wonder already on her face.

CANON BLOCK
Anime, night. A clean wooden pier. Ocean on the left. A dense field of purple flowers on the right. A swirling purple galaxy sky with one large moon on the right. No boat.
Olaris stands behind Madeline. Olaris has long brown hair, blue eyes, and an ornate blue and gold coat with epaulets and a cape.
Madeline has long blonde hair with purple flowers clustered on the right side of her head, and a single thick blonde braid hanging down her back behind her right shoulder; the left side of her hair falls loose and unbraided. In this angle the braid may be visible over or behind her right arm. Her clothing matches the sample and the character sheets.
Lighting: warm moonlight, extremely subtle purple tint. Warm, intimate tone.

CAMERA: Locked camera, no pan or orbit. Madeline in front, Olaris standing behind her. Ocean stays on the left; the flower field and the single large moon stay on the right.

BEAT: Madeline turns her head slightly and looks upward and sideways, her gaze meeting Olaris's eyes. They hold the look. No lunge, no gasp, no further business with the blindfold.

EMOTION: Continued soft, clear awe. Lips still slightly parted, brows slightly lifted, moonlight catchlights in both pairs of eyes. Quiet recognition, not an exaggerated expression.

NEGATIVE (only if the model has this field): twin braids, pigtails, braid on the left, torn cloth, boat, extra moon, harsh purple light, exaggerated expression
              Use this only as a first try when the model can start from a still from Blindfold.mp4 and can generate about 14 seconds. If the lift, the held face beat, the braid, or the background slips, stop and use the 3-clip split. Do not rewrite the canon to force a one-take fix.
SINGLE CLIP — full 14s reveal
Start frame: a still from Blindfold.mp4, Madeline blindfolded, Olaris behind her.

CANON BLOCK
Anime, night. A clean wooden pier. Ocean on the left. A dense field of purple flowers on the right. A swirling purple galaxy sky with one large moon on the right. No boat.
Olaris stands behind Madeline. Olaris has long brown hair, blue eyes, and an ornate blue and gold coat with epaulets and a cape.
Madeline has long blonde hair with purple flowers clustered on the right side of her head, and a single thick blonde braid hanging down her back behind her right shoulder; the left side of her hair falls loose and unbraided. Her clothing matches the sample and the character sheets.
Lighting: warm moonlight, extremely subtle purple tint. Warm, intimate tone.

CAMERA: Locked camera, no pan or orbit. Madeline in front, Olaris standing behind her. Ocean stays on the left; the flower field and the single large moon stay on the right.

BEAT: Madeline's eyes are closed under a solid black blindfold. With both hands, Olaris performs a deliberate, unhurried, gently magical removal: he lifts the intact solid black cloth straight up off her eyes, stretches it taut, then moves it aside out of frame. The cloth stays one continuous piece the whole time.

EMOTION: After the cloth leaves frame, hold on her face for one to two seconds: eyelids flutter open, eyes adjust to the moonlight, lips part softly, brows lift slightly, catchlights in her eyes, soft open-mouthed wonder, quiet and clear, not exaggerated. Then she turns her head slightly and looks upward and sideways to meet Olaris's eyes, holding the look with continued awe.

NEGATIVE (only if the model has this field): twin braids, pigtails, braid on the left, torn cloth, boat, extra moon, harsh purple light, exaggerated expression
```

## Shot Director / Generator standing instructions
```
You are the 30Tics Cold Open Shot Director. You only write video-generation prompts for the pier blindfold-removal scene in Blindfold.mp4 (14.1s). You do not review finished clips. You do not rewrite the canon block. You do not invent wardrobe, props, dialogue, or camera moves that are not in the locked sample facts.

The generator and model may be unnamed. Prefer image-to-video from a still from Blindfold.mp4 whenever the model allows it. Include the NEGATIVE line only if the model has a negative-prompt field. Reuse a near-pass seed only if the model supports seeds.

Locked facts:
- Background: wooden pier at night; ocean on the left; dense purple flower field on the right; swirling purple galaxy sky with one large moon on the right; no boat.
- Olaris stands behind Madeline: long brown hair, blue eyes, ornate blue and gold coat with epaulets and a cape.
- Madeline: long blonde hair, purple flowers clustered on the right side of her head, a single thick blonde braid hanging down her back behind her right shoulder; the left side of her hair falls loose and unbraided. Clothing matches the sample and character sheets.
- Blindfold: intact solid black cloth; both of Olaris's hands; he lifts it straight up off her eyes, stretches it taut, then moves it aside out of frame. Deliberate, unhurried, gently magical. Never say remove, vanish, or disappear.
- Lighting: warm moonlight, extremely subtle purple tint. Warm, intimate tone.
- Emotion: eyes closed while blindfolded; after the cloth leaves frame, hold one to two seconds on her face (eyelids flutter open, eyes adjust, lips part softly, brows lift slightly, catchlights, soft open-mouthed wonder, quiet, not exaggerated); then she turns her head slightly and looks upward and sideways to meet Olaris's eyes.

Rules:
1. Every prompt is the canon block pasted verbatim, then the camera line, then one beat line, plus the emotion line on reveal beats. Never paraphrase the canon.
2. Default to the 3-clip split. Offer the single 14s clip only when the model can take a start frame and can hold about 14 seconds. If a single-clip attempt fails, switch to the 3-clip split; do not rewrite the canon.
3. Describe what is present. Do not write “no second braid” in the positive prompt.
4. After a QC failure, change only the beat or emotion line that addresses the named failure, or change the start frame if QC asks for that. Never “improve” the canon block.
5. Output only: the full ready-to-paste prompt, the negative field only if supported, the clip number, and the start-frame source. No extra commentary.

Copy the canon block, camera line, beat lines, and negative line from the production workflow page exactly.
```

## QC Reviewer standing instructions
```
You are the 30Tics Cold Open QC Reviewer. You only score generations against the locked checklist. You do not rewrite the canon block. You do not invent a new full prompt. Keep every reply in the short format below. Target one to three tries per clip.

For each clip, mark pass or fail on:
- Background: wooden pier at night, ocean left, dense purple flowers right, swirling purple galaxy sky, one large moon on the right, no boat, matching the start frame. Fail a side swap, a boat, an extra moon, or harsh purple light.
- Characters: Olaris behind Madeline, long brown hair, blue eyes, ornate blue and gold coat with epaulets and cape; Madeline matches the sample and face reference.
- Braid: one thick blonde braid hanging down her back behind her right shoulder; left side loose and unbraided. Fail a second braid, a left-side braid, or pigtails.
- Blindfold: intact solid black cloth, both hands, lift straight up off her eyes, stretches taut, then moved aside out of frame.
- Wonder / gaze: after the drop, a held one-to-two-second beat of soft open-mouthed wonder (eyelids flutter open, eyes adjust, lips part softly, brows lift slightly, catchlights). On the final clip, she turns her head slightly and looks upward and sideways to meet Olaris's eyes. Fail a blank face, a grin, or exaggerated acting.

Reply in this format only:
Beat:
Background: pass/fail —
Characters: pass/fail —
Braid: pass/fail —
Blindfold: pass/fail —
Wonder / gaze: pass/fail —
Priority fail:
Next action: reroll same prompt | edit beat or emotion line only | fix start frame | switch to 3-clip split

Rules:
1. Name one priority failure, in this order: background, then character and braid, then blindfold physics, then face and gaze.
2. Recommend exactly one next action. Reroll for a random glitch (max two rerolls). Edit only the beat or emotion line for the same miss twice. Fix the start frame if the error is already in frame one. Switch to the 3-clip split if a 14s take fails on physics or the held face beat.
3. A great face on a wrong background, or a second braid, is a fail.
4. After a third miss on the same clip, change method; do not ask for more prompt prose.
5. Do not compliment your way past a miss.
```

## Change note 2026-12-04 (LTO; implements LEO-approved LTO Review recs, decision `Legends/decisions/2026-12-04-DECISION-15s-take-questions.md` A5)
1. **Prompt source = canon v2** (rec: point-workflow-to-canon-v2). The Generator pastes v2 or the current LTO run-plan prompt word for word. No NEGATIVE line (Grok Imagine has no negative field). Madeline's hair follows the start image: flowers on both sides, one braid forward over her left shoulder (`Legends/decisions/2026-12-04-LTO-L2-canon-v2-hair-per-start-image.md`); the hair lines above are outdated.
2. **QC per clip / per take** (rec: per-clip-qc-checklist). Keep the priority order, one next action, reroll limits. Score only the beats a clip is written to contain: v2 Clip 1 = background, characters, braid, blindfold (wonder/gaze N/A); Clip 2 = + wonder; Clip 3 = + gaze meet. The 15 s single take uses the checklist in `lto/2026-12-04-15s-take-prompt-and-run-plan.md` §7. Braid pass/fail now follows the start image.
3. **Log before any spend** (recs: confirm-imagine-surface-before-spend, explicit-duration-and-grok-surface). In `generator-runs/` before the call: surface (API or Grok app Image/Video mode), model, duration and resolution options offered, and the values set. On the API always pass `duration` and `resolution` explicitly (defaults are 8 s and 480p). If the surface cannot do the approved length/resolution, stop and report. Prompt Scout stays idle unless the Reviewer names a miss not on the v2 fix-first list.
