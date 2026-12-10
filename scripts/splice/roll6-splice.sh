#!/bin/bash
# What it does: Re-encodes a redone 0-8 s section and the rest of roll 6 into one 1280x720 24 fps file (hard splice at a matched frame).
# Used by: Selene (cold open generator), 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# usage: ./2026-12-04-roll6-splice.sh sectionA.mp4 out.mp4
# Section A (8 s, ends on the splice frame = roll 6 frame at 8.000 s) + roll 6 from 8.0417 s (the next frame) to the end.
# Re-encodes both to 1280x720, 24 fps, yuv420p; drops audio (audio does not matter).
A="$1"; OUT="${2:-2026-12-04-roll6-spliced.mp4}"
R6="bot-army/generator-runs/2026-12-04-15s-take-roll6.mp4"
ffmpeg -y -i "$A" -i "$R6" -filter_complex \
"[0:v]scale=1280:720:flags=lanczos,setsar=1,fps=24,format=yuv420p[a];\
[1:v]trim=start=8.0417,setpts=PTS-STARTPTS,scale=1280:720:flags=lanczos,setsar=1,fps=24,format=yuv420p[b];\
[a][b]concat=n=2:v=1:a=0[v]" -map "[v]" -c:v libx264 -crf 16 -preset slow -pix_fmt yuv420p -an "$OUT"
