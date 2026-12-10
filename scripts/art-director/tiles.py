#!/usr/bin/env python3
# What it does: Art-direction measurement helper (palette, borders, layout).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import sys, json
from PIL import Image, ImageDraw
src=sys.argv[1]; out=sys.argv[2]; boxes=json.loads(sys.argv[3]); S=int(sys.argv[4]) if len(sys.argv)>4 else 180
im=Image.open(src).convert("RGB")
cols=5; rows=(len(boxes)+cols-1)//cols
canvas=Image.new("RGB",(cols*(S+10), rows*(S+30)),(40,40,40)); d=ImageDraw.Draw(canvas)
for i,(name,b) in enumerate(boxes.items()):
    c=im.crop(tuple(b)); c=c.resize((S,S), Image.NEAREST)
    x=(i%cols)*(S+10); y=(i//cols)*(S+30)
    canvas.paste(c,(x,y+26)); d.text((x+2,y+4), f"{name} {b}", fill=(255,255,0))
canvas.save(out)
