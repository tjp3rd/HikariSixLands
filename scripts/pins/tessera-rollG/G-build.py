#!/usr/bin/env python3
# What it does: Builds the six Roll G pinned frames from real pixels of earlier takes, scale-fit to frame 0 (PIL + numpy, no generative edits).
# Used by: Tessera (key frame reconstructor), 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# Tessera roll G pin builder (PIL + numpy only, no generative edits).
# Re-composes real take frames to frame-0 figure scale over the armor-fixed start frame (pins/D-start-pin.png),
# then cleans the brow-to-lid skin zone. Rerun: python3 G-build.py [stage]
import sys, json, subprocess, numpy as np
sys.path.insert(0,'work/tessera-rollG'); sys.path.insert(0,'bot-army/generator-runs/2026-12-07-imagine-take/pins/tessera-rollG')
from eyeclean import ZONES, clean, lum
from PIL import Image, ImageDraw, ImageFilter, ImageChops
P="bot-army/generator-runs/2026-12-07-imagine-take/"
OUT=P+"pins/tessera-rollG/"
T="work/tessera-rollG/tmp/"
TAKES={'DF':('2026-12-07-rollD-FINAL-silent.mp4',0),'EF':('2026-12-07-rollE-FINAL-silent.mp4',0),'F1':('2026-12-07-rollF1-section-4.5-12.5s.mp4',4.5)}
def frame(tk,i):
    f,off=TAKES[tk]
    b=subprocess.run(['ffmpeg','-v','error','-i',P+f,'-vf',f'select=eq(n\\,{i})','-frames:v','1','-f','rawvideo','-pix_fmt','rgb24','-'],capture_output=True).stdout
    return Image.frombytes('RGB',(1088,720),b)
def r1088(p): return Image.open(p).convert('RGB').resize((1088,720),Image.LANCZOS)
S0=r1088(P+'B-start-frame-0.0s-leo-frame0.png')      # LEO start frame (framing / scale canon)
SB=r1088(P+'pins/D-start-pin.png')                    # armor-fixed start (base plate)
# ---------- pin sources ----------
PINS=[ # name, take, frame, global time, iris shift(px native, +right)
 ('G-pin1-5.0s',          'F1',28,  5.667, 0),
 ('G-pin2-6.5s-ocean',    'DF',270, 11.25, 0),
 ('G-pin3-7.5s-moon',     'DF',222, 9.25,  0),
 ('G-pin4-8.5s-speak',    'DF',276, 11.5,  0),
 ('G-pin5a-12.5s-turn',   'DF',300, 12.5,  0),
 ('G-pin5b-15.0s-end',    'DEND',None,15.0,0),
]
def src(tk,i):
    if tk=='DEND': return r1088(P+'pins/D-end-pin.png')
    return frame(tk,i)
def iris_shift(im, boxes, d):
    """Move each iris+pupil d px inside its eye opening (lids and lashes untouched); vacated sclera filled with sclera white."""
    a=np.asarray(im).astype(float); o=a.copy()
    for x0,y0,x1,y1 in boxes:
        sub=a[y0:y1,x0:x1]; r,g_,b=sub[...,0],sub[...,1],sub[...,2]; L=lum(sub)
        scl=(L>200)&(np.abs(r-b)<35)
        iris=((b>r+25)&(b>80))|((L<70)&(b>=r))      # blue iris + dark pupil
        ys,xs=np.nonzero(iris); 
        if len(xs)<20: continue
        ix0,ix1,iy0,iy1=xs.min(),xs.max()+1,ys.min(),ys.max()+1
        opening=np.zeros_like(scl); 
        for yy in range(sub.shape[0]):
            row=np.nonzero(scl[yy]|iris[yy])[0]
            if len(row): opening[yy,row.min():row.max()+1]=True
        white=np.median(sub[scl],axis=0) if scl.sum()>5 else np.array([235,235,240.])
        new=sub.copy()
        irisbox=np.zeros_like(scl); irisbox[iy0:iy1,ix0:ix1]=True
        movable=irisbox&opening&(iris|~scl)
        new[movable]=white
        src=np.roll(sub,d,axis=1); srcm=np.roll(movable,d,axis=1)
        put=srcm&opening
        new[put]=src[put]
        o[y0:y1,x0:x1]=new
    return Image.fromarray(np.clip(o,0,255).astype(np.uint8))
IRIS={}  # iris shift tried for pin2 (-5 px) and rejected: it tore the iris highlights and sclera (eye-sheet check)
def olaris_eyes(im):
    a=np.asarray(im.crop((340,110,520,230))).astype(int); r,g,b=a[...,0],a[...,1],a[...,2]
    m=(b>r+40)&(b>110)&(g>r+10); ys,xs=np.nonzero(m)
    if len(xs)<10: return None
    mid=(xs.min()+xs.max())/2; L=xs<mid; R=~L
    return np.array([xs[L].mean()+340, ys[L].mean()+110]), np.array([xs[R].mean()+340, ys[R].mean()+110])
EL0,ER0=olaris_eyes(S0); ED0=np.linalg.norm(ER0-EL0); C0=(EL0+ER0)/2
HL=[(375,250),(485,262),(495,300),(485,340),(440,350),(420,400),(380,430),(345,420),(360,330)]
HR=[(560,250),(650,255),(668,320),(668,440),(610,445),(590,380),(575,330)]
HB=[(478,268),(602,268),(602,302),(478,306)]
def poly_mask(polys,size=(1088,720)):
    m=Image.new('L',size,0); d=ImageDraw.Draw(m)
    for p in polys: d.polygon(p,fill=255)
    return m
def fill_holes(m):
    # m: L image 0/255; flood fill background from border, holes = not reached
    W,H=m.size; pad=Image.new('L',(W+2,H+2),0); pad.paste(m,(1,1))
    ImageDraw.floodfill(pad,(0,0),128)
    a=np.asarray(pad)[1:-1,1:-1]
    return Image.fromarray(np.where(a==128,0,255).astype(np.uint8))
def keep_connected(m,seeds):
    m=m.copy()
    for sd in seeds:
        sd=(int(sd[0]),int(sd[1]))
        if m.getpixel(sd)==255: ImageDraw.floodfill(m,sd,128)
    a=np.asarray(m); return Image.fromarray(np.where(a==128,255,0).astype(np.uint8))
def figure_matte(F,seeds=()):
    d=np.abs(np.asarray(F).astype(int)-np.asarray(S0).astype(int)).mean(2)
    m=Image.fromarray((d>22).astype(np.uint8)*255).filter(ImageFilter.MedianFilter(5))
    m=m.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    # keep only the big central blob: drop specks by min/max then fill holes
    m=m.filter(ImageFilter.MinFilter(5))
    m=keep_connected(m,seeds).filter(ImageFilter.MaxFilter(5))
    return fill_holes(m)
def recompose(F, s, c):
    # affine: output q -> source p = c + s*(q-C0)
    data=(s,0,c[0]-s*C0[0], 0,s,c[1]-s*C0[1])
    Fw=F.transform(F.size,Image.AFFINE,data,resample=Image.BICUBIC)
    seeds=[(c[0]+s*(q[0]-C0[0]), c[1]+s*(q[1]-C0[1])) for q in ((531,380),(C0[0],C0[1]+30),(520,470))]
    M=figure_matte(F,seeds)
    Mw=M.transform(F.size,Image.AFFINE,data,resample=Image.BILINEAR)
    valid=Image.new('L',F.size,255).transform(F.size,Image.AFFINE,data,resample=Image.BILINEAR)
    yb=int(C0[1]+(718-c[1])/s)           # bottom edge of the scaled source
    CORE=[(300,330),(615,330),(615,720),(300,720)]   # torso core: same-coloured dress over dress fools the diff matte, so force the layer here
    A=ImageChops.lighter(Mw, poly_mask([HL,HR,HB,CORE]))
    ROI=poly_mask([[(230,0),(700,0),(700,270),(655,320),(655,720),(120,720),(180,600),(242,480),(250,300),(230,280)]])
    A=ImageChops.multiply(A,ROI).filter(ImageFilter.GaussianBlur(1.5))
    a=np.asarray(A).astype(float)/255
    L=np.asarray(Fw).astype(float); B=np.asarray(SB).astype(float); base=B
    ramp=np.clip((yb-6-np.arange(720))/14.0,0,1)[:,None]
    a=a*ramp*(np.asarray(valid)/255.)
    out=base*(1-a[...,None])+L*a[...,None]
    return Image.fromarray(np.clip(out,0,255).astype(np.uint8)), Fw, M, yb, data
def band_fit(F,s,c):
    """Refine scale/translation so the re-composed torsos line up with the start-frame torsos in a band above the seam
    (the start frame supplies the lower bodies below the seam)."""
    M=figure_matte(F,[(c[0]+s*(q[0]-C0[0]), c[1]+s*(q[1]-C0[1])) for q in ((531,380),(C0[0],C0[1]+30),(520,470))])
    B=np.asarray(SB).astype(float)
    best=(1e18,1,0,0)
    for k in (0.90,0.92,0.94,0.96,0.98,1.0):  # bounded: wider ranges latched onto dark-region matches (checked visually)
        s2=s*k; data=(s2,0,c[0]-s2*C0[0],0,s2,c[1]-s2*C0[1])
        L=np.asarray(F.transform(F.size,Image.AFFINE,data,resample=Image.BILINEAR)).astype(float)
        A=np.asarray(M.transform(F.size,Image.AFFINE,data,resample=Image.BILINEAR))>150
        yb=int(C0[1]+(718-c[1])/s2); y0,y1=yb-110,yb-50
        cols=[x for x in range(200,660) if A[y0:y1,x].mean()>0.8]
        if len(cols)<40: continue
        cols=np.array(cols)
        blk=L[y0:y1][:,cols]
        for ty in range(-32,33,4):
            for tx in range(-28,29,4):
                ref=B[y0+ty:y1+ty][:,np.clip(cols+tx,0,1087)]
                e=np.abs(blk-ref).mean()
                if e<best[0]: best=(e,k,tx,ty)
    e,k,tx,ty=best
    # fine search at 1 px
    s2=s*k; data=(s2,0,c[0]-s2*C0[0],0,s2,c[1]-s2*C0[1])
    L=np.asarray(F.transform(F.size,Image.AFFINE,data,resample=Image.BILINEAR)).astype(float)
    A=np.asarray(M.transform(F.size,Image.AFFINE,data,resample=Image.BILINEAR))>150
    yb=int(C0[1]+(718-c[1])/s2); y0,y1=yb-110,yb-50
    cols=np.array([x for x in range(200,660) if A[y0:y1,x].mean()>0.8]); blk=L[y0:y1][:,cols]
    for dty in range(-3,4):
        for dtx in range(-3,4):
            ref=B[y0+ty+dty:y1+ty+dty][:,np.clip(cols+tx+dtx,0,1087)]
            e2=np.abs(blk-ref).mean()
            if e2<e: e,bx,by=e2,tx+dtx,ty+dty
    try: tx,ty=bx,by
    except NameError: pass
    # layer content at q moves to q-t... we want layer pixel at q to land at q+t: p = c + s2*(q - t - C0)
    c2=np.array([c[0]-s2*tx, c[1]-s2*ty])
    return s2,c2,dict(k=k,tx=int(tx),ty=int(ty),sad=round(float(e),2))

if __name__=='__main__':
    info={}
    for name,tk,i,t,shift in PINS:
        F=src(tk,i); e=olaris_eyes(F)
        if e is None:  # Olaris's eyes closed/hidden: interpolate scale and centre from the nearest frames where they are visible
            k=1
            while olaris_eyes(src(tk,i-k)) is None: k+=1
            j=1
            while olaris_eyes(src(tk,i+j)) is None: j+=1
            a1=olaris_eyes(src(tk,i-k)); a2=olaris_eyes(src(tk,i+j)); w=k/(k+j)
            el=a1[0]*(1-w)+a2[0]*w; er=a1[1]*(1-w)+a2[1]*w; interp=f"interp f{i-k}-f{i+j}"
        else: el,er=e; interp="direct"
        ed=np.linalg.norm(er-el); s=ed/ED0; c=(el+er)/2
        s,c,fit=band_fit(F,s,c)
        Fraw=F.copy()
        F,sk=clean(F,ZONES[name])                         # brow-to-lid skin clean at native resolution
        if name in IRIS: F=iris_shift(F,*IRIS[name])
        out,Fw,M,yb,data=recompose(F,s,c)
        rawout,_,_,_,_=recompose(Fraw,s,c)
        out.save(OUT+name+'.png'); rawout.save(T+name+'-noclean.png')
        F.save(T+name+'-src.png'); out.save(T+name+'-stage1.png'); M.save(T+name+'-matte.png')
        info[name]=dict(take=tk,frame=i,t=t,olaris_eye_dist=round(float(ed),2),start_eye_dist=round(float(ED0),2),scale_from_olaris_eyes=round(float(ed/ED0),4),final_scale=round(float(s),4),olaris_mid=[round(float(v),1) for v in c],yb=yb,olaris_eyes=interp,band_fit=fit,affine_out_to_src=[round(v,3) for v in data],skin_fill=[int(v) for v in sk] if sk is not None else None)
        print(name,info[name])
    json.dump(info,open(T+'info.json','w'),indent=1)
