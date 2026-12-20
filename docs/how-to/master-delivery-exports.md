# How to produce master delivery exports

This guide covers the files that leave the pipeline after review: the finished
dailies reel, edit timelines for a non-linear editor, 3D colour lookup tables
(LUTs), the dailies review index, contact sheets, subtitles, and portable cache
bundles for handoff.

Use `WS/` below as a placeholder for your local working folder.

## 1. Check the shots before export

Export only shots that pass the checks in
[QA and continuity checks](../reference/qa-and-continuity-checks.md):

```bash
animepipe qa-gate --clip WS/runs/shot_a/post/shot_a_post.mp4 --profile strict
animepipe diff-keeper --baseline WS/keepers/shot_a_keeper_handoff.json --candidate WS/runs/shot_a/qa.json
```

A `Keeper` is the finished shot the user selected to keep. Only the user decides
whether a new candidate replaces a `Keeper`.

Before export, confirm that every `BlueprintRoute` shot was produced from its
declared `ControlPass` and the `HeroFrame` stills it references, through the
`Skinning` step of its `SkinProvider`. See the
[`SkinProvider` matrix](../reference/provider-matrix.md).

## 2. Build the finished reel

```bash
animepipe assemble --shots WS/runs/shot_a/post/shot_a_post.mp4 WS/runs/shot_b/post/shot_b_post.mp4 --output-dir WS/master
```

`assemble` joins the finished `PostRecipe` outputs in playback order and writes
`WS/master/dailies_reel.mp4`, `WS/master/sequence.json`, and
`WS/master/dailies.receipt.json`. See
[Assemble a sequence, export an EDL, and write subtitles](assemble-sequence-and-edl.md)
for audio handling.

## 3. Export edit timelines

```bash
animepipe edl --sequence WS/master/cuts.json --output WS/master/episode_01.edl --format cmx3600 --title EPISODE_01 --fps 24
animepipe edl --sequence WS/master/cuts.json --output WS/master/episode_01.otio --format otio --title EPISODE_01 --fps 24
```

`--sequence` takes a JSON list of cuts, or an object with `cuts`, `entries`, or
`shots`. The CMX 3600 EDL is non-drop frame on the video track. The
OpenTimelineIO (OTIO) file is plain JSON written by our own code, with no
OpenTimelineIO package required. Media references must be portable relative
paths; absolute paths, drive letters, `~`, backslashes, and `..` are rejected.

## 4. Apply a 3D colour LUT

`animepipe.post.color_lut` reads and checks `.cube` 3D LUTs and builds the FFmpeg
`lut3d` filter string. It never runs FFmpeg itself.

```python
from animepipe.post.color_lut import build_lut3d_filter, load_cube_lut, validate_cube_lut

lut = load_cube_lut("WS/luts/master_look.cube")
validate_cube_lut(lut)
print(lut.size, lut.sha256)
print(build_lut3d_filter("WS/luts/master_look.cube", validate=True))
```

| Item | Rule |
| --- | --- |
| `LUT_3D_SIZE` | Required exactly once; the size is 2 to 256. |
| `TITLE`, `DOMAIN_MIN`, `DOMAIN_MAX` | Optional, at most once each. Each `DOMAIN_MIN` channel must be below `DOMAIN_MAX`. |
| Data | Exactly size cubed lines of three finite numbers, red changing fastest. |
| Rejected | 1D LUTs, unknown or duplicate keywords, `NaN` or `Inf`, wrong column counts, wrong line counts, and non-UTF-8 bytes. |
| `interp` | `nearest`, `trilinear`, `tetrahedral` (default), `pyramid`, or `prism`. |

The `sha256` is computed over the exact file bytes, so it matches `sha256sum` of
the `.cube` file. Invalid input raises `ColorLutError`.

## 5. Publish the dailies review index and contact sheets

```bash
animepipe dailies-index --runs-dir WS/runs --output-dir WS/master --title "Episode 01 Dailies"
animepipe contact-sheet --tiles WS/master/tiles.json --output WS/master/contact_sheet.png --columns 4
```

`dailies-index` writes `dailies.md` and a self-contained `dailies.html`. Both list
every shot with its clips, contact sheets, a QA status badge (`PASS`, `WARN`, or
`FAIL`), and its `Keeper` status. Output is deterministic: no timestamps or
absolute paths are written, and every link is relative.

`contact-sheet` renders a labelled PNG grid from a JSON list of tiles. Each tile
has `image_path` and `shot_id`, and may add `timecode`, `beat_label`, and
`qa_status`.

Sharing the index outside the local working folder requires explicit user
authorization.

## 6. Deliver subtitles

Write SubRip (`.srt`) subtitles from dialogue beats with `export_srt_subtitles`,
as shown in
[Assemble a sequence, export an EDL, and write subtitles](assemble-sequence-and-edl.md).

## 7. Package a portable cache bundle

```bash
animepipe cache-bundle --verify --cache-dir WS/runs
animepipe cache-bundle --export --bundle WS/delivery/episode_01_cache.tar.gz --cache-dir WS/runs
```

`--verify` checks every `StageReceipt` and output `sha256` in the cache
directory. `--export` writes a deterministic `.tar.gz` with a
`bundle_manifest.json` and portable paths only. On the receiving side,
`animepipe cache-bundle --import --bundle <bundle> --cache-dir <dir>` restores and
verifies the bundle.

## 8. Record spend

```bash
animepipe cost-ledger --run-dir WS/runs
```

`cost-ledger` adds up `cost_usd` across `StageReceipt`s and enforces the `$0`
default budget cap. By default every run uses `manual_handoff` with
`allow_paid: false`.

## Related

- [Run an episode sequence](run-episode-sequence.md)
- [Run a PostRecipe](run-post-recipe.md)
- [Mark a Keeper and hand it off](mark-keeper-handoff.md)
- [CLI reference](../reference/cli-reference.md)
