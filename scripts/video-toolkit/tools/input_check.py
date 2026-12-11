#!/usr/bin/env python3
"""input_check.py ROLL.json
Checks a roll manifest BEFORE the roll is submitted (or a finished clip after). Manifest keys (all paths absolute or relative to the json):
  roll, scene, prompt, clip (optional), start_pin, end_pin, keyframes:[{t,path}], refs:[paths], resolution:"480p", aspect_ratio:"16:9"
Checks: 16:9 and 480p on the roll settings and every pin/keyframe/clip (G-16); end pin present (G-11, F18, F39); pin figure size + headroom via pin_fit (face-template NCC,
G-11, G-15, F20, F34, F47); keyframe times sane and ordered
(F45); beats that text alone failed on have a keyframe in their window (G-10); prompt file saved beside the clip and hashed (G-12)."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import Report, load_scene, load_rules, probe, grab, sha256
from tools.figure_scale import refs_for
from tools.pin_fit import evaluate


def main():
    mp = os.path.abspath(sys.argv[1]); d = os.path.dirname(mp)
    m = json.load(open(mp)); sc = load_scene(m["scene"]); rules = load_rules(); th = rules["thresholds"]
    P = lambda p: p if os.path.isabs(p) else os.path.normpath(os.path.join(d, p))
    rep = Report("input_check %s (%s)" % (m.get("roll", os.path.basename(mp)), m["scene"]))
    # settings
    if m.get("aspect_ratio") != "16:9": rep.add("FAIL", "settings", "aspect_ratio is %r: pass '16:9' explicitly (a source image's own ratio drifts rolls to 3:2)" % m.get("aspect_ratio"), "G-16")
    if m.get("resolution") != "480p": rep.add("FAIL", "settings", "resolution is %r: rolls are 480p (1080 only when LEO converts the finished product)" % m.get("resolution"), "G-16")
    if m.get("aspect_ratio") == "16:9" and m.get("resolution") == "480p": rep.add("PASS", "settings", "480p, 16:9")
    imgs = []
    if m.get("start_pin"): imgs.append(("start_pin", 0.0, P(m["start_pin"])))
    if m.get("end_pin"): imgs.append(("end_pin", sc.get("duration_s", 15.0), P(m["end_pin"])))
    for k in m.get("keyframes", []): imgs.append(("keyframe@%.3f" % k["t"], k["t"], P(k["path"])))
    if not m.get("end_pin"): rep.add("FAIL", "end-pin", "no end pin: no end anchor gave a push-in and near-kiss (roll B, H1)", "F18, F39, G-11")
    if not m.get("start_pin"): rep.add("FAIL", "start-pin", "no start pin", "G-11")
    for name, t, p in imgs:
        if not os.path.exists(p): rep.add("FAIL", "exists", "%s missing: %s" % (name, p)); continue
        pr = probe(p); asp = pr["w"] / max(1, pr["h"])
        if abs(asp / th["aspect"] - 1) > th["aspect_tol"]: rep.add("FAIL", "aspect", "%s is %dx%d (%.3f), not 16:9" % (name, pr["w"], pr["h"], asp), "G-16")
        if pr["h"] > th["still_max_height_warn"]: rep.add("WARN", "pin-size", "%s is %dx%d: larger than 480p. Token burn (LEO's rule); downscale pins to 848x480 unless the extra detail is needed (ask LEO)" % (name, pr["w"], pr["h"]), "G-16")
    clip = m.get("clip")
    if clip and os.path.exists(P(clip)):
        pr = probe(P(clip)); asp = pr["w"] / max(1, pr["h"])
        if abs(asp / th["aspect"] - 1) > th["aspect_tol"]: rep.add("FAIL", "clip-aspect", "clip is %dx%d (%.3f): NON-STANDARD aspect, not 16:9" % (pr["w"], pr["h"], asp), "G-16")
        elif pr["h"] != th["video_height"]: rep.add("WARN", "clip-height", "clip height %d, rolls are %dp" % (pr["h"], th["video_height"]), "G-16")
        else: rep.add("PASS", "clip-format", "%dx%d" % (pr["w"], pr["h"]))
    # keyframe order / sanity
    ks = [k["t"] for k in m.get("keyframes", [])]
    if ks != sorted(ks): rep.add("FAIL", "keyframes", "keyframe times not in order: %s" % ks)
    # text-fail beats need a keyframe
    for b in sc.get("text_fail_beats", []):
        lo, hi = b["window"]
        if not any(lo <= t <= hi for t in ks):
            rep.add("WARN", "text-only-beat", "'%s' (%.1f-%.1f s) has no keyframe in that window; text alone has failed repeatedly" % (b["name"], lo, hi), b["ledger"] + ", G-10")
    # prompt beside clip + hash
    if m.get("prompt"):
        pp = P(m["prompt"])
        if os.path.exists(pp): rep.add("INFO", "prompt", "%s sha256 %s" % (os.path.basename(pp), sha256(pp)[:16]), "G-12")
        else: rep.add("FAIL", "prompt", "prompt file missing: save it before submitting", "G-12")
    # figure size + headroom of every pin/keyframe (pin_fit: face-template NCC, ledger W43/F47)
    pf = sc.get("pin_fit", {})
    if imgs:
        class A: ref = None; box = None
        refs = refs_for(sc, A)
        for name, t, p in imgs:
            if not os.path.exists(p) or name == "start_pin": continue
            r = evaluate(sc, refs, p, pf.get("target_scale", 1.0), pf.get("tol", 0.08), pf.get("min_headroom_px", 24))
            ch = "; ".join("%s %.2fx (ncc %.2f %s)" % (k, v[0], v[1], v[2]) for k, v in r["chars"].items())
            lvl = {"OK": "PASS", "UNVERIFIED": "WARN", "RESCALE": "FAIL", "REJECT": "FAIL"}[r["verdict"]]
            rep.add(lvl, "pin-fit", "%s: %s | headroom %s px | %s%s" % (name, r["verdict"], r["headroom"], ch, (" -> " + "; ".join(r["why"])) if r["why"] else ""), "F20, F34, F47, G-11, G-15")
    rep.print(); sys.exit(rep.code())


if __name__ == "__main__":
    main()
