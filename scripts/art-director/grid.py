#!/usr/bin/env python3
# What it does: Art-direction measurement helper (palette, borders, layout).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import sys
from PIL import Image, ImageDraw
src, out = sys.argv[1], sys.argv[2]
step = int(sys.argv[3]) if len(sys.argv)>3 else 100
im = Image.open(src).convert("RGB")
W,H = im.size
scale = 1600/W if W>1600 else 1
d = ImageDraw.Draw(im)
for x in range(0, W, step):
    d.line([(x,0),(x,H)], fill=(255,255,0), width=1)
    d.text((x+3,3), str(x), fill=(255,255,0))
for y in range(0, H, step):
    d.line([(0,y),(W,y)], fill=(0,255,255), width=1)
    d.text((3,y+3), str(y), fill=(0,255,255))
if scale<1: im = im.resize((int(W*scale), int(H*scale)))
im.save(out); print(src, W, H)
