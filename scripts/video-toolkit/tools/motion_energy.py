#!/usr/bin/env python3
"""motion_energy.py --scene NAME CLIP [CLIP ...]
How 'alive' a take is: mean abs difference between frames 1/8 s apart inside the figures' ROI (scene.json motion_roi), per 1 s window.
Puts a number on 'robotic' (ledger G-03/G-23): roll G 6-9 s windows were 1.3-2.4 vs 5.9-8.6 for warm rolls D/E at the same framing.
Compare only clips with the same framing/resolution. Warns when the 5-11 s mean is below thresholds.motion_energy_min_head * (a known warm clip's value if --vs is given)."""
import argparse, os, subprocess, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import load_scene, Report, load_rules, probe

def frames(path, fps=8, w=480):
    pr = probe(path); h = int(round(pr["h"] * w / pr["w"] / 2)) * 2
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", "fps=%d,scale=%d:%d" % (fps, w, h), "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True)
    a = np.frombuffer(p.stdout, np.uint8); n = a.size // (w * h); return a[: n * w * h].reshape(n, h, w).astype(float)

ap = argparse.ArgumentParser(); ap.add_argument("clips", nargs="+"); ap.add_argument("--scene", required=True); ap.add_argument("--vs", help="a warm reference clip to compare with")
a = ap.parse_args(); b = load_scene(a.scene)["motion_roi"]
def series(c):
    F = frames(c); n, h, w = F.shape
    R = F[:, int(b[1] * h):int(b[3] * h), int(b[0] * w):int(b[2] * w)]
    d = np.abs(np.diff(R, axis=0)).mean(axis=(1, 2)); return [d[i * 8:(i + 1) * 8].mean() for i in range(len(d) // 8)]
rep = Report("motion_energy [%s]" % a.scene); ref = None
if a.vs: ref = np.mean(series(a.vs)[5:11]); print("reference %s 5-11 s mean %.2f" % (os.path.basename(a.vs), ref))
for c in a.clips:
    per = series(c); m = float(np.mean(per[5:11]))
    print(os.path.basename(c)[:44].ljust(44), " ".join("%4.1f" % v for v in per), "| 5-11 s mean %.2f" % m)
    lim = 0.6 * ref if ref else load_rules()["thresholds"]["motion_energy_min_head"]
    rep.add("WARN" if m < lim else "PASS", "motion:" + os.path.basename(c)[:30], "5-11 s mean %.2f vs %s %.2f" % (m, "0.6 x reference" if ref else "floor", lim), "G-03, G-23")
rep.print()
