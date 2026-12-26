# animepipe verification map

This directory is the maintained source for verifying the user-facing behavior of `animepipe`. Read this index before driving the pipeline, then use the matching feature file as the recipe.

## Baseline preconditions

- Work from the repo root with `export PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1` and `PY=<venv>/bin/python`.
- Pick a fresh `RUN_ID`; the run owns `/tmp/animepipe-verify-$RUN_ID/{ws,evidence}`.
- The helper copies `tests/fixtures/synthetic_3shot/` into `ws/`. Never drive the repo's own `runs/` directory.
- Run `$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py doctor` and require exit 0.
- Keep `allow_paid: false`. Never run a live or paid generation from this map.

## Driving conventions

- Start every recipe from the baseline state unless its preconditions say otherwise.
- Treat every command as literal. Keep quoted names and flags unchanged.
- Prefer the helper for the full chain; use the raw CLI commands in each feature file to reproduce one stage by hand.
- Use `--json` on every CLI call so assertions read structured output.
- Restore nothing in the repo: all writes stay under the run directory.

## Proof and skip reporting

- Capture the command, exit code, stdout, and stderr for every driven process.
- Check files written on disk (receipts, MP4s, sequence, OTIO) alongside JSON output.
- Prove `$0` and offline behavior by observation (cost ledger, dry-run receipt, audit-hook events), not by the name "dry-run".
- Record the feature ID and entry point used with every artifact.
- Report an unreachable path with the attempted command and the unmet precondition.
- Do not report a skipped entry point as verified through a different path.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior. It then uses exactly four H2 sections in this order.

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with verify_e2e.py` starts with `Preconditions:` and uses labeled bullets that pair each user action with an exact command and observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

## Features

- [Script to ShotContract](./script-to-contract.md) covers fixture validation, per-shot `run`, receipts, and the `$0` cost ledger.
- [Prompt compile and Pre-Roll lint](./prompt-compile-and-preroll-lint.md) covers Kling 4.5 structured compilation, the 20-check `preroll_lint`, telemetry, and negative probes for stripped camera cues and over-budget prompts.
- [Kling plugin payload dry-run](./kling-plugin-payload-dry-run.md) covers the MCP stdio server handshake, tool listing, status, and the offline dry-run payload.
- [Timeline and PostRecipe assembly](./timeline-postrecipe-assembly.md) covers `assemble`, OTIO export through `edl`, and `ffprobe` checks of the stitched reel and WAV.
