#!/usr/bin/env python3
# What it does: Art-direction measurement helper (palette, borders, layout).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
R="bot-army/Legends/assets/2026-12-04-LEO-references/"
def runs(mask):
    out=[]
    for i,m in enumerate(mask):
        if m:
            if out and i==out[-1][1]+1: out[-1][1]=i
            else: out.append([i,i])
    return out
for f in ["madeline-character-sheet.jpg","olaris-character-sheet.jpg"]:
    a=np.asarray(Image.open(R+f).convert("RGB")).astype(int)
    H,W,_=a.shape
    # detect uniform near-black columns/rows
    mx=a.max(axis=2)
    colblk=(mx<=20).mean(axis=0); rowblk=(mx<=20).mean(axis=1)
    print(f,(W,H))
    print("  black col runs (>0.8):",runs(colblk>0.8))
    print("  black row runs (>0.8):",runs(rowblk>0.8))
    print("  black row runs (>0.5):",runs(rowblk>0.5))
    # find vertical divider by colour discontinuity in middle band
    cm=a.mean(axis=0); d=np.abs(np.diff(cm,axis=0)).sum(1)
    idx=np.argsort(-d)[:10]; print("  col edges:",sorted(int(i) for i in idx))
    rm=a.mean(axis=1); dr=np.abs(np.diff(rm,axis=0)).sum(1)
    idx=np.argsort(-dr)[:10]; print("  row edges:",sorted(int(i) for i in idx))
