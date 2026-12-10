#!/usr/bin/env python3
# What it does: Contact-sheet grid of frames at fixed time steps.
# Used by: Vesper
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import sys
from PIL import Image, ImageDraw
src,out,x0,y0,x1,y1=sys.argv[1],sys.argv[2],*map(int,sys.argv[3:7])
im=Image.open(src).convert('RGB').crop((x0,y0,x1,y1)); s=5
im=im.resize((im.width*s,im.height*s),Image.NEAREST); d=ImageDraw.Draw(im)
for x in range(x0 - x0%10 + 10, x1, 10): d.line([((x-x0)*s,0),((x-x0)*s,im.height)],fill=(0,255,0) if x%50==0 else (0,110,0)); 
for y in range(y0 - y0%10 + 10, y1, 10): d.line([(0,(y-y0)*s),(im.width,(y-y0)*s)],fill=(0,255,0) if y%50==0 else (0,110,0))
for x in range(x0 - x0%50 + 50, x1, 50): d.text(((x-x0)*s+2,2),str(x),fill=(255,255,0))
for y in range(y0 - y0%50 + 50, y1, 50): d.text((2,(y-y0)*s+2),str(y),fill=(255,255,0))
im.save(out)
