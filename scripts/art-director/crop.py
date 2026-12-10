#!/usr/bin/env python3
# What it does: Art-direction measurement helper (palette, borders, layout).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import sys
from PIL import Image, ImageDraw
src,out,x0,y0,x1,y1=sys.argv[1],sys.argv[2],*map(int,sys.argv[3:7])
step=int(sys.argv[7]) if len(sys.argv)>7 else 25
im=Image.open(src).convert("RGB").crop((x0,y0,x1,y1))
w,h=im.size; sc=min(4, 1400/w)
im=im.resize((int(w*sc),int(h*sc)), Image.NEAREST)
d=ImageDraw.Draw(im)
x=x0 - x0%step
while x<x1:
    if x>=x0:
        px=(x-x0)*sc; d.line([(px,0),(px,im.size[1])],fill=(0,255,0)); d.text((px+2,2),str(x),fill=(0,255,0))
    x+=step
y=y0 - y0%step
while y<y1:
    if y>=y0:
        py=(y-y0)*sc; d.line([(0,py),(im.size[0],py)],fill=(255,0,255)); d.text((2,py+2),str(y),fill=(255,0,255))
    y+=step
im.save(out)
