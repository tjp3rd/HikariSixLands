#!/usr/bin/env python3
# What it does: Shared helpers: take registry and fast frame extraction by index.
# Used by: Tessera
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

import subprocess, numpy as np
from PIL import Image, ImageDraw, ImageFont
P="bot-army/generator-runs/2026-12-07-imagine-take/"
T="work/tessera-rollG/tmp/"
TAKES={ # name: (file, start offset s)
 'DF':('2026-12-07-rollD-FINAL-silent.mp4',0),'EF':('2026-12-07-rollE-FINAL-silent.mp4',0),'FP':('2026-12-07-rollF-PREVIEW-silent.mp4',0),
 'CF':('2026-12-07-rollC-FINAL-silent.mp4',0),'C1':('2026-12-07-rollC1-full15s.mp4',0),'D1':('2026-12-07-rollD1-full15s.mp4',0),
 'D2':('2026-12-07-rollD2-section-4-7s.mp4',4.0),'D3':('2026-12-07-rollD3-section-7.5-11.5s.mp4',7.5),
 'E1':('2026-12-07-rollE1-section-4.5-11.5s.mp4',4.5),'E2':('2026-12-07-rollE2-section-7.5-11.5s.mp4',7.5),'E3':('2026-12-07-rollE3-section-7.5-11.5s.mp4',7.5),
 'F1':('2026-12-07-rollF1-section-4.5-12.5s.mp4',4.5),'F2':('2026-12-07-rollF2-section-4.5-12.5s.mp4',4.5),'F3':('2026-12-07-rollF3-section-4.5-12.5s.mp4',4.5),
 'C3':('2026-12-07-rollC3-section-8-13s.mp4',8.0),'B':('2026-12-07-B-full15s.mp4',0),'LEO':('leo-imagine-take.mp4',0),'AS':('2026-12-07-A-spliced-silent.mp4',0)}
def frames(name, idxs):
    f,off=TAKES[name]
    w,h=(1168,784) if name in ('LEO','AS') else (1088,720)
    want=set(idxs); out={}
    p=subprocess.Popen(['ffmpeg','-v','error','-i',P+f,'-f','rawvideo','-pix_fmt','rgb24','-'],stdout=subprocess.PIPE)
    n=0; mx=max(want) if want else -1
    while n<=mx:
        b=p.stdout.read(w*h*3)
        if len(b)<w*h*3: break
        if n in want:
            im=Image.frombytes('RGB',(w,h),b)
            if (w,h)!=(1088,720): im=im.resize((1088,720),Image.LANCZOS)
            out[n]=im
        n+=1
    p.kill(); return out
def gidx(name,t):  # global time -> local frame index
    return int(round((t-TAKES[name][1])*24))
def sheet(cells, cols, cw, ch, path, labels=True):
    rows=(len(cells)+cols-1)//cols
    S=Image.new('RGB',(cols*cw,rows*(ch+14)),(20,20,20)); d=ImageDraw.Draw(S)
    for i,(im,lab) in enumerate(cells):
        x=(i%cols)*cw; y=(i//cols)*(ch+14)
        if im is not None: S.paste(im.resize((cw,ch),Image.LANCZOS),(x,y+14))
        d.text((x+2,y+1),lab,fill=(255,255,0))
    S.save(path); return S
