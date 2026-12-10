#!/bin/bash
# What it does: Roll C final: full take with a 0-6 s cloth redo and an 8-13 s teeth redo, 3-frame crossfades at the seams.
# Used by: Selene, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Final roll C: base = rollC-spliced-silent (C2 0-6 s + C1 6-15 s); insert C3 (8.0-13.04 s, pinned both ends to base frames 192 and 312).
# 3-frame crossfades at 8.0 s and 12.875-13.0 s. Audio: C1 0-8 s + C3 8-13.04 s + C1 13.04-15.04 s, 40 ms fades at the joins.
cd "$(dirname "$0")"
ffmpeg -v error -y -i 2026-12-07-rollC-spliced-silent.mp4 -i 2026-12-07-rollC3-section-8-13s.mp4 -filter_complex \
"[0:v:0]trim=end_frame=195,setpts=PTS-STARTPTS,fps=24,format=yuv420p,settb=1/24[a];[1:v:0]setpts=PTS-STARTPTS,fps=24,format=yuv420p,settb=1/24[b];[0:v:0]trim=start_frame=309,setpts=PTS-STARTPTS,fps=24,format=yuv420p,settb=1/24,tpad=stop_mode=clone:stop=4[c];[a][b]xfade=transition=fade:duration=0.125:offset=8.0[ab];[ab][c]xfade=transition=fade:duration=0.125:offset=12.875,trim=end_frame=361,setpts=PTS-STARTPTS[v]" \
-map "[v]" -frames:v 361 -c:v libx264 -crf 16 -pix_fmt yuv420p -an 2026-12-07-rollC-FINAL-silent.mp4
ffmpeg -v error -y -i 2026-12-07-rollC1-full15s.mp4 -i 2026-12-07-rollC3-section-8-13s.mp4 -filter_complex \
"[0:a:0]atrim=0:8,afade=t=out:st=7.96:d=0.04,asetpts=PTS-STARTPTS[a1];[1:a:0]atrim=0:5.041,afade=t=in:d=0.04,afade=t=out:st=5.0:d=0.04,asetpts=PTS-STARTPTS[a2];[0:a:0]atrim=13.041:15.041,afade=t=in:d=0.04,asetpts=PTS-STARTPTS[a3];[a1][a2][a3]concat=n=3:v=0:a=1[aud]" \
-map "[aud]" -c:a aac -b:a 192k /tmp/rollC-audio.m4a
ffmpeg -v error -y -i 2026-12-07-rollC-FINAL-silent.mp4 -i /tmp/rollC-audio.m4a -map 0:v -map 1:a -c:v copy -c:a copy -t 15.041667 2026-12-07-rollC-FINAL.mp4
