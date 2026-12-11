#!/usr/bin/env python3
"""edge_check.py INPUT [INPUT ...] --scene NAME [--step 0.25] [--edge top]
Frame-edge crop check: are figure pixels touching the frame edge where they must not (heads/crowns at the top edge)?
INPUT = a video (sampled every --step s) or an image (a pin / keyframe). Works on the first 'strip_rows' rows of the edge.
A figure pixel = rule from scene.json edge_watch.rule (min_r, r_minus_b_min): the sky there is blue-dominant and bright,
hair/coat are dark and not blue-dominant. Reported as the fraction of the watched x-range's columns covered (Vesper's
top-row hair fraction: 0.0 in the pins, 0.19-0.27 in roll H's H2 keyframes). Flags > thresholds.edge_fraction_warn (0.05).
Ledger: Vesper roll H checklist item 12; G-15."""
import argparse, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import Report, grab, probe, sample_times, load_scene, load_rules, is_video


def frac(img, xr, rows, rule, edge="top"):
    a = np.asarray(img).astype(int)
    h, w = a.shape[:2]
    if edge == "top": s = a[:rows]
    elif edge == "left": s = np.transpose(a[:, :rows], (1, 0, 2))
    elif edge == "right": s = np.transpose(a[:, -rows:], (1, 0, 2))
    else: raise SystemExit("edge must be top/left/right (bottom edge always carries bodies)")
    row = s.mean(0)
    n = row.shape[0]
    x0, x1 = int(xr[0] * n), int(xr[1] * n)
    r, b = row[x0:x1, 0], row[x0:x1, 2]
    fig = (r >= rule["min_r"]) & ((r - b) >= rule["r_minus_b_min"])
    return float(fig.mean())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("--scene", required=True)
    ap.add_argument("--step", type=float, default=0.25)
    a = ap.parse_args()
    sc = load_scene(a.scene); lim = load_rules()["thresholds"]["edge_fraction_warn"]
    ew = sc["edge_watch"]; rule = ew["rule"]; rows = ew.get("strip_rows", 2)
    rep = Report("edge_check [%s]" % a.scene)
    for path in a.inputs:
        name = os.path.basename(path)
        for edge, items in ew.items():
            if edge not in ("top", "left", "right"):
                continue
            for it in items:
                if is_video(path):
                    ts = sample_times(probe(path)["duration"], a.step)
                    vals = [(t, frac(grab(path, t, (848, 480)), it["x"], rows, rule, edge)) for t in ts]
                    bad = [(t, v) for t, v in vals if v > lim]
                    if bad:
                        t0, t1 = bad[0][0], bad[-1][0]
                        mx = max(v for _, v in bad)
                        rep.add("FAIL", "edge:%s:%s" % (edge, it["name"]), "%s: figure touches the %s edge in %d/%d samples, %.2f-%.2f s, max fraction %.2f (limit %.2f)" % (name, edge, len(bad), len(vals), t0, t1, mx, lim), "G-15, Vesper H")
                    else:
                        rep.add("PASS", "edge:%s:%s" % (edge, it["name"]), "%s: max fraction %.3f over %d samples" % (name, max(v for _, v in vals), len(vals)))
                else:
                    v = frac(grab(path, 0, (848, 480)), it["x"], rows, rule, edge)
                    rep.add("FAIL" if v > lim else "PASS", "edge:%s:%s" % (edge, it["name"]), "%s: fraction %.3f (limit %.2f)" % (name, v, lim), "G-15, Vesper H")
    rep.print(); sys.exit(rep.code())


if __name__ == "__main__":
    main()
