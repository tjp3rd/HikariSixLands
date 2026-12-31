# Music Video Maker baseline regression hashes

`baseline.json` records outputs captured from commit
`9bd7c54571aa2c69401f6a848b35947ba4e93310` before later Music Video Maker
changes. `synthetic_song.json` records the synthetic song fixture hashes.

`capture.py` regenerates the `synthetic_3shot` input media in a temporary
workspace and runs the existing pipeline:

- CLI `run`: three shots plus a copy of the dialogue shot without audio, as in
  `tests/conftest.py` and `.cursor/skills/verify-animepipe/scripts/verify_e2e.py`.
  Direct renderer capture also records uncompressed frames, mouth-driver metadata
  and the mouth shapes drawn for the WAV-driven and seeded silent dialogue.
- Episode chain: reuses `run_episode` from `tests/test_e2e_v1_2_episode.py`.
- CLI `assemble`: dailies reel and assembly metadata.
- CLI `edl`: CMX 3600 EDL and OTIO.
- CLI `sequence-run`: sequence planning and checkpoint.

Media were byte-identical in two baseline runs, so they are hashed as raw bytes.
The `normalization` entries in `baseline.json` explain the few text artifacts
that contain temporary paths, wall-clock timestamps or hashes of such files.
Missing, additional and changed artifacts all fail the test.

Tests never rewrite these hashes. To inspect a separate capture:

```bash
python -B tests/mvm_golden/capture.py --output /tmp/capture.json
```

The command refuses to overwrite an existing file. Encoded media hashes are tied
to the recording tools; a different FFmpeg, zlib or image-library version may
change encoded bytes, so check the tool versions before interpreting a failure.
