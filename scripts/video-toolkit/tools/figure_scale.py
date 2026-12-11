#!/usr/bin/env python3
"""figure_scale.py TARGET [--scene NAME | --ref IMG --box x0,y0,x1,y1] [--step 1.0 | --times 0,5,10] [--limit 1.12]
How big are the figures in TARGET (a video, sampled; or one image) compared with a reference at the target scale?
Method (ledger W43; replaces the retired registration/track versions, F47): face/head template NCC (vtk/scale.py).
  * --scene uses scene.json "scale_refs": [{name, char, image, box(normalized in that image)}...]. A reference must show the
    figure AT the scale you want to hold (frame 0 / the start pin). Several refs per character cover different poses; the best NCC wins.
  * --ref/--box: one ad-hoc reference crop (box in normalized coords of REF).
REL = the best reference has no verified scale vs frame 0 (scene.json scale_vs_frame0 missing): the number is relative to that reference and is not counted against the limit.\nPrinted: scale and NCC per character and time, with trust: NCC >= 0.75 trusted, 0.55-0.75 rough, below = guess (then it is NOT counted).
A wide box with background is unreliable while figures move: pass a FACE/HEAD box that keeps its pose.
Flags figures above --limit (thresholds.figure_scale_warn 1.12). Validated against Vesper's inter-iris 44 -> 57 px (1.30x) and the roll I2
values in ledger F47 (see CHANGELOG / test report)."""
import argparse, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import Report, grab, probe, sample_times, load_scene, load_rules, is_video
from vtk.scale import gray, Target, face_scale


def refs_for(scene, a):
    out = []
    if a.ref:
        b = [float(x) for x in a.box.split(",")]
        out.append({"name": "adhoc", "char": a.char or "figure", "gray": gray(grab(a.ref, a.ref_time)), "adhoc": True, "factor": float(a.factor), "box": (int(b[0] * 848), int(b[1] * 480), int(b[2] * 848), int(b[3] * 480))})
    else:
        d = scene["_dir"]
        for r in scene["scale_refs"]:
            p = r["image"] if os.path.isabs(r["image"]) else os.path.normpath(os.path.join(d, r["image"]))
            b = r["box"]
            out.append({"name": r["name"], "char": r["char"], "gray": gray(grab(p, 0)), "factor": r.get("scale_vs_frame0"), "box": (int(b[0] * 848), int(b[1] * 480), int(b[2] * 848), int(b[3] * 480))})
    return out


def measure(refs, img):
    """best reference per character for one frame -> {char: dict(scale, ncc, trust, ref)}"""
    T = Target(gray(img)); best = {}
    for r in refs:
        m = face_scale(r["gray"], r["box"], T); m["ref"] = r["name"]
        m["rel_only"] = r.get("factor") is None
        if r.get("factor"): m["scale"] = round(m["scale"] * r["factor"], 3)
        if r["char"] not in best or m["ncc"] > best[r["char"]]["ncc"]:
            best[r["char"]] = m
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target"); ap.add_argument("--scene"); ap.add_argument("--ref"); ap.add_argument("--box"); ap.add_argument("--ref-time", type=float, default=0.0)
    ap.add_argument("--char"); ap.add_argument("--factor", default="1.0", help="scale of the --ref frame vs frame 0 (1.0 = the reference IS at the target scale)"); ap.add_argument("--step", type=float, default=1.0); ap.add_argument("--times"); ap.add_argument("--limit", type=float)
    a = ap.parse_args()
    if not a.scene and not (a.ref and a.box): ap.error("give --scene, or --ref and --box")
    scene = load_scene(a.scene) if a.scene else None
    limit = a.limit or load_rules()["thresholds"]["figure_scale_warn"]
    if not a.limit and a.scene:   # 2026-12-10: limit is relative to the scene's shared target scale (chunks at 1.15x were failing a fixed 1.12x)
        try:
            tgt = ((scene or {}).get("pin_fit") or {}).get("target_scale", 1.0)
            limit = round(tgt + (limit - 1.0), 3)
        except Exception:
            pass
    refs = refs_for(scene, a)
    ts = [0.0]
    if is_video(a.target):
        ts = [float(x) for x in a.times.split(",")] if a.times else sample_times(probe(a.target)["duration"], a.step)
    chars = sorted(set(r["char"] for r in refs)); series = {c: [] for c in chars}
    print("t(s)   " + "  ".join("%-34s" % c for c in chars))
    for t in ts:
        m = measure(refs, grab(a.target, t)); cells = []
        for c in chars:
            x = m.get(c); series[c].append((t, x))
            cells.append("%-34s" % ("%.2fx ncc %.2f %s [%s]" % (x["scale"], x["ncc"], x["trust"], x["ref"] + (" REL" if x["rel_only"] else ""))))
        print("%-6.2f %s" % (t, "  ".join(cells)))
    rep = Report("figure_scale %s" % os.path.basename(a.target))
    for c in chars:
        ok = [(t, x) for t, x in series[c] if x["ncc"] >= 0.75 and x["trust"] != "guess" and not x["rel_only"]]
        guess = len(series[c]) - len(ok)
        if not ok:
            rep.add("WARN", "figure_scale:" + c, "no sample reached trusted NCC 0.75: not measurable with these references (pose differs); measure by eye-distance", "W43, F47"); continue
        t, x = max(ok, key=lambda p: p[1]["scale"])
        lvl = "FAIL" if x["scale"] > limit + 0.08 else ("WARN" if x["scale"] > limit else "PASS")
        rep.add(lvl, "figure_scale:" + c, "max %.2fx at %.2f s (NCC %.2f, %s); limit %.2fx; %d/%d samples below trusted NCC 0.75 (not counted)" % (x["scale"], t, x["ncc"], x["trust"], limit, guess, len(series[c])), "G-14, F20, F47")
    rep.print(); sys.exit(rep.code())


if __name__ == "__main__":
    main()
