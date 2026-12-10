#!/usr/bin/env python3
# What it does: Template-tracks a face feature across frames to measure gaze drift.
# Used by: Vesper, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
T=np.asarray(Image.open("frames_0193.png").convert('L').crop((505,283,580,302))).astype(float)  # x0,y0
T=(T-T.mean())/T.std()
th,tw=T.shape
def track(fr,sx=25,sy=25,cx=505,cy=283):
  im=np.asarray(Image.open(f"frames_{fr+1:04d}.png").convert('L')).astype(float)
  best=(-9,0,0)
  for dy in range(-sy,sy+1):
    for dx in range(-sx,sx+1):
      p=im[cy+dy:cy+dy+th,cx+dx:cx+dx+tw]
      p=(p-p.mean())/(p.std()+1e-6)
      c=(p*T).mean()
      if c>best[0]: best=(c,dx,dy)
  return best
if __name__=="__main__":
  for fr in range(144,361,3):
    c,dx,dy=track(fr)
    print(fr, round(fr/24,3), dx, dy, round(c,3))
