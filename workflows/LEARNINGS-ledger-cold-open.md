<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# LEARNINGS: what works, what doesn't (pier blindfold cold open)

**Living ledger.** Kept by Selene (generator) and Vesper (reviewer). Created 2026-12-07 ~3:40 PM ET at LEO's request :
> "you and Vesper also need to have filed understandings of what works and why and what doesnt work and why so we can never use things that dont work and improve upon anything that does work."

**Evidence strength, strongest first:**
1. LEO's own words (quoted exactly, with date/time).
2. Frame checks (ffmpeg frame grabs, pixel diffs, mouth/cloth/head crop sheets).
3. Reviewer cards.
4. Generator notes and research.
5. Hypotheses, which are labelled **(hypothesis)** and are not yet proven.

**Sources read for this version:**
- Every roll .md, research, findings, -prompt.txt and .diff file in `generator-runs/` (rolls 1-10, 6b, 6c, 7, 8).
- `generator-runs/2026-12-07-imagine-take/`:
  - A and B notes and prompts.
  - Roll C: `2026-12-07-rollC.md`, `roll-C-diff-notes.md`, `rebuild-research.md` and the C2/C3 prompts.
- Every card in `reviewer-reports/`. The `clip1-try1..5` files are identical copies of roll cards 1-5.
- Vesper's notes: `reviewer-reports/LEARNINGS-reviewer-notes-vesper.md`.
- LEO's feedback from this conversation (summary plus -).

**Roll key:**
| Label | Date | What it is |
|---|---|---|
| Rolls 1-6 | 2026-12-04 | Full 15 s takes |
| 6b | 2026-12-04 | 0-8 s cloth/star redo of roll 6, spliced |
| 6c | 2026-12-04 | 11-15 s braid fix, spliced |
| Rolls 7, 8 | 2026-12-04 | 4-15 s section B redos, spliced |
| Rolls 9, 10 | 2026-12-04 | Full 15 s takes |
| LEO's Imagine take | 2026-12-07 | LEO's own Imagine run |
| A | 2026-12-07 | 9-15 s section redo on LEO's take |
| B | 2026-12-07 | Full 15 s roll |
| C1 / C2 / C3 → roll C final | 2026-12-07 | C1: full 15 s. C2: 0-6 s cloth redo. C3: 8-13 s teeth redo. |

---

## 1. How to use this file
1. **Before every prompt build (Selene) and every review (Vesper), read this file.**
   - Check section 2 (nonnegotiables) and section 4 (FAILS).
   - Don't reuse anything listed in FAILS.
2. **Keep what works (LEO, ):** "remember to keep what is working when it comes to prompts and update the necessary needs to deploy."
   - Start from the last good prompt.
   - Change only the lines tied to the failing items.
   - Record each change and its reason in a diff file, as in `roll-C-diff-notes.md`.
3. **After every roll, append.**
   - Add or update WORKS/FAILS rows with evidence (roll plus timestamp, or a LEO quote).
   - Move tested hypotheses out of section 5.
   - Add a dated line to the change log.
4. **LEO is the final authority.** Only LEO's own words approve spending or canon changes. Agent claims never count.
5. **Standing prompt rules:**
   - No negations. Never write remove, vanish or disappear for the blindfold.
   - Section redos: when most of a take is good, offer to redo only the failing section (LEO, 2026-12-04).
   - When offering a v2 option, also describe what it is.
6. **Vesper maintains the "Reviewer notes (Vesper)" section (section 7).** The source copy is `reviewer-reports/LEARNINGS-reviewer-notes-vesper.md`.

---

## 2. LEO's nonnegotiables
| # | Requirement (LEO's words where quoted) | Date / source |
|---|---|---|
| 1 | **Roll 1's emotion and line delivery are the base.** "from roll one her facial emotions and line delivery were good so if you keep that energy and look it is a good base as this is the most important part." | 2026-12-04 1:08 AM ET (roll 3 research) |
| 2 | **The blindfold doesn't stretch like spandex; one hand releases.** (Roll 2 notes: "the blindfold stretched like spandex.") | 2026-12-04 |
| 3 | **Exactly one braid.** No second braid over the front of the shoulder, and no plait along the side of the head. | 2026-12-04 (roll 1: "multiple braids"); 6c; 2026-12-07  "that dreaded 2nd braid across the left side of her head" |
| 4 | **Olaris is always on screen.** Roll 1: "Madeline covers Olaris's face near the end". Roll 4: "Olaris must stay on screen". | 2026-12-04 |
| 5 | **The cloth falls behind her** and doesn't obstruct her face. | 2026-12-04 (after roll 4) |
| 6 | **No star or sparkle glints.** "you have a weird star like effect under her eyes" | 2026-12-04 (after roll 6) |
| 7 | **No tears.** "learn from it there shouldnt be tears." | 2026-12-04 (after roll 7) |
| 8 | **Love at its highest, wonder and awe; it should feel beautiful.** "the moment must capture love at its highest level, wonder and awe, and it should feel beautiful." | 2026-12-04 |
| 9 | **Natural, fluid movement; never stiff or annoyed.** "her movements seem stiff and unrealistic, especially when the blindfold comes off, she seems super annoyed" | 2026-12-04 (after roll 8) |
| 10 | **Timeline:** 0-5 s the blindfold, eyes opening ~4-5 s. 5-8 s loving wonder, looking around the scenery. 8-15 s the line "Olaris... this place... it's so beautiful.", then she turns and their eyes meet. LEO: "the blindfold removal till her eyes open is too long so her dialogue is rushed, she never looks around" | 2026-12-04 (after roll 9); restated  2026-12-07 |
| 11 | **Olaris's shoulder armor matches LEO's new reference:** a silver-blue plate with a gold rim. | 2026-12-07  |
| 12 | **Madeline's side profile hair matches LEO's new reference:** smooth loose hair, no plait on the side. | 2026-12-07  |
| 13 | **Keep what works, change only what needs it.**  (above). | 2026-12-07 |
| 14 | **File what works and what fails, and why** (above). | 2026-12-07 |
| — | **Standing rules:** section redos; describe every v2 option; "all bots sleep unless they have something to do." | 2026-12-04 |

---

## 3. WORKS
| # | Technique or wording | What it fixed | Evidence | Why we think it works | Confidence |
|---|---|---|---|---|---|
| W1 | **Roll 9 emotion wording**: "Her face is relaxed and serene: a smooth, relaxed brow and a soft, trusting smile resting at her lips"; "like waking from a lovely dream"; "pure awe with softly arched brows, wide soft eyes and parted lips"; then "love with softly lifted cheeks, eyes that smile and a small soft closed-lip smile" | Stiffness and the annoyed look from roll 8. It gave love, wonder and awe | LEO on roll 9: "super good job on the emotional capture on this one… everything else is gold in this roll". Saved as `BEST-PROMPT-roll9-emotion-gold.txt` (byte-identical to roll 9's prompt) | It gives the closed-eye start warmth, so the awe grows from a soft base instead of jumping from neutral. Brow *shape* ("smooth, relaxed arcs") replaced brow *pull* | High (LEO) |
| W2 | **Describing facial actions instead of mood names** | Weak or wrong expressions | Roll 7 research (Ordinary Animator test). Rolls 8-9 and C use facial actions | Mood names ("wistful") barely change the face. What the face does lands | Medium (external test, one run) |
| W3 | **The serene closed-eye start with a soft smile** | The stern or annoyed blindfolded face | Roll 9 research diag crops: the kept 6b 1.5-4 s face was neutral to stern with flat brows. Roll 9 and B were serene | A warm start avoids a neutral-to-awe jump, which tends to warp (I2V guides) | Medium-high |
| W4 | **Section redo + 3-frame crossfade splice** (scripts `roll6-splice.sh`, `roll6c-splice.sh`, `roll7/8-splice.sh`, `A-splice.sh`, `C-splice.sh`, `C-final-splice.sh`) | Keeps the good parts and redoes only the failing section. Seams are soft | LEO: "I really like your idea A… lets keep more options like this open". Seams: 6c 11.0 s "clean", 7 4.0 s "clean", A 9.0 s "no visible jump" (diff ~4.6 in the fade), C seams 6.0/8.0/13.0 s "no jump (frame diff ~1-4)". 6b's hard cut had a one-frame snap (scdet ~0.98), which the crossfade fixed | Identical boundary frames plus a short blend hide small pose and eye jumps | High |
| W5 | **Hair-edited end pin**: GenerateImage edit, then a hair-only composite back onto the real frame | Side plait from roll 8 on | Reviewer roll 8: "Braid: pass — no plait… anywhere in 11-15 s". Roll 9 pass. Vesper's notes: "Fixing it in the end-frame/pin image did (roll 8 on)" | The pin shows the wanted hair as pixels, so the model copies it instead of inventing a side view | High |
| W6 | **Naming both hair sides and tying the braid to landmarks** ("on the FRAME RIGHT side, the same side as the moon and the flower field; on her right side… loose and wavy") | Second braid on her right side | Roll 3 had a second braid on frame left from ~5.5 s. Roll 4: braid PASS (after correction). Roll 5 pass | The loose side had been undescribed, so the model mirrored the braid | Medium |
| W7 | **A section redo (A, 9-15 s) started from the last clean frame (LEO frame 216, 9.0 s)** | The second thick braid over the front of her left shoulder, and the extra flower cluster | A notes: "Second braid over the front of her left shoulder: none… Duplicate flower cluster: none." | It starts right where the good part ends, and the hair-profile crop plus end state guides the turn | Medium-high (but see F14, the thin side strand) |
| W8 | **LEO's armor reference crop (`ref-olaris-armor-crop.png`) as a reference image** | The silver plate itself | B notes: "his shoulder is a silver plate with a thick gold rim and gold filigree, matching the reference" | A dedicated crop gives the object clearly | Medium (plate yes, fringe no: see F19) |
| W9 | **Armor-fixed first frame**: edit frame 0, then composite only the shoulder box back onto the real frame (`pins/C-start-armor-comp-v1.png`) | The gold fringe left under the plate in B | Roll C final: "Armor: from 0 to 15 s, silver plate with a gold rim and filigree, no fringe, consistent. PASS" | Image-to-video keeps the frame-0 costume, so fixing frame 0 beats asking in words (rebuild-research) | Medium (one roll) |
| W10 | **End-frame pin for the ending and camera** (`pins/C-end-pin-15.0s.png`: hair, armor, eyes open, no lean) | The ending (eyes open, no near-kiss), the hair profile and the push-in | C1 and roll C final: hair PASS, "eyes meet at ~12.5 s and stay open to 15 s… no kiss", camera PASS. B had no end pin and pushed in | last_frame pins the end state exactly (research) | Medium (the wording changed too) |
| W11 | **Camera lock written as a last-frame framing statement**: "The framing at 15 seconds is identical to the framing at 0 seconds: same crop, same angle, same lens, same distance" | The push-in | B pushed in from ~8 s. Roll C final: "the moon, ocean and railing stay put… PASS on the camera" | It states the end framing as a fact. External guide tests say push-in limits get ignored | Medium (confounded with W10) |
| W12 | **Whole-object costume wording that says what sits beneath**: "a polished silver-blue metal shoulder plate with a thick gold rim… its lower edge a smooth gold rim with his blue patterned coat sleeve directly below" | The fringe under the plate | Roll C final armor PASS | The object survives; fine threads get repainted. Naming what's under the rim leaves the fringe no slot (rebuild-research) | Medium (confounded with W9) |
| W13 | **"braid" kept only in the canon block; side described as "one smooth sheet of hair from the crown to the nape"; side-head sheet crop dropped** | The thin braided strand along the side of the head | Roll C final: "her left side is a smooth, loose sweep… no plait along the side… PASS". A and B both had the strand | The model drew a plait where the word or the reference art sat (rebuild-research diagnosis) | Medium |
| W14 | **Swapping the release hand to match the model's mirroring** (C2: his frame-left hand releases, his frame-right hand carries the cloth up and back) | The cloth touching her neck and chest | C2: "Passed: the cloth never touches her face, neck or chest." C1 (hands not swapped) failed: draped across her neck at 2.25-2.75 s | Writing the choreography the model already prefers removes the conflict that pushed the cloth across her (hypothesis) | Medium (see F22: it lands at her hip) |
| W15 | **Narrow-sliver lip wording while speaking**: "her lips soft and nearly together as she speaks, opening only a narrow sliver around each word" (C3) | Teeth while speaking | C1 teeth at 10-11.5 s. C3/final: "reduced but not zero; a small upper-teeth hint… at ~9.5-11 s. PARTIAL" | It caps how far the mouth opens | Low-medium (partial, one try) |
| W16 | **LEO's one-hand blindfold beat** ("his left hand (FRAME RIGHT) opens and lets go… a limp strip swinging once with its own weight") | Spandex stretch and tearing | Roll 4 reviewer: "Blindfold: PASS… No stretch, tear". Roll 2 notes: LEO said it stretched like spandex | One end held in one hand removes the two-handed tension that made the cloth stretch | Medium (the hands later mirrored: F13) |
| W17 | **Full Madeline and Olaris character sheets as references** | Olaris morphing; second braid down her back | Roll 2 reviewer: Characters PASS, Braid PASS | Identity references anchor costumes and faces | Medium |
| W18 | **Olaris named in every beat, plus "solid and fully drawn throughout"** | Olaris dropping out mid-take | Roll 4: Olaris gone 7-12 s. Roll 5 onward: Olaris solid all 15 s | The model stages only who's named in a beat (inference in roll 5 research) | Medium |
| W19 | **Giving Olaris his own gaze action** ("Olaris tilts his head down toward her… Olaris lowers his eyes to hers") | He looked at the camera, so their eyes didn't meet | 6c reviewer: "Olaris looks forward toward camera". Roll 7: "they truly meet at 13-15 s" | Only her action was described in 6c | Medium |
| W20 | **Dropping sparkle words** (twinkle, glistening, shining, shimmering) and using positive clean-skin/eye lines ("her cheeks smooth and plain") | Star glints | Roll 6 glints 3.75-7.2 s. 6b: "no star or sparkle glints". Roll C final: "Sparkle glints: none seen" | Those words invite sparkle effects (research inference) | Medium-high |
| W21 | **Removing the tear words** (teary-eyed, eyes wet, voice catching) | Tears | Roll 7 had tear-word prompts. LEO: "there shouldnt be tears". Roll 8: "no tears". But see F16 (B) | Tear words give wet eyes (external test) | Medium (B relapsed via other words) |
| W22 | **Moon-diff / background-only pixel check for the camera** | False "push-in" calls | Moon diffs 11→15 s: 6.13 / 6.19 / 5.76 / 5.72 for rolls 6/7/8/9, all locked; figures were leaning | The background shows camera motion; figure size shows figure motion | High |

---

## 4. FAILS: don't use these again
| # | Technique or wording | What went wrong | Evidence | Why we think it failed | What to use instead |
|---|---|---|---|---|---|
| F1 | **Sparkle words**: twinkle, twinkling catchlights, glistening, shining, shimmering, "starry sky" | White four-point star glints on and under her eyes, 3.75-7.2 s | LEO: "you have a weird star like effect under her eyes and this is the wrong idea for expressing loving and wonder". Roll 6 findings | Grok over-applies sparkle tropes (inference) | "Natural, soft moonlight lies on her face", "her eyes are clear…", "flat clean skin shading" |
| F2 | **Freeze words**: "She holds this open, reverent look, utterly still", "They hold this gaze, still" | Stiff, frozen look | LEO on roll 8: "her movements seem stiff and unrealistic" | Literally asks for stillness | MOTION block: "gentle, continuous and natural… breathes softly the whole time" |
| F3 | **Stern or neutral closed-eye starts, and half-lidded eye-opens**; "inner brows lift gently"; "jaw drops softly… quiet 'oh'" | Annoyed, deadpan or shocked read | LEO on roll 8: "she seems super annoyed". Roll 9 research: the 4.0 s start was stern, and the 4.4-4.7 s eye-open was half-lidded under flat brows | Neutral closed-eye faces plus half-lidded opens read as unimpressed | Roll 9 serene wording (W1/W3) |
| F4 | **"teary-eyed", "eyes wet", "eyes wet with happiness", "voice catching"** | Tear note; toothy smile growing through the line | Roll 7 prompt. LEO next: "learn from it there shouldnt be tears" | Tear words give wet eyes | Awe-then-love order with dry, clear eyes |
| F5 | **Teeth in the smile or while speaking** | Upper teeth show, which breaks the tender look | Reviewer roll 8 (8.5-10.5 s), roll 9 (8.5-9.5 s), roll 10 (8.5-9.3 s). A at 10 s. C1 at 10-11.5 s | Speech opens the mouth on top of a smile | Narrow-sliver wording (W15). **Still partial** |
| F6 | **Retiming roll 9's beats in text** (roll 10: eye-open moved to 4-4.5 s, look-around targets per second, phrase times) | Emotion lost; the timing still missed (eyes open ~6.75 s, no look-around) | LEO on roll 10: "the emotion got lost in this one." Reviewer roll 10 timing log | **(hypothesis)** Adding beat detail and timing to the emotion-heavy prompt diluted the emotion cues | Change timing by pin or section, not by rewriting the emotion beats. Keep roll 9's beat wording |
| F7 | **Tension/stretch cloth words**: "draws the cloth taut between his two hands", "pulled smooth and straight", "soft weight" | Spandex stretch ~3x; tearing | Roll 1 tore 2-3 s. Rolls 2-3 stretched (LEO: "stretched like spandex") | The hands spreading apart create the stretch | One-hand release beat (W16) |
| F8 | **A cloth path that goes behind the shoulder on the way down**: "swings the hanging cloth back behind her right shoulder" (roll 5); "lowers behind her right shoulder… slides down over her … hair" (roll 9, B) | Neck loop in roll 5. Cloth across her neck in B and C1 | Roll 5: strip on each side of her neck. B: "drawn down across her neck and chest, at 3.5-4.0 s". C1: "draped down across her neck and chest" 2.25-2.75 s. Selene on LEO's take: "the blindfold sinks into her neck" | The model finds the easiest route behind her, through her neck | Path "up and back over her shoulder, high behind her head", plus mirrored-hand swap (W14). Needs LEO's view on the hip landing (F22) |
| F9 | **Cloth hidden against dark clothing**: "hidden by her body"; cloth merging into his coat | The cloth vanishes instead of visibly dropping behind her | 6b reviewer: "the black cloth reads as merging into his dark coat… ~3.0-3.5 s". Roll 9: "simply gone" ~4.5-5 s | Low contrast, so the cloth dissolves | Show the cloth falling against her lighter hair or background **(hypothesis)** |
| F10 | **Cloth exiting the frame** ("carried… out of frame at the lower left edge"; drops out bottom-right) | Breaks "falls behind her" | Roll 4 exit lower left (LEO then asked for behind her). Rolls 6 and 10 drop out bottom-right ~5.75 s | | Drop behind her back |
| F11 | **Tight bust/close-up reference crop** (Madeline close-up crop) | Olaris translucent 5 s, gone 7-12 s; solo close-up | Roll 4 reviewer Characters FAIL | **(hypothesis)** The framing was borrowed from the portrait reference | Full sheets |
| F12 | **No identity references** | Olaris morphs at the turn; a boat appears; second braid | Roll 1 reviewer (11.5 s) | No costume anchor | Reference sheets |
| F13 | **Prompting against the model's hand mirroring** (spec left hand releases / right hand carries) | The cloth ends up in his LEFT hand (frame right); reversed three times, plus C1 | Reviewer roll 6, 9, 10: "3rd identical miss". C1: cloth "in his frame-right hand out to the side until ~5.5 s" | The model mirrors the hands regardless of the prompt | Write the mirrored choreography (W14, C2) or LEO accepts it |
| F14 | **"braid" words inside the hair-profile/turn lines, plus the sheet side-head crop** (`madeline-sheet-side-head-braid.png`, B's <IMAGE_5>, A's <IMAGE_3>) | Thin braided strand along the side of her head | A: "from ~10.5 s to 15 s, a braided strand runs along the side of her head". B: same at 13-15 s. Rebuild-research: "A side reference that itself shows plaiting near the ear seeds the side plait" | The word or reference art puts a plait where it's mentioned | "braid" only in the canon; "one smooth sheet of hair from the crown to the nape"; LEO's hair-profile crop only (W13) |
| F15 | **Text-only side-hair description without an end pin** | Side plait under the flower, 3 straight misses | Roll 6 (LEO caught it), 6c, 7 reviewer | The model has no side view to copy | Hair-edited end pin (W5) |
| F16 | **"the last perfect moment before tragedy", "trembling" (smile), "moonlight catchlights"** | Tear droplet on her cheek ~12-15 s, glossy eyes 10-11 s | B notes: "a droplet or tear mark is visible on her cheek". These phrases are in B's prompt | Grief and wet-eye cues **(hypothesis)**. Nuance: roll 9's prompt also had "before tragedy" and "trembling", and B also added "moonlight catchlights", so which phrase caused the tear is unconfirmed | "a perfect, peaceful, happy moment"; "Her eyes stay dry and clear, matte cel-shaded eyes, her cheeks smooth and dry" (roll C: no tears) |
| F17 | **"leaning a little toward him" and "one slow blink" at the ending** | Near-kiss with closed eyes 14-15 s | A and B notes. A prompt has "slight lean toward him" and "one slow blink"; B has both | The lean closes the distance; the blink closes the eyes | "both pairs of eyes open… the space between their faces the same as at 13 seconds" plus an eyes-open end pin (roll C: PASS) |
| F18 | **Full roll with no end pin** (B had none listed) | Real push-in from ~8 s to a tight close-up by 12-15 s | B notes: "Camera: not locked. From ~8 s there is a steady push-in" | No end anchor; "final second framed like the first" alone wasn't enough | End pin plus end-state framing statement (W10/W11) |
| F19 | **Armor asked for only in words or a reference, with frame 0 unchanged** | Gold fringe still hangs under the plate | B notes: "the gold fringe still hangs under the plate at 2, 6 and 10 s" | The model keeps the frame-0 costume (fringed epaulet) | Armor-fixed first frame (W9) plus beneath-rim wording (W12) |
| F20 | **End pin taken from a closer frame** (spliced-A frame 294, 12.25 s; figures ~1.2x frame 0) | Figures grow ~1.2x over 12-13 s | Roll C final: "The figures grow about 1.2x over 12-13 s… (the end pin's scale)… the figure scale change is worth flagging" | The pin bakes in the closer scale | Build the end pin at frame-0 figure scale (as the roll 9 re-compose did) |
| F21 | **Uncorrected reviewer calls**: push-in on rolls 6-9; roll 9 "end pin not applied"; roll 6 braid pass; roll 8 blindfold pass | Wrong next-action advice (e.g. "fix start frame") | Moon diffs (W22). Roll 9 last-frame diff 2.71 vs recomposed pin, 12.15 vs roll 8 pin. Corrections appended to the cards | Judging by figure size; eyeballing; thin sampling; not carrying splice fails forward | Background-only diff; numeric pin check; 0.125 s head sheets; carry over reused-frame fails (section 7) |
| F22 | **Mirrored-hand cloth falling beside her** | The cloth drops beside her hip on frame right (~3.75 s), out of view behind her by 4.0 s | C2: "it lands at her side and behind rather than straight down her back. PARTIAL on 'falls behind'" | **(hypothesis)** An arm extended out to frame right swings the drop to the side | **Open** (section 5) |

---

## 5. Open questions and hypotheses still untested
| # | Question / hypothesis | Evidence so far | How to test |
|---|---|---|---|
| O1 | **Teeth:** can the narrow-sliver wording remove the last hint? | C3 reduced teeth but a small upper-teeth hint remains ~9.5-11 s | One 8-13 s section redo pinned both ends, adding a closed-lip smile between words (already in the prompt). Only LEO decides if the hint is acceptable |
| O2 | **Cloth landing at her hip (frame right)** rather than straight down her back | C2 partial | Section redo of 0-6 s with a mid-keyframe showing the cloth behind her back, or LEO accepts "at her side and behind" |
| O3 | **Mirrored cloth choreography vs LEO's spec.** Does LEO accept the mirrored hand (cloth carried by his frame-right hand)? | Rolls 6, 9, 10, C1 mirrored. C2 worked with it | Ask LEO (LEO's call) |
| O4 | **Figure scale growth 1.2x at 12-13 s** in roll C. Is it from the end pin, or do the figures step closer as in LEO's take? | Roll C notes mention both | Rebuild the end pin at frame-0 scale and compare |
| O5 | **Roll C's emotion vs roll 9 gold.** Has LEO judged roll C's emotion? | No LEO feedback on roll C yet | LEO watch |
| O6 | **Why did roll 10 lose emotion when retimed?** | LEO quote only | Compare roll 9 and roll 10 face crops side by side |
| O7 | **Armor extras:** the model gave Olaris armored forearms and a larger pauldron than the crop | Roll C final | Check against LEO's reference; decide with LEO |
| O8 | **Quick turn** 11-12.5 s in roll C | Roll C final "the turn is quick" | Check with LEO |
| O9 | **Timeline vs emotion trade-off.** Roll 9 had emotion but late eyes. B had eyes on time (~4.5 s) but other fails. Roll C final timeline PASS | As listed | Review roll C against LEO's timeline |
| O10 | **Side-head sheet crop as a braid seed.** Is the crop itself the cause, or the word "braid"? | Both were changed together in C | Isolate one variable in a future roll (only if LEO approves spend) |

---

## 6. Roll-by-roll snapshot
| Roll | LEO / reviewer verdict (short) | Lesson |
|---|---|---|
| 1 | LEO: emotions great; covers Olaris's face; multiple braids. Reviewer: cloth tear, boat, morph | Emotion base |
| 2 | LEO: emotions and effects not good; spandex. Reviewer: push-in 8-15 s | Sheets fixed braid/Olaris |
| 3 | Second braid frame left; spandex | Name both hair sides |
| 4 | LEO: really strong; Olaris on screen; cloth behind her. One-hand cloth PASS; Olaris gone 7-12 s | One-hand beat; no bust crop |
| 5 | Cloth neck loop; push-in | Path behind shoulder loops neck |
| 6 | LEO: star effect. Hands reversed; side plait from ~11.4 s | Sparkle words |
| 6b | No glints; cloth merges into coat; seam snap fixed by crossfade | Crossfade splice |
| 6c | Side plait again; Olaris looks at camera | His gaze action needed |
| 7 | LEO: emotion not expressive enough; no tears | Tear words |
| 8 | LEO: stiff, annoyed. Braid fixed by end pin | Freeze words; stern start; edited end pin |
| 9 | LEO: emotion gold; timeline wrong | Keep roll 9 emotion wording |
| 10 | LEO: "the emotion got lost in this one" | Don't retime by rewriting beats |
| LEO Imagine take | Solid until the turn (~9 s); second braid; armor wrong; cloth into neck | Section redo at 9 s |
| A | Front-shoulder braid gone; thin side strand 10.5-15 s; near-kiss 14-15 s | Section redo works; side strand remains |
| B | Armor plate right, fringe remains; push-in; tear; cloth across neck; side strand | No end pin; grief words; frame-0 armor |
| C final | Braid PASS, armor PASS, camera PASS, no tears, ending PASS, timeline PASS; teeth partial; cloth at hip partial | Armor-fixed start, end pin, braid only in canon, mirrored hands |

---

## 7. Reviewer notes (Vesper)
_Pasted from `reviewer-reports/LEARNINGS-reviewer-notes-vesper.md`, written by Vesper, 2026-12-07 3:35 PM ET. **Vesper will keep this section up to date** after every review card._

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

---

## 8. Change log
| Date (ET) | Who | Change |
|---|---|---|
| 2026-12-07 ~3:40 PM | Selene (executor) | Created the ledger from rolls 1-10, 6b, 6c, 7, 8, the 2026-12-07 A/B runs, roll C (C1-C3 final), all reviewer cards and LEO's feedback (-). WORKS 22 rows, FAILS 22 rows. Pasted Vesper's reviewer notes (2026-12-07 3:35 PM ET) into section 7. |


---

## Roll D additions (2026-12-07 ~4:20 PM ET, Selene)
LEO  on roll C: "the shoulder armor is completely wrong… the overall shape and design of the armor stays exactly the same as the startup image, only the design on the silver portion needs to be updated." and "when she opens her eyes, should be slower and the love with wonder should be slightly more pronounced".

### WORKS (new)
| # | Technique | What it fixed | Evidence | Why | Confidence |
|---|---|---|---|---|---|
| W23 | **Inner-plate-only armor fix**: perspective-warp LEO's reference plate pattern into a polygon mask of the silver area inside the gold trim, colour-matched, 0.8 px feather (`2026-12-07-imagine-take/pins/armor-inner-warp.py`). Applied to the start and end pins | The armor shape, fringe and rim stay exactly as in the start image; only the top pattern changes | Roll D shoulder crops at 0/5/10/15 s: shape, rim, fringe kept, filigree present, no forearm armor | Only pixels inside the trim change, so the model has no new shape to copy. Deterministic, with no generative redraw | Medium-high (one roll; the pattern fades a little by 10-15 s) |
| W24 | **Two independent pinned section redos run in parallel** (D2 4-7 s, D3 7.5-11.5 s, both pinned to D1 frames) | Two separate failures fixed with one generation each, in the same round | Roll D seams diff 1.6-4.2, no spike; eye-open slower; teeth gone | Each section is bounded by real frames at both ends | Medium-high |
| W25 | **A dedicated short section for a slow beat** (3 s section with 1.5 s for the eye-open) | The eye-open being too fast | D1 (full-take text "over a long, unhurried second and a half") opened in ~0.5 s; D2 opened over ~0.8 s and finished later | A section gives the beat a bigger share of the clip | Medium (still short of 1.5 s) |
| W26 | **Smile in the cheeks and eyes with closed lips, plus narrow-sliver speech** (D3) | Teeth while speaking | D1 teeth at ~7.75-9 s; D3 none clearly visible 7.5-11.5 s | The smile no longer sits in the mouth while it opens for words | Medium (one try) |

### FAILS (new)
| # | Technique | What went wrong | Evidence | Why | Use instead |
|---|---|---|---|---|---|
| F23 | **Generative armor edit of the whole shoulder plus a box composite (roll C's `C-start-armor-comp-v1.png`), and the word "plate" standing in for the epaulet** | It reshaped the piece into a pauldron, dropped the fringe, and the video added forearm armor | LEO  "the shoulder armor is completely wrong… only the design on the silver portion needs to be updated" | The edit redrew the object, and the box mask let the new shape through. The model then extended the "plate armor" idea to the arms | Inner-plate warp (W23); prompt names "the same gold-rimmed epaulet shape with its long gold fringe" and "brown leather sleeves" |
| F24 | **Slowing a beat by text duration alone inside a full 15 s take** ("over a long, unhurried second and a half") | The eyes still opened in ~0.5 s | D1 4.5→5.0 s | Same as F6: in-text timing gets compressed | Pinned section for that beat (W25) |

### Still open
- O2/F22 cloth lands at her side, not straight behind her back (unchanged in D).
- End-pin figure scale (~1.2x) not re-composed (F20 still open); needs figure masks (the roll 9 method used cv2/SIFT, which isn't installed now).
- The eye-open starts at 5.0 s rather than ~4 s, and the lift is ~0.8 s, not 1.5 s.

### Change log
- 2026-12-07 ~4:20 PM ET: Roll D. Added W23-W26 and F23-F24; roll C's armor approach logged as FAIL F23. Final: `2026-12-07-imagine-take/2026-12-07-rollD-FINAL.mp4`.


---

## Roll E additions (2026-12-07 ~4:40 PM ET, Selene)
LEO  "she starts looking up when blind fold is removed… normalcy would be for her to be looking out forward then slowly side to side before looking up to him."  "also slight lose on the emotional gravity, lets recommit to that too".

### WORKS (new)
| # | Technique | What it fixed | Evidence | Why | Confidence |
|---|---|---|---|---|---|
| W27 | **Level-gaze wording with an anchor**: "her gaze is level, looking straight out ahead at the ocean and the moonlit horizon in front of her, her chin level", plus a pinned end frame that faces forward | Looking up at the reveal | Roll E final: eyes level and forward from ~6.0 s through the line; they lift only at the turn ~12-12.5 s. D looked up from 5.5 s | Horizon and chin give a concrete eye-line target; D's "up to the great moon" put it high | Medium (one roll) |
| W28 | **Check gaze direction over the whole stretch before picking section points** | Avoided an 8 s out point that was looking up | D gaze sheet showed up-gaze through 10.5 s, so the section ran to 11.5 s | The redo must end on a frame already in the wanted state | High |

### FAILS (new)
| # | Technique | What went wrong | Evidence | Why | Use instead |
|---|---|---|---|---|---|
| F25 | **Side-to-side look written as one sentence inside a 2.5 s window** ("turn slowly… to one side… and then slowly across to the other side") | Only a slight drift to one side; no clear second sweep | E1 ~6.5-7.5 s | Too many moves for the time, and two slow turns don't fit in 2.5 s **(hypothesis)** | Give the sweep its own section or a mid keyframe (e.g. a pin facing frame left at ~6.5 s), or start the look-around right at the eye-open |
| F26 | **Eye-open inside a long (7 s) section** | Opened later (~5.75-6.0 s) and quickly | E1 | Same as F6/F24: the model compresses beats in long windows | A short section for the eye-open (W25) |
| F27 | **Front-facing speech** | Teeth hints return (E1 ~7.75-8.25, 9.0 s; E2 and E3 ~8.5-9.75 s) even with narrow-sliver wording, and with either emotion line | E2 vs E3 differ only in the emotion line, with the same teeth. D3 (upward profile-ish face) had none | **(hypothesis)** A frontal mouth shows teeth that a raised head hid | Open: try a closed-mouth speaking cue ("speaks softly, barely moving her lips") or accept small hints. LEO's call |

### Emotion lessons
- Deepened roll 9 wording ("one soft breath in, lips parting gently, brows lifting in soft arcs, eyes widening and softening with deep warmth, cheeks warming into a tender smile of awe, a quiet, overwhelming love and wonder") read as comparable to D, not clearly stronger. The blush and tender smile landed late (8.5-11 s) rather than at the first look.
- Swapping the deepened emotion line for D's (E2 vs E3) didn't change the teeth, so the emotion wording is safe to keep.

### Change log
- 2026-12-07 ~4:40 PM ET: Roll E (E1-E3). Added W27-W28, F25-F27 and the emotion lessons. Final: `2026-12-07-imagine-take/2026-12-07-rollE-FINAL.mp4`.

---

## Roll G pins (2026-12-07 ~5:10 PM ET, Tessera key-frame reconstructor)
| # | Technique | Result | Evidence | Confidence |
|---|---|---|---|---|
| W29 | **Remove the inner-eye patches by filling every pixel darker than skin −5 between brow and lash with the forehead skin median, keeping ink (L < skin −85)** (pins/tessera-rollG/eyeclean.py) | Brow-to-lid zone vs cheek moved from −6 to −10 L to within 2 L on pins 2-5a. Brows, lashes and strands are kept | Frame check: G-checksheet-eyes.png, G-eye-luminance.json | Medium-high |
| W30 | **Frame-0 re-compose without cv2**: diff matte vs the start frame, flood-fill hole fill, affine scale from Olaris iris distance plus a torso band fit, and the start-image lower bodies below the seam | Figures back at frame-0 scale; the raised hands and blindfold are gone | Frame check: G-checksheet-full.png | Medium (seam at the bottom of the layer) |
| F28 | **Old brow-clean (only medium-dark blobs, opening filter)** | Left dash marks above the lids that LEO still saw in roll F | Frame check: checks/rollF/pin-cleanup-before-after.png | High |
| F29 | **Iris shift inside the eye opening to fake a gaze change** | Tore the iris highlights and sclera | Frame check (pin2 test) | High: don't use |
| F30 | **Diff matte alone over same-coloured clothing** | Start dress showed through the end pin's chest | Frame check, fixed with a forced torso core | High |
| O5 | **No take has a head turn to frame left with closed lips** (rolls 1-10, A-F, LEO) | Pin2 faces forward | Frame check / gaze metric | Needs a generation that targets it (hypothesis: the pin2/pin3 keyframes themselves) |
