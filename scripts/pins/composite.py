#!/usr/bin/env python3
# What it does: Pastes only a feathered box of an edited image back onto the real frame (hair-only or armour-only fix).
# Used by: Selene / Tessera (key-frame pins)
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
# usage: composite.py SRC EDIT OUT x0 y0 x1 y1 [feather]   (coords in 1168x784)
# Pastes only the box region of the edit (resized to 1168x784) onto the real frame, feathered.
import sys
from PIL import Image, ImageDraw, ImageFilter
src, ed, out = sys.argv[1:4]; x0,y0,x1,y1 = map(int, sys.argv[4:8]); F = int(sys.argv[8]) if len(sys.argv)>8 else 16
S = Image.open(src).convert("RGB"); W,H = S.size
E = Image.open(ed).convert("RGB").resize((W,H), Image.LANCZOS)
m = Image.new("L",(W,H),0); ImageDraw.Draw(m).rectangle((x0+F,y0+F,x1-F,y1-F),fill=255)
m = m.filter(ImageFilter.GaussianBlur(F/2))
Image.composite(E,S,m).save(out); print("wrote",out)
