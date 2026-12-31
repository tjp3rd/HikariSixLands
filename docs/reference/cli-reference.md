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

### `brief-compile`

```
animepipe brief-compile --brief BRIEF.json [--mode {shot,sequence}] [--output OUT.json]
```

Validates a structured brief JSON and compiles it into a `$0` `ShotContract` (`--mode shot`)
or sequence bundle (`--mode sequence`, default). Never enables paid execution.

### `reframe`

```
animepipe reframe --input IN.mp4 --output OUT.mp4 [--preset {16:9,9:16,1:1,4:5}] [--focus-x 0.5] [--focus-y 0.5] [--width W] [--height H] [--no-audio]
```

Reframes a video clip to a social aspect preset (`9:16` default) using deterministic
focal-point cropping and even-dimension scaling.

### `teaser`

```
animepipe teaser --shots SHOTS.json --output OUT.mp4 [--target-s 15.0] [--fps 24] [--width W] [--height H] [--fade-to-black] [--fade-s 1.0] [--no-audio]
```

Plans and assembles a deterministic social teaser cutdown from a JSON list of shot clips.

### `thumbnail`

```
animepipe thumbnail --video IN.mp4 --output OUT_PNG_OR_DIR [--count 1]
```

Extracts and scores deterministic thumbnail candidates offline. `--count 1` (default) writes
the single hero PNG to `--output`; `--count N` (`N > 1`) writes candidate PNGs and a report
JSON into the `--output` directory.

### `caption-burnin`

```
animepipe caption-burnin --input IN.mp4 --srt CAPTIONS.srt --output OUT.mp4 [--font-size 48] [--position {bottom,top,center}] [--platform generic] [--engine {auto,ass,drawtext}]
```

Burns styled SRT captions into a video clip offline with safe-area styling.

### `provenance`

```
animepipe provenance --action {record,verify,clearance} --ledger LEDGER.json [--root DIR] [--asset PATH] [--origin TEXT] [--clearance {cleared,pending,restricted,rejected}]
```

Records asset SHA-256 provenance entries (`--action record`), verifies recorded hashes
against files under `--root` (`--action verify`), or checks whether all entries are
`"cleared"` (`--action clearance`).

### `episode-validate`

```
animepipe episode-validate --manifest EPISODE.json
```

Validates an episode manifest JSON (scene IDs, numbering, durations) and computes total
episode runtime.

### `migrate-contract`

```
animepipe migrate-contract --input CONTRACT.json [--kind {shot,sequence}] [--output OUT.json]
```

Upgrades a legacy v0/v1.0/v1.1 `ShotContract` or `SequenceContract` JSON to `v1.2`,
validates the result through `ValidationGate`, and optionally writes it to `--output`.

### `hook-pacing`

```
animepipe hook-pacing --durations D1 D2 ... [--format {short,teaser,episode}] [--intro-silence 0.0] [--outro-silence 0.0]
```

Analyzes shot durations and dead air to score opening hook strength and pacing rhythm.

### `safe-zone`

```
animepipe safe-zone --elements ELEMENTS.json --platform {broadcast_16_9,portrait_4_5,square_feed,vertical_short} --width W --height H
```

Audits UI/caption bounding boxes against platform safe-zone insets and occlusion bands.

### `delivery-audit`

```
animepipe delivery-audit --package-dir DIR [--spec SPEC.json] [--require-provenance]
```

Runs pre-publish delivery readiness checks on a release folder: `SHA256SUMS` verification,
FFprobe media spec checks, stray temp/cache detection, and provenance clearance checks.

### `release-package`

```
animepipe release-package --release-id ID --artifacts ARTIFACTS.json --output-dir DIR [--archive]
animepipe release-package --verify PACKAGE_DIR
```

Builds a deterministic release package with `release_manifest.json`, `SHA256SUMS`,
package-relative provenance normalization, and an optional reproducible `.tar.gz` archive,
or verifies an existing package with `--verify`.

### `telemetry-digest`

```
animepipe telemetry-digest --reports R1.json [R2.json ...] [--ledger LEDGER.json] [--events EVENTS.jsonl] [--markdown OUT.md]
```

Aggregates run reports, optional cost ledgers, and optional event logs into a deterministic
production telemetry digest JSON (and optional Markdown summary via `--markdown`).

### `fan-triage`

```
animepipe fan-triage --prompt PROMPT.json [--history HISTORY.json] [--policy POLICY.json] [--reply TEXT]
```

Triages a community fan prompt locally (`$0`) against safety and sliding-window rate-limit
policies, and optionally builds a `FanResponsePack` for human review when `--reply` is passed.

### `playbook-export`

```
animepipe playbook-export --channels CHANNELS.json --items ITEMS.json [--bundle-id ID] [--output OUT.json]
```

Builds and validates a channel-partitioned social playbook export bundle locally (`$0`) and
optionally writes the deterministic JSON bundle to `--output`.

### `localize-validate`

```
animepipe localize-validate --pack PACK.json [--check-parity] [--reference-locale LOCALE] [--required-kinds KIND ...] [--duration-tolerance S]
```

Validates a localization pack JSON and optionally runs cross-locale track/line/duration parity
checks.

### `cast-validate`

```
animepipe cast-validate --sheet SHEET.json [--shot SHOT.json] [--non-strict]
```

Validates a continuity `CastSheet` JSON and optionally resolves a `ShotContract`'s cast
references against it.

### `chapters-export`

```
animepipe chapters-export --chapters CHAPTERS.json [--duration S] [--track-id ID] [--format ffmetadata|youtube|both] [--non-strict] [--output OUT]
```

Validates chapter markers and exports FFmpeg `FFMETADATA1` chapters, YouTube timestamp lines,
or both (default `both`).

### `dialogue-timing`

```
animepipe dialogue-timing --lines LINES.json [--start-s S] [--wpm WPM] [--gap-s S] [--speaker-change-gap-s S] [--fps FPS] [--output OUT.json]
```

Computes deterministic spoken dialogue timing beats from script lines locally (`$0`).

### `stems-export`

```
animepipe stems-export --stems STEMS.json --output-dir DIR [--duration S] [--sample-rate HZ] [--no-overwrite]
```

Validates and mixes local 48 kHz WAV dialogue and M&E (Music and Effects) stems plus a
manifest with `allow_paid: false` enforced.

### `gif-preview`

```
animepipe gif-preview --source VIDEO.mp4 --output OUT.gif|OUT.webp [--format gif|webp] [--start-s S] [--duration-s S] [--fps FPS] [--width W] [--height H] [--max-colors N] [--quality Q] [--loop N]
```

Renders a deterministic local `$0` animated GIF or WebP preview clip from a source video.

### `end-card`

```
animepipe end-card --output OUT.mp4|OUT.png [--mode video|frame] [--aspect-ratio RATIO] [--width W] [--height H] [--title TEXT] [--subtitle TEXT] [--cta TEXT] [--duration-s S] [--fps FPS] [--fade-in-s S] [--fade-out-s S]
```

Renders a deterministic local `$0` end-card still frame (`--mode frame`) or MP4 video
(`--mode video`).

### `audio-clipping`

```
animepipe audio-clipping --audio AUDIO_OR_VIDEO
```

Audits an audio or video file locally for sample-peak clipping, 4x true-peak clipping, DC
offset, and interior silence dropouts.

### `flicker-detect`

```
animepipe flicker-detect --video VIDEO.mp4 [--fps FPS] [--luma-threshold V] [--chroma-threshold V] [--max-flicker-ratio R] [--max-frames N]
```

Audits a video clip locally for temporal luma and chroma flicker reversals.

### `prompt-ab`

```
animepipe prompt-ab (--prompt TEXT | --prompt-file FILE) [--strategies S ...] [--max-variants N] [--reference-id ID]
```

Generates deterministic A/B prompt variants and a pairwise diff report locally (`$0`).

### `snapshot-verify`

```
animepipe snapshot-verify (--root DIR [--output INV.json] | --baseline BASE --current CUR)
```

Builds a deterministic snapshot inventory (`--root`, optionally written with `--output`) or
compares a baseline snapshot against a current directory or inventory JSON for drift.

### `project-init`

`
animepipe project-init --target-dir DIR [--project-name NAME] [--fps FPS] [--width W] [--height H] [--route PuppetRoute|BlueprintRoute] [--no-sample-pack] [--overwrite]
`

Bootstraps a deterministic `$0` project workspace (`animepipe.project.json`, `README.md`,
workspace folders, and an optional starter shot). The written project file loads directly
with `project-config`.

### `project-config`

`
animepipe project-config [--config CONFIG.json] [--set KEY=VALUE ...] [--output OUT.json]
`

Loads a project config (including a bootstrap `animepipe.project.json`), applies
`KEY=VALUE` overrides, and validates the effective `$0` settings. Any attempt to enable
paid spend is refused.

### `preflight`

`
animepipe preflight --workspace DIR [--config CONFIG.json] [--required-path P ...] [--required-tool T ...] [--min-free-mb MB] [--output-dir DIR] [--no-writable-check] [--probe-versions]
`

Runs the pre-render preflight checks on a workspace and exits 1 when a blocking check fails.

### `dag-graph`

`
animepipe dag-graph --sequence SEQUENCE.json [--format mermaid|dot] [--direction LR|TB|RL|BT] [--graph-id ID] [--default-route auto|PuppetRoute|BlueprintRoute] [--no-link-shots] [--output OUT]
`

Renders the pipeline DAG for a shot list, SequenceContract, or BeatSheet as Mermaid or DOT text.

### `benchmark`

`
animepipe benchmark [--work-dir DIR] [--iterations N] [--timeout S] [--include-ffmpeg] [--no-subprocess]
`

Runs the local `$0` micro-benchmark suite and reports per-sample timing statistics.

### `release-notes`

`
animepipe release-notes --before MANIFEST.json --after MANIFEST.json [--title TEXT] [--highlight TEXT ...] [--output NOTES.md]
`

Diffs two release or snapshot manifests into deterministic release notes (optionally written
as Markdown).

### `series-continuity`

`
animepipe series-continuity (--ledger LEDGER.json | --new SERIES_ID) [--episode EPISODE_ID --facts FACTS.json] [--output OUT.json]
`

Creates, extends, or audits a series continuity ledger and exits 1 when the audit finds errors.

### `asset-index`

`
animepipe asset-index --root DIR [--extension EXT ...] [--lookup SHA256_PREFIX] [--output INDEX.json]
`

Builds a content-addressed SHA-256 asset index, reports duplicate groups, and optionally looks
up assets by hash prefix.

### `sfx-cue-sheet`

`
animepipe sfx-cue-sheet --sheet SHEET.json [--edl OUT.edl] [--title TEXT]
`

Validates an SFX / Foley cue sheet and optionally exports deterministic CMX 3600 EDL markers.

### `pose-tween`

`
animepipe pose-tween --keyframes KEYFRAMES.json [--start-frame N] [--end-frame N] [--step N] [--no-shortest-angle] [--output OUT.json]
`

Samples an eased 2D rig pose keyframe track into per-frame poses.

### `camera-shake`

`
animepipe camera-shake [--amplitude-x PX] [--amplitude-y PX] [--rotation-deg D] [--frequency-hz HZ] [--decay K] [--seed N] [--impact-frame N] [--duration-frames N] [--fps FPS] [--output OUT.json]
`

Generates deterministic seeded camera shake offsets per frame.

### `sprite-slice`

`
animepipe sprite-slice --image SHEET.png [--mode bbox|grid] [--cell-width W --cell-height H] [--margin PX] [--spacing PX] [--keep-empty] [--alpha-threshold A] [--min-area PX] [--padding PX] [--output OUT.json]
`

Slices a sprite sheet into regions by alpha bounding boxes (default) or by a fixed grid.

### `loudness-presets`

`
animepipe loudness-presets [--preset ID [--integrated-lufs L --true-peak-dbtp P [--lra-lu R]]]
`

Lists the broadcast and social loudness presets, shows one preset, or checks measured
loudness against it (exit 1 when out of compliance).

### `subtitle-sync`

`
animepipe subtitle-sync --input SUBS.srt|SUBS.vtt [--offset-ms MS] [--speed-factor F] [--min-duration-ms MS] [--fix-overlaps] [--min-gap-ms MS] [--format same|srt|vtt] [--output OUT]
`

Shifts, speed-scales, and optionally de-overlaps SRT or WebVTT subtitles.

### `provider-router`

`
animepipe provider-router [--list | --route-kind puppet|blueprint|hero_frame [--needs-control-pass] [--control-mode MODE] [--duration-s S] [--width W] [--height H] [--preferred-provider ID] [--available ID ...] [--allow-remote]]
`

Lists routable SkinProviders or picks a deterministic `$0` route for one shot. Paid routing is
never enabled.

### `subtitle-qa`

`
animepipe subtitle-qa --input SUBS.srt|SUBS.vtt [--max-cps CPS] [--max-line-length N] [--max-lines N] [--min-duration-ms MS] [--max-duration-ms MS] [--min-gap-ms MS]
`

Audits SRT or WebVTT subtitles for readability and timing, and exits 1 on errors.

### `aspect-audit`

`
animepipe aspect-audit --clip VIDEO.mp4 [--expected-aspect RATIO] [--tolerance T] [--luma-threshold V] [--min-bar-px PX] [--timeout S]
`

Audits a clip for letterbox / pillarbox bars and aspect-ratio mismatch, and exits 1 when it fails.

### `studio-rpc`

`
animepipe studio-rpc [--request JSON | --file REQUEST.json]
`

Dispatches one studio JSON-RPC 2.0 request or batch (stdin when neither flag is given) to the
`$0` studio handlers, and exits 1 when the response carries an error.

### `demo-episode`

`
animepipe demo-episode --output-dir DIR [--episode-id ID] [--width W] [--height H] [--fps FPS] [--frames-per-shot N] [--seed N]
`

Generates a synthetic `$0` 2-scene demo episode with contracts, assets, clips, and a manifest.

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
