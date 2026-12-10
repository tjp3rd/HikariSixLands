#!/usr/bin/env python3
# What it does: Head crop sheets over time for braid/hair checks.
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import sys
from PIL import Image, ImageDraw
D='work/qc-1207/'
n=sys.argv[1]; box=tuple(map(int,sys.argv[2].split(','))); t0=float(sys.argv[3]); t1=float(sys.argv[4]); step=float(sys.argv[5]); out=sys.argv[6]; cols=int(sys.argv[7])
ts=[]; t=t0
while t<=t1+1e-6: ts.append(round(t,3)); t+=step
ims=[]
for t in ts:
  i=min(int(round(t*24)),360)
  im=Image.open(f'{D}{n}_{i+1:03d}.png').convert('RGB').crop(box)
  dr=ImageDraw.Draw(im); dr.rectangle([0,0,78,22],fill='black'); dr.text((4,5),f'{t:.3f}s',fill='yellow')
  ims.append(im)
w,h=ims[0].size; rows=(len(ims)+cols-1)//cols
S=Image.new('RGB',(w*cols,h*rows))
for k,im in enumerate(ims): S.paste(im,((k%cols)*w,(k//cols)*h))
S.save(out); print(out,S.size,len(ims))
