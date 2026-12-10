#!/bin/bash
# What it does: Splices roll 8's section B with the kept opening.
# Used by: Selene, 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# usage: ./2026-12-04-roll8-splice.sh sectionB.mp4 [out.mp4]
# Same assembly as roll 7: keeps frames 0-95 (0.000-3.958 s) of the roll 6b xfade take untouched, then a 3-frame (0.125 s)
# crossfade from the original frames 96-98 into roll 8 section B (B's first frame IS the original 4.0 s frame), then B to its end.
# Length = 4.125 + len(B) - 0.125 = 15.0 s with an 11 s B. 1280x720, 24 fps, no audio (voice is separate).
set -e
B="$1"; OUT="${2:-bot-army/generator-runs/2026-12-04-15s-take-roll8-spliced.mp4}"
BASE="bot-army/generator-runs/2026-12-04-15s-take-roll6b-spliced-xfade.mp4"
ffmpeg -y -i "$BASE" -i "$B" -filter_complex \
"[0:v]trim=end=4.125,setpts=PTS-STARTPTS,fps=24,scale=1280:720,setsar=1,format=yuv420p[a];\
[1:v]setpts=PTS-STARTPTS,fps=24,scale=1280:720:flags=lanczos,setsar=1,format=yuv420p[b];\
[a][b]xfade=transition=fade:duration=0.125:offset=4.0,format=yuv420p[v]" \
-map "[v]" -c:v libx264 -crf 16 -preset slow -pix_fmt yuv420p -an "$OUT"
