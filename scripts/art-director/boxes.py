#!/usr/bin/env python3
# What it does: Art-direction measurement helper (palette, borders, layout).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import sys, json
from PIL import Image, ImageDraw
src=sys.argv[1]; out=sys.argv[2]; boxes=json.loads(sys.argv[3])
im=Image.open(src).convert("RGB"); d=ImageDraw.Draw(im)
for name,(x0,y0,x1,y1) in boxes.items():
    d.rectangle([x0,y0,x1-1,y1-1], outline=(0,255,0), width=2)
    d.text((x0, y0-11), name, fill=(0,255,0))
W,H=im.size
sc=1600/W if W>1600 else 1
if sc<1: im=im.resize((int(W*sc),int(H*sc)))
im.save(out)
