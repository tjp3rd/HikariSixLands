#!/usr/bin/env python3
# What it does: Feature boxes used by the roll F luminance checks.
# Used by: Vesper, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
from PIL import Image, ImageDraw
from track import track
A=(519,289,529,298); B=(550,289,577,297); FH=(515,246,560,264)
def shifted(fr):
  c,dx,dy=track(fr,sx=30,sy=30)
  dx=int(dx); dy=int(dy)
  s=lambda b:(b[0]+dx,b[1]+dy,b[2]+dx,b[3]+dy)
  return s(A),s(B),s(FH),c
def draw(fr,crop,s,out=None):
  x0,y0,x1,y1=crop
  im=Image.open(f"frames_{fr+1:04d}.png").convert('RGB').crop(crop); im=im.resize((im.width*s,im.height*s),Image.LANCZOS)
  a,b,fh,c=shifted(fr)
  d=ImageDraw.Draw(im)
  for bb,col in [(a,(0,255,0)),(b,(255,255,0)),(fh,(0,200,255))]:
    d.rectangle([(bb[0]-x0)*s,(bb[1]-y0)*s,(bb[2]-x0)*s,(bb[3]-y0)*s],outline=col,width=2)
  d.rectangle([0,im.height-30,200,im.height],fill=(0,0,0)); d.text((4,im.height-26),f"f{fr} {fr/24:.2f}s c={c:.2f}",fill=(255,255,0))
  return im
tiles=[draw(fr,(460,230,660,360),3) for fr in [150,156,168,186,210,240,264,282,294,300]]
W,H=tiles[0].size
o=Image.new('RGB',(W*2,H*5))
for i,t in enumerate(tiles): o.paste(t,((i%2)*W,(i//2)*H))
o.save('boxtrack-v2.png')
