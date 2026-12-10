#!/usr/bin/env python3
# What it does: Warps an armour region in a pin frame to match the reference.
# Used by: Selene / Tessera
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Roll D armor fix: warp ONLY the silver top plate (inside the gold trim) of LEO's v2 reference onto the frame's epaulet.
# Outline, gold rim, fringe and every other pixel stay identical (polygon mask, 1.5 px feather). Colour matched per channel to the original plate.
# usage: armor-inner-warp.py SRC OUT "quad x0,y0 x1,y1 x2,y2 x3,y3 (TL TR BR BL)" "poly x,y x,y ..."
import sys, numpy as np
from PIL import Image, ImageDraw, ImageFilter
REF = "bot-army/generator-runs/2026-12-07-imagine-take/ref-olaris-armor-v2-crop.png"
REFQ = [(140,188),(452,188),(452,302),(140,302)]  # inner silver plate of the reference crop
src, out, qs, ps = sys.argv[1:5]
S = Image.open(src).convert("RGB"); W,H = S.size
Q = [tuple(map(float,p.split(","))) for p in qs.split()]
P = [tuple(map(float,p.split(","))) for p in ps.split()]
def coeffs(dst, srcq):  # perspective coeffs mapping output(dst) -> input(src)
    A=[];B=[]
    for (x,y),(u,v) in zip(dst,srcq):
        A+= [[x,y,1,0,0,0,-u*x,-u*y],[0,0,0,x,y,1,-v*x,-v*y]]; B+=[u,v]
    return np.linalg.solve(np.array(A,float),np.array(B,float)).tolist()
R = Image.open(REF).convert("RGB")
warp = R.transform((W,H), Image.PERSPECTIVE, coeffs(Q,REFQ), Image.BICUBIC)
mask = Image.new("L",(W,H),0); ImageDraw.Draw(mask).polygon(P, fill=255)
m = np.asarray(mask)>0
s = np.asarray(S).astype(float); w = np.asarray(warp).astype(float)
for c in range(3):  # match mean/std of the original plate region
    a=s[...,c][m]; b=w[...,c][m]
    w[...,c] = (w[...,c]-b.mean())/(b.std()+1e-6)*a.std()*1.15 + a.mean()
w = np.clip(w,0,255).astype(np.uint8)
fm = mask.filter(ImageFilter.GaussianBlur(0.8))
outim = Image.composite(Image.fromarray(w), S, fm); outim.save(out)
# preview: original | new | reference, shoulder zoom
xs=[p[0] for p in P]; ys=[p[1] for p in P]
bx=(int(min(xs))-40,int(min(ys))-40,int(max(xs))+40,int(max(ys))+90)
z=lambda im: im.crop(bx).resize(((bx[2]-bx[0])*4,(bx[3]-bx[1])*4),Image.LANCZOS)
a1=z(S); a2=z(outim); r=R.resize((int(R.width*a1.height/R.height),a1.height))
pv=Image.new("RGB",(a1.width*2+r.width+20,a1.height)); pv.paste(a1,(0,0)); pv.paste(a2,(a1.width+10,0)); pv.paste(r,(a1.width*2+20,0))
pv.save(out.rsplit(".",1)[0]+"_preview.png"); print("wrote",out)
