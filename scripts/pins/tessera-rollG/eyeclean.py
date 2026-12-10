#!/usr/bin/env python3
# What it does: Fills sub-skin darkening in the eye zone with forehead skin median, keeping ink lines.
# Used by: Tessera
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

# Brow-to-lid skin cleanup (native resolution, before re-composition). PIL+numpy only.
import numpy as np
from PIL import Image, ImageFilter
ZONES={ # per pin: native boxes between the brow line and the upper lash line (ink lines are protected inside)
 'G-pin1-5.0s':[(485,297,533,319),(537,297,589,319)],
 'G-pin2-6.5s-ocean':[(485,301,539,319),(541,301,602,319)],
 'G-pin3-7.5s-moon':[(486,264,539,283),(544,264,602,282)],
 'G-pin4-8.5s-speak':[(486,304,539,321),(544,304,604,321)],
 'G-pin5a-12.5s-turn':[(491,287,539,304),(538,287,594,303)],
 'G-pin5b-15.0s-end':[(564,265,594,279)],
}
def lum(a): return a[...,0]*.3+a[...,1]*.59+a[...,2]*.11
def skin_ref(a,zones):
    # skin = bright, warm, low-saturation pixels in a band just above the zones (forehead) and the nose bridge
    xs0=min(z[0] for z in zones); xs1=max(z[2] for z in zones); y0=min(z[1] for z in zones)
    reg=a[max(0,y0-30):y0-4, xs0:xs1].reshape(-1,3)
    L=lum(reg); r,g,b=reg[:,0],reg[:,1],reg[:,2]
    ok=(r>g)&(g>b-10)&(L>np.percentile(L,40))&(L<np.percentile(L,85))&(r-b<70)
    return np.median(reg[ok],axis=0)
def clean(im,zones,feather=1.2):
    if not zones: return im, None
    a=np.asarray(im).astype(float); L=lum(a)
    sk=skin_ref(a,zones); sL=float(sk@[.3,.59,.11])
    m=np.zeros(L.shape)
    ink=np.asarray(Image.fromarray(((L<sL-85)*255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3)))>0
    hair=(L>sL+12)&(a[...,1]>a[...,2]+5)          # light blonde strands
    hairN=np.asarray(Image.fromarray((hair*255).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)))>0
    for x0,y0,x1,y1 in zones:
        sub=L[y0:y1,x0:x1]
        dark=(sub<sL-5)                            # any darkening vs skin (patches, smudges, crease dashes)
        keep=ink[y0:y1,x0:x1]   # keep strand outlines and real ink lines (brows, lashes, strands)
        m[y0:y1,x0:x1]=dark&~keep
    M=Image.fromarray((m*255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(feather))
    k=np.asarray(M).astype(float)/255
    # soft skin fill: target skin colour plus faint low-frequency variation from the surrounding skin
    fill=np.ones_like(a)*sk
    o=a*(1-k[...,None])+fill*k[...,None]
    return Image.fromarray(np.clip(o,0,255).astype(np.uint8)), sk
