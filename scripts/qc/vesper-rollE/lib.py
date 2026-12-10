#!/usr/bin/env python3
# What it does: Frame loading, labelling and diff helpers for the roll E QC.
# Used by: Vesper, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
from PIL import Image, ImageDraw, ImageFont, ImageChops, ImageStat
import subprocess
def font(sz=24):
    try: return ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',sz)
    except: return None
def allframes(path):
    pr=subprocess.run(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height','-of','csv=p=0',path],capture_output=True,text=True).stdout.strip().split(',')
    w,h=int(pr[0]),int(pr[1])
    raw=subprocess.run(['ffmpeg','-v','error','-i',path,'-f','rawvideo','-pix_fmt','rgb24','-'],capture_output=True).stdout
    n=len(raw)//(w*h*3)
    return [Image.frombytes('RGB',(w,h),raw[i*w*h*3:(i+1)*w*h*3]) for i in range(n)]
def label(im,txt,sz=24,pos=(4,4)):
    d=ImageDraw.Draw(im); d.text(pos,txt,fill=(255,255,0),font=font(sz),stroke_width=2,stroke_fill=(0,0,0)); return im
def sheet(cells,cols,out):
    w=max(c.width for c in cells); h=max(c.height for c in cells)
    rows=(len(cells)+cols-1)//cols
    S=Image.new('RGB',(w*cols,h*rows),(0,0,0))
    for i,c in enumerate(cells): S.paste(c,((i%cols)*w,(i//cols)*h))
    S.save(out); print(out,S.size)
def diff(a,b):
    if a.size!=b.size: b=b.resize(a.size,Image.LANCZOS)
    return sum(ImageStat.Stat(ImageChops.difference(a,b)).mean)/3
