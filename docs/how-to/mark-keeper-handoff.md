# How to mark a Keeper and hand it off

A `Keeper` is a finished shot that the user has selected to keep. Marking it pins a copy
that retention never deletes and writes a handoff record for review.

## 1. Mark the Keeper

```bash
animepipe mark-keeper --shot-id <shot_id> --artifact WS/runs/<shot_id>/post/<shot_id>_post.mp4 \
  --quote "<the user's verbatim approval quote>" --keepers-dir WS/keepers
```

All four flags are required. The quote must be non-empty; it is stored verbatim as the
record of the user's selection. Only mark a `Keeper` after the user has actually chosen it.

## 2. What gets written

- `WS/keepers/<shot_id>_<sha256[:12]><suffix>`: a pinned copy of the artifact, re-hashed to confirm it matches.
- `WS/keepers/<shot_id>_keeper_handoff.json`:

| Field | Meaning |
| --- | --- |
| `shot_id` | The shot |
| `output_path` | Path of the pinned copy |
| `sha256` | Hash of the artifact |
| `leo_quote` | The verbatim approval quote passed with `--quote` |
| `timestamp_utc` | When it was marked |
| `target_gate` | `"Lore Protection Agent -> Lore Verifier"` |

## 3. The review gate

`target_gate` names the generic review path: the Lore Protection Agent checks that the
artifact carries no private lore or secrets that must stay out of shared outputs, then the
Lore Verifier confirms it. `animepipe` only writes the handoff record; it does not run the gate.

## 4. Pinning

`keepers/` and `quarantine/` are pinned forever: `animepipe gc` never deletes them.
`--keepers-dir` must not sit under `dist`, `build`, `out`, `coverage`, or `target`.
