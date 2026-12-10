#!/bin/bash
# What it does: Roll E final: D with a 7 s section (4.5-11.5 s) replaced, crossfades and audio concat.
# Used by: Selene, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Roll E final: roll D FINAL with E1 replacing 4.5-11.5 s (pinned D f108 -> D f276). 3-frame crossfades at 4.5 s and 11.375 s.
# Audio: D 0-4.5 s + E1 4.5-11.54 s (its own voice for the line) + D 11.54-15.04 s.
cd "$(dirname "$0")"
V="fps=24,format=yuv420p,settb=1/24"
ffmpeg -v error -y -i 2026-12-07-rollD-FINAL.mp4 -i 2026-12-07-rollE1-section-4.5-11.5s.mp4 -filter_complex \
"[0:v:0]trim=end_frame=111,setpts=PTS-STARTPTS,${V}[a];[1:v:0]setpts=PTS-STARTPTS,${V}[b];[0:v:0]trim=start_frame=273,setpts=PTS-STARTPTS,$V,tpad=stop_mode=clone:stop=4[c];[a][b]xfade=transition=fade:duration=0.125:offset=4.5[ab];[ab][c]xfade=transition=fade:duration=0.125:offset=11.375,trim=end_frame=361,setpts=PTS-STARTPTS[v]" \
-map "[v]" -frames:v 361 -c:v libx264 -crf 16 -pix_fmt yuv420p -an /tmp/rollE-v.mp4
ffmpeg -v error -y -i 2026-12-07-rollD-FINAL.mp4 -i 2026-12-07-rollE1-section-4.5-11.5s.mp4 -filter_complex \
"[0:a:0]atrim=0:4.5,afade=t=out:st=4.46:d=0.04,asetpts=PTS-STARTPTS[a1];[1:a:0]atrim=0:7.041,afade=t=in:d=0.04,afade=t=out:st=7.0:d=0.04,asetpts=PTS-STARTPTS[a2];[0:a:0]atrim=11.541:15.041,afade=t=in:d=0.04,asetpts=PTS-STARTPTS[a3];[a1][a2][a3]concat=n=3:v=0:a=1[aud]" \
-map "[aud]" -c:a aac -b:a 192k /tmp/rollE-a.m4a
ffmpeg -v error -y -i /tmp/rollE-v.mp4 -i /tmp/rollE-a.m4a -map 0:v -map 1:a -c copy -t 15.041667 2026-12-07-rollE-FINAL.mp4
ffmpeg -v error -y -i 2026-12-07-rollE-FINAL.mp4 -map 0:v -c copy 2026-12-07-rollE-FINAL-silent.mp4
