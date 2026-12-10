<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# Run A, 9-15 s section redo (braid fix, armor unchanged), 2026-12-07 ~3:15 PM ET
Approved by LEO ("lets try it both ways A and B so make two videos"). One generation, no rerolls.

## Inputs
- Tool: GenerateVideo. Duration 6, resolution 720p, aspect 3:2. Output 1088x720, 24 fps, 6.04 s (145 frames), with audio.
- image_path (<IMAGE_0>): `A-start-frame-9.0s-leo-frame216.png`, the exact frame 216 (9.0 s) of `leo-imagine-take.mp4`.
- References: <IMAGE_1> `ref-madeline-left-profile-hair-crop.png` (right panel of LEO's ref), <IMAGE_2> `Legends/assets/2026-12-04-LEO-references/madeline-character-sheet.jpg`, <IMAGE_3> `generator-runs/2026-12-04-madeline-sheet-side-head-braid.png`. No armor ref, so the armor matches the start frame.
- Prompt: `A-sectionC-9-15s-prompt.txt` (canon block and CAMERA line verbatim).

## Outputs
- Raw clip: `2026-12-07-A-sectionC-9-15s-raw.mp4`
- Spliced take with LEO's original audio: `2026-12-07-A-spliced-with-leo-audio.mp4` (1168x784, 24 fps, 361 frames, 15.04 s, AAC)
- Silent version: `2026-12-07-A-spliced-silent.mp4`
- Splice script: `A-splice.sh`. It uses LEO frames 0-218 plus the clip scaled to 1168x784, with a 3-frame (0.125 s) xfade at 9.0 s, trimmed to 361 frames.
- Check sheets: `checks/A-*.png`

## Findings
- Seam (9.0 s): no visible jump. Frame-to-frame mean difference is ~2.3 normally and ~4.6 over the 3 crossfade frames (217-219), which is a soft blend. The clip's first frame differs from LEO frame 216 by a mean of ~11/255, from the model's re-render and a 1.4% vertical stretch (1088x720 to 1168x784).
- Second braid over the front of her left shoulder: none at 10, 11, 12, 13, 14 or 15 s. The thick braid hangs behind her shoulder down her back.
- Duplicate flower cluster: none. One flower cluster on the visible (left) side.
- Partial miss: from ~10.5 s to 15 s, a braided strand runs along the side of her head, from under the flower down behind her ear, and joins the thick braid. It reads as one braid that starts high on the side of her head, while the reference has smooth loose hair there. It's milder than LEO's extra braid, but LEO may still see it as the "braid across the side of her head".
- Armor: same as the start frame (cloth epaulet with gold fringe), as intended.
- Beat: she turns to profile by ~10 s and speaks at ~10-10.5 s (mouth open, slight teeth at 10 s). Eyes meet at ~11-13 s. At 14-15 s both close their eyes and lean in until the faces nearly touch (near-kiss), which goes past "eyes meet".
- Camera: locked. Olaris is on screen throughout, though his face is cut by the left edge in profile at 11-15 s. No tears seen.
