#!/usr/bin/env python3
# What it does: Before/after frame comparison sheet for a QC card.
# Used by: Vesper
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import sys
from PIL import Image
pairs=[(sys.argv[i],sys.argv[i+1],tuple(map(int,sys.argv[i+2].split(',')))) for i in range(2,len(sys.argv),3)]
rows=[]
for a,b,bx in pairs:
  A=Image.open(a).crop(bx); B=Image.open(b).crop(bx); s=4
  A=A.resize((A.width*s,A.height*s),Image.LANCZOS); B=B.resize((B.width*s,B.height*s),Image.LANCZOS)
  r=Image.new('RGB',(A.width*2+8,A.height)); r.paste(A,(0,0)); r.paste(B,(A.width+8,0)); rows.append(r)
W=max(r.width for r in rows); H=sum(r.height for r in rows)+8*len(rows); o=Image.new('RGB',(W,H)); y=0
for r in rows: o.paste(r,(0,y)); y+=r.height+8
o.save(sys.argv[1])
