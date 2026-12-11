#!/usr/bin/env python3
"""prop_contact.py CLIP --scene NAME [--from 0.5] [--to 6.0] [--baseline-t T | --pctl 35] [--fps 12] [--sheet OUT.png]
RULE (ledger F46, LEO): a held or moving prop must never touch a character - any contact is a deal breaker, no duration allowance;
that includes crossing the OTHER character's face. This tool only GENERATES CANDIDATES: it can't certify a clean pass.
For each protected zone (scene.json prop_contact.zones, normalized boxes) it measures the fraction of prop-coloured pixels
(prop_rgb_max: every channel <= value) per frame at --fps and compares with the same zone at --baseline-t (a frame where the prop is
known to be elsewhere). Samples above baseline + 0.03 of the zone area are listed as ranges and a 12 fps crop sheet of those
ranges is written for a human/Vesper to look at.
Limits (so nobody over-trusts it): a dark prop over dark clothing (her black sleeves/shoulders) is invisible to a colour test, so shoulder
contact is NOT detected; hair that is nearly black can hide a pass. Vesper's 12 fps prop crops stay the authority."""
import argparse, os, subprocess, sys
import numpy as np
from PIL import Image, ImageDraw
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import Report, load_scene, probe


def frames(clip, t0, t1, fps):
    p = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t0), "-t", str(t1 - t0), "-i", clip, "-vf", "fps=%d,scale=848:480" % fps, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    return np.frombuffer(p.stdout, np.uint8).reshape(-1, 480, 848, 3)


def ranges(ts, flags, gap):
    out = []; cur = None
    for t, f in zip(ts, flags):
        if f:
            if cur and t - cur[1] <= gap: cur[1] = t
            else:
                cur = [t, t]; out.append(cur)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("clip"); ap.add_argument("--scene", required=True)
    ap.add_argument("--from", dest="t0", type=float); ap.add_argument("--to", dest="t1", type=float)
    ap.add_argument("--baseline-t", type=float); ap.add_argument("--pctl", type=float, default=35.0); ap.add_argument("--fps", type=int); ap.add_argument("--sheet")
    ap.add_argument("--delta", type=float, default=0.03)
    a = ap.parse_args()
    pc = load_scene(a.scene)["prop_contact"]
    fps = a.fps or pc.get("fps", 12); t0 = a.t0 if a.t0 is not None else pc.get("t0", 0.0); t1 = a.t1 if a.t1 is not None else pc.get("t1", 6.0)
    bt = a.baseline_t
    F = frames(a.clip, t0, t1, fps); n = len(F); ts = [t0 + i / fps for i in range(n)]
    B = frames(a.clip, bt, min(bt + 0.2, probe(a.clip)["duration"]), fps)[0] if bt is not None else None
    mx = np.array(pc["prop_rgb_max"])
    rep = Report("prop_contact %s [%s] %.1f-%.1f s @%d fps (candidates only)" % (os.path.basename(a.clip), a.scene, t0, t1, fps))
    allr = []
    for zn, b in pc["zones"].items():
        x0, y0, x1, y1 = int(b[0] * 848), int(b[1] * 480), int(b[2] * 848), int(b[3] * 480)
        dark = lambda im: float(((im[y0:y1, x0:x1] <= mx).all(-1)).mean())
        vals = [dark(f) for f in F]
        base = dark(B) if B is not None else float(np.percentile(vals, a.pctl))   # default: the zone own 35th-percentile level (the prop is in a zone for a minority of frames)
        flags = [v > base + a.delta for v in vals]
        rg = ranges(ts, flags, 1.5 / fps)
        if rg:
            rep.add("WARN", "contact-candidate:" + zn, "prop-coloured pixels above baseline (%.3f) in %s: %s. Look at them at 12 fps; ANY touch of this character fails (F46)" % (base, zn, ", ".join("%.2f-%.2f s" % (s, e + 1.0 / fps) for s, e in rg)), "F46, G-20")
            allr += [(zn, s, e) for s, e in rg]
        else:
            rep.add("INFO", "contact-candidate:" + zn, "no sample above baseline %.3f + %.2f. That is NOT proof of no contact (dark-on-dark is invisible to this test)" % (base, a.delta), "F46")
    if a.sheet and allr:
        picks = sorted(set(round(s * fps) for _, s, e in allr for s in np.arange(s, e + 0.01, 1.0 / fps)))[:40]
        tiles = []
        for k in picks:
            i = int(round((k / fps - t0) * fps))
            if 0 <= i < n:
                im = Image.fromarray(F[i]).resize((212, 120)); ImageDraw.Draw(im).text((2, 2), "%.2f" % (t0 + i / fps), fill=(255, 255, 0)); tiles.append(im)
        if tiles:
            cols = 6; rows = (len(tiles) + cols - 1) // cols; S = Image.new("RGB", (212 * cols, 120 * rows))
            for j, im in enumerate(tiles): S.paste(im, ((j % cols) * 212, (j // cols) * 120))
            S.save(a.sheet); print("sheet", a.sheet)
    rep.print(); sys.exit(rep.code())


if __name__ == "__main__":
    main()
