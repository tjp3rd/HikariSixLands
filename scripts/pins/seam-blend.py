#!/usr/bin/env python3
# What it does: Softens a horizontal seam band in a composited pin frame.
# Used by: Tessera
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import sys, numpy as np
from PIL import Image, ImageFilter
# Light seam blend: soften a horizontal seam band (y0..y1) with a vertical-only blur, feathered top and bottom. usage: seam-blend.py SRC OUT y0 y1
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
