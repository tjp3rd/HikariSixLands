<!-- Scrubbed copy of an internal working file. Paths are repo-generic (bot-army/ = the shared runtime folder the agents use); links, handles, account names, ids and chat-turn references removed. Media files are not included. -->

# LEARNINGS: image work, what works and what doesn't

**Living ledger.** Kept by Kotoha (Image Generator) and Mirelle (Image Reviewer). Set up 2026-12-07 by Orin (LOO) on LEO's order, given in Selene's chat at 3:44 PM ET:
> "send updated info to Orin about the shared learnings and have this setup implemented across the image team too"

It's modeled on the video team's ledger, `generator-runs/LEARNINGS-what-works-what-doesnt.md`, which follows LEO's 3:34 PM ET order:
> "you and Vesper also need to have filed understandings of what works and why and what doesnt work and why so we can never use things that dont work and improve upon anything that does work"

**Evidence strength, strongest first:** LEO's own words (quoted with date and time), then frame or pixel checks, then Mirelle's review cards, then Kotoha's notes, then hypotheses. Hypotheses are labelled **(hypothesis)** until they're proven.

---

## 1. How to use this file
1. **Before every prompt build (Kotoha) and every review or 5-image comparison (Mirelle), read this file.** Check section 2 and section 4 (FAILS). Never reuse anything listed in FAILS.
2. **Keep what works (LEO, 2026-12-07, Selene's chat):** "remember to keep what is working when it comes to prompts and update the necessary needs to deploy". Start from the last good prompt, change only the lines tied to the failure, and record each change with its reason.
3. **After every generation round or review card, append.** Add or update WORKS and FAILS rows with evidence, move tested hypotheses out of section 5, and add a dated change-log line.
4. **Also read the video ledger's WORKS and FAILS before character-sheet work.** It covers the same characters and canon.
5. LEO is the final authority. Only LEO's own words approve spending or canon changes.
6. Mirelle maintains section 7, the reviewer notes.

## 2. LEO's nonnegotiables (his words, with dates)
| # | Requirement | Date / source |
|---|---|---|
| 1 | Character sheets: 5 images, then best parts, then a final image, then QC (LOO ) | 2026-12-07 |
| 2 | Madeline has exactly one braid, at the nape and down her back. She has no braid on the side of her head. | Cold open canon. See the video ledger, section 2. |

## 3. WORKS
| Technique | What it fixed | Evidence | Why | Confidence |
|---|---|---|---|---|
| Describe facial actions (brows, eyelids, cheeks, lips), not mood words | Expression accuracy | Video ledger, rolls 9 and C | The model renders physical cues more reliably than mood words | High (carried over from video) |
| Fix the actual picture (edit the reference or start image) rather than asking in words | Armor and hair errors | Video roll C | Words get partly ignored, while pixels anchor the result | High (carried over from video) |

## 4. FAILS
| Technique | What went wrong | Evidence | Why | Use instead |
|---|---|---|---|---|
| Sparkle or twinkle words | Star glints | Video ledger | Taken literally | Plain "soft warm light" |
| Grief or tragedy words ("before tragedy", "trembling") | Tears | Video roll C notes | Emotion words leak in as visuals | Physical facial actions only |
| The word "braid" in the side-of-head hair description | An extra braid on the side of her head | Video roll C | Any mention plants it | Describe the side as "smooth loose hair past her ear" |
| A side-head reference crop | Seeded an extra braid | Video ledger | Crops plant their defects | Use full sheet views, and check crops before using them |

## 5. Open questions and hypotheses
- Do the video lessons hold for still images in the same way? **(hypothesis)**
- Olaris's armor: only the pattern inside the gold trim changes, and the start image's shape and fringe stay as they are (LEO, 2026-12-07, 3:44 PM). Confirm this on the image sheets.

## 6. Round-by-round snapshot
_(Kotoha appends one row per generation round.)_

## 7. Reviewer notes (Mirelle)
_(Which checks caught real problems, which calls were wrong and why, and what to check every time.)_

## 8. Change log
- 2026-12-07 3:50 PM ET: created by Orin, with lessons carried over from the video ledger.
