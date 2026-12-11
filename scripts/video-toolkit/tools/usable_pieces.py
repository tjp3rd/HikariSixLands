#!/usr/bin/env python3
"""usable_pieces.py - the Vesper -> Tessera handoff tool (pipeline step 2 -> 3, see scripts/video-toolkit/PLAYBOOK.md).

  validate MANIFEST            check a usable-pieces manifest (schema usable-pieces/1): fields, files, Vesper cards, in/out inside the clip,
                               16:9, 480p, frame grid, discard ranges not overlapping the kept range. Exit 1 on errors.
  extract  MANIFEST OUTDIR     validate, then write for Tessera:
                                 OUTDIR/segments/<id>.mkv           frame-exact lossless cut (FFV1 + FLAC) of every listed piece
                                 OUTDIR/stills/<id>/<id>-NNN-<kind>-s<source time>.png   candidate key stills (full resolution, from the cut)
                                 OUTDIR/sheets/<id>-sheet.png       numbered contact sheet of the candidates
                                 OUTDIR/candidates.json             every candidate: frame, source time, kind, motion (low = settled), sharp
                                 OUTDIR/FOR-TESSERA.txt             what is here and what to do next
                               Candidates = first, middle and last frame of each piece, scene-change peaks, and pose-change points
                               (mean difference to the previous chosen still above --pose-thresh). Candidates only: Tessera chooses
                               the start / mid / end still per beat and fixes them (pin_fit, join_frame, ...).
  validate-stills KEYSTILLS    check Tessera's key-stills manifest (schema key-stills/1) incl. that it points at a valid usable-pieces manifest.

Reading the sources never changes them. Nothing here generates, posts or spends. Stdlib + numpy + PIL + ffmpeg.
"""
import argparse, json, os, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk import pieces as P


def show(err, warn):
    for w in warn:
        print("  WARN  " + w)
    for e in err:
        print("  FAIL  " + e)
    print("  => " + ("FAIL (%d errors)" % len(err) if err else "PASS (%d warnings)" % len(warn)))


def cmd_validate(a):
    err, warn, d = P.validate_pieces(a.manifest)
    print("== usable-pieces manifest: " + a.manifest)
    if d:
        print("  scene=%s pieces=%d created_by=%s reading=%s" % (d.get("scene"), len(d.get("pieces", [])), d.get("created_by"), json.dumps(d.get("reading"))))
    show(err, warn)
    return 1 if err else 0


def cmd_stills(a):
    err, warn, d = P.validate_stills(a.manifest)
    print("== key-stills manifest: " + a.manifest)
    show(err, warn)
    return 1 if err else 0


def frame_png(seg, idx, out):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", seg, "-vf", "select=eq(n\\,%d)" % idx, "-frames:v", "1", "-vsync", "0", out], check=True)


def sheet(paths, labels, out, cols=4, tw=320):
    from PIL import Image, ImageDraw
    ims = [Image.open(p).convert("RGB") for p in paths]
    th = int(tw * ims[0].size[1] / ims[0].size[0]); rows = (len(ims) + cols - 1) // cols
    S = Image.new("RGB", (cols * tw, rows * (th + 14)), (20, 20, 20)); d = ImageDraw.Draw(S)
    for i, (im, lb) in enumerate(zip(ims, labels)):
        x, y = (i % cols) * tw, (i // cols) * (th + 14)
        S.paste(im.resize((tw, th)), (x, y + 14)); d.text((x + 3, y + 1), lb, fill=(255, 255, 160))
    S.save(out)


def cmd_extract(a):
    err, warn, d = P.validate_pieces(a.manifest)
    print("== extract: " + a.manifest)
    show(err, warn)
    if err:
        print("  Refusing to extract an invalid manifest. Vesper fixes it, then re-run.")
        return 1
    base = P.resolve(d.get("base_dir", P.BOT_ARMY), os.path.dirname(os.path.abspath(a.manifest)))
    for sub in ("segments", "stills", "sheets"):
        os.makedirs(os.path.join(a.outdir, sub), exist_ok=True)
    roi = [float(x) for x in a.roi.split(",")] if a.roi else None
    allc, lines = [], []
    for p in d["pieces"]:
        src = P.resolve(p["file"], base); m = P.probe(src); fps = m["fps"]
        f0 = int(round(p["in"] * fps)); f1 = int(round(p["out"] * fps))
        seg = os.path.join(a.outdir, "segments", "%s.mkv" % p["id"])
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vf", "select=between(n\\,%d\\,%d),setpts=N/(%s*TB)" % (f0, f1 - 1, fps),
                        "-af", "aselect=between(t\\,%.6f\\,%.6f),asetpts=N/SR/TB" % (f0 / fps, f1 / fps), "-c:v", "ffv1", "-c:a", "flac", seg], check=True)
        g = P.gray_frames(seg)
        cs = P.candidates(g, fps, a.pose_thresh, a.scene_thresh, a.min_gap, a.max_stills, roi)
        sd = os.path.join(a.outdir, "stills", p["id"]); os.makedirs(sd, exist_ok=True)
        paths, labels = [], []
        for k, c in enumerate(cs, 1):
            c["piece"] = p["id"]; c["source_file"] = p["file"]; c["source_time"] = round(p["in"] + c["frame"] / fps, 3)
            c["file"] = os.path.join(sd, "%s-%03d-%s-s%.3f.png" % (p["id"], k, c["kind"], c["source_time"]))
            frame_png(seg, c["frame"], c["file"]); paths.append(c["file"]); labels.append("%d %s s%.2f mo%.1f" % (k, c["kind"], c["source_time"], c["motion"]))
        sheet(paths, labels, os.path.join(a.outdir, "sheets", "%s-sheet.png" % p["id"]))
        allc += cs
        lines.append("%s  %s  %.3f-%.3f s (%d frames)  beat=%s  good for: %s  -> %d candidate stills" % (p["id"], p["file"], p["in"], p["out"], len(g), p["beat"], p["good_for"], len(cs)))
        print("  piece %s: %d frames, %d candidates" % (p["id"], len(g), len(cs)))
    json.dump({"schema": "key-still-candidates/1", "manifest": os.path.abspath(a.manifest), "scene": d["scene"], "candidates": allc}, open(os.path.join(a.outdir, "candidates.json"), "w"), indent=1)
    open(os.path.join(a.outdir, "FOR-TESSERA.txt"), "w").write(
        "Usable pieces for scene %s (selected by %s, manifest %s)\nReadings assumed: %s\n\n%s\n\nsegments/ = lossless cuts; stills/<id>/ = candidate key stills; sheets/ = numbered contact sheets; candidates.json = every candidate (low motion = settled pose).\n"
        "Your job (PLAYBOOK.md step 3): choose start / mid / end stills per beat from these (and fix them), write the key-stills manifest (schema key-stills/1), "
        "validate it with usable_pieces.py validate-stills, then rebuild the full video image-to-video, first and last frame per segment, with the gate: "
        "pipeline_gate.py rebuild --scene %s --actor tessera --claim\n" % (d["scene"], d["created_by"], os.path.abspath(a.manifest), json.dumps(d.get("reading")), "\n".join(lines), d["scene"]))
    print("  wrote %s (%d candidates)" % (a.outdir, len(allc)))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("validate"); s.add_argument("manifest"); s.set_defaults(f=cmd_validate)
    s = sp.add_parser("validate-stills"); s.add_argument("manifest"); s.set_defaults(f=cmd_stills)
    s = sp.add_parser("extract"); s.add_argument("manifest"); s.add_argument("outdir")
    s.add_argument("--pose-thresh", type=float, default=6.0, help="mean gray diff (0-255) to the last chosen still that makes a new pose-change candidate")
    s.add_argument("--scene-thresh", type=float, default=14.0, help="frame-to-frame diff that counts as a scene-change peak")
    s.add_argument("--min-gap", type=float, default=0.25, help="minimum seconds between pose-change candidates")
    s.add_argument("--max-stills", type=int, default=12, help="cap per piece (first/last/middle and scene changes are kept first)")
    s.add_argument("--roi", help="x0,y0,x1,y1 normalized region to measure change in (e.g. the figures), default whole frame")
    s.set_defaults(f=cmd_extract)
    a = ap.parse_args(); sys.exit(a.f(a))


if __name__ == "__main__":
    main()
