#!/usr/bin/env python3
# What it does: Art-direction measurement helper (palette, borders, layout).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
R="bot-army/Legends/assets/2026-12-04-LEO-references/"
for f in ["frame0-start-image.png","frame0-start-image-16x9.png","madeline-character-sheet.jpg","olaris-character-sheet.jpg","madeline-face-reference.png"]:
    a=np.asarray(Image.open(R+f).convert("RGB")).astype(int)
    H,W,_=a.shape
    dark=(a.max(axis=2)<=12)
    rowfrac=dark.mean(axis=1); colfrac=dark.mean(axis=0)
    rows=[i for i in range(H) if rowfrac[i]>0.9]; cols=[i for i in range(W) if colfrac[i]>0.9]
    def runs(ix):
        out=[]; 
        for i in ix:
            if out and i==out[-1][1]+1: out[-1][1]=i
            else: out.append([i,i])
        return out
    print(f, (W,H), "dark-row runs:", runs(rows), "dark-col runs:", runs(cols))
