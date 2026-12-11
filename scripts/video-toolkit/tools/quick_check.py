#!/usr/bin/env python3
"""quick_check.py CLIP PREFIX --scene NAME
The per-roll quick check (LEO 2026-12-10): one 8 fps decode at 480p, then the contact sheets named in scene.json "review_crops"
(box = normalized crop, times = "t0:t1:step" or a comma list, w = tile width, cols). Writes PREFIX-<name>.png.
It only steers the next roll: it never picks keepers (Vesper-first order, LEO). Sampling lessons (ledger G-28): use 0.125 s steps
through head turns, 6-12 fps for props, and re-centre crops on the face for each time window instead of one fixed box."""
import argparse, os, subprocess, sys
import numpy as np
from PIL import Image, ImageDraw
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import load_scene

def times(spec):
    if ":" in spec:
        a, b, s = [float(x) for x in spec.split(":")]
        n = int(round((b - a) / s)); return [round(a + i * s, 3) for i in range(n + 1)]
    return [float(x) for x in spec.split(",")]

ap = argparse.ArgumentParser(); ap.add_argument("clip"); ap.add_argument("prefix"); ap.add_argument("--scene", required=True); ap.add_argument("--fps", type=int, default=8)
a = ap.parse_args()
sc = load_scene(a.scene)
W, H = 848, 480
p = subprocess.run(["ffmpeg", "-v", "error", "-i", a.clip, "-vf", "fps=%d,scale=%d:%d" % (a.fps, W, H), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
F = np.frombuffer(p.stdout, np.uint8).reshape(-1, H, W, 3)
for name, c in sc["review_crops"].items():
    ims = []
    for t in times(c["times"]):
        fr = Image.fromarray(F[min(int(round(t * a.fps)), len(F) - 1)]); b = c["box"]
        im = fr.crop((int(b[0] * W), int(b[1] * H), int(b[2] * W), int(b[3] * H))); im = im.resize((c["w"], int(c["w"] * im.height / im.width)), Image.LANCZOS)
        d = ImageDraw.Draw(im); d.rectangle((0, 0, 34, 10), fill=0); d.text((1, 0), "%.2f" % t, fill=(255, 255, 0)); ims.append(im)
    cols = c["cols"]; h = ims[0].height; rows = (len(ims) + cols - 1) // cols
    S = Image.new("RGB", (c["w"] * cols, h * rows))
    for i, im in enumerate(ims): S.paste(im, ((i % cols) * c["w"], (i // cols) * h))
    S.save("%s-%s.png" % (a.prefix, name)); print("wrote %s-%s.png" % (a.prefix, name))
