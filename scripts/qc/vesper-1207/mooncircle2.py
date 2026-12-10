#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
def g(n,i): return np.asarray(Image.open(f'{n}_{i+1:03d}.png').convert('L')).astype(float)
for n,xr in [('B',720),('A',860),('LEO',860)]:
  print(n,'  (left limb = strongest +gradient of horizontal profile in band y 60-200; bottom limb = strongest -gradient vertical profile, cols right of xr+150)')
  for t in [0,2,4,5,5.5,6,6.5,7,7.5,8,9,11,13,15]:
    i=min(int(round(t*24)),360)
    a=g(n,i)
    prof=a[60:200,xr:].mean(0)
    k=np.ones(7)/7; prof=np.convolve(prof,k,mode='same')
    gr=np.gradient(prof)
    j=int(np.argmax(gr[8:len(gr)-8]))+8
    # bottom limb: vertical gradient, columns in right portion
    x1=a.shape[1]
    vprof=a[:500, xr+200:x1-20].mean(1)
    vprof=np.convolve(vprof,k,mode='same')
    vg=np.gradient(vprof)
    jb=int(np.argmin(vg[8:len(vg)-8]))+8
    print(f'  {t:4.1f}s left-limb x~{j+xr} (g {gr[j]:.1f})   bottom-limb y~{jb} (g {vg[jb]:.1f})')
