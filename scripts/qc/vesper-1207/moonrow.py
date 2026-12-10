#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import numpy as np
from PIL import Image, ImageDraw
D='work/qc-1207/'
def row_profile(n,i,y,x0,x1):
  a=np.asarray(Image.open(f'{D}{n}_{i+1:03d}.png').convert('L')).astype(float)
  return a[y-3:y+4, x0:x1].mean(0)
# plot profiles as images
def plot(profs, x0, title, path, marks):
  W=len(profs[0][1])*2; H=260
  S=Image.new('RGB',(W,H),'white'); dr=ImageDraw.Draw(S)
  colors=[(200,0,0),(0,140,0),(0,0,220),(200,120,0),(150,0,150),(0,150,150),(80,80,80)]
  for k,(lab,p) in enumerate(profs):
    pts=[(x*2, H-20-p[x]/255*(H-50)) for x in range(len(p))]
    dr.line(pts,fill=colors[k%len(colors)],width=2)
    dr.text((10,8+14*k),lab,fill=colors[k%len(colors)])
  for m in marks:
    xx=(m-x0)*2; dr.line([(xx,0),(xx,H)],fill=(180,180,180))
    dr.text((xx+2,H-15),str(m),fill=(100,100,100))
  S.save(path)
for n,y,x0,x1 in [('A',180,850,1168),('B',150,650,1088)]:
  profs=[(f'{n} {i/24:.1f}s',row_profile(n,i,y,x0,x1)) for i in [0,120,168,216,264,312,360]]
  plot(profs,x0,'',f'bot-army/reviewer-reports/2026-12-07-{n}-moonrow-y{y}-v1.png',list(range(x0,x1,50)))
