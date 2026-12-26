---
name: verify-animepipe
description: Drive the real animepipe CLI and the offline Kling paid MCP stdio server through a $0 dry-run end-to-end loop (synthetic script fixtures -> validated ShotContracts -> Kling 4.5 structured prompt -> 20-check preroll_lint -> MCP dry-run payload -> assembled dailies reel + OTIO timeline verified with ffprobe), capture proof under /tmp, and clean up scratch state. Use before declaring an animepipe change done, before any paid or live generation, or whenever a silent regression (stripped camera cues, over-budget prompts, broken assembly wiring) must be ruled out with empirical evidence.
---

# Verify animepipe end to end ($0 dry-run)

`animepipe` is a headless Python pipeline. Its user surfaces are:

- the JSON CLI: `python -B -m animepipe.cli --json <subcommand>` (`doctor`, `validate`, `run`, `prompt-compile`, `assemble`, `edl`, `cost-ledger`, ...)
- the offline Kling paid MCP stdio server: `python -B -m animepipe.connectors.kling_paid.server` (line-delimited JSON-RPC 2.0 on stdin/stdout)

There is no long-running server and no shared database. Each drive is a set of short-lived processes inside one disposable run directory.

The helper `.cursor/skills/verify-animepipe/scripts/verify_e2e.py` drives the whole chain. The feature map in [`features/README.md`](features/README.md) lists each user-facing feature and its proof.

## Launch

`animepipe` needs Python >= 3.11 with `jsonschema`, `numpy`, and `pillow`, plus `ffmpeg`/`ffprobe` on `PATH`. Use a virtualenv interpreter that has those dependencies (written `<venv>` below); a system `python3` without `jsonschema` fails the import, so always call the venv interpreter explicitly.

```bash
cd <repo-root>
export PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1
PY=<venv>/bin/python
RUN_ID="verify-$(date +%Y%m%d-%H%M%S)"
```

Isolation rules:

- One run owns `/tmp/animepipe-verify-$RUN_ID/`. Scratch state goes to `ws/`; proof goes to `evidence/`.
- `run-e2e` refuses a `RUN_ID` whose directory already exists, so concurrent runs never share state. `RUN_ID` must match `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`.
- The synthetic fixture `tests/fixtures/synthetic_3shot/` is copied into `ws/`; the repo's own `runs/` directory is never written.
- Ready means `doctor` exits 0 (see below). Nothing needs to be installed or migrated.

## Doctor

Read-only. Run it first whenever anything looks off.

```bash
$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py doctor
```

It prints JSON and exits 0 only when every required check passes:

- `python_version` >= 3.11 and `dont_write_bytecode` true
- `animepipe_importable`
- `ffmpeg_present`, `ffprobe_present`
- `synthetic_fixture_present` (three ShotContracts plus `beat_sheet.json`)
- `kling_paid_defaults_unpaid`: `KlingPaidConfig()` has `allow_paid=False`, `allow_live_calls=False`, `dry_run=True`
- `cli_doctor`: `python -B -m animepipe.cli --json doctor` exits 0 with `"passed": true`

Informational (non-required) checks: `git_checkout` (this working copy may not be a git checkout) and `no_cache_dirs` (lists any `__pycache__`, `.pytest_cache`, `.ruff_cache`).

## Drive

Full loop through the helper (runs all five stages, then removes `ws/` unless `--keep-ws`):

```bash
$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py run-e2e --run-id "$RUN_ID"
```

Equivalent raw commands, run by hand inside an isolated workspace (`ws/` holds a copy of the fixture):

```bash
WS=/tmp/animepipe-verify-$RUN_ID/ws
mkdir -p "$WS" && cp -r tests/fixtures/synthetic_3shot "$WS/" && cd "$WS"

# Stage 1: script fixtures -> validated ShotContracts -> rendered + PostRecipe shots
$PY -B -m animepipe.cli --json validate --contracts synthetic_3shot/shot_01_dialogue.json synthetic_3shot/shot_02_bridge.json synthetic_3shot/shot_03_hold.json --beat-sheet synthetic_3shot/beat_sheet.json --check-files
$PY -B -m animepipe.cli --json run --contract synthetic_3shot/shot_01_dialogue.json --runs-dir runs
$PY -B -m animepipe.cli --json run --contract synthetic_3shot/shot_02_bridge.json --runs-dir runs
$PY -B -m animepipe.cli --json run --contract synthetic_3shot/shot_03_hold.json --runs-dir runs
$PY -B -m animepipe.cli --json cost-ledger --run-dir runs

# Stage 2: Kling 4.5 structured prompt (derived contract, see Gotchas in the feature file)
$PY -B -m animepipe.cli --json prompt-compile --contract kling45/kling45_contract.json --beat-sheet kling45/kling45_beats.json --asset-pack synthetic_3shot/asset_pack/sheet.json --provider kling --model kling-4.5-preview --structured

# Stage 3: MCP stdio dry-run (initialize -> tools/list -> kling_paid_status -> kling_paid_dry_run), then EOF
$PY -B -m animepipe.connectors.kling_paid.server < requests.jsonl

# Stage 4: stitched timeline
$PY -B -m animepipe.cli --json assemble --shots runs/syn_shot_01_dialogue/post/syn_shot_01_dialogue_post.mp4 runs/syn_shot_02_bridge/post/syn_shot_02_bridge_post.mp4 runs/syn_shot_03_hold/post/syn_shot_03_hold_post.mp4 --output-dir assembled
$PY -B -m animepipe.cli --json edl --sequence assembled/cuts.json --output assembled/timeline.otio --format otio
ffprobe -v error -show_entries format=duration,size:stream=codec_type,codec_name,width,height,sample_rate,channels -of json assembled/dailies_reel.mp4
```

Stage 2 lint calls (`run_preroll_lint`, `lint_prompt`, `prompt_telemetry`) and the two negative probes have no CLI of their own; the helper calls the library functions directly and records their reports.

## Evidence

Everything lands in `/tmp/animepipe-verify-$RUN_ID/evidence/`:

| File | Proof |
| --- | --- |
| `01_doctor.json` | doctor checks |
| `02_cli_run.json` | stage 1: exact commands, exit codes, stdout/stderr, validate result, per-shot route/cost, receipts, cost ledger (`allow_paid: false`, `total_actual_usd: 0.0`) |
| `03_compiled_prompt.txt` | the compiled Kling 4.5 structured prompt |
| `03_prompt_lint.json` | stage 2: `prompt-compile` transcript, `preroll_lint` report (0 fails, 0 warns), telemetry (non-zero `camera_cue_count`), `lint_prompt` raw + normalized, budget, negative probes |
| `03_negative_no_camera_prompt.txt` | 3-beat prompt with camera cues stripped; must raise `PREROLL_20_CAMERA_CUE_COVERAGE` |
| `04_mcp_requests.jsonl`, `04_mcp_responses.jsonl` | raw MCP JSON-RPC transcript |
| `04_mcp_dryrun.json` | stage 3: status (`allow_paid: false`), dry-run plan/receipt (`network_called: false`, `would_dispatch: false`, `cost_usd: 0.0`), audit-hook event list (must contain no socket/DNS/URL events), server exit code 0 |
| `05_artifacts_ffprobe.json` | stage 4: assemble + edl transcripts, OTIO summary, ffprobe of reel, shot posts, and the fixture WAV |
| `artifacts/` | copies of `dailies_reel.mp4`, `sequence.json`, `cuts.json`, `timeline.otio`, `shot1_dialogue.wav` |
| `summary.json` | per-stage pass/fail, `allow_paid: false`, `spend_usd: 0.0`, cleanup result |
| `06_cleanup.json` | teardown result and evidence listing after `ws/` removal |

Proof standards:

- Drive the real CLI and the real MCP server process; no internal setters.
- Record the command, exit code, stdout, and stderr for every child process.
- Check side effects on disk (receipts, post MP4s, sequence, OTIO), not only exit codes.
- A dry-run is proven by observation: the MCP server runs under a `sys.addaudithook` recorder that logs `socket.*`, `urllib.*`, and `http.client*` events. Zero such events plus `network_called: false` is the network proof. The receipt's `cost_usd: 0.0` and the cost ledger are the spend proof.
- Negative proof is required: a run where the stripped-camera prompt or the over-budget prompt is not caught fails stage 2.
- Scratch workspace paths are rewritten to `<ws>` in evidence JSON.

## Cleanup

```bash
$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py cleanup --run-id "$RUN_ID"
```

- Removes `/tmp/animepipe-verify-$RUN_ID/ws/` only.
- Kills only PIDs recorded in `ws/pids.json` by this run, and only if the live PID still has its cwd or argv under this run's `ws/` (guards against PID reuse). Never kills by process name.
- Preserves `/tmp/animepipe-verify-$RUN_ID/evidence/` and writes `06_cleanup.json` there, including `summary_survives`.
- `run-e2e` calls this cleanup itself unless `--keep-ws` is given.
- After cleanup, confirm `/tmp/animepipe-verify-$RUN_ID/evidence/summary.json` still exists.
- Remove cache dirs the test suite may create in the repo: `find . -name __pycache__ -o -name .pytest_cache -o -name .ruff_cache`.

## Helpers

`.cursor/skills/verify-animepipe/scripts/verify_e2e.py` (executable, Python stdlib + `animepipe` imports):

```bash
$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py doctor
$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py run-e2e --run-id "$RUN_ID" [--keep-ws]
$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py cleanup --run-id "$RUN_ID"
```

Exit codes: 0 passed, 1 a stage or check failed, 2 invalid `run-id` or run directory already exists. Each subcommand prints JSON.
