#!/usr/bin/env python3
# What it does: Phase-correlation + scale fit of a region between frames to quantify camera push-in.
# Used by: Vesper (cold open reviewer), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
def g(n,i): return np.asarray(Image.open(f'{n}_{i+1:03d}.png').convert('L')).astype(np.float32)
def hann2(h,w): return np.outer(np.hanning(h),np.hanning(w))
def pc(a,b):
  h=max(a.shape[0],b.shape[0]); w=max(a.shape[1],b.shape[1])
  def pad(x):
    o=np.zeros((h,w),np.float32); o[:x.shape[0],:x.shape[1]]=x-x.mean(); return o*hann2(h,w)
  A=np.fft.rfft2(pad(a)); B=np.fft.rfft2(pad(b))
  R=A*np.conj(B); R/=np.abs(R)+1e-9
  c=np.fft.irfft2(R,s=(h,w))
  iy,ix=np.unravel_index(np.argmax(c),c.shape)
  peak=c[iy,ix]
  if iy>h//2: iy-=h
  if ix>w//2: ix-=w
  return ix,iy,peak
def fit(n,i,j,box):
  x0,y0,x1,y1=box
  a=g(n,i)[y0:y1,x0:x1]; b=g(n,j)[y0:y1,x0:x1]
  best=None
  for s in np.arange(0.5,1.81,0.02):
    bs=np.asarray(Image.fromarray(b.astype(np.uint8)).resize((max(2,int(round(b.shape[1]*s))),max(2,int(round(b.shape[0]*s)))),Image.BICUBIC)).astype(np.float32)
    dx,dy,p=pc(a,bs)
    if best is None or p>best[0]: best=(p,s,dx,dy)
  return best
for n,box in [('A',(860,0,1168,300)),('LEO',(860,0,1168,300)),('B',(760,0,1088,280))]:
  for i,j in [(0,144),(0,192),(144,192),(192,264),(264,360),(0,360)]:
    p,s,dx,dy=fit(n,i,j,box)
    print(f'{n} {i/24:4.1f}s -> {j/24:4.1f}s : scale={s:.2f} shift dx={dx} dy={dy} peak={p:.3f}', flush=True)
