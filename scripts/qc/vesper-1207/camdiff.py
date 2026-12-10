#!/usr/bin/env python3
# What it does: Frame-to-frame difference measure for camera drift.
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import numpy as np
from PIL import Image, ImageChops, ImageStat
D='work/qc-1207/'
def fr(n,i): return Image.open(f'{D}{n}_{i+1:03d}.png').convert('L')
def diff(n,i,j,box):
  return ImageStat.Stat(ImageChops.difference(fr(n,i).crop(box),fr(n,j).crop(box))).mean[0]
crops={'A':{'moonTR':(900,40,1168,300),'skyTL':(0,40,200,250),'flowersR':(900,480,1168,626)},
       'LEO':{'moonTR':(900,40,1168,300),'skyTL':(0,40,200,250),'flowersR':(900,480,1168,626)},
       'B':{'moonTR':(860,32,1088,270),'skyTL':(0,32,180,230)}}
for n,cs in crops.items():
  for cn,box in cs.items():
    print(n,cn,'0v264=%.1f 264v360=%.1f 0v360=%.1f'%(diff(n,0,264,box),diff(n,264,360,box),diff(n,0,360,box)))
# scale estimate by template matching moon texture on edge map
def edges(a):
  gy,gx=np.gradient(a.astype(float)); return np.hypot(gx,gy)
def scale_shift(n,i,j,box):
  A=edges(np.asarray(fr(n,i).crop(box)))
  B=np.asarray(fr(n,j).crop(box))
  best=None
  for s in np.arange(0.8,1.81,0.025):
    Bs=Image.fromarray(B.astype(np.uint8)).resize((int(round(B.shape[1]*s)),int(round(B.shape[0]*s))),Image.LANCZOS)
    Be=edges(np.asarray(Bs))
    h,w=A.shape; H,W=Be.shape
    # slide Be over A if Be larger, else A over Be
    for dy in range(-int(0.25*h),int(0.25*h)+1,4):
      for dx in range(-int(0.25*w),int(0.25*w)+1,4):
        # compare overlap region: map A pixel (y,x) to Be (y*s+dy? )
        pass
  return None
