# How to assemble a sequence, export an EDL, and write subtitles

This guide covers turning finished shots into one multi-shot sequence: describing the
order in a `SequenceContract`, building the dailies reel, exporting a CMX 3600 EDL and a
clean-room OpenTimelineIO (OTIO) JSON timeline, checking the 48 kHz audio, and writing
SubRip (`.srt`) subtitles.

Use `WS/` below as a placeholder for your local working folder.

## 1. Describe the order in a `SequenceContract`

A `SequenceContract` lists `ShotContract` files in playback order. Relative paths
resolve against the folder that holds the `SequenceContract` file.

```json
{
  "sequence_id": "scene_01",
  "fps": 24,
  "resolution": {"width": 1920, "height": 1080},
  "shots": [
    {"shot_id": "shot_a", "contract_path": "shots/shot_a.json", "scene_id": "scene_01"},
    {"shot_id": "shot_b", "contract_path": "shots/shot_b.json", "scene_id": "scene_01", "transition_in": "cut"}
  ],
  "audio_bed_cues": [
    {"cue_id": "bed_01", "path": "audio/bed_48k.wav", "start_shot_id": "shot_a", "end_shot_id": "shot_b", "license_ref": "synthetic_test"}
  ]
}
```

| Field | Rule |
| --- | --- |
| `sequence_id`, `fps`, `resolution`, `shots` | Required. `fps` is 1 to 120; width and height must be even. |
| `shots[].shot_id`, `shots[].contract_path` | Required per shot. `shot_id` values must be unique. |
| `shots[].transition_in` / `transition_out` | Optional: `cut`, `whip_pan`, or `camera_cross`. |
| `audio_bed_cues` | Optional music or ambience beds. Each cue names a `path` and may give `start_shot_id`, `end_shot_id`, `start_offset_s`, `gain_db`, and `license_ref`. |
| `asset_pack_refs` | Optional `AssetPack` directories allowed for the shots. |
| `budget` | Optional. Omitted keys default to `"allow_paid": false` and `$0`. |

Schema: [sequence_contract.schema.json](../../animepipe/contract/schemas/sequence_contract.schema.json).

Validate it with the Python API (there is no CLI flag for `SequenceContract` files yet):

```python
from animepipe.contract.sequence import load_sequence_contract

result = load_sequence_contract("WS/scene_01/sequence_contract.json").validate(check_files=True)
print(result.to_dict())
```

The check has two layers, like the `ValidationGate`: the JSON Schema first, then semantic
rules (duplicate `shot_id`s, missing or invalid `ShotContract` files, `shot_id` / `fps` /
resolution mismatches, cross-shot `AssetPack` consistency, scene break order, transitions
between neighbours, audio bed cue references, and the `$0` budget gate).
`canonical_json()` returns deterministic JSON with sorted keys and relative paths only.

## 2. Build the dailies reel

Render each shot first, then join the finished `PostRecipe` outputs in playback order:

```bash
animepipe run --contract WS/scene_01/shots/shot_a.json --runs-dir WS/runs
animepipe run --contract WS/scene_01/shots/shot_b.json --runs-dir WS/runs
animepipe assemble --shots WS/runs/shot_a/post/shot_a_post.mp4 WS/runs/shot_b/post/shot_b_post.mp4 --output-dir WS/dailies
```

`assemble` writes `WS/dailies/sequence.json` (order, sha256, start time, and duration per
clip), `WS/dailies/dailies_reel.mp4`, and `WS/dailies/dailies.receipt.json`. Each clip is
scaled to the first clip's size and frame rate before the clips are joined.

## 3. Export a CMX 3600 EDL and clean-room OTIO JSON

Both exporters live in `animepipe.post.edl_export` and are pure standard library. They
take a list of cut entries in timeline order:

| Entry key | Meaning |
| --- | --- |
| `shot_id` | Clip identifier; also the default reel name. |
| `reel` | Optional explicit reel name. |
| `duration_s` | Clip length in seconds, or give `record_in_s` and `record_out_s`. |
| `source_in_s` / `source_out_s` | Optional in and out points inside the source clip. |
| `transition` | Optional transition into this entry: `"cut"`, or `{"type": "dissolve", "duration_frames": 12}`. The first entry cannot have a dissolve. |
| `media_path` | Optional portable relative media path for OTIO. Absolute paths, drive letters, `~`, backslashes, and `..` are rejected. The default is `<shot_id>.mp4`. |

```python
from animepipe.post.edl_export import export_cmx3600_edl, export_otio_json

cuts = [
    {"shot_id": "shot_a", "duration_s": 3.0, "media_path": "media/shot_a.mp4"},
    {"shot_id": "shot_b", "duration_s": 4.0, "source_in_s": 0.5, "media_path": "media/shot_b.mp4",
     "transition": {"type": "dissolve", "duration_frames": 12}},
]
export_cmx3600_edl(cuts, title="SCENE_01", fps=24, output_path="WS/dailies/scene_01.edl")
export_otio_json(cuts, name="SCENE_01", fps=24, output_path="WS/dailies/scene_01.otio")
```

- The EDL is non-drop frame on the video track. Dissolves are centred on the cut and
  written as the two-line CMX 3600 form. Record out-points are exclusive.
- The OTIO file is plain JSON with one video track. Dissolves become transitions between
  clips. It is written by our own code, with no OpenTimelineIO package required.
- Invalid input raises `EdlExportError`.

## 4. Audio stems: 48 kHz and `-16 LUFS`

- Prepare every stem as 48 kHz WAV with a non-empty `license_ref`. See
  [Prepare audio stems](prepare-audio-stems.md).
- Loudness is set per shot: the `PostRecipe` applies `loudnorm=I=-16:TP=-1.5:LRA=11`
  when `post.loudnorm` is `true`, and output audio is AAC at 48 kHz.
- `assemble` carries each clip's audio into the reel as 48 kHz stereo AAC. When some
  clips have audio and others do not, silent stereo audio is added to the silent clips.
  It does not mix in `audio_bed_cues`; bed mixing is a manual step in your editor.
- Check the result:

```bash
animepipe qa --audio WS/audio/bed_48k.wav
animepipe qa --clip WS/dailies/dailies_reel.mp4 --audio WS/dailies/reel_audio.wav
```

The audio check fails when the sample rate is not 48 kHz, the channel count is not 1 or
2, samples are clipped, the file is empty or silent, or A/V duration drift is over 0.1 s.

## 5. Write `.srt` subtitles

`export_srt_subtitles` in `animepipe.post.timeline` turns dialogue beats into SubRip cues.
Each shot needs `duration_s`; beats without a non-empty `dialogue` string are skipped.
Beat `start_s` / `end_s` are relative to the shot start; without them the beat spans the shot.

```python
from pathlib import Path
from animepipe.post.timeline import export_srt_subtitles

shots = [
    {"shot_id": "shot_a", "duration_s": 3.0, "beats": [{"dialogue": "First line.", "start_s": 0.5, "end_s": 2.5}]},
    {"shot_id": "shot_b", "duration_s": 4.0, "beats": [{"dialogue": "Second line."}]},
]
Path("WS/dailies/scene_01.srt").write_text(export_srt_subtitles(shots), encoding="utf-8")
```

Advanced SubStation Alpha (`.ass`) export is not implemented in this version; use the
`.srt` output and convert it in your subtitle editor if `.ass` styling is needed.

## Related

- [Run a PostRecipe](run-post-recipe.md)
- [Run the QA gate and regression checks](run-qa-gate-and-regression.md)
- [CLI reference](../reference/cli-reference.md)
