#!/usr/bin/env python3
# What it does: Eye-zone luminance vs character-sheet reference (eye-area darkening check).
# Used by: Vesper, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image
from boxes import shifted
def L(p):
  a=np.asarray(Image.open(p).convert('RGB')).astype(float); return a[...,0]*.299+a[...,1]*.587+a[...,2]*.114
def m(a,b): x0,y0,x1,y1=b; return a[y0:y1,x0:x1].mean()
cs=L("bot-army/Legends/assets/2026-12-04-LEO-references/madeline-character-sheet.jpg")
rp=L("ref-right-panel.png")
CS_L=(3098,520,3135,552); CS_R=(3180,515,3215,545); CS_FH=(3120,400,3200,460)
RP_P=(318,338,350,350); RP_FH=(300,290,330,320); RP_CHK=(345,395,385,415)
def stats(a,l,r_,fh):
  fl=m(a,fh); return m(a,l),m(a,r_),fl,m(a,l)/fl,m(a,r_)/fl
print("REF1 charsheet L,R,fh, L/fh, R/fh:", [round(v,3) for v in stats(cs,CS_L,CS_R,CS_FH)])
fl=m(rp,RP_FH); p=m(rp,RP_P); ck=m(rp,RP_CHK)
print("REF2 profile patch,fh,cheek, patch/fh, patch/cheek:", round(p,1),round(fl,1),round(ck,1),round(p/fl,3),round(p/ck,3))
print()
print("frame  t     L    R    fh   L/fh  R/fh  dL%   dR%  corr")
rows=[]
for fr in range(150,301,6):
  a=L(f"frames_{fr+1:04d}.png")
  l,r_,fh,c=shifted(fr)
  vl,vr,vf=m(a,l),m(a,r_),m(a,fh)
  rows.append((fr,vl/vf,vr/vf))
refL=stats(cs,CS_L,CS_R,CS_FH)[3]; refR=stats(cs,CS_L,CS_R,CS_FH)[4]
for fr,rl,rr in rows:
  print(f"{fr:4d} {fr/24:5.2f} {rl:.3f} {rr:.3f}  {(rl/refL-1)*100:+5.1f} {(rr/refR-1)*100:+5.1f}")
