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

### `qa`

```
animepipe qa [--clip MP4] [--audio A] [--sequence C [C ...]] [--beat-sheet B] [--frame-pairs OUT IN ...]
```

| Argument | Meaning |
| --- | --- |
| `--clip MP4` | Analyze one video clip (black frames, frozen duplicate runs, luminance clipping, size, fps) |
| `--audio A` | Analyze one audio file (48 kHz, channels, clipping, silence); with `--clip`, also A/V duration drift |
| `--sequence C [C ...]` | Ordered `ShotContract`s for the sequence continuity check (axis side, cut-boundary look, emotional jumps) |
| `--beat-sheet B` | Optional `BeatSheet`; its beats are attached to matching shots for the emotional continuity check |
| `--frame-pairs OUT IN ...` | Optional boundary frame pairs for `--sequence` (even number of paths) |

At least one of `--clip`, `--audio`, or `--sequence` is required. Output includes `clip`,
`audio`, and/or `continuity`, each with its own `passed` and `warnings`/`issues`.
`passed` is true only when every requested check passed.

### `ingest-clip`

```
animepipe ingest-clip --contract P --clip MP4 --run-dir D
```

| Argument | Meaning |
| --- | --- |
| `--contract P` | Required `ShotContract` for the returned clip |
| `--clip MP4` | Required clip returned from the manual handoff |
| `--run-dir D` | Required run directory that receives the copy and receipt |

Validates the `ShotContract`, probes the clip with `ffprobe`, checks the control mode's
720p/1080p target and `post.upscale` parity, copies the clip to
`D/ingest/<shot_id>_ingested<suffix>`, and writes `D/ingest_receipt.json`. Paths in the
output are relative to `D`. A missing clip reports `"status": "awaiting_manual_handoff"`
with exit code `1`.

### `scaffold`

```
animepipe scaffold --shot-id ID --route PuppetRoute|BlueprintRoute --output-dir D [--performance-recipe ID]
```

| Argument | Meaning |
| --- | --- |
| `--shot-id ID` | Required shot id (letters, digits, `_`, `.`, `-`) |
| `--route ROUTE` | Required: `PuppetRoute` or `BlueprintRoute` |
| `--output-dir D` | Required directory for the starter files |
| `--performance-recipe ID` | Optional known performance recipe written on the starter beat |

Writes `D/shot_contract.json`, `D/beat_sheet.json`, `D/asset_pack.json`, and
`D/asset_pack/sheet.json` with empty slot folders, then validates the new `ShotContract`
and `BeatSheet`. `files` lists paths relative to `D`. Re-running with the same inputs
rewrites byte-identical files. Unknown recipes or invalid ids fail with exit code `1`.

### `plan`

```
animepipe plan --contracts P [P ...] --run-dir D
```

| Argument | Meaning |
| --- | --- |
| `--contracts P [P ...]` | Required ordered `ShotContract`s |
| `--run-dir D` | Required run directory whose receipts are inspected |

Builds a `$0` dry-run DAG plan (validate, render/skinning, post, assemble) and predicts
cache hits and misses from existing receipts without rendering or writing anything.
Output includes `dry_run`, `valid`, `shot_count`, per-shot `stages` and `cache`,
`assemble`, `cache_summary`, and `errors`. `passed` mirrors `valid`. Dailies outputs
recorded as absolute paths are relocated inside `D`, so a copied run directory still
predicts correctly.

### `report`

```
animepipe report --run-dir D [--markdown OUT.md]
```

| Argument | Meaning |
| --- | --- |
| `--run-dir D` | Required run directory to summarize |
| `--markdown OUT.md` | Also write the Markdown report to `OUT.md` |

Summarizes `StageReceipt`s and matching run logs: stage counts, cache hits/misses,
estimated durations, fallback triggers, spend, and artifacts. Every path is relative to
`D`. When duplicate receipts share a shot and stage, files are read in sorted path order,
the first valid receipt wins, and later duplicates are listed in `invalid_receipts`.

### `rpc`

```
animepipe rpc [--request JSON | --file P]
```

| Argument | Meaning |
| --- | --- |
| `--request JSON` | One JSON-RPC 2.0 request as a JSON string |
| `--file P` | File containing one JSON-RPC 2.0 request |

With neither option, one request is read from stdin. Methods: `doctor`, `list_recipes`,
`enrich_prompt`, `validate_contract`, `plan_batch`. Stdout is the JSON-RPC 2.0 response
object itself (an empty object `{}` for a notification). Exit code is `1` when the
response carries an `error`; invalid JSON returns `-32700`, and batch arrays are rejected
with `-32600`.


### `batch-handoff`

```
animepipe batch-handoff --contracts P [P ...] --output-dir D
```

| Argument | Meaning |
| --- | --- |
| `--contracts P [P ...]` | Required ordered `ShotContract` JSON files |
| `--output-dir D` | Required output directory for the batch handoff bundle |

Compiles a portable `$0` `manual_handoff` batch directory containing per-shot bundles,
`upload_checklist.csv`, and `manifest.json` across `grok_imagine`, `kling`, and `seedance`
`SkinProvider`s.

### `edl`

```
animepipe edl --sequence P --output OUT [--format cmx3600|otio] [--title T] [--fps F]
```

| Argument | Meaning |
| --- | --- |
| `--sequence P` | Required JSON list of cuts or object with `cuts`/`entries`/`shots` |
| `--output OUT` | Required destination file (`.edl` or `.otio`) |
| `--format cmx3600|otio` | Export format (default: `cmx3600`) |
| `--title T` | Sequence title (default: `ANIMEPIPE_SEQ`) |
| `--fps F` | Frame rate (default: `24.0`) |

Exports a deterministic CMX 3600 EDL or OpenTimelineIO JSON timeline with portable media
references.

### `qa-gate`

```
animepipe qa-gate --clip MP4 [--profile dailies|draft|strict] [--reference-clip MP4]
```

| Argument | Meaning |
| --- | --- |
| `--clip MP4` | Required video clip to evaluate |
| `--profile dailies|draft|strict` | Named QA threshold profile (default: `dailies`) |
| `--reference-clip MP4` | Optional reference clip for SSIM/PSNR comparison |

Evaluates clip metrics against the selected QA profile and returns a deterministic JSON
report (exit `0` on pass, `1` on failure).

### `diff-keeper`

```
animepipe diff-keeper --baseline P --candidate P
```

| Argument | Meaning |
| --- | --- |
| `--baseline P` | Required `Keeper` baseline receipt or QA JSON file |
| `--candidate P` | Required candidate receipt or QA JSON file |

Compares a candidate run against a pinned `Keeper` baseline with deterministic metric drift
tolerances.

### `audit-pack`

```
animepipe audit-pack --pack P
```

| Argument | Meaning |
| --- | --- |
| `--pack P` | Required `AssetPack` directory or `sheet.json` path |

Audits an `AssetPack` for turnaround coverage, license allow-list compliance, alpha/dimension
hygiene, and sha256 manifest integrity.

### `cost-ledger`

```
animepipe cost-ledger --run-dir D [--allow-paid] [--budget-cap USD]
```

| Argument | Meaning |
| --- | --- |
| `--run-dir D` | Required run directory containing `StageReceipt`s |
| `--allow-paid` | Opt in to non-zero spend up to `--budget-cap` |
| `--budget-cap USD` | Maximum allowed spend in USD (default: `0.0`) |

Aggregates `cost_usd` across `StageReceipt`s and enforces the `$0` default budget cap unless
paid spend is explicitly authorized.

### `cache-bundle`

```
animepipe cache-bundle (--verify | --export --bundle P | --import --bundle P) --cache-dir D
```

| Argument | Meaning |
| --- | --- |
| `--verify` | Verify every `StageReceipt` and output sha256 in `--cache-dir` |
| `--export` | Export a portable `.tar.gz` cache bundle to `--bundle` |
| `--import` | Import and verify a `.tar.gz` cache bundle into `--cache-dir` |
| `--cache-dir D` | Required source or target cache directory |
| `--bundle P` | Bundle tarball path (required with `--export` or `--import`) |

Verifies, exports, or imports deterministic content-addressed cache bundles with portable
paths and sha256 integrity checks.

### `dailies-index`

```
animepipe dailies-index --runs-dir D --output-dir D [--title T]
```

| Argument | Meaning |
| --- | --- |
| `--runs-dir D` | Required runs directory containing shot receipts and clips |
| `--output-dir D` | Required destination directory for `dailies.html` and `dailies.md` |
| `--title T` | Page title (default: `animepipe Dailies`) |

Builds a self-contained offline HTML (`dailies.html`) and Markdown (`dailies.md`) dailies
review index with relative links.

### `contact-sheet`

```
animepipe contact-sheet --tiles JSON --output PNG [--columns N] [--title T]
```

| Argument | Meaning |
| --- | --- |
| `--tiles JSON` | Required JSON list of tile objects (`image_path`, `shot_id`, optional `timecode`, `beat_label`, `qa_status`) |
| `--output PNG` | Required destination PNG path |
| `--columns N` | Grid column count (default: `4`) |
| `--title T` | Header title (default: `animepipe Contact Sheet`) |

Renders a deterministic labeled contact sheet PNG with QA status badges.

### `sequence-run`

```
animepipe sequence-run --sequence P --run-dir D [--execute] [--no-resume] [--max-nodes N] [--no-checkpoint]
```

| Argument | Meaning |
| --- | --- |
| `--sequence P` | Required `SequenceContract` JSON path |
| `--run-dir D` | Required run directory for stage outputs and checkpoints |
| `--execute` | Execute stages instead of planning in `dry_run` mode (default is `dry_run: true`) |
| `--no-resume` | Ignore any existing checkpoint in `--run-dir` |
| `--max-nodes N` | Optional maximum number of DAG nodes to process in this invocation |
| `--no-checkpoint` | Skip writing a checkpoint file |

Plans or runs a deterministic multi-shot `SequenceContract` DAG with resume checkpoints and
`$0` default execution.

### `scene-split`

```
animepipe scene-split --beat-sheet P --sequence P [--output-dir D] [--scene-id ID] [--no-carry-hero-frames]
```

| Argument | Meaning |
| --- | --- |
| `--beat-sheet P` | Required `BeatSheet` JSON path |
| `--sequence P` | Required `SequenceContract` JSON path |
| `--output-dir D` | Optional directory to write individual `ShotContract` JSON files |
| `--scene-id ID` | Optional scene identifier override or filter |
| `--no-carry-hero-frames` | Disable automatic end-`HeroFrame` carry across consecutive cuts |

Splits a scene `BeatSheet` and `SequenceContract` into ordered per-shot `ShotContract`
payloads and optionally writes them to `--output-dir`.

### `master`

```
animepipe master --input MP4 --output MP4 --profile youtube_1080p_24|youtube_4k_24|shorts_vertical_1080x1920|dailies_proxy_720p [--no-validate]
```

| Argument | Meaning |
| --- | --- |
| `--input MP4` | Required source video clip path |
| `--output MP4` | Required destination mastered clip path |
| `--profile NAME` | Required delivery mastering profile (`youtube_1080p_24`, `youtube_4k_24`, `shorts_vertical_1080x1920`, or `dailies_proxy_720p`) |
| `--no-validate` | Skip post-encode `ffprobe` CFR, pixel-format, and SAR validation |

Transcodes a clip to a locked delivery profile and validates the output streams.

### `dropbox-match`

```
animepipe dropbox-match --dropbox D --contracts P [P ...] [--output P] [--min-score F] [--duration-tolerance F] [--recursive]
```

| Argument | Meaning |
| --- | --- |
| `--dropbox D` | Required directory containing returned manual `Skinning` clips |
| `--contracts P [P ...]` | One or more `ShotContract` JSON paths to match against |
| `--output P` | Optional destination path for the deterministic `ingest_plan.json` |
| `--min-score F` | Minimum match score threshold (default: `0.5`) |
| `--duration-tolerance F` | Allowed clip duration delta in seconds (default: `0.5`) |
| `--recursive` | Scan subdirectories inside `--dropbox` |

Matches returned manual-handoff clips to `BlueprintRoute` `ShotContract`s without copying or
mutating the drop-box files.

### `av-sync`

```
animepipe av-sync --clip P [--audio WAV] [--fps F] [--drift-tolerance F] [--max-lag F]
```

| Argument | Meaning |
| --- | --- |
| `--clip P` | Required video clip path or directory of PNG frames |
| `--audio WAV` | Optional external WAV audio stem (defaults to the clip audio stream) |
| `--fps F` | Optional frame rate override |
| `--drift-tolerance F` | Maximum allowed A/V drift in seconds before flagging (default: `0.08`) |
| `--max-lag F` | Maximum cross-correlation lag search window in seconds (default: `0.5`) |

Measures deterministic mouth-motion vs. speech-envelope cross-correlation lag and flags A/V
drift or frozen mouths.

### `profile`

```
animepipe profile --run-dir D [--output-dir D] [--top-n N] [--title T]
```

| Argument | Meaning |
| --- | --- |
| `--run-dir D` | Required run directory containing `StageReceipt` JSON files |
| `--output-dir D` | Optional destination directory for `profile.json` and `profile.md` |
| `--top-n N` | Number of slowest shots and bottleneck stages to highlight (default: `5`) |
| `--title T` | Markdown report title (default: `animepipe Stage Timing Profile`) |

Aggregates per-stage timing percentiles, cache hit rates, and bottleneck shots from
`StageReceipt`s.

### `hygiene`

```
animepipe hygiene [--root D] [--exclude-dirs NAME [NAME ...]] [--markdown P]
```

| Argument | Meaning |
| --- | --- |
| `--root D` | Directory to audit (default: `.`) |
| `--exclude-dirs NAME [NAME ...]` | Optional additional directory names to skip |
| `--markdown P` | Optional path to write a Markdown hygiene report |

Audits a directory for forbidden build/cache directories, host path leaks, retired terms,
inline lint/type suppressions, and disallowed HTTP client imports.

### `prompt-compile`

```
animepipe prompt-compile --contract P [--beat-sheet P] [--provider NAME] [--performance-recipe ID] [--max-chars N] [--on-overflow error|truncate]
```

| Argument | Meaning |
| --- | --- |
| `--contract P` | Required `ShotContract` JSON path |
| `--beat-sheet P` | Optional `BeatSheet` JSON path for beat context |
| `--provider NAME` | Optional `SkinProvider` target override |
| `--performance-recipe ID` | Optional performance acting recipe identifier |
| `--max-chars N` | Optional maximum character limit override |
| `--on-overflow error|truncate` | Overflow policy when a prompt exceeds the limit (default: `error`) |

Compiles and lints a deterministic, clean-room, provider-aware prompt from a `ShotContract`.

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
