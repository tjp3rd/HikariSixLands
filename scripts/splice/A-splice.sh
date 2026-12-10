#!/bin/bash
# What it does: Splice a 9-15 s redo onto the producer's own take with a 3-frame crossfade.
# Used by: Selene, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# LEO take 0-9.125s + new clip from 9.0s, 3-frame crossfade (0.125s) at 9.0s, 1168x784 24fps, trimmed to 361 frames (15.0417s)
cd "$(dirname "$0")"
ffmpeg -v error -y -i leo-imagine-take.mp4 -i 2026-12-07-A-sectionC-9-15s-raw.mp4 -filter_complex \
"[0:v:0]trim=end_frame=219,setpts=PTS-STARTPTS,fps=24,format=yuv420p,settb=1/24[a];[1:v:0]fps=24,scale=1168:784:flags=lanczos,setsar=1,format=yuv420p,tpad=stop_mode=clone:stop_duration=1,setpts=PTS-STARTPTS,fps=24,settb=1/24[b];[a][b]xfade=transition=fade:duration=0.125:offset=9.0,tpad=stop_mode=clone:stop=4,trim=end_frame=361,setpts=PTS-STARTPTS[v]" \
-map "[v]" -frames:v 361 -c:v libx264 -crf 16 -pix_fmt yuv420p -an 2026-12-07-A-spliced-silent.mp4
ffmpeg -v error -y -i 2026-12-07-A-spliced-silent.mp4 -i leo-imagine-take.mp4 -map 0:v -map 1:a:0 -c:v copy -c:a aac -b:a 192k -t 15.041667 2026-12-07-A-spliced-with-leo-audio.mp4
ffmpeg -v error -y -i 2026-12-07-A-spliced-with-leo-audio.mp4 -map 0:v -c copy 2026-12-07-A-spliced-silent.mp4
