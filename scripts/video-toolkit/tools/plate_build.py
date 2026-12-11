#!/usr/bin/env python3
"""plate_build.py OUT_PREFIX CLIP [CLIP ...] [--every 1.0]
Background plate for a LOCKED-camera scene (ledger W44): per-pixel mode (coarse 16-level histogram, then the median of the winners) of frames sampled
from many takes with the same camera. Writes OUT_PREFIX.png (plate) and OUT_PREFIX-support.png (white where >= 35% of samples agree with the plate,
black where figures cover the pixel in most frames). 848x480. Needs numpy only."""
import argparse, os, subprocess, sys
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import grab, probe, sample_times
import os as _o, sys as _s; _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__))))
from vtk.gate import guard_cli
guard_cli("plate_build")  # pipeline gate: Tessera only (G-51)
ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("clips", nargs="+"); ap.add_argument("--every", type=float, default=1.0); a = ap.parse_args()
F = []
for c in a.clips:
    for t in sample_times(probe(c)["duration"], a.every): F.append(np.asarray(grab(c, t, (848, 480))))
F = np.stack(F); n = len(F); print(n, "frames")
q = (F // 16).astype(np.int32); key = q[..., 0] * 256 + q[..., 1] * 16 + q[..., 2]
plate = np.zeros(F.shape[1:], np.uint8); sup = np.zeros(F.shape[1:3], np.float32)
for y in range(F.shape[1]):
    ky = key[:, y]  # n x W
    for x0 in range(0, F.shape[2], 1):
        col = ky[:, x0]; vals, cnt = np.unique(col, return_counts=True); k = vals[cnt.argmax()]; sel = col == k
        plate[y, x0] = np.median(F[sel, y, x0], axis=0); sup[y, x0] = cnt.max() / n
Image.fromarray(plate).save(a.out + ".png"); Image.fromarray(((sup >= 0.35) * 255).astype(np.uint8)).save(a.out + "-support.png"); print("wrote", a.out + ".png")
