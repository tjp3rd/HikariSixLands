#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import numpy as np
from PIL import Image
def best_edge(n,i,xr,yr0,yr1):
  im=np.asarray(Image.open(f'work/qc-1207/{n}_{i+1:03d}.png').convert('L')).astype(float)
  band=im[yr0:yr1, xr:]
  prof=band.mean(0)
  # smooth
  k=np.ones(5)/5; prof=np.convolve(prof,k,mode='same')
  g=np.gradient(prof)
  # moon limb: dark sky -> bright moon going right = positive gradient; find max positive in left half
  j=int(np.argmax(g[5:len(g)//2]))+5
  return j+xr, g[j], prof[j-8], prof[j+8]
for n,xr,yr0,yr1 in [('A',850,60,300),('LEO',850,60,300),('B',700,50,280)]:
  print(n)
  s=[]
  for i in range(0,361,12):
    x,gv,pl,pr=best_edge(n,i,xr,yr0,yr1)
    s.append('%4.1fs limb x=%d (grad %.0f, L %.0f R %.0f)'%(i/24,x,gv,pl,pr))
  print('\n'.join(s))
