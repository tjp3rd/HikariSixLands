# Creative Preference System: workflow and roles

Owner: LEO (final authority). Overseer: Orin (LOO The Coordinator). Profile keeper: Iroha (Art Director). Tool: `scripts/prefs.py`. Active session: `ACTIVE_SESSION`.

## 1. The bot that receives LEO's feedback logs it right away
- Trigger: LEO clearly says yes/no (approve/reject, like/dislike) about an image, clip, track, prompt or review.
- Where he says it does not matter: if LEO gives the feedback in a creative bot's own chat (not through Orin), that bot logs it itself, with LEO's exact words (LEO, 2026-12-10: "yes that bot can log it").
- Run: `python3 preferences/scripts/prefs.py log --medium M --verdict like|dislike --bot <you> --asset <path or description> --quote "<his exact words>" --why "<his reason>" --tags a,b`
- Only LEO's words count. Quote exactly; never paraphrase, never log your own opinion or another bot's. Relayed feedback counts only if Orin/the relayer quotes LEO verbatim; otherwise ask for the quote.
- No "why": ask once ("what made it work / not work?"). If he doesn't answer, log with no `--why` (stored as "why: not given", weight low).
- Vague or mixed replies ("it's ok", "maybe") are not a verdict: don't log; ask yes/no.
- Mixed feedback (likes the light, dislikes the pose) = two entries.
- Style tags grow freely (LEO, 2026-12-10): any bot may create a tag when logging. Reuse an existing tag when one fits (`prefs.py stats` and `prefs.py tags` list them); duplicates are fine, Iroha merges them. Tags name what he reacted to: light, palette, pacing, mood, character beat, instrument...
- Tell the Art Director that a batch is ready (file note in your run notes; Orin routes if needed).

## 2. The Art Director (Iroha) keeps the profile
After each feedback batch (or at the end of a session):
1. Check the style tags: if the same thing has two tags (duplicates or near-synonyms such as `rainy-light` and `rain-lighting`), merge them into one canonical tag in `TAGS.md` (add the canonical tag to the Glossary, add alias -> canonical rows to the Alias map). Never edit old entry files to rename a tag; `prefs.py stats` counts aliases under the canonical tag.
2. `prefs.py stats` for counts and candidate patterns (merged tags included).
3. Read the entries behind the candidates (likes and dislikes together, all three media).
4. Rewrite `sessions/<active>/PROFILE.md`:
   - A pattern needs **>= 2 supporting entries** (low-weight entries count half). One-offs go in a "watch" note, not in Apply first.
   - Flag contradictions under Open contradictions with both entry links and the question for LEO. Never average them away.
   - **Apply first**: <= 15 bullets, ids AF1..AF15, imperative, specific, each backed by evidence. Merge and prune; keep it short.
   - Fill Emotional / Stylistic / Narrative / Per-medium notes; update Evidence counts with entry links.
   - Describe taste in the work, not LEO as a person.
   - Add a Changelog line: date, what changed, entries it rests on.
5. `prefs.py check` must pass (it also checks the alias map). Tell Orin the profile was updated.

## 3. All creative bots apply it
- Before writing any image, video or music prompt, review or edit decision: read PROFILE.md's **Apply first** (or run `prefs.py profile-prompt`). Don't read the entries.
- In the run notes cite the bullets applied (e.g. "Applied AF2, AF5; AF7 n/a for this shot").
- A bullet that clashes with the brief, LEO's latest instruction or a technical limit (LEARNINGS ledgers): LEO's latest words win; note the clash and ask the Art Director.
- Profile empty ("No entries yet"): fall back to canon and the LEARNINGS ledgers; do not invent taste.

## 4. Reviewers add "Profile fit"
Mirelle (image), Vesper (video), Cadence (music): add one line to each QC card: `Profile fit: fits | partial | conflicts. AFn applied, AFm missed, <short reason>`. It is advice to LEO, not a verdict; only LEO's yes/no becomes an entry.

## 5. Orin (LOO) oversees
Confirms entries carry exact quotes, the profile is updated after batches, Apply first stays <= 15, sessions are named and archived, and contradictions get put to LEO. Starting or switching a session for a new project goes through Orin and LEO. Nothing here posts, sends, spends or publishes. Publishing (LEO, 2026-12-10: "yes"): the repo carries the preference scripts and templates only; sessions stay private.

## 6. Audience profile (LEO, 2026-12-10 3:23 AM ET: "Yes, use the Creative Preference System and add an audience profile")
The same system also keeps an audience side in `audience/`. `AUDIENCE-PROFILE.md` and `TAGS.md` there record what large fantasy and anime audiences respond to and why. It is fed only by Akashi-verified entries in `lmo/trend-catalog/TREND-LOG.md`, which every quarterly playbook refresh adds to. Lyra keeps it the same way Iroha keeps the taste profile:
- A pattern needs at least 3 verified entries (LEO, 3:24 AM ET: "make the pattern 3 verified trend entries"). They may share a source, and each pattern shows "distinct sources: N" so readers can see how broad its evidence is.
- Contradictions are flagged.
- Apply first has up to 15 bullets (AP1..AP15).
- Every change goes in the Changelog.
- It tracks dated predictions and scores them as hits or misses at the next refresh.
It covers aggregate audiences only and never profiles individual people. Social bots read its Apply first section. It never replaces LEO's taste profile, and where the two clash, LEO decides. Like sessions, it stays private and out of the repo.

## Relation to other ledgers
The LEARNINGS ledgers are technical (what the model does). This system is taste. Keep them separate.
