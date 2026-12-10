#!/usr/bin/env python3
# What it does: Roll F review-sheet builder.
# Used by: Vesper, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
from PIL import Image, ImageDraw
def lab(im,t):
  d=ImageDraw.Draw(im); d.rectangle([0,im.height-36,12*len(t)+8,im.height],fill=(0,0,0)); d.text((4,im.height-31),t,fill=(255,255,0)); return im
W,H=450,270
def vt(fr):
  im=Image.open(f"frames_{fr+1:04d}.png").convert('RGB').crop((450,180,700,330)).resize((W,H),Image.LANCZOS)
  return lab(im,f"F f{fr} {fr/24:.2f}s")
cs=Image.open("bot-army/Legends/assets/2026-12-04-LEO-references/madeline-character-sheet.jpg").convert('RGB').crop((2880,250,3420,760))
cs=lab(cs.resize((W,int(cs.height*W/cs.width)),Image.LANCZOS),"REF1 character sheet")
rp=Image.open("ref-right-panel.png").convert('RGB').crop((250,250,450,450)); rp=lab(rp.resize((W,H),Image.LANCZOS),"REF2 right panel profile")
def page(frs,out):
  tiles=[cs,rp]+[vt(f) for f in frs]
  cols=4; rows=(len(tiles)+cols-1)//cols
  o=Image.new('RGB',(W*cols,H*rows),(15,15,15))
  for i,t in enumerate(tiles): o.paste(t,((i%cols)*W,(i//cols)*H))
  o.save(out)
page(list(range(150,241,6)),'inner-eye-4fps-vs-refs-p1-v2.png')
page(list(range(246,361,6)),'inner-eye-4fps-vs-refs-p2-v2.png')
