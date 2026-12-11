#!/usr/bin/env python3
"""join_frame.py CLIP@SECONDS OUT.png --scene NAME [--scale S] [--seam-y 0.62] [--thr 28] [--target-scale T] [--fill IMG]
Pull a join/pin frame from the best take and scale-match its FIGURES to the target scale (frame-0 scale, LEO: 'keep their size steady
from the first frame'; ledger F20, F47, W44, G-19) before it is used as a pin. Locked camera only.
Steps: (1) measure figure scale with pin_fit's face-template NCC (or take --scale); (2) figure matte = |frame - background plate| above --thr
(plus where the plate has no support), closed, hole-filled, feathered; (3) rescale the matte layer by target/measured about the first
character's face, landing that face on the same place as in the start reference; (4) composite over the plate; (5) below --seam-y take the
start reference's lower bodies (frame-0 scale) with a feathered seam, as Tessera's G-build did (W30); (6) re-measure and print.
The output is a CANDIDATE PIN for review: final-production pins are Tessera's job, and Vesper scores the result. Without a plate
(scene.json bg_plate / bg_plate_support, built by plate_build.py) it refuses. No cv2/scipy needed."""
import argparse, os, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import grab, load_scene
from vtk.scale import gray, Target, face_scale
from tools.figure_scale import refs_for, measure
from tools.pin_fit import load_candidate, evaluate


def matte(frame, plate, support, thr):
    f = np.asarray(frame.filter(ImageFilter.GaussianBlur(1.5))).astype(int); p = np.asarray(plate.filter(ImageFilter.GaussianBlur(1.5))).astype(int)
    m = (np.abs(f - p).max(2) > thr)
    if support is not None: m |= (np.asarray(support.convert("L")) < 128)
    im = Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.MinFilter(7)).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    # hole fill: flood the background from the corners, anything not reached is inside
    pad = Image.new("L", (im.width + 2, im.height + 2), 0); pad.paste(im, (1, 1))
    ImageDraw.floodfill(pad, (0, 0), 128)
    a = np.asarray(pad)[1:-1, 1:-1]
    return Image.fromarray(((a != 128) * 255).astype(np.uint8))


def main():
    from vtk.gate import guard_cli
    guard_cli("join_frame", keep_scene=True)  # pipeline gate: Tessera only (G-51)
    ap = argparse.ArgumentParser(); ap.add_argument("cand"); ap.add_argument("out"); ap.add_argument("--scene", required=True)
    ap.add_argument("--scale", type=float); ap.add_argument("--seam-y", type=float, default=0.62); ap.add_argument("--thr", type=int, default=28)
    ap.add_argument("--target-scale", type=float, help="override scene pin_fit.target_scale (e.g. 1.15)")
    ap.add_argument("--row-fill", action="store_true", help="close matte gaps up to 48 px per row and column (no holes where the plate holds figure-like pixels; fixes face/forehead blocks when the source crown is cropped)")
    ap.add_argument("--fill", help="image at the TARGET scale used for the lower bodies below --seam-y and outside the plate support (default: scene start pin, frame-0 scale); --seam-y 1.0 disables the lower-body fill")
    a = ap.parse_args(); sc = load_scene(a.scene); d = sc["_dir"]; pf = sc.get("pin_fit", {})
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(d, p))
    if not sc.get("bg_plate"): raise SystemExit("scene.json has no bg_plate: build one with tools/plate_build.py (per-pixel mode over takes with the same locked camera)")
    plate = Image.open(P(sc["bg_plate"])).convert("RGB").resize((848, 480))
    support = Image.open(P(sc["bg_plate_support"])).resize((848, 480)) if sc.get("bg_plate_support") else None
    start = grab(P(sc["refs"]["start_pin"]), 0, (848, 480))
    if a.fill: start = grab(a.fill, 0, (848, 480))
    cand = load_candidate(a.cand)
    class A: ref = None; box = None
    refs = refs_for(sc, A); m = measure(refs, cand)
    s = a.scale
    if s is None:
        good = [x["scale"] for x in m.values() if x["ncc"] >= 0.75 and x["trust"] != "guess" and not x["rel_only"]]
        if not good: raise SystemExit("no character measured with trusted NCC; pass --scale after measuring by eye distance")
        s = float(np.mean(good))
    tgt = a.target_scale or pf.get("target_scale", 1.0); f = tgt / s
    print("measured %.3fx -> rescale %.3f" % (s, f))
    mt = matte(cand, plate, support, a.thr)
    if a.row_fill:
        mm_ = np.asarray(mt) > 127; rf = mm_.copy()
        for yy in range(mm_.shape[0]):   # close horizontal gaps up to 48 px only (a full row span pulled scaled sky bands in)
            xs = np.nonzero(mm_[yy])[0]
            for x0, x1 in zip(xs[:-1], xs[1:]):
                if 1 < x1 - x0 <= 48: rf[yy, x0:x1] = True
        for xx in range(mm_.shape[1]):   # and vertical gaps up to 48 px
            ys = np.nonzero(rf[:, xx])[0]
            for y0, y1 in zip(ys[:-1], ys[1:]):
                if 1 < y1 - y0 <= 48: rf[y0:y1, xx] = True
        mt = Image.fromarray((rf * 255).astype(np.uint8))
    # pivot: first measured character's face centre in the candidate, and the same face in the start reference
    ch = pf.get("pivot_char") or list(pf.get("headroom", {"x": 0}).keys())[0]
    ref = next(r for r in refs if r["char"] == ch and r.get("factor") == 1.0)
    T = Target(gray(cand)); mm = face_scale(ref["gray"], ref["box"], T)
    bw, bh = ref["box"][2] - ref["box"][0], ref["box"][3] - ref["box"][1]
    cx, cy = mm["x"] + bw * mm["scale"] / 2, mm["y"] + bh * mm["scale"] / 2
    rx, ry = (ref["box"][0] + ref["box"][2]) / 2, (ref["box"][1] + ref["box"][3]) / 2
    # scaled layer: new = (old - c) * f + r
    aff = (1 / f, 0, cx - rx / f, 0, 1 / f, cy - ry / f)
    fig = cand.transform(cand.size, Image.AFFINE, aff, Image.BICUBIC)
    al = mt.transform(cand.size, Image.AFFINE, aff, Image.BILINEAR).filter(ImageFilter.GaussianBlur(1.2))
    base = plate.copy()
    if support is not None:   # outside the plate's support use the start frame's own background
        base = Image.composite(plate, start, support.convert("L").point(lambda v: 255 if v >= 128 else 0))
    out = Image.composite(fig, base, al)
    sy = int(a.seam_y * 480); seam = Image.new("L", (848, 480), 0); ImageDraw.Draw(seam).rectangle((0, sy, 848, 480), fill=255); seam = seam.filter(ImageFilter.GaussianBlur(6))
    if a.seam_y < 1.0: out = Image.composite(start, out, seam)
    out.save(a.out)
    sheet = Image.new("RGB", (848 * 3, 480)); sheet.paste(cand, (0, 0)); sheet.paste(out, (848, 0)); sheet.paste(start, (1696, 0)); sheet.save(a.out.rsplit(".", 1)[0] + "_preview.png")
    r = evaluate(sc, refs, a.out, tgt, pf.get("tol", 0.08), pf.get("min_headroom_px", 24))
    print("after: %s | %s | headroom %s | %s" % (r["verdict"], "; ".join("%s %.2fx ncc %.2f" % (k, v[0], v[1]) for k, v in r["chars"].items()), r["headroom"], "; ".join(r["why"])))
    print("wrote", a.out, "(+ _preview.png: candidate | rescaled | start). CANDIDATE for Tessera/Vesper, not a final pin.")


if __name__ == "__main__":
    main()
