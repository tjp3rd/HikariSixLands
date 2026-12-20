# CLI reference

`animepipe` is a stateless JSON command-line interface. Run it as `animepipe <command>`
after installation, or as `venv/bin/python -m animepipe.cli <command>`.

Global option: `--json` is accepted for explicitness; output is always JSON.
`-h` / `--help` prints usage and exits `0`.

Relative paths inside a `ShotContract` (`asset_pack`, `audio.path`, `blueprint` images,
`blueprint.manual_clip_path`, and `puppet` layer paths) resolve against the directory
that holds the `ShotContract` file, not the current working directory.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success (`"passed": true`), or `--help` |
| `1` | The command failed, the `ValidationGate` rejected the input, a file was missing, a durable path was forbidden, or the command line was invalid |

An invalid command line prints `{"passed": false, "errors": ["invalid command line arguments"]}`
on stdout (argparse usage text goes to stderr). Other errors print
`{"command": ..., "passed": false, "errors": ["<ExceptionType>: <message>"]}`.

## Subcommands

### `doctor`

```
animepipe doctor
```

Checks Python >= 3.11, `jsonschema`, `numpy`, `Pillow`, `ffmpeg`, `ffprobe`, the
libx264 encoder, and yuv420p. `rhubarb` is optional (`warn`). Output: `passed`,
`checks` (name, status, required, detail), `warnings`.

### `validate`

```
animepipe validate --contract P [--check-files]
animepipe validate --beat-sheet B --contracts P [P ...] [--check-files]
```

| Argument | Meaning |
| --- | --- |
| `--contract P` | Validate one `ShotContract` |
| `--beat-sheet B` | Validate a `BeatSheet`; requires `--contracts` |
| `--contracts P [P ...]` | The `ShotContract`s the `BeatSheet` refers to |
| `--check-files` | Also check referenced files on disk (AssetPack, images, puppet layers, WAV header) |

At least one of `--contract` or `--beat-sheet` is required. Output includes
`check_files`, and `contract` and/or `contracts` plus `beat_sheet`, each with
`passed`, `errors`, `warnings`.

### `run`

```
animepipe run --contract P --runs-dir D [--fallback-on-missing-manual]
```

| Argument | Meaning |
| --- | --- |
| `--contract P` | Required `ShotContract` |
| `--runs-dir D` | Required runs directory (must not contain a forbidden durable directory name) |
| `--fallback-on-missing-manual` | When a `manual_handoff` clip is missing, descend the Fallback Ladder and log the audit |

Flow: `ValidationGate` with file checks, DAG cache lookup, `PuppetRoute` render or
`BlueprintRoute` `Skinning`, `PostRecipe`, receipts. Output includes `validation`,
`receipts`, `cache` (per stage hit), `cache_hit`, `effective_route`,
`fallback_ladder`, `fallback_audit`, `render_output`, `final_output`, `cost_usd`,
`errors`, `shot_dir`, and `status` when blocked.

`run_status.json` in `<runs-dir>/<shot_id>/` is `open` while running, `closed` after a
successful `PostRecipe`, `blocked` when waiting on a manual clip, and `failed` on error.

### `assemble`

```
animepipe assemble --shots MP4 [MP4 ...] --output-dir D
```

Builds `D/sequence.json` and `D/dailies_reel.mp4`, and writes `D/dailies.receipt.json`.
Shot ids in `sequence.json` come from file names ending in `_post.mp4`.

### `mark-keeper`

```
animepipe mark-keeper --shot-id ID --artifact P --quote TEXT --keepers-dir D
```

All four arguments are required; `--quote` must be non-empty. Pins the artifact in `D`
and writes `D/<shot_id>_keeper_handoff.json`. Output: `keeper_handoff`, `keeper_handoff_path`.

### `gc`

```
animepipe gc --workspace D [--dry-run | --apply]
```

Dry run by default. Reports `pinned`, `closed_runs`, `skipped_open_runs`,
`receipts_store`, and `would_delete` with `reclaimable_bytes` (dry run) or `deleted`
with `reclaimed_bytes` and `errors` (`--apply`).

### `prompt-batch`

```
animepipe prompt-batch --contract P --output-dir D
```

Compiles the `$0` `manual_handoff` `D/handoff_spec.json` for a `BlueprintRoute`
`ShotContract`. Fails for `PuppetRoute` contracts. Output: `handoff_spec_path`,
`handoff_spec`, `cost_usd`.

## Headless Agent Contract

Any LLM or orchestrator can drive `animepipe` with these guarantees:

1. **Stateless.** No command keeps session state. All state lives in files under the
   workspace you pass (`--runs-dir`, `--output-dir`, `--keepers-dir`, `--workspace`).
2. **One JSON document on stdout.** Parse stdout as a single JSON object. Stderr carries
   only argparse usage text for invalid command lines. Check `"passed"` and the exit code.
3. **Exit codes.** `0` success, `1` failure or gate rejection. Never treat exit `1` as partial success.
4. **`$0` default.** `budget.allow_paid` defaults to `false` and `execution_mode`
   defaults to `manual_handoff`. Do not set `allow_paid: true` or `api_live` without
   explicit user authorization. Spending is a consequential action.
5. **`stochastic` cache semantics.**
   - `stochastic: false` (`puppet_2d`, `post`, `dailies`): a receipt is reused when the
     input hash matches, it passed, and every output exists with the recorded sha256.
   - `stochastic: true` (`skinning`): never reused by default, because the output is not
     guaranteed byte-reproducible. The one exception is a `manual_handoff` ingest, whose
     output is a byte copy of a clip whose hash is part of the input hash.
   - `run` reports per-stage hits in `cache` and an overall `cache_hit`.
6. **Portable paths.** Receipts written by `run` store output paths relative to
   `--runs-dir`, and input hashes use workspace-relative names, so moving a workspace keeps
   cache hits. See the [receipt and cache spec](receipt-and-cache-spec.md).
7. **Blocked is not failed.** `"status": "awaiting_manual_handoff"` means a human or agent
   must supply the clip, or you may pass `--fallback-on-missing-manual`.
8. **Consequential actions.** All consequential actions (push, merge, spend, publish, delete shared skills) require explicit user authorization; 3-way consensus is a quality gate only.
