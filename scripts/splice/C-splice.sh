#!/bin/bash
# What it does: First roll C splice (section redo plus crossfade).
# Used by: Selene, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Roll C splice: C2 (0-6 s cloth redo) frames 0-146 + C1 from frame 141, 3-frame crossfade at 5.875-6.0 s. 1088x720 24 fps, 361 frames. C1 audio kept (generated, voice included).
cd "$(dirname "$0")"
ffmpeg -v error -y -i 2026-12-07-rollC2-section-0-6s.mp4 -i 2026-12-07-rollC1-full15s.mp4 -filter_complex \
"[0:v:0]trim=end_frame=147,setpts=PTS-STARTPTS,fps=24,format=yuv420p,settb=1/24[a];[1:v:0]trim=start_frame=141,setpts=PTS-STARTPTS,fps=24,format=yuv420p,settb=1/24,tpad=stop_mode=clone:stop=4[b];[a][b]xfade=transition=fade:duration=0.125:offset=5.875,trim=end_frame=361,setpts=PTS-STARTPTS[v]" \
-map "[v]" -frames:v 361 -c:v libx264 -crf 16 -pix_fmt yuv420p -an 2026-12-07-rollC-spliced-silent.mp4
ffmpeg -v error -y -i 2026-12-07-rollC-spliced-silent.mp4 -i 2026-12-07-rollC1-full15s.mp4 -map 0:v -map 1:a:0 -c:v copy -c:a aac -b:a 192k -t 15.041667 2026-12-07-rollC-spliced.mp4
