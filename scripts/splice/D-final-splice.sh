#!/bin/bash
# What it does: Roll D final: four seams with 3-frame crossfades and audio stitched from the matching sections.
# Used by: Selene, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Roll D final: D1 (full 15 s) with D2 replacing 4.0-7.0 s (slower eye-open, pinned D1 f96 -> f168) and D3 replacing 7.5-11.5 s (teeth, pinned D1 f180 -> f276).
# 3-frame crossfades at 4.0, 6.875, 7.5, 11.375 s. 1088x720, 24 fps, 361 frames. Audio: D1 0-7.5 s + D3 7.5-11.54 s + D1 11.54-15.04 s.
cd "$(dirname "$0")"
V="fps=24,format=yuv420p,settb=1/24"
ffmpeg -v error -y -i 2026-12-07-rollD1-full15s.mp4 -i 2026-12-07-rollD2-section-4-7s.mp4 -i 2026-12-07-rollD3-section-7.5-11.5s.mp4 -filter_complex \
"[0:v:0]trim=end_frame=99,setpts=PTS-STARTPTS,${V}[a];[1:v:0]setpts=PTS-STARTPTS,${V}[b];[0:v:0]trim=start_frame=165:end_frame=183,setpts=PTS-STARTPTS,${V}[c];[2:v:0]setpts=PTS-STARTPTS,${V}[d];[0:v:0]trim=start_frame=273,setpts=PTS-STARTPTS,$V,tpad=stop_mode=clone:stop=4[e];\
[a][b]xfade=transition=fade:duration=0.125:offset=4.0[ab];[ab][c]xfade=transition=fade:duration=0.125:offset=6.875[abc];[abc][d]xfade=transition=fade:duration=0.125:offset=7.5[abcd];[abcd][e]xfade=transition=fade:duration=0.125:offset=11.375,trim=end_frame=361,setpts=PTS-STARTPTS[v]" \
-map "[v]" -frames:v 361 -c:v libx264 -crf 16 -pix_fmt yuv420p -an /tmp/rollD-v.mp4
ffmpeg -v error -y -i 2026-12-07-rollD1-full15s.mp4 -i 2026-12-07-rollD3-section-7.5-11.5s.mp4 -filter_complex \
"[0:a:0]atrim=0:7.5,afade=t=out:st=7.46:d=0.04,asetpts=PTS-STARTPTS[a1];[1:a:0]atrim=0:4.041,afade=t=in:d=0.04,afade=t=out:st=4.0:d=0.04,asetpts=PTS-STARTPTS[a2];[0:a:0]atrim=11.541:15.041,afade=t=in:d=0.04,asetpts=PTS-STARTPTS[a3];[a1][a2][a3]concat=n=3:v=0:a=1[aud]" \
-map "[aud]" -c:a aac -b:a 192k /tmp/rollD-a.m4a
ffmpeg -v error -y -i /tmp/rollD-v.mp4 -i /tmp/rollD-a.m4a -map 0:v -map 1:a -c copy -t 15.041667 2026-12-07-rollD-FINAL.mp4
ffmpeg -v error -y -i 2026-12-07-rollD-FINAL.mp4 -map 0:v -c copy 2026-12-07-rollD-FINAL-silent.mp4
