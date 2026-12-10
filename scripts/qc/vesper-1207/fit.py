#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import numpy as np
from PIL import Image, ImageDraw
D='work/qc-1207/'
def g(n,i): return np.asarray(Image.open(f'{D}{n}_{i+1:03d}.png').convert('L')).astype(np.float32)
def fit(n,i,j,box,scales,maxshift,step=3):
  x0,y0,x1,y1=box
  a=g(n,i)[y0:y1,x0:x1]; b=g(n,j)[y0:y1,x0:x1]
  h,w=a.shape
  # center of region
  best=None
  for s in scales:
    bs=Image.fromarray(b.astype(np.uint8)).resize((max(1,int(round(w*s))),max(1,int(round(h*s)))),Image.BICUBIC)
    B=np.asarray(bs).astype(np.float32)
    H,W=B.shape
    # place B so that its center corresponds to A's center plus shift
    for dy in range(-maxshift,maxshift+1,step):
      for dx in range(-maxshift,maxshift+1,step):
        # top-left of B in A coords
        ox=int(round((w-W)/2))+dx; oy=int(round((h-H)/2))+dy
        ax0=max(0,ox); ay0=max(0,oy); ax1=min(w,ox+W); ay1=min(h,oy+H)
        if ax1-ax0< w*0.5 or ay1-ay0<h*0.5: continue
        aa=a[ay0:ay1,ax0:ax1]; bb=B[ay0-oy:ay1-oy,ax0-ox:ax1-ox]
        aa=aa-aa.mean(); bb=bb-bb.mean()
        c=float((aa*bb).sum()/np.sqrt((aa*aa).sum()*(bb*bb).sum()+1e-9))
        if best is None or c>best[0]: best=(c,s,dx,dy)
  c,s,dx,dy=best
  print(f'{n} {i/24:5.2f}s -> {j/24:5.2f}s : scale={s:.3f} shift dx={dx} dy={dy} ncc={c:.3f}')
  return best
sc=np.arange(0.85,2.01,0.025)
for n,i,j,box in [('A',0,216,(880,40,1168,330)),('A',216,264,(880,40,1168,330)),('A',264,360,(900,40,1168,260)),('A',0,360,(900,40,1168,260)),
                  ('LEO',264,312,(900,40,1168,260)),
                  ('B',0,120,(860,32,1088,270)),('B',120,168,(800,32,1088,300)),('B',168,216,(760,32,1088,320)),('B',216,264,(700,32,1088,330)),('B',264,360,(700,32,1088,330))]:
  fit(n,i,j,box,sc,60)
