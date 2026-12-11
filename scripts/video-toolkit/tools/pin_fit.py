#!/usr/bin/env python3
"""pin_fit.py CANDIDATE [CANDIDATE ...] --scene NAME [--target-scale 1.0] [--tol 0.08] [--min-headroom 24]
Gate BEFORE a frame is used as a pin or keyframe (ledger F47, W43, F20, F34, G-11, G-15): measure each candidate's
  * figure size per character (face/head template NCC against the scene's scale_refs, so 1.00 = the scale the references are at),
  * headroom: pixels (at 848x480) between the top edge and the top of the head (scene pin_fit.headroom x-ranges), because a pin with the
    crown on the edge makes the model crop it (roll H, F15 keyframes),
and compares them with the target. CANDIDATE is an image, or CLIP@SECONDS (e.g. take.mp4@7.0).
Verdict per candidate:
  OK       every character measured (trusted NCC >= 0.75) within target +- tol, and headroom >= min.
  RESCALE  trusted but off target: prints the figure-only rescale factor (target/measured) for join_frame.py.
  REJECT   headroom below the minimum (crown on or near the edge).
  UNVERIFIED  a character could not be measured with trusted NCC (pose differs from every reference): measure it by eye distance and,
              if good, add the frame as a new scale_ref with its scale_vs_frame0, or do not use it as a pin.
Exit 1 if any candidate is REJECT or RESCALE (UNVERIFIED exits 0 but is printed loudly: a pin must be verified before spend)."""
import argparse, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import grab, load_scene, load_rules
from vtk.scale import gray, head_top
from tools.figure_scale import refs_for, measure


def load_candidate(s):
    if "@" in s and not os.path.exists(s):
        p, t = s.rsplit("@", 1); return grab(p, float(t), (848, 480))
    return grab(s, 0.0, (848, 480))


def evaluate(scene, refs, cand, tgt, tol, minhead):
    img = load_candidate(cand); m = measure(refs, img); pf = scene.get("pin_fit", {}); res = {"cand": cand, "chars": {}, "verdict": "OK", "why": []}
    for c, x in m.items():
        good = x["ncc"] >= 0.75 and x["trust"] != "guess" and not x["rel_only"]
        res["chars"][c] = (x["scale"], x["ncc"], x["trust"], x["ref"], good)
        if not good:
            res["why"].append("%s not measurable (best NCC %.2f via %s%s)" % (c, x["ncc"], x["ref"], ", REL ref" if x["rel_only"] else "")); res["verdict"] = "UNVERIFIED" if res["verdict"] == "OK" else res["verdict"]
        elif abs(x["scale"] - tgt) > tol:
            res["why"].append("%s is %.2fx (target %.2fx +-%.2f): rescale by %.3f" % (c, x["scale"], tgt, tol, tgt / x["scale"])); res["verdict"] = "RESCALE"
    rule = scene["edge_watch"]["rule"]; res["headroom"] = {}
    for c, xr in pf.get("headroom", {}).items():
        y = head_top(img, xr, rule); res["headroom"][c] = y
        if y is None or y < minhead:
            res["why"].append("%s headroom %s px < %d px (crown on/near the top edge)" % (c, "none found" if y is None else y, minhead)); res["verdict"] = "REJECT"
    return res


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("cands", nargs="+"); ap.add_argument("--scene", required=True)
    ap.add_argument("--target-scale", type=float); ap.add_argument("--tol", type=float); ap.add_argument("--min-headroom", type=int)
    a = ap.parse_args(); sc = load_scene(a.scene); pf = sc.get("pin_fit", {})
    tgt = a.target_scale or pf.get("target_scale", 1.0); tol = a.tol or pf.get("tol", 0.08); mh = a.min_headroom or pf.get("min_headroom_px", 24)
    class A: ref = None; box = None
    refs = refs_for(sc, A)
    print("target %.2fx +-%.2f, min headroom %d px (848x480)" % (tgt, tol, mh)); bad = False
    for c in a.cands:
        r = evaluate(sc, refs, c, tgt, tol, mh)
        ch = "; ".join("%s %.2fx ncc %.2f %s" % (k, v[0], v[1], v[2]) for k, v in r["chars"].items())
        hd = ", ".join("%s %s px" % (k, "?" if v is None else v) for k, v in r["headroom"].items())
        print("%-11s %s | %s | headroom: %s%s" % (r["verdict"], os.path.basename(c.split("@")[0]) + ("@" + c.split("@")[1] if "@" in c and not os.path.exists(c) else ""), ch, hd, ("\n            -> " + "; ".join(r["why"])) if r["why"] else ""))
        bad = bad or r["verdict"] in ("REJECT", "RESCALE")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
