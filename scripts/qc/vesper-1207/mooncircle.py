#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
# Detect bright moon disk in B: find left limb and bottom limb of bright region on right half.
def g(n,i): return np.asarray(Image.open(f'{n}_{i+1:03d}.png').convert('L')).astype(float)
for n,xr in [('B',720),('A',860),('LEO',860)]:
  print(n)
  for t in [0,2,4,5,6,6.5,7,7.5,8,9,11,13,15]:
    i=min(int(round(t*24)),360)
    a=g(n,i)
    sub=a[:420,xr:]
    # bright pixels
    m=sub>140
    # left boundary per row: first bright pixel
    lefts=[]
    for y in range(0,420,4):
      idx=np.nonzero(m[y])[0]
      if len(idx)>15: lefts.append((y,idx.min()+xr))
    # bottom boundary per col
    bots=[]
    for x in range(0,sub.shape[1],4):
      idx=np.nonzero(m[:,x])[0]
      if len(idx)>15: bots.append((x+xr,idx.max()))
    if lefts:
      ly=min(l[1] for l in lefts)
    else: ly=-1
    if bots:
      by=max(b[1] for b in bots)
    else: by=-1
    print(f'  {t:4.1f}s left-limb x~{ly}  bottom y~{by}')
