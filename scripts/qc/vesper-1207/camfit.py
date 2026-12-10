#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
def g(n,i): return np.asarray(Image.open(f'{n}_{i+1:03d}.png').convert('L')).astype(np.float32)
def fit(n,i,j,box,scales,maxshift=40,step=2):
  x0,y0,x1,y1=box
  a=g(n,i)[y0:y1,x0:x1]; b=g(n,j)[y0:y1,x0:x1]
  h,w=a.shape; best=None
  for s in scales:
    B=np.asarray(Image.fromarray(b.astype(np.uint8)).resize((max(1,int(round(w*s))),max(1,int(round(h*s)))),Image.BICUBIC)).astype(np.float32)
    H,W=B.shape
    for dy in range(-maxshift,maxshift+1,step):
      for dx in range(-maxshift,maxshift+1,step):
        ox=int(round((w-W)/2))+dx; oy=int(round((h-H)/2))+dy
        ax0=max(0,ox); ay0=max(0,oy); ax1=min(w,ox+W); ay1=min(h,oy+H)
        if ax1-ax0<w*0.5 or ay1-ay0<h*0.5: continue
        aa=a[ay0:ay1,ax0:ax1]; bb=B[ay0-oy:ay1-oy,ax0-ox:ax1-ox]
        aa=aa-aa.mean(); bb=bb-bb.mean()
        c=float((aa*bb).sum()/np.sqrt((aa*aa).sum()*(bb*bb).sum()+1e-9))
        if best is None or c>best[0]: best=(c,round(float(s),3),dx,dy)
  return best
sc=np.arange(0.6,1.61,0.025)
for n,box in [('A',(860,0,1168,260)),('LEO',(860,0,1168,260)),('B',(760,0,1088,260))]:
  for i,j in [(0,144),(0,192),(144,192),(192,264),(264,360),(0,360)]:
    c,s,dx,dy=fit(n,i,j,box,sc)
    print(f'{n} {i/24:4.1f}s -> {j/24:4.1f}s : scale={s:.3f} dx={dx} dy={dy} ncc={c:.3f}', flush=True)
