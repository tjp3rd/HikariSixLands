#!/usr/bin/env python3
# What it does: Art-direction measurement helper (palette, borders, layout).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
R="bot-army/Legends/assets/2026-12-04-LEO-references/"
def runs(ix):
    out=[]
    for i in ix:
        if out and i==out[-1][1]+1: out[-1][1]=i
        else: out.append([i,i])
    return out
for f in ["madeline-face-reference.png","madeline-character-sheet.jpg","olaris-character-sheet.jpg"]:
    im=Image.open(R+f); print(f, im.mode)
    a=np.asarray(im.convert("RGB")).astype(int)
    H,W,_=a.shape
    dark=(a.max(axis=2)<=12)
    for t in (0.9,0.97,0.995):
        print("  t",t,"rows",runs([i for i in range(H) if dark[i].mean()>t]),"cols",runs([i for i in range(W) if dark[:,i].mean()>t]))
    # column mean brightness
    colmean=a.mean(axis=(0,2)); 
    # find transitions in column mean
    dif=np.diff(colmean)
    jumps=np.argsort(-np.abs(dif))[:12]
    print("  biggest col jumps:", sorted([(int(j), round(float(dif[j]),1)) for j in jumps]))
    rowmean=a.mean(axis=(1,2)); difr=np.diff(rowmean)
    jr=np.argsort(-np.abs(difr))[:8]
    print("  biggest row jumps:", sorted([(int(j), round(float(difr[j]),1)) for j in jr]))
