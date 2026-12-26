# Script to ShotContract

Script to ShotContract lets a user validate synthetic ShotContract and BeatSheet JSON, render each shot through its route and PostRecipe, and confirm every stage receipt records `$0` spend.

## Sub-features

- `contract-validate` validates all three synthetic ShotContracts and the BeatSheet, including referenced files.
- `shot-run-puppet` renders a PuppetRoute shot and its PostRecipe output.
- `shot-run-blueprint` ingests the manual handoff clip for the BlueprintRoute shot and runs its PostRecipe.
- `receipts-zero-cost` records stage receipts and a cost ledger with `allow_paid: false` and zero spend.

## How to get to it (user POV)

- Run `python -B -m animepipe.cli --json validate --contracts <shot.json ...> --beat-sheet <beat_sheet.json> --check-files`.
- Run `python -B -m animepipe.cli --json run --contract <shot.json> --runs-dir <dir>` once per shot.
- Run `python -B -m animepipe.cli --json cost-ledger --run-dir <dir>`.

## Driving it with verify_e2e.py

Preconditions:

- `doctor` exits 0.
- `/tmp/animepipe-verify-$RUN_ID/` does not exist yet.

- **Full chain.** Run `$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py run-e2e --run-id "$RUN_ID"`. Exit code `0`; `evidence/summary.json` shows `"script_to_contract": true`.
- **Validate.** Covered by the same run. `evidence/02_cli_run.json` shows `validate_exit_0`, `all_contracts_passed`, and `beat_sheet_passed` true, and the `validate` transcript has exit code `0`.
- **Run shots.** `runs` lists `syn_shot_01_dialogue` and `syn_shot_03_hold` with `effective_route` `PuppetRoute`, and `syn_shot_02_bridge` with `BlueprintRoute`; every entry has exit code `0`, `passed: true`, `cost_usd: 0.0`.
- **Receipts and ledger.** `receipts` lists at least six `*.receipt.json` files; `cost_ledger.allow_paid` is `false` and `cost_ledger.total_actual_usd` is `0.0`.
- **By hand.** In `ws/`: `$PY -B -m animepipe.cli --json validate --contracts synthetic_3shot/shot_01_dialogue.json synthetic_3shot/shot_02_bridge.json synthetic_3shot/shot_03_hold.json --beat-sheet synthetic_3shot/beat_sheet.json --check-files` exits `0` with `"passed": true`.

## Gotchas

- `validate --contract <shot> --beat-sheet <beats>` fails with `--beat-sheet needs --contracts`. Use `--contracts` (plural) when passing a BeatSheet.
- `run` resolves fixture-relative paths (`asset_pack`, `audio`, `manual_handoff`) against the contract's directory, so run it with the copied fixture directory intact.
- Each `run` takes several seconds because ffmpeg renders and post-processes real media.
- `--runs-dir` must not contain a forbidden durable directory name such as `dist`, `build`, or `out`.
