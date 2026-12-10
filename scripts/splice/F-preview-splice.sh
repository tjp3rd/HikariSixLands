#!/bin/bash
# What it does: Roll F preview splice built from three 8 s section candidates.
# Used by: Selene, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Roll F working preview (final export goes to the Edit Desk): roll E FINAL (= roll D outside 4.5-11.5 s) with F3 replacing 4.5-12.5 s.
# F3 is pinned E/D f108 (brow-cleaned) -> mid E f166 at +2.417 s (brow-cleaned) -> D f300 (brow-cleaned). 3-frame crossfades at 4.5 s and 12.375 s.
# Audio: base 0-4.5 s + F3 0-8.0 s + base 12.5-15.04 s.
cd "$(dirname "$0")"
V="fps=24,format=yuv420p,settb=1/24"
B=2026-12-07-rollE-FINAL.mp4; S=2026-12-07-rollF3-section-4.5-12.5s.mp4
ffmpeg -v error -y -i $B -i $S -filter_complex \
"[0:v:0]trim=end_frame=111,setpts=PTS-STARTPTS,${V}[a];[1:v:0]trim=end_frame=193,setpts=PTS-STARTPTS,${V}[b];[0:v:0]trim=start_frame=297,setpts=PTS-STARTPTS,$V,tpad=stop_mode=clone:stop=4[c];[a][b]xfade=transition=fade:duration=0.125:offset=4.5[ab];[ab][c]xfade=transition=fade:duration=0.125:offset=12.375,trim=end_frame=361,setpts=PTS-STARTPTS[v]" \
-map "[v]" -frames:v 361 -c:v libx264 -crf 16 -pix_fmt yuv420p -an /tmp/rollF-v.mp4
ffmpeg -v error -y -i $B -i $S -filter_complex \
"[0:a:0]atrim=0:4.5,afade=t=out:st=4.46:d=0.04,asetpts=PTS-STARTPTS[a1];[1:a:0]atrim=0:8.0,afade=t=in:d=0.04,afade=t=out:st=7.96:d=0.04,asetpts=PTS-STARTPTS[a2];[0:a:0]atrim=12.5:15.041,afade=t=in:d=0.04,asetpts=PTS-STARTPTS[a3];[a1][a2][a3]concat=n=3:v=0:a=1[aud]" \
-map "[aud]" -c:a aac -b:a 192k /tmp/rollF-a.m4a
ffmpeg -v error -y -i /tmp/rollF-v.mp4 -i /tmp/rollF-a.m4a -map 0:v -map 1:a -c copy -t 15.041667 2026-12-07-rollF-PREVIEW.mp4
ffmpeg -v error -y -i 2026-12-07-rollF-PREVIEW.mp4 -map 0:v -c copy 2026-12-07-rollF-PREVIEW-silent.mp4
