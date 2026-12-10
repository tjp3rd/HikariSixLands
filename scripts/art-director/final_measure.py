#!/usr/bin/env python3
# What it does: Final palette measurement pass.
# Used by: Iroha (art director), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import json, numpy as np, colorsys
from PIL import Image
R="bot-army/Legends/assets/2026-12-04-LEO-references/"
S={"f0":R+"frame0-start-image.png","mad":R+"madeline-character-sheet.jpg","ol":R+"olaris-character-sheet.jpg"}
IM={k:np.asarray(Image.open(v).convert("RGB")).astype(float) for k,v in S.items()}
def hx(c): return "#%02X%02X%02X"%tuple(int(round(v)) for v in c)
def kmeans(px,k=3,iters=60,seed=0):
    rng=np.random.default_rng(seed)
    if len(px)>40000: px=px[rng.choice(len(px),40000,replace=False)]
    c=[px[rng.integers(len(px))]]
    for _ in range(k-1):
        d=np.min([((px-cc)**2).sum(1) for cc in c],axis=0); c.append(px[rng.choice(len(px),p=d/d.sum())])
    c=np.array(c)
    for _ in range(iters):
        lab=np.argmin(((px[:,None,:]-c[None])**2).sum(2),axis=1)
        nc=np.array([px[lab==i].mean(0) if (lab==i).any() else c[i] for i in range(k)])
        if np.allclose(nc,c): break
        c=nc
    lab=np.argmin(((px[:,None,:]-c[None])**2).sum(2),axis=1)
    out=[(np.median(px[lab==i],0),float((lab==i).mean())) for i in range(k) if (lab==i).any()]
    out.sort(key=lambda t:t[0].mean()); return out
def hsv(c):
    h,s,v=colorsys.rgb_to_hsv(*(np.array(c)/255)); return round(h*360),round(s,2),round(v,2)
# id, role, img, box, method ("median" | "k3:<index by lum 0..2>" | "sat:<minS>,<minV>" masked median)
E=[
# ---- Madeline sheet (LEO reference, canon art)
("M-HAIR-BASE","Madeline hair base (platinum blonde)","mad",[3030,90,3380,200],"k3:2"),
("M-HAIR-SHADE","Madeline hair mid-shade strands","mad",[3030,90,3380,200],"k3:1"),
("M-HAIR-LINE","Madeline hair strand/ink lines in hair","mad",[3030,90,3380,200],"k3:0"),
("M-SKIN-MID","Madeline skin midtone (cheek)","mad",[3010,650,3100,750],"median"),
("M-SKIN-FORE","Madeline skin, forehead","mad",[3110,340,3290,425],"median"),
("M-LIPS","Madeline lips","mad",[3110,770,3205,800],"k3:1"),
("M-EYE-IRIS","Madeline iris blue","mad",[3005,545,3070,598],"sat:0.5,0.5"),
("M-FLOWER-PURPLE","Madeline hair flower, purple petals","mad",[3430,280,3560,400],"sat:0.35,0.45"),
("M-FLOWER-PALE","Madeline hair flower, pale blue-lilac petals","mad",[2815,215,2925,320],"k3:2"),
("M-EARRING","Madeline crystal earring","mad",[3367,758,3467,867],"sat:0.3,0.35"),
("M-CHOKER-GEM","Madeline choker gem (deep violet)","mad",[3140,1040,3190,1095],"sat:0.4,0.2"),
("M-BODICE","Madeline bodice magenta","mad",[2750,1167,2833,1367],"k3:1"),
("M-SKIRT-MAGENTA","Madeline outer skirt magenta (full-length view)","mad",[1300,1270,1440,1400],"sat:0.45,0.35"),
("M-SKIRT-GREY","Madeline grey underskirt","mad",[750,1200,830,1310],"median"),
("M-SLEEVE-BLACK","Madeline black puffed sleeve","mad",[2603,1075,2700,1160],"median"),
("M-LACE","Madeline white lace trim","mad",[3433,1042,3483,1167],"k3:2"),
("M-GOLD-BOOT","Madeline gold boot/trim","mad",[800,1960,890,2090],"sat:0.4,0.5"),
("SHEET-BG-MAD","Madeline sheet presentation background (not art)","mad",[3700,300,3820,1400],"median"),
# ---- Olaris sheet
("O-HAIR-BASE","Olaris hair brown (mid)","ol",[3320,80,3480,170],"k3:1"),
("O-HAIR-LIGHT","Olaris hair highlight brown","ol",[3320,80,3480,170],"k3:2"),
("O-SKIN","Olaris skin midtone (forehead)","ol",[3360,235,3540,290],"median"),
("O-EYE","Olaris eye blue","ol",[3330,322,3400,362],"sat:0.4,0.3"),
("O-COAT-BLUE","Olaris coat navy-indigo (front view)","ol",[180,650,320,850],"k3:1"),
("O-CAPE-BACK","Olaris cape, back view indigo with gold scroll","ol",[2500,600,2750,1000],"k3:1"),
("O-CAPE-GOLD","Olaris cape gold scrollwork","ol",[2500,600,2750,1000],"k3:2"),
("O-LEATHER","Olaris leather brown (bracer/belts)","ol",[3440,1070,3600,1200],"k3:1"),
("O-SILVER","Olaris silver ornament (bracer star)","ol",[3520,1142,3644,1248],"k3:2"),
("O-BRACER-BLACK","Olaris black bracer cuff","ol",[3300,1450,3460,1575],"median"),
("O-GOLD-FRINGE","Olaris gold epaulet fringe (sheet front view)","ol",[450,330,560,420],"k3:2"),
("O-PANTS","Olaris dark trousers/greaves","ol",[520,950,620,1200],"k3:1"),
("SHEET-BG-OL","Olaris sheet presentation background (not art)","ol",[60,300,300,900],"median"),
# ---- Frame 0 (LEO start image, scene grade)
("F0-MOON-BRIGHT","Moon lit surface","f0",[1800,85,1900,160],"median"),
("F0-MOON-MID","Moon midtone","f0",[1650,140,1740,200],"median"),
("F0-MOON-SHADOW","Moon shadow side","f0",[1660,335,1715,370],"median"),
("F0-SKY-VOID","Sky darkest void","f0",[60,70,220,170],"median"),
("F0-SKY-INDIGO","Sky indigo swirl (dark)","f0",[880,70,1040,160],"median"),
("F0-SKY-LILAC","Sky lilac haze near horizon","f0",[1300,560,1420,640],"median"),
("F0-SKY-VIOLET","Sky vivid violet (masked, sat>=0.4 & V>=0.3)","f0",[1200,70,1550,640],"sat:0.4,0.3"),
("F0-OCEAN-FAR","Ocean far band under horizon","f0",[20,760,180,830],"median"),
("F0-OCEAN-MOONPATH","Ocean mid band","f0",[230,790,330,870],"median"),
("F0-OCEAN-NEAR","Ocean near / deep shadow","f0",[20,1000,230,1130],"median"),
("F0-FLOWERS-LIT","Flower field lit","f0",[1400,930,1620,1000],"median"),
("F0-FLOWERS-HIGH","Flower field highlight petals (k3 top)","f0",[1400,930,1620,1000],"k3:2"),
("F0-FLOWERS-SHADOW","Flower field shadow","f0",[1450,1030,1640,1100],"median"),
("F0-PIER-DECK","Pier deck stone/wood","f0",[1240,980,1330,1130],"median"),
("F0-RAIL","Railing post","f0",[1660,880,1710,1130],"median"),
("F0-BLINDFOLD","Blindfold black cloth","f0",[880,475,1010,510],"median"),
("F0-SKIN-MAD","Madeline skin as graded in the scene (cheek)","f0",[900,545,935,600],"median"),
("F0-SKIN-OLARIS","Olaris skin as graded in the scene (cheek)","f0",[775,335,815,365],"median"),
("F0-GOLD-FRINGE","Olaris gold epaulet fringe, scene grade","f0",[530,455,640,520],"k3:2"),
("F0-COAT-BLUE","Olaris coat blue, scene grade (mask sat>=0.3 V>=0.25)","f0",[300,640,560,1100],"sat:0.3,0.25"),
("F0-BODICE","Madeline bodice, scene grade (mask sat>=0.4 V>=0.2)","f0",[840,700,1000,900],"sat:0.4,0.2"),
]
res=[]
for id_,role,k,box,m in E:
    x0,y0,x1,y1=box; px=IM[k][y0:y1,x0:x1].reshape(-1,3)
    if m=="median": c=np.median(px,0)
    elif m.startswith("k3:"):
        km=kmeans(px,3); i=int(m[3:]); c=km[min(i,len(km)-1)][0]
    elif m.startswith("sat:"):
        ms,mv=map(float,m[4:].split(","))
        hv=np.array([colorsys.rgb_to_hsv(*(p/255)) for p in px[::max(1,len(px)//20000)]])
        sub=px[::max(1,len(px)//20000)][(hv[:,1]>=ms)&(hv[:,2]>=mv)]
        c=np.median(sub,0) if len(sub)>=30 else np.median(px,0)
    km=kmeans(px,3)
    res.append({"id":id_,"role":role,"src":k,"file":S[k],"box":box,"n":int(len(px)),"method":m,"hex":hx(c),"rgb":[int(round(v)) for v in c],"hsv":hsv(c),"k3":[(hx(a),round(b,2)) for a,b in km],"overall_median":hx(np.median(px,0))})
json.dump(res,open("work/art-director-iroha-work/final_results.json","w"),indent=1)
for r in res: print(r["id"],r["hex"],r["hsv"],r["method"],r["box"],"| k3",r["k3"],"| med",r["overall_median"])
