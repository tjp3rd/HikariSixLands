#!/bin/bash
# EXTRACTED FROM RUN NOTES (not saved as a file by the agents; assembled from commands recorded in the notes).
# What it does: frame grabs the generator and reviewer repeat on every take.
#   1) frame 0 of a source clip (the start frame for image-to-video)
#   2) the last frame of a clip (the start frame for the next clip)
#   3) a frame sequence for QC sheets (the reviewer cards describe fps 1, 2, 4, 6 and 8 grabs and 0.125 s head crops)
# Used by: Selene (start frames), Vesper and Tessera (QC and key-frame extraction).
set -euo pipefail
SRC="${1:?source clip}"; OUTDIR="${2:-frames}"; FPS="${3:-4}"
mkdir -p "$OUTDIR"
ffmpeg -i "$SRC" -frames:v 1 -q:v 2 "$OUTDIR/frame0.png"            # recorded: ffmpeg -i Blindfold.mp4 -frames:v 1 -q:v 2 frame0.png
ffmpeg -sseof -0.1 -i "$SRC" -frames:v 1 -q:v 2 "$OUTDIR/last.png"   # recorded: ffmpeg -sseof -0.1 -i clipN.mp4 -frames:v 1 -q:v 2 clipN-last.png
ffmpeg -i "$SRC" -vf "fps=$FPS" -q:v 2 "$OUTDIR/f_%04d.png"          # pattern described in the QC cards (fps sampling)
