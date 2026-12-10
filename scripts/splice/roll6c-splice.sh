#!/bin/bash
# What it does: Splices a redone 11-15 s section onto roll 6 to fix the second braid, keeping everything else.
# Used by: Selene, 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# usage: ./2026-12-04-roll6c-splice.sh sectionC.mp4 [out.mp4]
# Keeps frames 0-263 (0.000-10.958 s) of the roll 6b xfade take untouched, then a 0.125 s (3-frame) crossfade
# from the original frames 264-266 into the new clip C (C's first frame IS the original 11.0 s frame, so the blend starts identical),
# then C to its end. Result: 11.125 + len(C) - 0.125 s. With a 4 s C that is exactly 15.0 s. 1280x720, 24 fps, no audio.
C="$1"; OUT="${2:-2026-12-04-roll6c-spliced.mp4}"
BASE="bot-army/generator-runs/2026-12-04-15s-take-roll6b-spliced-xfade.mp4"
ffmpeg -y -i "$BASE" -i "$C" -filter_complex \
"[0:v]trim=end=11.125,setpts=PTS-STARTPTS,fps=24,scale=1280:720,setsar=1,format=yuv420p[a];\
[1:v]setpts=PTS-STARTPTS,fps=24,scale=1280:720:flags=lanczos,setsar=1,format=yuv420p[b];\
[a][b]xfade=transition=fade:duration=0.125:offset=11.0,format=yuv420p[v]" \
-map "[v]" -c:v libx264 -crf 16 -preset slow -pix_fmt yuv420p -an "$OUT"
