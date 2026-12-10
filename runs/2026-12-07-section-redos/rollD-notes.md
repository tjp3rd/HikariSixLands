<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Roll D (2026-12-07, ~3:50-4:20 PM ET). LEO. 3 generations used (budget 3).

## Pins
- Start `pins/D-start-pin.png`: LEO frame 0, unchanged except the silver top plate inside the gold trim. LEO's v2 reference plate (`ref-olaris-armor-v2-crop.png`, cropped from the left panel of `leo-ref-armor-v2-with-fringe-and-hair-profile.png`) is perspective-warped into a polygon mask of the inner plate, colour-matched, with a 0.8 px feather (`pins/armor-inner-warp.py`). Outline, gold rim, fringe and every other pixel are identical. Preview: `pins/D-start-pin_preview.png` (original | new | reference).
- End `pins/D-end-pin.png`: spliced-A frame 294 plus roll C's hair-only composite (`pins/D-end-haironly.png`), then the same inner-plate warp. It has the real fringed epaulet and no forearm armor. Preview: `pins/D-end-pin_preview.png`. Not re-composed to frame-0 figure scale: cv2/SIFT isn't on the box now, and a figure re-scale without masks would warp the pin. So the ~1.2x figure growth at 12-13 s remains.

## Rolls
1. **D1** `2026-12-07-rollD1-full15s.mp4`: full 15 s. Prompt `roll-D-prompt.txt` (6 line changes vs C, see `roll-D-diff-notes.md`); refs: armor v2 crop, hair crop, Madeline sheet, Olaris sheet; 720p, 3:2. Results:
   - Armor passes 0-15 s.
   - Hair passes; the cloth goes as in C2.
   - Eye-open is still fast: closed at 4.5 s, open by 5.0 s.
   - Teeth show in the smile at ~7.75-9 s.
2. **D2** `2026-12-07-rollD2-section-4-7s.mp4`: 3 s, pinned D1 f96 (4.0 s) to f168 (7.0 s). One variable: the eye-open beat gets its own 3 s section (0-1.5 s slow lift, 1.5-3 s first look with a tender smile of awe). Prompt `roll-D2-section-4-7s-prompt.txt`. Result: eyes closed to 5.0 s, lids lift 5.0-5.7 s, fully open ~5.8-6.0 s, then blush and a soft smile at ~5.5-6 s before the awe "oh".
3. **D3** `2026-12-07-rollD3-section-7.5-11.5s.mp4`: 4 s, pinned D1 f180 (7.5 s) to f276 (11.5 s). One variable: the smile is moved into the cheeks and eyes with closed lips, plus the narrow-sliver speech wording. Prompt `roll-D3-section-7.5-11.5s-prompt.txt`. Its voice is in its own audio (about -14 dB through 7.5-11.5 s).
- Final `D-final-splice.sh` gives **`2026-12-07-rollD-FINAL.mp4`** (1088x720, 24 fps, 361 frames, 15.04 s; audio D1 + D3 + D1) and `-silent.mp4`. Seams at 4.0, 6.875, 7.5 and 11.375 s show frame diffs of 1.6-4.2, with no spike.

## Frame check (final)
- Armor: shoulder crops at 0, 5, 10 and 15 s (`checks/D1-shoulder-0-5-10-15s.png`) show the start-image epaulet shape, gold rim and full gold fringe, with gold filigree on the silver top plate inside the trim. There's no forearm armor. The pattern reads fainter at 10-15 s. PASS.
- Braid: 12-15 s left side smooth and loose, one braid from the nape down her back, one flower cluster. PASS.
- Cloth: lifted at 0-1.5 s; the frame-right hand holds it out to the side at 2-3.75 s and it drops beside her at frame right at ~3.75-4.0 s. It never touches her face, neck or chest, but it lands at her side (F22, as in C). PARTIAL.
- Eye-open: starts at 5.0 s, about 1 s later than LEO's ~4 s target, and is fully open at ~5.8 s. Slower than C/D1 (~0.5 s), but the lift itself takes ~0.7-0.8 s, not 1.5 s. PARTIAL.
- Wonder: at the first look (~5.5-6.5 s), blush and a soft smile, then wide eyes and a parted-lip "oh" to 7.5 s. More pronounced than D1. PASS (LEO to judge).
- Teeth: 7.5-11.5 s small mouth openings, no clear teeth. 11.5-12 s closed smile. PASS (light check at 0.25 s steps).
- Tears or glints: none seen. PASS.
- Camera: the background is fixed. Figures grow ~1.2x at 12-13 s (end-pin scale), the same as C. Olaris's face is in frame throughout. PASS on the camera, scale flagged.
- Ending: eyes meet at ~12.5 s and stay open to 15 s, closed-lip smile, no kiss. PASS.
