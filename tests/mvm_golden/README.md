# Music Video Maker baseline regression hashes

`baseline.json` records outputs based on commit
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

Media are fingerprinted by decoded content: PCM samples for audio and decoded
frames or pixels for video and images. Each entry also records dimensions,
sample rates, frame counts and durations. JSON files that embed media hashes
are checked against the original files and then normalized to the decoded-content
fingerprints. Other text artifacts keep their raw-byte hashes. Missing,
additional and changed artifacts all fail the test, with the changed fields
reported.

Tests never rewrite these hashes. To inspect a separate capture:

    python -B tests/mvm_golden/capture.py --output /tmp/capture.json

Add `--full-baseline` to write a complete baseline document including tool
versions. The command refuses to overwrite an existing file. Review the output
before deliberately replacing `baseline.json`. If the FFmpeg version changes,
update the checksum-pinned FFmpeg installation in
`.github/workflows/animepipe.yml` to the same build.

Before capturing, the regression tests compare the installed FFmpeg, FFprobe,
zlib and Pillow versions with `baseline_tools` and fail immediately if any
differ. Lossy encoding can still change decoded content between FFmpeg versions.
CI downloads a specific static FFmpeg archive and verifies its SHA-256 before
extracting it. Locally, put that same build's `bin` directory first on `PATH`.
`synthetic_song.json` records zlib, which affects its generated PNG bytes, and
also stores decoded-content fingerprints.
