#!/usr/bin/env python3
# What it does: Measures median/k-means colour of labelled boxes on the references to build the palette sheet (hex values).
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import json, numpy as np, colorsys
from sample import load, hx, kmeans
R="bot-army/Legends/assets/2026-12-04-LEO-references/"
G="bot-army/generator-runs/2026-12-07-imagine-take/"
srcs={"f0":R+"frame0-start-image.png","mad":R+"madeline-character-sheet.jpg","ol":R+"olaris-character-sheet.jpg","face":R+"madeline-face-reference.png","leo":G+"leo-ref-armor-v2-with-fringe-and-hair-profile.png"}
face_boxes={"faceref_hair":[1700,620,1760,700],"faceref_skin_forehead":[1760,720,1830,800],"faceref_eye":[1680,860,1740,900]}
allres={}
for key,bf in [("f0","f0_boxes.json"),("mad","mad_boxes.json"),("ol","olaris_boxes.json"),("leo","leo_boxes.json")]:
    a=load(srcs[key]); boxes=json.load(open(bf))
    if key=="mad":
        pass
    for name,box in boxes.items():
        x0,y0,x1,y1=box; px=a[y0:y1,x0:x1].reshape(-1,3)
        med=np.median(px,0)
        lum=px.mean(1)
        lo,hi=np.percentile(lum,[30,70]); sel=px[(lum>=lo)&(lum<=hi)]
        mid=np.median(sel,0)
        km=kmeans(px,3)
        kml=[(hx(np.median(p,0)), round(s,2)) for c,s,p in km]
        r,g,b=med
        h,s,v=colorsys.rgb_to_hsv(r/255,g/255,b/255)
        allres[f"{key}:{name}"]={"box":box,"n":int(len(px)),"median":hx(med),"mid30_70":hx(mid),"k3":kml,"rgb":[int(round(x)) for x in med],"hue_deg":round(h*360,1),"sat":round(s,3)}
a=load(srcs["face"])
for name,box in face_boxes.items():
    x0,y0,x1,y1=box; px=a[y0:y1,x0:x1].reshape(-1,3); med=np.median(px,0)
    km=kmeans(px,3); kml=[(hx(np.median(p,0)), round(s,2)) for c,s,p in km]
    allres[f"face:{name}"]={"box":box,"n":int(len(px)),"median":hx(med),"k3":kml,"rgb":[int(round(x)) for x in med]}
json.dump(allres,open("measure_results.json","w"),indent=1)
for k,v in allres.items():
    print(k, v["box"], "median",v["median"], "mid",v.get("mid30_70"), "k3",v["k3"], "rgb",v["rgb"])
