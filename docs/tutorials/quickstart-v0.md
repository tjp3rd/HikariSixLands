# Tutorial: quickstart v0 (`$0` synthetic 3-shot run)

This tutorial takes you from a fresh checkout to a finished `dailies_reel.mp4`, a pinned
`Keeper`, and a retention report. It uses the synthetic, non-canon benchmark pack in
`tests/fixtures/synthetic_3shot/`. Nothing here costs money or uses the network.

All commands run from the repository root. Every command prints exactly one JSON document
on stdout and exits `0` on success or `1` on failure.

## 1. Set up the environment

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.lock
venv/bin/pip install setuptools
venv/bin/pip install --no-build-isolation --no-deps -e .   # installs the animepipe command
```

Python 3.11 or newer and system `ffmpeg`/`ffprobe` with libx264 are required. If you skip
the install, `venv/bin/python -m animepipe.cli` works the same as `animepipe`.

Choose a workspace for outputs. Do not put it under `dist`, `build`, `out`, `coverage`,
or `target`, because those directory names are refused for durable outputs.

```bash
export WS=runs/quickstart
export FIX=tests/fixtures/synthetic_3shot
```

## 2. Check the environment with `doctor`

```bash
animepipe doctor
```

Expect `"passed": true`. Each check (`python`, `jsonschema`, `numpy`, `PIL`, `ffmpeg`,
`ffprobe`, `libx264`, `yuv420p`) reports `pass` or `fail`. The optional `rhubarb`
binary reports `warn` when missing, and that does not fail the command.

## 3. Validate the BeatSheet and the three ShotContracts

```bash
animepipe validate --beat-sheet $FIX/beat_sheet.json \
  --contracts $FIX/shot_01_dialogue.json $FIX/shot_02_bridge.json $FIX/shot_03_hold.json \
  --check-files
```

The `ValidationGate` checks each `ShotContract` against its schema and rules, then checks
the `BeatSheet`: every beat must name a known `shot_id`, and screen direction must stay
continuous across the 180-degree axis. `--check-files` also confirms that the `AssetPack`,
images, and audio WAV files exist. Expect `"passed": true` and exit code `0`.

The three shots are:

| Shot | Route | Content |
| --- | --- | --- |
| `syn_shot_01_dialogue` | `PuppetRoute` (`dialogue`) | 2 s dialogue with WAV-driven lip-flap |
| `syn_shot_02_bridge` | `BlueprintRoute` (`pinned_keyframes`) | 1.5 s `manual_handoff` gap bridge |
| `syn_shot_03_hold` | `PuppetRoute` (`harmony_hold`) | 2 s still hold |

## 4. Compile the manual handoff spec

```bash
animepipe prompt-batch --contract $FIX/shot_02_bridge.json --output-dir $WS/handoff
```

This writes `$WS/handoff/handoff_spec.json` with the exact prompt, the ordered
`<IMAGE_n>` list, the control mode, and `"target_resolution": "720p"`, at
`"cost_usd": 0.0`. In real use you would run that spec by hand and save the downloaded
clip. The fixture already ships a synthetic clip at
`blueprint.manual_clip_path` (`manual_handoff/shot2_bridge_raw.mp4`), so you can continue.
See [Manual handoff to Grok Imagine](../how-to/manual-handoff-grok-imagine.md).

## 5. Run each shot twice (pass 1 miss, pass 2 cache hit)

```bash
for s in 01_dialogue 02_bridge 03_hold; do
  animepipe run --contract $FIX/shot_$s.json --runs-dir $WS/runs   # pass 1
  animepipe run --contract $FIX/shot_$s.json --runs-dir $WS/runs   # pass 2
done
```

On pass 1, `"cache_hit": false` and every stage in `"cache"` is `false`. On pass 2,
`"cache_hit": true` and every stage is `true`, because the inputs did not change.
Each successful run writes:

- `$WS/runs/<shot_id>/post/<shot_id>_post.mp4`, the finished shot
- `$WS/runs/receipts/<shot_id>/<stage>.receipt.json`, one `StageReceipt` per stage
- `$WS/runs/<shot_id>/run_status.json` with `"status": "closed"`

The stages are `puppet_2d` then `post` for `PuppetRoute`, and `skinning` then `post`
for `BlueprintRoute`. Every run reports `"cost_usd": 0.0`.

## 6. Assemble the dailies reel

```bash
animepipe assemble --shots \
  $WS/runs/syn_shot_01_dialogue/post/syn_shot_01_dialogue_post.mp4 \
  $WS/runs/syn_shot_02_bridge/post/syn_shot_02_bridge_post.mp4 \
  $WS/runs/syn_shot_03_hold/post/syn_shot_03_hold_post.mp4 \
  --output-dir $WS/dailies
```

This writes `$WS/dailies/sequence.json`, `$WS/dailies/dailies_reel.mp4`, and
`$WS/dailies/dailies.receipt.json`. The clips are normalized to the first clip's size and
fps before concatenation. If any clip has audio, silent clips get a silent stereo 48 kHz track.

## 7. Mark a Keeper

```bash
animepipe mark-keeper --shot-id syn_shot_02_bridge \
  --artifact $WS/runs/syn_shot_02_bridge/post/syn_shot_02_bridge_post.mp4 \
  --quote "Synthetic test keeper" --keepers-dir $WS/keepers
```

The artifact is copied into `$WS/keepers/` under `<shot_id>_<sha256[:12]>.mp4`, and
`$WS/keepers/syn_shot_02_bridge_keeper_handoff.json` records the sha256 and the verbatim
quote. See [Mark a Keeper and hand it off](../how-to/mark-keeper-handoff.md).

## 8. Preview retention with `gc --dry-run`

```bash
animepipe gc --workspace $WS --dry-run
```

`gc` is a dry run by default. The report lists `closed_runs`, `skipped_open_runs`,
`pinned` directories (`keepers/`, `quarantine/`), and `would_delete`. Nothing is
deleted. See [Troubleshoot fallback and GC](../how-to/troubleshoot-fallback-and-gc.md).

## Next steps

- [Author a ShotContract](../how-to/author-shot-contract.md) for your own shots.
- [CLI reference](../reference/cli-reference.md) for every flag and exit code.
