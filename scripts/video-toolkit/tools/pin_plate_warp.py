#!/usr/bin/env python3
"""pin_plate_warp.py SRC OUT "quad TLx,y TRx,y BRx,y BLx,y" "poly x,y x,y ..." (--ref IMG --refq "x,y x,y x,y x,y" | --scene NAME)
Costume detail fix on a PIN (ledger G-25, W23, W40, F23): perspective-warp the reference's pattern area into a polygon mask of the target
area; every pixel outside the polygon stays identical (feather 0.8 px), colours matched per channel (85% reference / 15% old). The quad
is the pattern area in the SOURCE frame (TL TR BR BL); the reference quad (--refq) must contain only the pattern, never the rim/background (v1 mistake).
--scene reads refs.armor_ref and refs.armor_plate_quad_in_ref from scene.json (the v2 plate). Writes OUT and OUT_preview.png."""
import argparse, os, sys, json
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import load_scene
import os as _o, sys as _s; _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__))))
from vtk.gate import guard_cli
guard_cli("pin_plate_warp", keep_scene=True)  # pipeline gate: Tessera only (G-51)
ap = argparse.ArgumentParser(); ap.add_argument("src"); ap.add_argument("out"); ap.add_argument("quad"); ap.add_argument("poly")
ap.add_argument("--ref"); ap.add_argument("--refq"); ap.add_argument("--scene"); a = ap.parse_args()
if a.scene:
    sc = load_scene(a.scene); d = sc["_dir"]
    a.ref = a.ref or os.path.normpath(os.path.join(d, sc["refs"]["armor_ref"])); refq = [tuple(p) for p in sc["refs"]["armor_plate_quad_in_ref"]]
else:
    refq = [tuple(map(float, p.split(","))) for p in a.refq.split()]
S = Image.open(a.src).convert("RGB"); W, H = S.size
Q = [tuple(map(float, p.split(","))) for p in a.quad.split()]; P = [tuple(map(float, p.split(","))) for p in a.poly.split()]
def coeffs(dst, srcq):
    A = []; B = []
    for (x, y), (u, v) in zip(dst, srcq):
        A += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]; B += [u, v]
    return np.linalg.solve(np.array(A, float), np.array(B, float)).tolist()
R = Image.open(a.ref).convert("RGB")
warp = R.transform((W, H), Image.PERSPECTIVE, coeffs(Q, refq), Image.BICUBIC)
mask = Image.new("L", (W, H), 0); ImageDraw.Draw(mask).polygon(P, fill=255); m = np.asarray(mask) > 0
s = np.asarray(S).astype(float); w = np.asarray(warp).astype(float)
for c in range(3):
    x = s[..., c][m]; b = w[..., c][m]
    w[..., c] = (w[..., c] - b.mean()) / (b.std() + 1e-6) * b.std() + b.mean() * 0.85 + x.mean() * 0.15
w = np.clip(w, 0, 255).astype(np.uint8)
out = Image.composite(Image.fromarray(w), S, mask.filter(ImageFilter.GaussianBlur(0.8))); out.save(a.out)
xs = [p[0] for p in P]; ys = [p[1] for p in P]; bx = (int(min(xs)) - 40, int(min(ys)) - 40, int(max(xs)) + 40, int(max(ys)) + 90)
z = lambda im: im.crop(bx).resize(((bx[2] - bx[0]) * 4, (bx[3] - bx[1]) * 4), Image.LANCZOS)
a1 = z(S); a2 = z(out); r = R.resize((int(R.width * a1.height / R.height), a1.height))
pv = Image.new("RGB", (a1.width * 2 + r.width + 20, a1.height)); pv.paste(a1, (0, 0)); pv.paste(a2, (a1.width + 10, 0)); pv.paste(r, (a1.width * 2 + 20, 0))
pv.save(a.out.rsplit(".", 1)[0] + "_preview.png"); print("wrote", a.out)
