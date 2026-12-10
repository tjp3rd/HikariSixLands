#!/usr/bin/env python3
# What it does: Measures the moon's size and position per frame to prove the camera is locked (QC: background).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import numpy as np
from PIL import Image
def moon(n,i,xr):
  im=np.asarray(Image.open(f'work/qc-1207/{n}_{i+1:03d}.png').convert('RGB')).astype(float)
  lum=im.mean(2)
  sub=lum[:,xr:]
  m=sub>150
  colc=m.sum(0); rowc=m.sum(1)
  cols=np.nonzero(colc>0.25*colc.max())[0]; rows=np.nonzero(rowc>0.25*rowc.max())[0]
  return (cols.min()+xr, cols.max()+xr, rows.min(), rows.max(), cols.max()-cols.min(), rows.max()-rows.min())
for n,xr in [('A',800),('LEO',800),('B',700)]:
  out=[]
  for i in range(0,361,12):
    r=moon(n,i,xr)
    out.append('%d(%.1fs): w%d h%d x%d-%d y%d-%d'%(i,i/24,r[4],r[5],r[0],r[1],r[2],r[3]))
  print(n)
  print('\n'.join('  '+o for o in out))
