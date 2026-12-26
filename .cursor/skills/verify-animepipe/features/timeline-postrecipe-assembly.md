# Timeline and PostRecipe assembly

Timeline assembly lets a user stitch the PostRecipe outputs of several shots into one dailies reel, export the cut list as an OTIO timeline, and confirm the rendered media with `ffprobe`.

## Sub-features

- `assemble-reel` concatenates the three shot post MP4s into `dailies_reel.mp4` and writes `sequence.json`.
- `otio-export` exports the cut list as an OTIO `Timeline.1` JSON file with one clip per shot.
- `ffprobe-reel` checks the reel has non-zero bytes, video and audio streams, and a duration matching the shots.
- `ffprobe-wav` checks the fixture dialogue WAV is a 48 kHz audio stream.
- `evidence-copies` copies the reel, sequence, cuts, OTIO, and WAV into evidence so they survive cleanup.

## How to get to it (user POV)

- Run `python -B -m animepipe.cli --json assemble --shots <post.mp4 ...> --output-dir <dir>`.
- Run `python -B -m animepipe.cli --json edl --sequence <cuts.json> --output <timeline.otio> --format otio`.
- Inspect media with `ffprobe -v error -show_entries format=duration,size:stream=codec_type,codec_name -of json <file>`.

## Driving it with verify_e2e.py

Preconditions:

- `doctor` exits 0.
- Stage 1 produced `runs/<shot_id>/post/<shot_id>_post.mp4` for all three shots.

- **Full chain.** Run `$PY -B .cursor/skills/verify-animepipe/scripts/verify_e2e.py run-e2e --run-id "$RUN_ID"`. `evidence/summary.json` shows `"stitched_timeline_artifacts": true`.
- **Assemble.** `evidence/05_artifacts_ffprobe.json` shows the `assemble` transcript with exit code `0`, `assemble.cost_usd` `0.0`, and `sequence.sequence` with three entries.
- **OTIO.** The `edl otio` transcript has exit code `0`; `otio_summary.schema` is `Timeline.1`, `clip_names` lists the three shot ids, and `otio_duration_matches_sequence` is true.
- **ffprobe.** `ffprobe.dailies_reel.bytes` is greater than `0`, it has video and audio streams, and its duration is within 0.1 s of the sum of the shot post durations. `ffprobe.dialogue_wav` has a 48 kHz audio stream.
- **Artifacts.** `evidence/artifacts/` contains `dailies_reel.mp4`, `sequence.json`, `cuts.json`, `timeline.otio`, and `shot1_dialogue.wav` with SHA-256 hashes listed in `evidence_artifacts`.

## Gotchas

- `assemble --shots` takes the shot MP4 files, not shot run directories; passing a directory fails with `shot video not found`.
- `assemble` writes `sequence.json` with a `sequence` list and absolute media paths. `edl` reads only `cuts`, `entries`, or `shots`, and OTIO export rejects absolute media paths. The helper derives `assembled/cuts.json` with `record_in_s`, `record_out_s`, and workspace-relative `media_path` values.
- Cut entries need `record_out_s`; `duration_s` alone is rejected with `missing required key 'record_out_s'`.
- The bridge shot post is about 1.29 s after PostRecipe, shorter than its 1.5 s source clip. Compare the reel against the post outputs, not the contracts.
- `assemble` does not emit a standalone WAV; the reel carries an AAC audio stream, and the WAV check uses the fixture dialogue audio.
