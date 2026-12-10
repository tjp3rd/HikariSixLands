#!/usr/bin/env python3
# What it does: Art-direction measurement helper (palette, borders, layout).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np, json
from PIL import Image
def hx(c): return "#%02X%02X%02X" % tuple(int(round(v)) for v in c)
out={}
def prof(path, p0, p1, name):
    a=np.asarray(Image.open(path).convert("RGB")).astype(float)
    n=int(max(abs(p1[0]-p0[0]),abs(p1[1]-p0[1])))+1
    xs=np.linspace(p0[0],p1[0],n).round().astype(int); ys=np.linspace(p0[1],p1[1],n).round().astype(int)
    px=a[ys,xs]; lum=px.mean(1)
    i=int(np.argmin(lum))
    # line core: pixels within 12 lum of min near the minimum
    core=[j for j in range(max(0,i-2),min(n,i+3)) if lum[j]<=lum[i]+12]
    line=np.median(px[core],0)
    # neighbours: ends of the profile
    left=np.median(px[:3],0); right=np.median(px[-3:],0)
    # half-max width
    base=max(lum[:3].mean(), lum[-3:].mean()); half=(base+lum[i])/2
    w=int((lum<=half).sum())
    res={"profile":[p0,p1],"line_core":hx(line),"side_a":hx(left),"side_b":hx(right),"halfmax_width_px":w,"samples":n}
    out[name]=res
    print(name, res)
R="bot-army/Legends/assets/2026-12-04-LEO-references/"
# Madeline sheet close-up: jaw contour on her left (image left) around x 2960-3010, y 780-800 ; eyelash upper lid
prof(R+"madeline-character-sheet.jpg",(3040,560),(3040,600),"mad_sheet_upper_lash_vertical")
prof(R+"madeline-character-sheet.jpg",(3130,640),(3170,680),"mad_sheet_hair_strand_line")
# Olaris sheet close-up face jaw
prof(R+"olaris-character-sheet.jpg",(3300,520),(3340,560),"ol_sheet_jaw_line")
# frame0 Madeline jaw contour
prof(R+"frame0-start-image.png",(905,590),(935,620),"f0_mad_jaw_line")
prof(R+"frame0-start-image.png",(790,262),(790,285),"f0_olaris_hairline_brow?")
json.dump(out,open("line_results.json","w"),indent=1)
