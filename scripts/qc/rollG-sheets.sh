#!/bin/bash
# What it does: ffmpeg contact sheets for Roll G candidates.
# Used by: Vesper
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# usage: sheets.sh VIDEO TAG
cd "$(dirname "$0")/../.."; f=$1; t=$2; o=checks/rollG
ffmpeg -v error -y -i $f -vf "fps=1,scale=272:180,tile=5x3" -frames:v 1 $o/$t-full-every1s.png
ffmpeg -v error -y -i $f -vf "fps=4,select=between(t\,3.9\,13.1),crop=240:150:430:170,drawtext=text='%{pts\:hms}':x=3:y=3:fontcolor=yellow:fontsize=14,tile=8x5" -frames:v 1 $o/$t-face-4-13s.png
ffmpeg -v error -y -i $f -vf "fps=4,select=between(t\,4.9\,12.1),crop=150:60:475:225,scale=300:-2,drawtext=text='%{pts\:hms}':x=2:y=2:fontcolor=yellow:fontsize=12,tile=5x6" -frames:v 1 $o/$t-eyes-5-12s.png
