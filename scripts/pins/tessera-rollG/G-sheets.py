#!/usr/bin/env python3
# What it does: Builds review sheets of the Roll G pins against references.
# Used by: Tessera
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Check sheets + eye-zone luminance numbers for the roll G pins.
import sys, json, numpy as np
sys.path.insert(0,'work/tessera-rollG')
from PIL import Image, ImageDraw
from eyeclean import ZONES, lum
P="bot-army/generator-runs/2026-12-07-imagine-take/"; OUT=P+"pins/tessera-rollG/"; T="work/tessera-rollG/tmp/"
info=json.load(open(T+'info.json')); names=list(ZONES)
S=Image.open(P+'B-start-frame-0.0s-leo-frame0.png').convert('RGB').resize((1088,720),Image.LANCZOS)
def lab(im,t):
    d=ImageDraw.Draw(im); d.rectangle((0,0,len(t)*6+6,13),fill=(0,0,0)); d.text((3,1),t,fill=(255,255,0)); return im
# full sheet
W,H=544,360; FS=Image.new('RGB',(2*W,len(names)*H),(0,0,0))
for i,n in enumerate(names):
    FS.paste(lab(S.resize((W,H),Image.LANCZOS),'START (LEO frame 0)'),(0,i*H)); FS.paste(lab(Image.open(OUT+n+'.png').resize((W,H),Image.LANCZOS),n),(W,i*H))
FS.save(OUT+'G-checksheet-full.png')
# eye numbers
def stats(a,box,ink_cut=None):
    x0,y0,x1,y1=box; sub=a[y0:y1,x0:x1].reshape(-1,3).astype(float); L=lum(sub)
    if ink_cut is not None: sub=sub[L>ink_cut]; L=L[L>ink_cut]
    return sub.mean(0), float(L.mean())
rows=[]
REF=[('char-sheet closeup','bot-army/Legends/assets/2026-12-04-LEO-references/madeline-character-sheet.jpg',[(2990,515,3100,532),(3230,510,3340,532)],[(2990,610,3100,640),(3230,610,3340,640)],(2840,440,3460,700)),
     ('LEO hair-profile panel',P+'leo-ref-armor-v2-with-fringe-and-hair-profile.png',[(1277,337,1310,347)],[(1310,380,1343,393)],(1200,280,1420,420))]
refcrops=[]
for nm,f,zs,cs,crop in REF:
    a=np.asarray(Image.open(f).convert('RGB'))
    zl=[stats(a,z,ink_cut=100) for z in zs]; cl=[stats(a,c) for c in cs]
    zL=np.mean([v[1] for v in zl]); cL=np.mean([v[1] for v in cl])
    rows.append(dict(img=nm,zone_L=round(zL,1),cheek_L=round(cL,1),delta=round(zL-cL,1),zone_rgb=[int(v) for v in np.mean([v[0] for v in zl],0)],cheek_rgb=[int(v) for v in np.mean([v[0] for v in cl],0)]))
    refcrops.append(Image.open(f).convert('RGB').crop(crop))
def cheek_boxes(n,zs):
    if n=='G-pin5b-15.0s-end': return [(545,295,575,310)]
    if n=='G-pin1-5.0s': return [(495,332,525,345),(550,332,580,345)]
    return [(x0+6,y1+45,x1-6,y1+58) for x0,y0,x1,y1 in zs]
def to_out(n,box):
    s,_,tx,_,_,ty=info[n]['affine_out_to_src']; x0,y0,x1,y1=box
    return (int((x0-tx)/s),int((y0-ty)/s),int(np.ceil((x1-tx)/s)),int(np.ceil((y1-ty)/s)))
EY=[]
for n in names:
    zs=ZONES[n]; cs=cheek_boxes(n,zs)
    for tag,img,conv in (('source frame (native, before)',Image.open(T+n+'-src.png'),False),('pin before clean (frame-0 scale)',Image.open(T+n+'-noclean.png'),True),('PIN after clean (frame-0 scale)',Image.open(OUT+n+'.png'),True)):
        a=np.asarray(img.convert('RGB'))
        Z=[to_out(n,z) if conv else z for z in zs]; C=[to_out(n,c) if conv else c for c in cs]
        zl=[stats(a,z,ink_cut=100) for z in Z]; cl=[stats(a,c) for c in C]
        zL=np.mean([v[1] for v in zl]); cL=np.mean([v[1] for v in cl])
        rows.append(dict(img=n+' | '+tag,zone_L=round(zL,1),cheek_L=round(cL,1),delta=round(zL-cL,1),zone_rgb=[int(v) for v in np.mean([v[0] for v in zl],0)],cheek_rgb=[int(v) for v in np.mean([v[0] for v in cl],0)]))
    # eye crop in output coords around the zones
    Z=[to_out(n,z) for z in zs]; bx=(min(z[0] for z in Z)-14,min(z[1] for z in Z)-12,max(z[2] for z in Z)+14,max(z[3] for z in Z)+22)
    EY.append((n,Image.open(T+n+'-noclean.png').crop(bx),Image.open(OUT+n+'.png').crop(bx)))
json.dump(rows,open(OUT+'G-eye-luminance.json','w'),indent=1)
for r in rows: print(r)
# eye sheet: per row [char-sheet ref | LEO profile ref | pin before clean | PIN]
cw,ch=360,180; ES=Image.new('RGB',(4*cw,len(EY)*ch),(0,0,0))
def fit(im): 
    k=min(cw/im.width,ch/im.height); return im.resize((int(im.width*k),int(im.height*k)),Image.LANCZOS)
for i,(n,b,a) in enumerate(EY):
    for j,(im,t) in enumerate(((refcrops[0],'REF character sheet'),(refcrops[1],'REF LEO hair-profile'),(b,n+' before clean'),(a,n+' PIN'))):
        ES.paste(lab(fit(im),t),(j*cw,i*ch))
ES.save(OUT+'G-checksheet-eyes.png')
