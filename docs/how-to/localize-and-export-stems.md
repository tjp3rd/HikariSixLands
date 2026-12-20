# How to localize and export stems

This guide prepares the pieces a localized release needs from a finished
episode or shot: estimated dialogue timing, a localization pack that lists the
subtitle, caption, dub and audio-description tracks for each locale, a parity
check across locales, time-aligned Dialogue and M&E (Music and Effects) stems,
and chapter markers.

Every module here is available both as a Python API (shown in the snippets below)
and through the `$0` `animepipe` CLI (`dialogue-timing`, `localize-validate`,
`stems-export`, and `chapters-export`; see the
[CLI reference](../reference/cli-reference.md)). Everything runs locally and costs `$0`.

Use `WS/` below as a placeholder for your local working folder.

## 1. Estimate dialogue timing from the script

`animepipe.performance.dialogue_timing` turns ordered script lines into timed
beats. Story text always comes from the human writers; this module only
estimates how long each line takes to speak.

```python
from animepipe.performance.dialogue_timing import DialogueLine, build_dialogue_timeline

lines = [
    DialogueLine("We should leave before the storm reaches the ridge.", speaker="a", line_id="line_001"),
    DialogueLine("Wait, do you hear that?", speaker="b", line_id="line_002", pace="brisk"),
]
beats = build_dialogue_timeline(lines, fps=24, speaker_change_gap_s=0.3)
for beat in beats:
    print(beat.to_beat_dict())
```

The spoken length of one line is its word count at the speaking rate (150 words
per minute by default), scaled by its pace, plus fixed pauses for commas,
semicolons, colons, dashes and ellipses. `estimate_line_duration_s` returns that
length for a single line.

| Pace | Duration multiplier |
| --- | --- |
| `slow` | 1.25 |
| `measured` | 1.1 |
| `normal` | 1.0 |
| `brisk` | 0.9 |
| `fast` | 0.8 |

Set `fps` to snap every boundary to the frame grid. Each beat's
`to_beat_dict()` gives `dialogue`, `speaker`, `start_s` and `end_s`, which the
subtitle writer reads; see
[Assemble a sequence, export an EDL, and write subtitles](assemble-sequence-and-edl.md).
A human-written `BeatSheet` can be split into `ShotContract`s with
[Direct performance beats](direct-performance-beats.md).

## 2. Build a localization pack

`animepipe.contract.localization` records which localized files exist for one
content item. Each `LocaleTrack` has a locale, a kind, a relative path, and
optionally the dialogue line ids it covers and its duration.

```python
from animepipe.contract.localization import build_localization_pack, validate_localization_pack

pack = build_localization_pack(
    "episode_01",
    "en-US",
    [
        {"locale": "en-US", "kind": "subtitle", "path": "loc/en-US/subs.srt", "line_ids": ["line_001", "line_002"]},
        {"locale": "es-MX", "kind": "subtitle", "path": "loc/es-MX/subs.srt", "line_ids": ["line_001", "line_002"]},
        {"locale": "es-MX", "kind": "dub", "path": "loc/es-MX/dub.wav", "duration_s": 42.0},
    ],
)
print(validate_localization_pack(pack).passed)
```

| Kind | Meaning |
| --- | --- |
| `subtitle` | Translated dialogue text. |
| `caption` | Text for the same language, including sound cues. |
| `dub` | Replacement dialogue audio. |
| `audio_description` | Narrated description track. |

Locale tags are canonicalized (`en-us` becomes `en-US`), tracks are sorted by
locale, kind and path, and duplicate `(locale, kind)` pairs are rejected. Paths
must be relative POSIX paths that stay inside the pack folder. By default the
source locale must have at least one track; pass `require_source_track=False`
to allow a pack without one.

## 3. Check parity across locales

```python
from animepipe.contract.localization import check_locale_parity

parity = check_locale_parity(pack, required_kinds=["subtitle"])
print(parity.passed, parity.errors, parity.warnings)
print(parity.missing_kinds, parity.missing_line_ids, parity.duration_drift)
```

Each locale is compared with the reference locale (the source locale unless you
pass `reference_locale`). For every kind the reference has, every other locale
must have that kind too. `required_kinds` adds kinds that every locale,
including the reference, must provide. For subtitle and caption tracks that
list line ids, missing or extra line ids are reported. Dub and
audio-description durations are compared within `duration_tolerance_s`
(0.5 s by default); drift is an error for audio tracks and a warning for text
tracks.

## 4. Export Dialogue and M&E stems

`animepipe.post.audio_stems_export` mixes the source stems into two
time-aligned files that a localization or dubbing team can work from.

```python
from animepipe.post.audio_stems_export import (
    StemSpec,
    export_me_and_dialogue_stems,
    validate_stem_set,
)

stems = [
    StemSpec("dx_main", "WS/audio/dialogue.wav", "dialogue"),
    StemSpec("music_bed", "WS/audio/music.wav", "music", gain_db=-3.0),
    StemSpec("footsteps", "WS/audio/steps.wav", "sfx", start_s=1.5),
    StemSpec("wind", "WS/audio/wind.wav", "ambience"),
]
print(validate_stem_set(stems, check_files=True))
result = export_me_and_dialogue_stems(stems, "WS/loc/stems", duration_s=42.0)
print(result.dialogue_path, result.me_path, result.manifest_path)
```

| Role | Goes into |
| --- | --- |
| `dialogue` | `dialogue.wav` |
| `music`, `sfx`, `ambience` | `me.wav` |

Both files are 16-bit PCM WAV, 48 kHz stereo, of identical length, and
`stems_manifest.json` records their SHA-256 hashes and sample counts. Each stem
gets its `gain_db` and is delayed by its `start_s`. The common length is
`duration_s` when given, otherwise the latest stem end. A group with no stems is
written as silence, so both files always exist. FFmpeg calls have explicit
timeouts and a deadline watchdog. To prepare single stems at 48 kHz first, see
[Prepare audio stems](prepare-audio-stems.md).

## 5. Add chapter markers

`animepipe.contract.chapter_markers` builds a gap-free chapter track and writes
it as FFmpeg metadata or as description timestamps.

```python
from animepipe.contract.chapter_markers import (
    build_chapter_track,
    export_ffmetadata_chapters,
    export_youtube_chapters,
    validate_chapter_track,
)

track = build_chapter_track(
    [
        {"title": "Opening", "start_s": 0.0},
        {"title": "The ridge", "start_s": 45.5},
        {"title": "Closing", "start_s": 110.0},
    ],
    duration_s=150.0,
)
print(validate_chapter_track(track))
ffmetadata = export_ffmetadata_chapters(track)
timestamps = export_youtube_chapters(track)
```

The first chapter must start at 0, and each chapter ends where the next one
starts (the last ends at `duration_s`). Times are rounded to whole
milliseconds. `export_ffmetadata_chapters` returns an `;FFMETADATA1` document
with one `[CHAPTER]` block per marker, which FFmpeg can mux into the master.
`export_youtube_chapters` returns one `M:SS Title` (or `H:MM:SS Title`) line per
marker and, by default, enforces the platform rules: the first chapter at 0:00,
at least three chapters, and every chapter at least 10 seconds long.

## 6. Run the final checks

Audit the exported audio for clipping, DC offset and dropouts, and check the
picture for flicker; see
[Studio QA and finishing](../reference/studio-qa-and-finishing.md). Confirm that
every delivered shot is a `Keeper` and that its `ShotContract` passed the
`ValidationGate`. Nothing here uploads or publishes a localized release;
sharing it requires explicit user authorization.

## Related

- [Prepare audio stems](prepare-audio-stems.md)
- [Assemble a sequence, export an EDL, and write subtitles](assemble-sequence-and-edl.md)
- [Triage fan prompts and build playbooks](triage-fan-prompts-and-playbooks.md)
- [Studio QA and finishing](../reference/studio-qa-and-finishing.md)
- [Package and audit a release](package-and-audit-release.md)
