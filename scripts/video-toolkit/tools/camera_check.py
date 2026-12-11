#!/usr/bin/env python3
"""camera_check.py CLIP --scene NAME [--step 1.0] [--ref IMAGE_OR_CLIP]
Is the camera locked? Uses only BACKGROUND landmarks (scene.json camera_landmarks: normalized boxes on things that never move, e.g.
the moon, a railing), never the figures (a figure leaning or growing is not camera motion: ledger W22, F21).
For each landmark and each sample time it reports
  * best-shift: the (dx,dy) within +-6 px at 848x480 that best aligns the crop with the same crop of the reference frame, and the
    residual mean abs diff at that shift. A real lock aligns within ~3-4 px (Vesper roll H);
  * raw: the unaligned mean abs diff, printed only for information: it reads 9-16 for a LOCKED camera when the sky swirl animates
    (Vesper roll H), so it is NOT a pass/fail test;
  * size: the bright-blob area of the landmark relative to the reference (zoom/push-in shows as a size change; locked is within +-5%).
size needs "size_bright" (an absolute luminance, e.g. 150 for the moon: Vesper's moon area 13.4-14.0k px) on that landmark; other landmarks use shift only.
Fails when best-shift > thresholds.camera_best_shift_px (6) or the size ratio leaves 0.93-1.07. Ledger: G-13, W22, Vesper roll H."""
import argparse, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import Report, grab, probe, sample_times, load_scene, load_rules

S = 6


def crop(img, b):
    a = np.asarray(img.convert("L")).astype(np.float32); H, W = a.shape
    return a, (int(b[0] * W), int(b[1] * H), int(b[2] * W), int(b[3] * H))


def best_shift(ref, cur, box):
    x0, y0, x1, y1 = box
    x0, y0 = max(x0, S), max(y0, S); x1, y1 = min(x1, ref.shape[1] - S), min(y1, ref.shape[0] - S)
    r = ref[y0:y1, x0:x1]; best = (1e9, 0, 0)
    for dy in range(-S, S + 1):
        for dx in range(-S, S + 1):
            d = float(np.abs(cur[y0 + dy:y1 + dy, x0 + dx:x1 + dx] - r).mean())
            if d < best[0]: best = (d, dx, dy)
    return best


def area(a, box, thr):
    x0, y0, x1, y1 = box
    return int((a[y0:y1, x0:x1] > thr).sum())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("clip"); ap.add_argument("--scene", required=True)
    ap.add_argument("--step", type=float, default=1.0); ap.add_argument("--ref")
    a = ap.parse_args()
    sc = load_scene(a.scene); th = load_rules()["thresholds"]
    ref_src = a.ref or a.clip
    ref_img = grab(ref_src, 0, (848, 480))
    ref, _ = crop(ref_img, (0, 0, 1, 1))
    ts = sample_times(probe(a.clip)["duration"], a.step)
    rep = Report("camera_check %s [%s]" % (os.path.basename(a.clip), a.scene))
    print("t(s)  " + "  ".join("%-30s" % n for n in sc["camera_landmarks"]))
    worst = {n: [0, 1.0] for n in sc["camera_landmarks"]}
    for t in ts:
        cur_img = grab(a.clip, t, (848, 480)); cur, _ = crop(cur_img, (0, 0, 1, 1))
        cells = []
        for n, lm in sc["camera_landmarks"].items():
            b = lm["box"] if isinstance(lm, dict) else lm
            _, box = crop(ref_img, b)
            res, dx, dy = best_shift(ref, cur, box)
            raw = float(np.abs(cur[box[1]:box[3], box[0]:box[2]] - ref[box[1]:box[3], box[0]:box[2]]).mean())
            thr = lm.get("size_bright") if isinstance(lm, dict) else None
            ratio = (area(cur, box, thr) / max(1, area(ref, box, thr))) if thr else 1.0
            cells.append("%-30s" % ("shift(%+d,%+d) res%.1f raw%.1f%s" % (dx, dy, res, raw, (" A%.2f" % ratio) if thr else "")))
            worst[n][0] = max(worst[n][0], max(abs(dx), abs(dy)))
            if abs(ratio - 1) > abs(worst[n][1] - 1): worst[n][1] = ratio
        print("%-5.1f %s" % (t, "  ".join(cells)))
    for n, (sh, ra) in worst.items():
        bad = sh > th["camera_best_shift_px"] or abs(ra - 1) > 0.07
        rep.add("FAIL" if bad else "PASS", "camera:" + n, "max best-shift %d px (limit %d), size ratio worst %.2f (locked: 0.93-1.07). raw diff is printed above for information only" % (sh, th["camera_best_shift_px"], ra), "G-13, W22")
    rep.print(); sys.exit(rep.code())


if __name__ == "__main__":
    main()
