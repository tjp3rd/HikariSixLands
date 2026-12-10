#!/usr/bin/env python3
# What it does: Composites the edited end frame for roll 8 (hair edit onto the real frame).
# Used by: Selene, 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# usage: python3 2026-12-04-roll8-endframe-composite.py EDITED.png [OUT.png]
# Pastes ONLY the hair zone of the GenerateImage edit back onto the real roll 6 15.0 s frame, with a feathered edge,
# so both faces, eyes, Olaris, the framing and the background stay the original pixels.
# Zone (1280x720 coords): x 695-805, y 210-410 = the plait from under the flower down to the nape. Feather 14 px.
# Also writes OUT_preview.png (original | composite, head crops 2x) for a quick visual check.
import sys
from PIL import Image, ImageDraw, ImageFilter
G = "bot-army/generator-runs/"
SRC = G + "2026-12-04-roll8-endframe-source-roll6-15.0s.png"
ed_path = sys.argv[1]
out = sys.argv[2] if len(sys.argv) > 2 else G + "2026-12-04-roll8-endframe-15.0s-braid-fixed.png"
BOX = (695, 210, 805, 410); FEATHER = 14
src = Image.open(SRC).convert("RGB").resize((1280, 720), Image.LANCZOS)
ed = Image.open(ed_path).convert("RGB").resize((1280, 720), Image.LANCZOS)
mask = Image.new("L", (1280, 720), 0)
x0, y0, x1, y1 = BOX
ImageDraw.Draw(mask).rectangle((x0 + FEATHER, y0 + FEATHER, x1 - FEATHER, y1 - FEATHER), fill=255)
mask = mask.filter(ImageFilter.GaussianBlur(FEATHER / 2))
comp = Image.composite(ed, src, mask)
comp.save(out)
crop = (560, 140, 880, 460)
pv = Image.new("RGB", (1280, 640))
pv.paste(src.crop(crop).resize((640, 640)), (0, 0)); pv.paste(comp.crop(crop).resize((640, 640)), (640, 0))
pv.save(out.rsplit(".", 1)[0] + "_preview.png")
print("wrote", out)
