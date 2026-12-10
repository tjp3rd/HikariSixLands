#!/usr/bin/env python3
# What it does: Contact-sheet grid helper.
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import sys
from PIL import Image, ImageDraw
D='work/qc-1207/'
n=sys.argv[1]; ts=[float(x) for x in sys.argv[2].split(',')]; out=sys.argv[3]
ims=[]
for t in ts:
  i=min(int(round(t*24)),360)
  im=Image.open(f'{D}{n}_{i+1:03d}.png').convert('RGB')
  dr=ImageDraw.Draw(im)
  for x in range(0,im.width,50):
    c=(255,0,0) if x%100==0 else (255,150,150)
    dr.line([(x,0),(x,im.height)],fill=c)
    if x%100==0: dr.text((x+2,45 if n!='B' else 36),str(x),fill='red')
  for y in range(0,im.height,50):
    c=(0,255,0) if y%100==0 else (150,255,150)
    dr.line([(0,y),(im.width,y)],fill=c)
    if y%100==0: dr.text((2,y+2),str(y),fill='lime')
  dr.rectangle([im.width//2-50,im.height-24,im.width//2+50,im.height],fill='black'); dr.text((im.width//2-45,im.height-20),f'{n} {t:.2f}s',fill='yellow')
  ims.append(im)
w,h=ims[0].size
S=Image.new('RGB',(w*len(ims),h))
for k,im in enumerate(ims): S.paste(im,(k*w,0))
S.save(out)
