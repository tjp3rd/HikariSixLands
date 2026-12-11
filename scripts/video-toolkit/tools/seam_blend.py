#!/usr/bin/env python3
# generic (copied from generator-runs pins/seam-blend.py): vertical-only blur of a seam band y0..y1 on a pin, feathered.
import sys, numpy as np
from PIL import Image, ImageFilter
# Light seam blend: soften a horizontal seam band (y0..y1) with a vertical-only blur, feathered top and bottom. usage: seam-blend.py SRC OUT y0 y1
import os as _o, sys as _s; _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__))))
from vtk.gate import guard_cli
guard_cli("seam_blend")  # pipeline gate: Tessera only (G-51)
src,out,y0,y1=sys.argv[1],sys.argv[2],int(sys.argv[3]),int(sys.argv[4])
im=Image.open(src).convert('RGB'); a=np.asarray(im).astype(float)
k=np.exp(-0.5*(np.arange(-6,7)/3.0)**2); k/=k.sum()
b=a.copy()
for c in range(3):
    col=np.pad(a[...,c],((6,6),(0,0)),mode='edge')
    b[...,c]=sum(k[i]*col[i:i+a.shape[0]] for i in range(13))
w=np.zeros(a.shape[0]); mid=(y0+y1)/2; half=(y1-y0)/2
yy=np.arange(a.shape[0]); w=np.clip(1-np.abs(yy-mid)/half,0,1)**0.7
o=a*(1-w[:,None,None])+b*w[:,None,None]
Image.fromarray(np.clip(o,0,255).astype(np.uint8)).save(out); print(out)
