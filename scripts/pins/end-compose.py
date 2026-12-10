#!/usr/bin/env python3
# What it does: Composes the end pin frame (hair and armour fixes) at the start-frame figure scale.
# Used by: Selene / Tessera
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# End pin: A spliced frame 294 (12.25 s) + hair-only composite from the head-crop edit + armor-only composite from the full-frame edit.
from PIL import Image, ImageDraw, ImageFilter
P = "bot-army/generator-runs/2026-12-07-imagine-take/pins/"
def feather_paste(base, over, box, F):
    W,H = base.size; m = Image.new("L",(W,H),0)
    x0,y0,x1,y1 = box; ImageDraw.Draw(m).rectangle((x0+F,y0+F,x1-F,y1-F),fill=255)
    return Image.composite(over, base, m.filter(ImageFilter.GaussianBlur(F/2)))
src = Image.open(P+"A-cand-f294.png").convert("RGB")
# hair: head-crop edit maps back to crop box (540,200)-(860,520)
he = Image.open(P+"C-end-head-hair-edit-raw.jpg").convert("RGB").resize((320,320), Image.LANCZOS)
layer = src.copy(); layer.paste(he, (540,200))
out = feather_paste(src, layer, (640,222,812,520), 14)
# armor from full-frame edit
ae = Image.open(P+"C-end-hair-armor-edit-raw.jpg").convert("RGB").resize(src.size, Image.LANCZOS)
out = feather_paste(out, ae, (185,300,360,470), 16)
out.save(P+"C-end-pin-15.0s.png")
pv = Image.new("RGB",(1280,640))
pv.paste(src.crop((560,180,880,500)).resize((640,640)),(0,0)); pv.paste(out.crop((560,180,880,500)).resize((640,640)),(640,0))
pv.save(P+"C-end-pin-hair-preview.png")
pv2 = Image.new("RGB",(1280,480))
pv2.paste(src.crop((160,260,480,500)).resize((640,480)),(0,0)); pv2.paste(out.crop((160,260,480,500)).resize((640,480)),(640,0))
pv2.save(P+"C-end-pin-armor-preview.png")
s0 = Image.open("bot-army/generator-runs/2026-12-07-imagine-take/B-start-frame-0.0s-leo-frame0.png").convert("RGB"); c0 = Image.open(P+"C-start-armor-comp-v1.png").convert("RGB")
pv3 = Image.new("RGB",(1280,480))
pv3.paste(s0.crop((200,200,520,440)).resize((640,480)),(0,0)); pv3.paste(c0.crop((200,200,520,440)).resize((640,480)),(640,0))
pv3.save(P+"C-start-armor-preview.png")
print("ok")
