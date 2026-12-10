# Spend ledger: template (structure only)

The live ledger is kept by the coordinator agent (Orin). It exists because "only the producer's own words approve spending" must be checkable. **This template contains no amounts, real approval dates or account details.**

Rules the ledger enforces:

1. Spending is always IGS Level 1. Only the producer's own words approve it.
2. A note written by an agent that says "approved" is the agent's record, not a decision file, until a decision file exists.
3. Every paid generation is listed with the approval it relies on, or flagged as "no decision file".
4. The review agent for the technical chain checks the ledger and flags paid rows with no approval.

## 1. Spend approvals on record

| # | Date / time | Producer's exact words | Scope as recorded | Decision file |
|---|---|---|---|---|
| S1 | | "..." | what exactly was approved, and what was NOT approved | decisions/<file>.md |

## 2. Generated video rolls

| # | Roll | Date / time | Length | Approval quoted in the run note | Covered by a decision file? |
|---|---|---|---|---|---|
| 1 | | | | | Yes (S1) / No: run note only |

## 3. Image edits

| # | Edit | Date / time | Source | Approval on record |
|---|---|---|---|---|

## 4. Plugin credits (free-tier use is logged too, so pool drain is visible)

| Date / time | Agent | Plugin and model | Task | Credits (0 if free) | Producer approval, if any |
|---|---|---|---|---|---|

## 5. Totals and flags

- Generations found / covered by a decision file / quote-only.
- Flags for the producer, each with a recommended action (for example "verify the quoted approvals against the generator's transcript and record them as decision files").
