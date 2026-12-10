#!/usr/bin/env python3
# What it does: Roll F review-sheet builder.
# Used by: Vesper, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
from PIL import Image, ImageDraw
def lab(im,t):
  d=ImageDraw.Draw(im); d.rectangle([0,im.height-40,13*len(t)+8,im.height],fill=(0,0,0)); d.text((4,im.height-34),t,fill=(255,255,0)); return im
def vt(fr,crop,W):
  im=Image.open(f"frames_{fr+1:04d}.png").convert('RGB').crop(crop)
  return lab(im.resize((W,int(im.height*W/im.width)),Image.LANCZOS),f"F f{fr} {fr/24:.2f}s")
cs=Image.open("bot-army/Legends/assets/2026-12-04-LEO-references/madeline-character-sheet.jpg").convert('RGB').crop((2960,400,3340,660))
rp=Image.open("ref-right-panel.png").convert('RGB').crop((280,290,420,420))
def page(frs,crop,out,W=560):
  a=lab(cs.resize((W,int(cs.height*W/cs.width)),Image.LANCZOS),"REF1 character sheet close-up")
  b=lab(rp.resize((W,int(rp.height*W/rp.width)),Image.LANCZOS),"REF2 right panel profile")
  tiles=[a,b]+[vt(f,crop,W) for f in frs]
  H=max(t.height for t in tiles)
  cols=3; rows=(len(tiles)+cols-1)//cols
  o=Image.new('RGB',(W*cols,H*rows),(15,15,15))
  for i,t in enumerate(tiles): o.paste(t,((i%cols)*W,(i//cols)*H))
  o.save(out)
page(list(range(108,187,6)),(450,200,700,400),'eyeopen-4.5-7.75s-4fps-v1.png')
