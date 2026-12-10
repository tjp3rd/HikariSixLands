<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Roll C, full 15 s rebuild (2026-12-07, ~3:20-3:50 PM ET). LEO. 3 generations used (budget 3).

## Pins
- Start: `pins/C-start-armor-comp-v1.png`. A GenerateImage edit of LEO frame 0 with the armor crop (`pins/C-start-armor-edit-raw.jpg`); only the shoulder box x250-435, y235-395 is composited back onto the real frame (`pins/composite.py`). Preview: `pins/C-start-armor-preview.png`.
- End (C1): `pins/C-end-pin-15.0s.png`. Spliced-A frame 294 (12.25 s, profile, eyes open, before the lean). The hair comes from a head-crop edit (`pins/C-end-head-hair-edit-raw.jpg`, box x640-812, y222-520) and the armor from the full-frame edit (box x185-360, y300-470). Built with `pins/end-compose.py`; previews in `pins/C-end-pin-*-preview.png`. Note: the figures are about 1.2x larger than in frame 0, though the background and moon are identical (LEO's take has them step closer).

## Rolls
1. **C1** `2026-12-07-rollC1-full15s.mp4`. Full 15 s, prompt `roll-C-prompt.txt` (8 line changes vs B, see `roll-C-diff-notes.md`). image_path is the start pin, last_frame_path the end pin, refs: armor crop, hair crop, Madeline sheet, Olaris sheet. 720p, 3:2. Results:
   - Passed: hair profile, armor, camera, eyes open at the end, no tears.
   - Failed the cloth: at 2.25-2.75 s it's draped down across her neck and chest, and it's still in his frame-right hand out to the side until ~5.5 s.
   - Teeth show while she speaks at 10-11.5 s.
2. **C2** `2026-12-07-rollC2-section-0-6s.mp4`. One variable: the cloth choreography. Hands swapped to match the model's mirroring: his frame-left hand releases, and the frame-right hand carries the cloth up and back and drops it. 0-6 s section, start pin to C1's 6.0 s frame (`pins/C2-end-pin-C1-6.0s-frame144.png`). Prompt `roll-C2-section-0-6s-prompt.txt`. Results:
   - Passed: the cloth never touches her face, neck or chest.
   - Partial: his arm extends out to frame right at 2-3.5 s and drops the cloth beside her hip on frame right at ~3.75 s. It goes out of view behind her by 4.0 s, so it lands at her side and behind rather than straight down her back.
   - Eyes open at ~5.0 s.
   - Splice: `C-splice.sh` gives `2026-12-07-rollC-spliced.mp4`.
3. **C3** `2026-12-07-rollC3-section-8-13s.mp4`. One variable: speech wording ("lips soft and nearly together... opening only a narrow sliver around each word"), to fix the teeth. 8-13 s section pinned at both ends to spliced frames 192 and 312. Prompt `roll-C3-section-8-13s-prompt.txt`. Results:
   - Smaller mouth; the voice is in its own audio at 8-11 s.
   - Final: `C-final-splice.sh` gives **`2026-12-07-rollC-FINAL.mp4`** (1088x720, 24 fps, 361 frames, 15.04 s, audio C1 + C3 + C1) and `-silent.mp4`.

## Final frame check (rollC-FINAL)
- Braid: from 12 to 15 s her left side is a smooth, loose sweep from the temple over the ear. The one braid gathers low behind the ear and nape and hangs down her back. There's no plait along the side, no braid over the front of her shoulder, and one flower cluster on the visible side. PASS.
- Armor: from 0 to 15 s, silver plate with a gold rim and filigree, no fringe, consistent. The model also gave him armored forearms and a larger pauldron than the crop. PASS.
- Camera: the moon, ocean and railing stay put. The seams at 6.0 s, 8.0 s and 13.0 s show no jump (frame diff ~1-4, no spike). The figures grow about 1.2x over 12-13 s as they move toward each other (the end pin's scale); the camera itself doesn't move. Olaris's face stays fully in frame. PASS on the camera; the figure scale change is worth flagging.
- Tears or wet eyes: none seen. Sparkle glints: none seen. Teeth: reduced but not zero; a small upper-teeth hint shows in her smile at ~9.5-11 s. PARTIAL.
- Cloth: covered under C2 above. It never touches her face, neck or chest, but it drops at her frame-right side rather than straight behind her back. PASS on the neck rule, PARTIAL on "falls behind".
- Ending: eyes meet at ~12.5 s and stay open to 15 s, in profile, with a soft closed-lip smile and no kiss. Their faces are close, as in the pin. PASS.
- Timeline: blindfold 0-4 s; eyes open ~4.75-5.0 s; awe and looking around 5-8 s; the line 8-11 s; turn 11-12.5 s; eyes meet 12.5-15 s. PASS, though the turn is quick.
