# Receipt and cache spec

## Schemas (authoritative)

Field definitions live in the JSON Schemas. Read them directly rather than relying on copies:

- [`ShotContract`: shot_contract.schema.json](../../animepipe/contract/schemas/shot_contract.schema.json)
- [`BeatSheet`: beat_sheet.schema.json](../../animepipe/contract/schemas/beat_sheet.schema.json)
- [`AssetPack`: asset_pack.schema.json](../../animepipe/contract/schemas/asset_pack.schema.json)
- [`StageReceipt`: stage_receipt.schema.json](../../animepipe/contract/schemas/stage_receipt.schema.json)

All schemas are JSON Schema Draft 2020-12.

## `StageReceipt`

A `StageReceipt` is the content-addressed record of one pipeline stage run. It requires
`shot_id`, `stage`, `input_hash`, `output_paths`, `output_hashes`, `stochastic`,
`passed`, `errors`, `cost_usd`, and `timestamp_utc`, allows an optional
`fallback_audit`, and forbids any other property. `output_paths` and `output_hashes`
must have the same length. Hashes are 64-character lowercase sha256 hex strings.

| `stage` | Produced by | `stochastic` |
| --- | --- | --- |
| `puppet_2d` | `PuppetRoute` renderer | `false` |
| `skinning` | `BlueprintRoute` `SkinProvider` | `true` |
| `post` | `PostRecipe` | `false` |
| `dailies` | `assemble` | `false` |

`fallback_audit` records a Fallback Ladder step: `rung` (1 to 4), `action`, `reason`,
and `trigger_hash` (sha256 hex).

Stage-specific details that do not fit the receipt, such as the `PostRecipe` stage list
and `ffprobe` verification, are written beside the output as `<shot_id>_post_audit.json`.

### Where receipts are stored

- `<runs-dir>/receipts/<shot_id>/<stage>.receipt.json` for `run` stages
- `<output-dir>/dailies.receipt.json` for `assemble`

Receipts are written atomically (temporary file, then rename) after schema validation.

## Workspace-relative portable paths

- `run` receipts store `output_paths` relative to `--runs-dir` (POSIX separators).
- Input hashes name each input file relative to an anchor: `contract:<path>` for files
  under the `ShotContract` directory, then `runs:<path>` for files under `--runs-dir`.
  A file under neither anchor gets a `contract:` name relative with `../`.
- Absolute path strings inside the hashed contract payload are rewritten the same way, but
  only for path-valued keys, so a prompt that starts with `/` is hashed verbatim.
- Result: moving a workspace, or copying it to another absolute location, keeps cache hits.
- `assemble` receipts currently record absolute output paths.

## Early-cutoff SHA-256 cache keys

Hash helpers in `animepipe/cache/dag_cache.py`:

| Helper | Computes |
| --- | --- |
| `hash_file(path)` | sha256 of a file's bytes |
| `hash_bytes(data)` | sha256 of an in-memory byte string |
| `contract_input_hash(contract)` | sha256 of the canonical JSON of a `ShotContract` |
| `compute_input_hash(payload, file_paths, path_labels=None)` | sha256 of canonical JSON of the payload plus an ordered list of (path name, file sha256) |

Canonical JSON uses sorted keys and compact separators.

A `run` stage input hash covers the stage name, the portable contract payload, and the
content of every input file: the `AssetPack` `sheet.json` and all pack files, the audio
stem, `blueprint` images and the manual clip, and `puppet` layer files outside the pack.
The `post` stage hashes its input video, the audio stem, and the `post` settings.

**Cache hit** requires: the receipt exists and is valid, `passed` is true, `input_hash`
equals the current hash, the receipt is reusable under the `stochastic` rule below, and
every output still exists with its recorded sha256. A render-stage hit also requires the
stored `fallback_audit` to equal the current one.

**Early cutoff:** downstream stages hash their input files. If a rebuilt upstream stage
produces byte-identical output, downstream stages stay cached.

## `stochastic: true/false`

- `stochastic: false`: deterministic stage; reuse is safe when hashes match.
- `stochastic: true`: output is not guaranteed byte-reproducible; `lookup_cache` treats
  it as a miss unless `allow_stochastic=True`.
- `run` sets `allow_stochastic` for `skinning` only when the contract is in
  `manual_handoff` mode and `blueprint.manual_clip_path` exists, because the ingested
  output is a byte copy of that clip and the clip's hash is part of the input hash.
