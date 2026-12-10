#!/bin/bash
# What it does: Second ffmpeg contact-sheet pass for Roll G.
# Used by: Vesper
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
cd "$(dirname "$0")/../.."; f=$1; t=$2; o=checks/rollG
ffmpeg -v error -y -i $f -vf "fps=2,select=between(t\,4.9\,11.6),crop=150:110:480:200,scale=300:-2,drawtext=text='%{pts\:hms}':x=2:y=2:fontcolor=yellow:fontsize=12,tile=5x3" -frames:v 1 $o/$t-face2x-5-11.5s.png
ffmpeg -v error -y -i $f -vf "fps=4,select=between(t\,5.4\,12.1),crop=90:50:500:290,scale=180:-2,drawtext=text='%{pts\:hms}':x=2:y=2:fontcolor=yellow:fontsize=10,tile=9x3" -frames:v 1 $o/$t-mouth-5.5-12s.png
ffmpeg -v error -y -i $f -vf "fps=4,select=between(t\,0.9\,5.1),scale=360:240,drawtext=text='%{pts\:hms}':x=2:y=2:fontcolor=yellow:fontsize=14,tile=6x3" -frames:v 1 $o/$t-cloth-1-5s.png
ffmpeg -v error -y -i $f -vf "fps=2,select=between(t\,11.4\,15.1),crop=420:280:380:120,drawtext=text='%{pts\:hms}':x=2:y=2:fontcolor=yellow:fontsize=14,tile=4x2" -frames:v 1 $o/$t-turn-11.5-15s.png
