#!/usr/bin/env python3
"""skin_patch_clean.py SRC OUT 'zones json [[x0,y0,x1,y1],...]' [--feather 1.2]
Remove dark patches between two ink features (e.g. brow and upper lash line) on a pin, keeping the ink (ledger G-26, W29; retires brow-clean.py, F28).
Zone boxes are pixel boxes in SRC (brow-to-lash band, one per eye). Skin colour = median of a warm, bright, low-saturation band 4-30 px above the zones.
Every pixel darker than skin-5 inside a zone is filled with the skin colour (feathered), except ink (L < skin-85, dilated 3 px), so brows, lashes and
strands survive. PIL + numpy only. Judge the result against the CHARACTER SHEET, not the start image (LEO's rule)."""
import json, sys
import numpy as np
from PIL import Image, ImageFilter
lum = lambda a: a[..., 0] * .3 + a[..., 1] * .59 + a[..., 2] * .11
import os as _o, sys as _s; _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__))))
from vtk.gate import guard_cli
guard_cli("skin_patch_clean")  # pipeline gate: Tessera only (G-51)
src, out, zj = sys.argv[1:4]; feather = float(sys.argv[5]) if len(sys.argv) > 5 and sys.argv[4] == "--feather" else 1.2
zones = [tuple(z) for z in json.loads(zj)]
im = Image.open(src).convert("RGB"); a = np.asarray(im).astype(float); L = lum(a)
xs0 = min(z[0] for z in zones); xs1 = max(z[2] for z in zones); y0 = min(z[1] for z in zones)
reg = a[max(0, y0 - 30):y0 - 4, xs0:xs1].reshape(-1, 3); Lr = lum(reg); r, g, b = reg[:, 0], reg[:, 1], reg[:, 2]
ok = (r > g) & (g > b - 10) & (Lr > np.percentile(Lr, 40)) & (Lr < np.percentile(Lr, 85)) & (r - b < 70)
sk = np.median(reg[ok], axis=0); sL = float(sk @ [.3, .59, .11])
ink = np.asarray(Image.fromarray(((L < sL - 85) * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3))) > 0
m = np.zeros(L.shape)
for x0, y0_, x1, y1 in zones:
    m[y0_:y1, x0:x1] = (L[y0_:y1, x0:x1] < sL - 5) & ~ink[y0_:y1, x0:x1]
k = np.asarray(Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(feather))).astype(float) / 255
o = a * (1 - k[..., None]) + np.ones_like(a) * sk * k[..., None]
Image.fromarray(np.clip(o, 0, 255).astype(np.uint8)).save(out); print("wrote", out, "skin", sk.round())
