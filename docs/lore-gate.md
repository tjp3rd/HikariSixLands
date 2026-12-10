# The lore gate: keep a deep story consistent while agents create around it

A writer with a deep world (many characters, places, powers, a long timeline) can hand fan-facing and creative work to AI agents only if something guards the lore. The lore gate is a small, reusable design for that: a canon library, a lore reviewer, an independent verifier, three plain verdicts, an intake that asks instead of guessing, and a trigger that keeps the gate quiet while creative work is still being drafted. It was built for the 30Tics series (used here only as the example) and is written to be adopted by any writer.

## The design in six parts

1. **A canon library.** One folder tree (lore/) that holds the author's raw material (inbox/) and the organized facts (canon/). Every fact cites its source and carries a status. The structure is a starting proposal; the reviewer reshapes it from the author's answers.
2. **A lore reviewer** (the Lore Keeper agent). It checks what the creator picks as a keeper in the creative pipeline, and everything a fan-facing agent picks or creates to post or share: text, GIFs, stills, clips, captions, thumbnails, video descriptions, chat messages, lyrics and on-screen text.
3. **An independent verifier** (the Lore Verifier agent). It re-opens the item and the canon files itself and agrees or disagrees with the review, with a reason. It reports to the same lead as the reviewer, not to the reviewer, and it never rewrites content.
4. **Three verdicts.** PASS; FIX (with exact corrections, each backed by a canon quote); HOLD-ASK-AUTHOR, used when the canon does not say. A held item waits for the author.
5. **Ask-never-guess intake.** When the author provides episodes or lore documents, the reviewer reads them and asks the author a numbered, plain-word batch of questions (how to organize, what is canon, what fans may know, spellings, official looks). Answers are logged. Nothing is assumed.
6. **Two triggers, quiet otherwise.** The reviewer does not run during drafting, prompting, rerolls or retries, so creative work is never slowed. It runs when the creator picks a keeper ("yes, this one is perfect", "I'm going to use this one") and, for fan-facing agents, on everything they pick or create to post or share, every time.

## Flow

```mermaid
flowchart LR
  C["Creator picks a keeper"] -->|"hand-off with the creator's exact words"| K["Lore Keeper: review record"]
  F["Fan-facing agent: picked or created to post or share"] -->|"every time"| K
  K -->|"every review"| V["Lore Verifier: AGREE or DISAGREE"]
  V -->|"DISAGREE"| K
  K -->|"still disagree"| A["Author decides"]
  V -->|"AGREE and PASS"| Q["Existing QC reviewer or release"]
  Q --> A
  K -->|"HOLD"| A
```

The lore gate is an extra gate. It does not replace image, video, music or social QC reviewers, and it does not approve anything: only the author's own words approve.

## Where it sits in a production pipeline

- **Creative pipeline, when the creator picks a keeper:** the agent that hears the creator's words ("yes, this one is perfect", "I'm going to use this one", "that's the one") hands that selected output to the Lore Keeper together with the creator's exact words, then the Verifier checks the review. Nothing is reviewed while the work is still being drafted, prompted or rerolled, and no creative agent waits on the gate. If the review says FIX, the agent makes a corrected version and the creator picks again.
- **Fan-facing agents, every time:** everything a fan-facing agent picks or creates to post or share goes to the Lore Keeper, then the Verifier, then the social reviewer, then the author.

## The four checks

| Check | Question |
|---|---|
| Quality | Is it clear, on tone, with names spelled right? (Art, audio and platform quality stay with the other reviewers.) |
| No new or unconfirmed lore | Is every fact in it in the canon files? Anything else is flagged and held, never invented. |
| Lore used correctly | Names, timeline, relationships, terms, looks, places and symbols match the canon. |
| No spoilers beyond what the author cleared | Only what the spoiler-status table lists as cleared may reach fans. Unknown means held. |

## Canon rules in one paragraph

Only the author-confirmed information is canon. What an agent extracts or infers is PROPOSED until the author confirms it, and a PROPOSED fact can never justify a PASS. Each fact cites its source (episode and position, document and section, or the author's quoted words with the date). Conflicts list both versions and become a question. Nothing is deleted; replaced facts are marked SUPERSEDED. See templates/CANON-RULES.md.

## Adopting it

1. Copy lore/ (the empty scaffold), templates/ and agents/ into your repo. Keep the lore folder name or change it everywhere.
2. Add the roster lines in configs/roster-lines.yaml to your roster and run your roster validator.
3. Give the author's episodes and lore documents to the Lore Keeper in lore/inbox/ and let it ask its first round of questions (templates/INTAKE-PLAN.md has a generic starter list).
4. Point each agent at the gate: one short paragraph in its prompt (see agents/lore-keeper.md, section "Handoff lines for other agents"), one version for creative agents and one for fan-facing agents.
5. Rename the author's title and the verdict names to fit your project.

## Limits, stated plainly

- These are prompts and a folder protocol, not enforcement code. The gate works because every agent follows it and the author reads the held items.
- Two agents can still share a blind spot. The verifier reduces that risk; it does not remove it. The author is the final authority.
- The library is only as good as the material the author provides and the answers the author gives.

Licence: released with this repository's licence for code and documentation. The example series name stays the property of its owner.
