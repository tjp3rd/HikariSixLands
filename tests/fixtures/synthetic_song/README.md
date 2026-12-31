# Synthetic song fixtures

Generate the complete set from the repository root into a new or empty directory:

```bash
python -B tests/fixtures/make_synthetic_song.py --output-dir /tmp/synthetic_song
```

Python must be the project's virtual-environment interpreter. The tests generate
everything into temporary directories. Git ignores the generated WAV and PNG files.

This directory contains committed copies of three text files, which the generator
rewrites from its fixed definition:

- `lyrics.txt`: invented syllables under bracketed section tags.
- `timing_sheet.json`: one entry per syllable with absolute integer
  `start_sample` and exclusive `end_sample`, plus its dominant intended Rhubarb
  shape in `rhubarb_shape`. `mouth_cues` covers the entire song and uses `X` between syllables.
- `sections.json`: contiguous sections, tempo and beat positions.

The generated media and manifest are:

- `master.wav`: 24-second, 48 kHz, mono 16-bit PCM. It mixes drum-like pulses and
  a tone bed at 120 BPM with the vocal stem.
- `vocal_stem.wav`: same format and length, starting at sample 0. It contains
  tone and noise bursts during the syllables and digital silence elsewhere.
- `frames/placeholder_singer_a/cam_front/`: five flat-color section frames and
  one explicitly occluded frame.
- `manifest.json`: audio layout, frame descriptions and file hashes.

These files are test inputs. Their format is specific to this fixture and is not
a production LipSyncTrack or song-sidecar schema.
