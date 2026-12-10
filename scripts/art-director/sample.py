#!/usr/bin/env python3
# What it does: Colour sampling and k-means helpers.
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np, json, sys
from PIL import Image
def load(p): return np.asarray(Image.open(p).convert("RGB")).astype(float)
def hx(c): return "#%02X%02X%02X" % tuple(int(round(v)) for v in c)
def kmeans(px, k=3, iters=50, seed=0):
    rng=np.random.default_rng(seed)
    # kmeans++ init
    c=[px[rng.integers(len(px))]]
    for _ in range(k-1):
        d=np.min([((px-cc)**2).sum(1) for cc in c],axis=0)
        c.append(px[rng.choice(len(px), p=d/d.sum())])
    c=np.array(c)
    for _ in range(iters):
        lab=np.argmin(((px[:,None,:]-c[None])**2).sum(2),axis=1)
        nc=np.array([px[lab==i].mean(0) if (lab==i).any() else c[i] for i in range(k)])
        if np.allclose(nc,c): break
        c=nc
    order=np.argsort(c.mean(1))
    return [(c[i], float((lab==i).mean()), px[lab==i]) for i in order]
def region(a, box):
    x0,y0,x1,y1=box
    return a[y0:y1, x0:x1].reshape(-1,3)
def report(name, a, box, k=3, pct=None):
    px=region(a,box)
    med=np.median(px,axis=0)
    lum=px.mean(1)
    out={"name":name,"box":box,"n":len(px),"median":hx(med),"mean":hx(px.mean(0))}
    if pct is not None:
        lo,hi=np.percentile(lum,pct)
        sel=px[(lum>=lo)&(lum<=hi)]
        out["mid_band_%s"%str(pct)]=hx(np.median(sel,axis=0))
    km=kmeans(px,k)
    out["kmeans"]=[(hx(c), round(s,3), hx(np.median(p,0))) for c,s,p in km]
    return out
