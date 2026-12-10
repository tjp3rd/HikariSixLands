<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Roll C rebuild research (2026-12-07, ~3:25 PM ET)
Sources: X search via the 'x' connector (recent posts on Grok Imagine camera, keyframes, consistency), Kuro's "Grok Imagine Video 1.5 prompting guide" (meetkuro.com), METAGROK "Pin first and last frames", Layer help "Prompt Grok Imagine for image-to-video", pippit / versely locked-off-shot posts, rasgo / aistheticos hairstyle-consistency posts.

## What mattered
- **Negatives get ignored** (xAI doc, Kuro tested it). Write the wanted state.
- **Camera lock as an end-state claim.** "The framing at N seconds is identical to the framing at 0 seconds: same crop, angle, lens, distance" held framing in Kuro's tests, while push-in limits were ignored. Words like reveal, follow, closer or face-focused also invite moves.
- **last_frame pins the ending exactly** (1.5 model, works with references, 720p cap). That's the strongest fix for the end state: hair profile, armor, eyes open, no kiss.
- **Garment detail survives at the object level**, while threads and fine detail get repainted. Give the armor as one object, "plate with a thick gold rim", and say what sits under it, so fringe has no slot.
- **Hairstyle consistency:** spec the parts you can inspect (where it sits around the ear, the shape at the back), give a side reference a defined role, and keep the trait words exact. A side reference that itself shows plaiting near the ear seeds the side plait.
- **Audio is mixed to the camera:** the voice drops when the face turns away. Keep the line while she faces the lens (8-11 s) and the turn after it.
- **Image-to-video:** describe only what changes. The first frame fixes identity and costume, so fixing the armor in frame 0 beats asking the model to change it.

## Diagnosis of A and B
- **Side plait (A and B):** both prompts said "braid" twice inside the profile description and cited the sheet side-head crop. The model drew a plait where the word sat. Roll C keeps "braid" only in the canon, drops that crop, describes "one smooth sheet of hair from the crown to the nape", and pins it in the end frame.
- **Fringe (B):** the start frame had the fringed epaulet, and image-to-video keeps frame-0 costume. Fixed by editing frame 0.
- **Push-in (B):** no end anchor. "Final second framed like the first" alone wasn't enough. Fixed with the end pin plus the end-state framing claim.
- **Tear (B):** "the last perfect moment before tragedy", "trembling smile" and "moonlight catchlights" read as grief and wet eyes.
- **Near-kiss (A and B):** "leaning a little toward him" and "one slow blink" at the end turned into a kiss with closed eyes.
- **Cloth on the neck (B):** "lowers behind her right shoulder... slides down over her hair" put the cloth path through her neck. Also, the model mirrors hands: the cloth ends up in his left (frame-right) hand, as in rolls 6, 9, 10 and C1.
