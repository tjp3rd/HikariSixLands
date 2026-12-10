#!/usr/bin/env python3
# What it does: Roll F review-sheet builder.
# Used by: Vesper, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import numpy as np
from PIL import Image, ImageDraw
from track import track
def lab(im,t):
  d=ImageDraw.Draw(im); d.rectangle([0,im.height-34,11*len(t)+8,im.height],fill=(0,0,0)); d.text((4,im.height-29),t,fill=(255,255,0)); return im
W,H=480,240
# video eye window at f192
VX0,VY0,VX1,VY1=480,255,640,315
def vtile(fr):
  c,dx,dy=track(fr,sx=30,sy=30); dx=int(dx); dy=int(dy)
  im=Image.open(f"frames_{fr+1:04d}.png").convert('RGB').crop((VX0+dx,VY0+dy,VX1+dx,VY1+dy)).resize((W,int(60*W/160)),Image.LANCZOS)
  return lab(im,f"F {fr/24:.2f}s")
cs=Image.open("bot-army/Legends/assets/2026-12-04-LEO-references/madeline-character-sheet.jpg").convert('RGB').crop((2990,440,3290,640))
cs=cs.resize((W,int(cs.height*W/cs.width)),Image.LANCZOS); cs=lab(cs,"REF1 character sheet")
rp=Image.open("ref-right-panel.png").convert('RGB').crop((290,305,400,395)); rp=rp.resize((int(rp.width*180/90),180),Image.LANCZOS); rp=lab(rp,"REF2 right panel profile")
TH=180
def pad(im):
  c=Image.new('RGB',(W,TH),(15,15,15)); c.paste(im,(0,0)); return c
refs=[pad(cs),pad(rp)]
frs=list(range(150,361,6))
tiles=refs+[pad(vtile(f)) for f in frs]
cols=4; rows=(len(tiles)+cols-1)//cols
o=Image.new('RGB',(W*cols,TH*rows),(15,15,15))
for i,t in enumerate(tiles): o.paste(t,((i%cols)*W,(i//cols)*TH))
o.save('inner-eye-4fps-vs-refs-v1.png')
print(len(tiles))
