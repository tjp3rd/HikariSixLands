#!/usr/bin/env python3
"""box_composite.py SRC EDIT OUT x0 y0 x1 y1 [feather=16]
Real-pixel composite (ledger G-27, W5, W9, W41): paste ONLY the box region of EDIT (resized to SRC's size) onto the real frame SRC, feathered.
Use it so a generative edit can never change anything outside the region you meant to change. Coordinates in SRC pixels."""
import sys
from PIL import Image, ImageDraw, ImageFilter
import os as _o, sys as _s; _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__))))
from vtk.gate import guard_cli
guard_cli("box_composite")  # pipeline gate: Tessera only (G-51)
src, ed, out = sys.argv[1:4]; x0, y0, x1, y1 = map(int, sys.argv[4:8]); F = int(sys.argv[8]) if len(sys.argv) > 8 else 16
S = Image.open(src).convert("RGB"); W, H = S.size; E = Image.open(ed).convert("RGB").resize((W, H), Image.LANCZOS)
m = Image.new("L", (W, H), 0); ImageDraw.Draw(m).rectangle((x0 + F, y0 + F, x1 - F, y1 - F), fill=255)
Image.composite(E, S, m.filter(ImageFilter.GaussianBlur(F / 2))).save(out); print("wrote", out)
