#!/usr/bin/env python3
# What it does: Cleans dark inner-eye patches on a pin frame against cheek tone.
# Used by: Tessera
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import sys, json, numpy as np
from PIL import Image, ImageFilter
# Light skin-only cleanup of the inner-brow shadow patches (between brow and upper eyelid).
# usage: brow-clean.py SRC OUT 'boxes json [[x0,y0,x1,y1],...]' skinx0,skiny0,skinx1,skiny1
src,out,bj,sk=sys.argv[1:5]
im=Image.open(src).convert('RGB'); a=np.asarray(im).astype(float)
L=a[...,0]*.3+a[...,1]*.59+a[...,2]*.11
sx0,sy0,sx1,sy1=map(int,sk.split(','))
skin=np.median(a[sy0:sy1,sx0:sx1].reshape(-1,3),axis=0); sL=skin@[.3,.59,.11]
m=np.zeros(L.shape,np.uint8)
for x0,y0,x1,y1 in json.loads(bj):
    sub=L[y0:y1,x0:x1]; mm=(sub<sL-8)&(sub>60)
    m[y0:y1,x0:x1][mm]=255
M=Image.fromarray(m).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(0.8))  # opening: thin hair strands and ink lines drop out, wide shadow patches stay
# keep the hard ink lines: never paint pixels darker than 60
prot=np.asarray(Image.fromarray(((L<80)*255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3)))>0
k=np.asarray(M).astype(float)/255*(~prot)
fill=np.ones_like(a)*skin
o=a*(1-k[...,None])+fill*k[...,None]
Image.fromarray(np.clip(o,0,255).astype(np.uint8)).save(out)
# (a median second pass was tried and rejected: it smeared lash ink and hair strands)
