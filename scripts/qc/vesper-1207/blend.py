#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import numpy as np
from PIL import Image, ImageDraw
D='work/qc-1207/'
def rgb(n,i): return np.asarray(Image.open(f'{D}{n}_{i+1:03d}.png').convert('RGB')).astype(np.uint8)
def blend(n,i,j,box,out):
  x0,y0,x1,y1=box
  a=rgb(n,i)[y0:y1,x0:x1]; b=rgb(n,j)[y0:y1,x0:x1]
  # red = frame i edges, cyan = frame j edges
  ga=np.asarray(Image.fromarray(a).convert('L')).astype(float); gb=np.asarray(Image.fromarray(b).convert('L')).astype(float)
  def ed(g):
    gy,gx=np.gradient(g); e=np.hypot(gx,gy); return np.clip(e/ (np.percentile(e,99)+1e-6),0,1)
  ea,eb=ed(ga),ed(gb)
  o=np.zeros_like(a); o[...,0]=(ea*255).astype(np.uint8); o[...,1]=(eb*255).astype(np.uint8); o[...,2]=(eb*255).astype(np.uint8)
  im=Image.fromarray(o); dr=ImageDraw.Draw(im)
  dr.rectangle([0,0,260,20],fill='black'); dr.text((3,4),f'{n}: red={i/24:.2f}s cyan={j/24:.2f}s',fill='yellow')
  return im
items=[('A',0,216,(860,40,1168,626)),('A',216,264,(860,40,1168,626)),('A',264,360,(860,40,1168,626)),
       ('B',0,144,(700,32,1088,577)),('B',144,216,(700,32,1088,577)),('B',216,360,(700,32,1088,577))]
ims=[blend(*it,'') for it in items]
# normalize sizes per clip by padding
W=max(i.width for i in ims); H=max(i.height for i in ims)
S=Image.new('RGB',(W*3,H*2))
for k,im in enumerate(ims): S.paste(im,((k%3)*W,(k//3)*H))
S.save('bot-army/reviewer-reports/2026-12-07-AB-bg-edgeblend-v1.png')
