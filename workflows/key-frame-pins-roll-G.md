<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Roll G pinned frames (Tessera, 2026-12-07 ~5:10 PM ET)
Folder: generator-runs/2026-12-07-imagine-take/pins/tessera-rollG/. Rebuild: `python3 G-build.py && python3 G-sheets.py` (PIL + numpy only, no generative edits).
Eye target per LEO  character sheet + LEO's "Left Side View Madeline's Hair Profile" panel (not the start image, whose eyes are under the blindfold).

## Pins (1088x720)
| Pin | Face/upper bodies (real pixels) | Lower bodies, background, armor | Final scale (src/frame-0) |
|---|---|---|---|
| G-pin1-5.0s | rollF1 section f28 (5.667 s global): eyes half-lidded, serene, forward | start frame via pins/D-start-pin.png | 1.168 |
| G-pin2-6.5s-ocean | rollD-FINAL f270 (11.25 s, = D1 f270): eyes open, closed-lip smile, blush | D-start-pin | 1.495 |
| G-pin3-7.5s-moon | rollD-FINAL f222 (9.25 s, = D3 local f42): head and eyes turned frame right, lips closed | D-start-pin | 1.415 |
| G-pin4-8.5s-speak | rollD-FINAL f276 (11.5 s, = D1 f276): forward, lips together, warm | D-start-pin | 1.511 |
| G-pin5a-12.5s-turn | rollD-FINAL f300 (12.5 s, = D1 f300) | D-start-pin | 1.451 |
| G-pin5b-15.0s-end | pins/D-end-pin.png (spliced-A f294 + hair/armor fixes); picked over C-end-pin (D has the W23 epaulet) | D-start-pin below y≈555 | 1.271 |
In every pin: Olaris's raised hands, forearms and the blindfold from the start frame are replaced by the scaled source layer.

## Scale method
- Olaris iris distance: start frame 36.6 px. Source frames: 47.5 (pin1, interpolated from F1 f2/f45 because his eyes are shut at f28), 60.8, 57.5, 61.4, 59.0 and 47.4 px, so 1.30-1.68x.
- Then a band fit aligned the scaled torsos with the start-frame torsos (bounded k 0.90-1.00, ±32 px). It chose k=0.90 for pins 1-5a and 0.98 for 5b, so the final scales are in the table. Olaris's head is therefore about 10% larger than in the start image, and Madeline's torso matches it. Wider fit ranges latched onto dark regions and were rejected.
- Figure growth over time, as Olaris iris distance: D/E/F takes run 1.0x at 0 s, ~1.3x at 5 s, ~1.45x at 7.5 s, ~1.65x at 11.5 s and ~1.3x at 15 s. LEO's own take grows too (1.2x at 5 s, 1.5x at 11.5 s).

## Eye zone (brow to upper lid). Mean L, ink excluded; delta = zone − cheek
| Image | Source frame | Pin before clean | PIN |
|---|---|---|---|
| pin1 (eyes closed) | +5.0 | +4.8 | +7.2 |
| pin2 | -1.6 | -8.4 | +0.1 |
| pin3 | -4.2 | -8.8 | -1.9 |
| pin4 | -3.7 | -10.2 | -1.7 |
| pin5a | -2.7 | -6.3 | -0.2 |
| pin5b (profile) | -9.4 | -15.6 | -12.2 |
| Ref: LEO hair-profile panel | -15.6 | | |
| Ref: character sheet | -53.3 (its box catches lash/brow edges and a very bright cheek highlight; the sheet itself has soft warm shading under the brow) | | |
The full numbers with RGB are in G-eye-luminance.json. Method: inside hand-set native boxes, every pixel darker than skin −5 is filled with the forehead skin median, and ink (L < skin −85, dilated 1 px) is kept. Brows, lashes and strand outlines stay.

## Known weaknesses
- **Pin2 is not a true look to frame left.** No take has a head turn to frame left with closed lips. Rolls 1-10, A-F and LEO's take were all scanned, and the D/E/F gaze metric reached at most -0.09. The pin uses a forward, closed-lip, blushing frame. A -5 px iris shift was tried and rejected because it tore the irises.
- Pin3's chin is slightly raised (D3 looks up toward the moon side), not level.
- Pin1 eyes are half-lidded and looking down a little. It was taken at 5.67 s.
- There is a horizontal seam where the scaled layer ends: y≈531-555 on pins 2-5b, 631 on pin1. It is most visible on pin5b, where a turned upper body meets the start image's frontal dress and belts.
- The background behind the old raised hands comes from the scaled source, so the star field is at a slightly wrong scale in small areas beside her head.
- Pin5b still has 12 L of natural socket shading in profile (the LEO profile reference has 16).
- Rolls 1-10 (1280x720, a different start image, costume and framing; rolls 1 and 4 are close-ups) were scanned at 5/6.5/7/7.5/8.5 s (tmp sheet rolls1-10.png). None were used. Roll 1 at ~7.0-7.5 s has a closed-lip head turn to frame right, but in the wrong costume and framing.

## Fixes vs rolls C-F
- Inner-eye dark patches (LEO, C-F): pins 2-5a now match cheek tone to within 2 L. The old brow-clean left dashes; this pass removes all sub-skin darkening except ink.
- Figure scale growth (F20/O4): all six pins are at frame-0 scale (±10%).
- The armor comes from D-start-pin wherever the start image's torso shows. The epaulet in the upper layers is D's W23 epaulet.
