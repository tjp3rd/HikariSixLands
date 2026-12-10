#!/bin/bash
# EXTRACTED FROM RUN NOTES (commands recorded in the local-transcriber notes and the edit desk's rules).
# What it does: (1) finds where sound starts and ends to sanity-check subtitle timing, (2) burns an SRT into a video,
#   (3) the recorded 16:9 crop of a taller still, kept as a comment.
# Used by: Tsuzuri (subtitles), Vesper and Cadence (timing checks), Koma (crops).
set -euo pipefail
IN="${1:?input video}"; SRT="${2:-}"
ffmpeg -i "$IN" -af silencedetect=noise=-35dB:d=0.2 -f null - 2>&1 | grep -E 'silence_(start|end)' || true   # recorded
if [ -n "$SRT" ]; then
  ffmpeg -i "$IN" -vf "subtitles=$SRT:force_style='FontSize=18,Alignment=2,MarginV=30'" -c:a copy "${IN%.mp4}-burned.mp4"   # recorded
fi
# recorded: ffmpeg -i frame0-start-image.png -vf "crop=1920:1080:0:60" frame0-start-image-16x9.png
