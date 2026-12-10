#!/usr/bin/env python3
# What it does: Reviewer measurement helper for the 2026-12-07 QC passes (camera lock, moon tracking, registration, blending).
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import cv2, numpy as np
from PIL import Image, ImageDraw
D='work/qc-1207/'
def g(n,i): return np.asarray(Image.open(f'{D}{n}_{i+1:03d}.png').convert('L')).astype(np.float32)
def reg(n,i,j,box,label):
  x0,y0,x1,y1=box
  a=g(n,i)[y0:y1,x0:x1]; b=g(n,j)[y0:y1,x0:x1]
  warp=np.eye(2,3,dtype=np.float32)
  crit=(cv2.TERM_CRITERIA_EPS|cv2.TERM_CRITERIA_COUNT,500,1e-7)
  cc,warp=cv2.findTransformECC(a,b,warp,cv2.MOTION_AFFINE,crit,None,5)
  sx=np.hypot(warp[0,0],warp[1,0]); sy=np.hypot(warp[0,1],warp[1,1])
  print(f'{label}: cc={cc:.3f} scale_x={sx:.3f} scale_y={sy:.3f} tx={warp[0,2]:.1f} ty={warp[1,2]:.1f}')
  return warp
tests=[
 ('A',0,216,(880,40,1168,330)),('A',216,264,(880,40,1168,330)),('A',264,360,(880,40,1168,330)),('A',0,360,(880,40,1168,330)),
 ('LEO',216,264,(880,40,1168,330)),('LEO',264,312,(880,40,1168,330)),
 ('B',0,96,(860,32,1088,270)),('B',96,144,(860,32,1088,270)),('B',144,168,(860,32,1088,270)),('B',168,192,(860,32,1088,270)),('B',192,216,(860,32,1088,270)),('B',216,264,(860,32,1088,270)),('B',264,360,(860,32,1088,270)),('B',0,360,(860,32,1088,270)),
]
for n,i,j,box in tests:
  try: reg(n,i,j,box,f'{n} {i/24:.1f}s->{j/24:.1f}s moon')
  except Exception as e: print(n,i,j,'fail',e)
