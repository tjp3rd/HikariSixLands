# How to prepare audio stems

Audio enters a `ShotContract` through the optional `audio` object. The `ValidationGate`
audio gate enforces the format.

## Requirements

| Field | Rule |
| --- | --- |
| `path` | Must end in `.wav`. Relative paths resolve against the `ShotContract` directory. |
| `sample_rate_hz` | Must be `48000`. |
| `channels` | `1` or `2`. A mismatch with the WAV header is a warning, not an error. |
| `license_ref` | Must be non-empty. This is the license gate: every stem needs a recorded license or source reference. |
| `is_voice` | `true` for dialogue. |

With `--check-files`, the gate also opens the file, reads the WAV header, and rejects a
file that is missing, unreadable, or not actually 48 kHz.

## 1. Normalize to 48 kHz WAV

```bash
ffmpeg -y -i input_audio.ext -ar 48000 -c:a pcm_s16le stem_48k.wav
```

Add `-ac 1` for mono or `-ac 2` for stereo to match `channels`.

## 2. Optionally preview loudness

The `PostRecipe` applies `loudnorm=I=-16:TP=-1.5:LRA=11` at mux time when
`post.loudnorm` is `true`, so you do not need to normalize loudness beforehand. To
preview the result:

```bash
ffmpeg -i stem_48k.wav -af loudnorm=I=-16:TP=-1.5:LRA=11 -f null -
```

## 3. Declare the stem

```json
"audio": {
  "path": "audio/shot1_dialogue.wav",
  "sample_rate_hz": 48000,
  "channels": 1,
  "license_ref": "synthetic_test",
  "is_voice": true
}
```

## 4. Dialogue lip-flap

In a `PuppetRoute` shot with `"puppet": {"mode": "dialogue"}`, the WAV drives the
three-shape mouth flap from its amplitude envelope (`mouth_driver: "wav_envelope"`). If no
audio file is present, a fixed-seed pattern is used instead (`seeded_prng`). The optional
`rhubarb` tool is not required in v0.

## 5. Validate

```bash
animepipe validate --contract path/to/shot.json --check-files
```

Audio errors start with `audio_gate:`. The audio file's bytes are part of the stage input
hash, so replacing a stem invalidates the cached result.
