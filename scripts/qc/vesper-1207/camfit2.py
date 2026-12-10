#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
def g(n,i): return np.asarray(Image.open(f'{n}_{i+1:03d}.png').convert('L')).astype(np.float32)
def small(a,f):
  im=Image.fromarray(a.astype(np.uint8)); return np.asarray(im.resize((int(a.shape[1]*f),int(a.shape[0]*f)),Image.BOX)).astype(np.float32)
def ncc_shift(a,b,maxs):
  h,w=a.shape; H,W=b.shape; best=None
  for dy in range(-maxs,maxs+1):
    for dx in range(-maxs,maxs+1):
      ox=int(round((w-W)/2))+dx; oy=int(round((h-H)/2))+dy
      ax0=max(0,ox); ay0=max(0,oy); ax1=min(w,ox+W); ay1=min(h,oy+H)
      if ax1-ax0<w*0.5 or ay1-ay0<h*0.5: continue
      aa=a[ay0:ay1,ax0:ax1]; bb=b[ay0-oy:ay1-oy,ax0-ox:ax1-ox]
      aa=aa-aa.mean(); bb=bb-bb.mean()
      c=float((aa*bb).sum()/np.sqrt((aa*aa).sum()*(bb*bb).sum()+1e-9))
      if best is None or c>best[0]: best=(c,dx,dy)
  return best
def fit(n,i,j,box):
  x0,y0,x1,y1=box
  a=g(n,i)[y0:y1,x0:x1]; b=g(n,j)[y0:y1,x0:x1]
  f=0.25
  as_=small(a,f)
  best=None
  for s in np.arange(0.5,1.81,0.05):
    bs=small(b,f*s)
    c,dx,dy=ncc_shift(as_,bs,10)
    if best is None or c>best[0]: best=(c,s,dx,dy)
  # refine
  c0,s0,_,_=best
  best2=None
  for s in np.arange(s0-0.05,s0+0.051,0.0125):
    bs=small(b,f*s)
    c,dx,dy=ncc_shift(as_,bs,10)
    if best2 is None or c>best2[0]: best2=(c,s,dx,dy)
  c,s,dx,dy=best2
  return c,s,dx/f,dy/f
for n,box in [('A',(860,0,1168,300)),('LEO',(860,0,1168,300)),('B',(760,0,1088,280))]:
  for i,j in [(0,144),(0,192),(144,192),(192,264),(264,360),(0,360)]:
    c,s,dx,dy=fit(n,i,j,box)
    print(f'{n} {i/24:4.1f}s -> {j/24:4.1f}s : scale={s:.3f} dx={dx:.0f} dy={dy:.0f} ncc={c:.3f}', flush=True)
