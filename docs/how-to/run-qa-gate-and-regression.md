# How to run the QA gate and regression checks

This guide covers checking contracts before rendering, measuring finished clips and
audio, checking continuity across a sequence, comparing a new run with a pinned
`Keeper`, checking `AssetPack` files, and producing a dailies review summary.

Use `WS/` below as a placeholder for your local working folder.

## 1. Run the `ValidationGate`

```bash
animepipe validate --contract WS/shots/shot_a.json --check-files
animepipe validate --beat-sheet WS/beats.json --contracts WS/shots/shot_a.json WS/shots/shot_b.json
```

The `ValidationGate` checks the JSON Schema first, then pipeline rules: resolution,
budget (`allow_paid` defaults to `false`), audio format and license, `PostRecipe` bounds,
files on disk (with `--check-files`), and 180-degree axis continuity in a `BeatSheet`.
Output is JSON with `passed`, `errors`, and `warnings`; the exit code is `1` on failure.

`animepipe run` runs the same gate before any render, so an invalid `ShotContract` never
reaches a `SkinProvider`.

Named gate profiles (`strict`, `dailies`, `draft`) are not implemented in this version.
The gate has one behaviour; choose how much to check with `--check-files`.

## 2. Measure clips, audio, and continuity

```bash
animepipe qa --clip WS/runs/shot_a/post/shot_a_post.mp4
animepipe qa --audio WS/audio/shot_a_dialogue.wav --clip WS/runs/shot_a/post/shot_a_post.mp4
animepipe qa --sequence WS/shots/shot_a.json WS/shots/shot_b.json --beat-sheet WS/beats.json
```

| Check | What it reports |
| --- | --- |
| `--clip` | Black frames, frozen duplicate runs, luminance clipping, size, and fps, each with warn and fail levels. |
| `--audio` | 48 kHz sample rate, 1 or 2 channels, clipping, silence; with `--clip`, A/V duration drift. |
| `--sequence` | Axis-side flips and unbridged emotional jumps (errors); cut-boundary look jumps (warnings). `--frame-pairs OUT IN ...` adds boundary frames for the look check. |

`passed` is true only when every requested check passed.

## 3. Compare a candidate run with a `Keeper` baseline

A `Keeper` is the finished shot the user selected to keep, pinned by
`animepipe mark-keeper` (see [Mark a Keeper and hand it off](mark-keeper-handoff.md)).

There is no automatic regression-diff command or shot-difference contact sheet in this
version. Compare a candidate with the pinned `Keeper` by hand:

1. Find the pinned copy in `WS/keepers/` and its `<shot_id>_keeper_handoff.json`, which
   records the `sha256` of the kept artifact.
2. Hash the candidate and compare:

```bash
sha256sum WS/runs/shot_a/post/shot_a_post.mp4
sha256sum WS/keepers/<shot_id>_<hash>.mp4
```

3. If the hashes differ, run `animepipe qa --clip` on both files and compare the
   metrics, then review both side by side. A changed hash is not by itself a failure;
   only the user decides whether the candidate replaces the `Keeper`.

## 4. Check `AssetPack` integrity

```python
from animepipe.contract.asset_pack import AssetPack, compile_sheet

compile_sheet("WS/packs/pack_a")           # rewrite sheet.json from the category folders
pack = AssetPack.load("WS/packs/pack_a")   # raises ValueError listing any missing files
print(pack.pack_id)
```

`compile_sheet` scans the `angles`, `expressions`, `props`, and `deltas` folders and
writes a deterministic `sheet.json`. `AssetPack.load` rejects a missing or invalid
`sheet.json` and lists every slot whose image file is missing. You can also run
`animepipe validate --contract <ShotContract> --check-files`, which checks the
`AssetPack` files the `ShotContract` references.

Licenses: `AssetPack` `sheet.json` files carry no license field, so license records are
kept outside the pack. Audio stems are license-gated: `audio.license_ref` must be
non-empty. Keep packs clean-room: synthetic or properly licensed art only, with no
private lore. See [Prepare an AssetPack](prepare-asset-pack.md).

## 5. Publish a dailies review summary

```bash
animepipe assemble --shots WS/runs/shot_a/post/shot_a_post.mp4 WS/runs/shot_b/post/shot_b_post.mp4 --output-dir WS/dailies
animepipe report --run-dir WS/runs --markdown WS/dailies/review.md
```

`assemble` builds `dailies_reel.mp4` and `sequence.json`. `report` summarizes
`StageReceipt`s and run logs: stage counts, cache hits and misses, fallback triggers,
spend, and artifacts, with every path relative to the run directory. Share the reel and
`review.md` with the reviewer. Publishing anywhere outside the local working folder
requires explicit user authorization.

## Related

- [Assemble a sequence, export an EDL, and write subtitles](assemble-sequence-and-edl.md)
- [Troubleshoot fallback and GC](troubleshoot-fallback-and-gc.md)
- [CLI reference](../reference/cli-reference.md)
