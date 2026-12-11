#!/usr/bin/env python3
"""selftest_pipeline_gate.py : proves the pipeline gate and the usable-pieces tool on a synthetic scene (temp folder scenes/_selftest-gate, removed at the end).
Run after any change to vtk/gate.py, vtk/pieces.py, tools/pipeline_gate.py, tools/usable_pieces.py or a gated tool. Exit 0 = all expectations held."""
import json, os, shutil, subprocess, sys, tempfile
TK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable; GATE = [PY, TK + "/tools/pipeline_gate.py"]; SC = "_selftest-gate"
SD = TK + "/scenes/" + SC; tmp = tempfile.mkdtemp(prefix="gate-selftest-"); bad = 0


def run(cmd, expect, label):
    global bad
    p = subprocess.run(cmd, capture_output=True, text=True)
    ok = p.returncode == expect
    bad += not ok
    first = (p.stderr.strip().splitlines() or p.stdout.strip().splitlines() or [""])
    print("%-4s %-62s exit %d (want %d)  %s" % ("ok" if ok else "FAIL", label, p.returncode, expect, (first[1] if len(first) > 1 and p.returncode == 3 else first[-1])[:90]))
    return p


def G(*a, expect=0, label=""):
    return run(GATE + list(a) + ["--scene", SC], expect, label or " ".join(a))


try:
    os.makedirs(SD, exist_ok=True)
    clip = tmp + "/take.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=854x480:rate=24:duration=3", "-pix_fmt", "yuv420p", clip], check=True)
    png = tmp + "/pin.png"; subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", clip, "-frames:v", "1", png], check=True)
    card = tmp + "/card.md"; open(card, "w").write("Vesper card (synthetic)\n")
    man = tmp + "/pieces.json"
    good = {"schema": "usable-pieces/1", "scene": SC, "created": "2026-12-11", "created_by": "Vesper", "base_dir": tmp, "reading": {},
            "pieces": [{"id": "P01", "file": "take.mp4", "in": 0.0, "out": 2.0, "beat": "test", "good_for": "synthetic", "reason": "selftest", "vesper_card": "card.md",
                        "discard": [{"in": 2.0, "out": 3.0, "why": "synthetic cut"}]}]}
    json.dump(good, open(man, "w"))
    G("status", label="status before init (no state)", expect=3)
    G("init", label="init")
    G("rebuild", "--actor", "tessera", expect=3, label="rebuild before select/manifest is refused")
    G("deliver", "--actor", "tsuzuri", expect=3, label="deliver before rebuild is refused")
    G("select", "--actor", "vesper", expect=3, label="select before roll complete is refused")
    G("roll", "--actor", "selene", "--add-roll", clip, label="roll as Selene")
    G("roll", "--actor", "vesper", expect=3, label="roll as Vesper is refused (wrong owner)")
    G("roll", "--actor", "selene", "--complete", label="roll complete")
    G("select", "--actor", "selene", expect=3, label="select as Selene is refused")
    G("rebuild", "--actor", "tessera", "--claim", expect=3, label="rebuild without a usable-pieces manifest is refused")
    bad_m = dict(good, created_by="Selene"); json.dump(bad_m, open(tmp + "/bad.json", "w"))
    G("select", "--actor", "vesper", "--manifest", tmp + "/bad.json", "--complete", expect=3, label="manifest not created by Vesper is refused")
    run([PY, TK + "/tools/usable_pieces.py", "validate", man], 0, "usable_pieces validate (good manifest)")
    G("select", "--actor", "vesper", "--manifest", man, "--complete", label="select complete with a valid manifest")
    for tool, args in (("seam_blend", [png, tmp + "/o.png", "10", "20"]), ("box_composite", [png, png, tmp + "/o.png", "0", "0", "100", "100"])):
        run([PY, TK + "/tools/%s.py" % tool] + args + ["--scene", SC], 3, tool + " without actor is refused")
        run([PY, TK + "/tools/%s.py" % tool] + args + ["--scene", SC, "--actor", "selene"], 3, tool + " as Selene is refused")
    run([PY, TK + "/tools/seam_blend.py", png, tmp + "/o.png", "10", "20", "--scene", SC, "--actor", "tessera"], 0, "seam_blend as Tessera (stage rebuild open)")
    G("rebuild", "--actor", "tessera", "--claim", label="Tessera claims the rebuild")
    run([PY, TK + "/tools/seam_blend.py", png, tmp + "/o2.png", "10", "20", "--scene", SC], 0, "claim lets Tessera's tools run without --actor")
    run([PY, TK + "/tools/seam_blend.py", png, tmp + "/o3.png", "10", "20", "--scene", SC, "--actor", "selene"], 3, "explicit --actor selene is refused even with a claim")
    run([PY, TK + "/tools/usable_pieces.py", "extract", man, tmp + "/out"], 0, "usable_pieces extract")
    for f in ("segments/P01.mkv", "candidates.json", "FOR-TESSERA.txt", "sheets/P01-sheet.png"):
        ok = os.path.isfile(tmp + "/out/" + f); bad += not ok; print("%-4s extract wrote %s" % ("ok" if ok else "FAIL", f))
    c = json.load(open(tmp + "/out/candidates.json"))["candidates"]
    kinds = {x["kind"] for x in c}; ok = {"first", "middle", "last"} <= kinds; bad += not ok
    print("%-4s candidates include first/middle/last (%d candidates: %s)" % ("ok" if ok else "FAIL", len(c), sorted(kinds)))
    json.dump(dict(good, reading={"edited": True}), open(man, "w"))
    G("rebuild", "--actor", "tessera", expect=3, label="manifest edited after Vesper signed off is refused")
    G("deliver", "--actor", "tsuzuri", expect=3, label="deliver without rebuild / LEO pick / lore is refused")
    G("rebuild", "--actor", "selene", "--record", "video=x", expect=3, label="Selene cannot record rebuild facts")
    run(GATE + ["audit", "--scene", SC], 0, "audit: every successful build call was by its owner")
finally:
    shutil.rmtree(SD, ignore_errors=True); shutil.rmtree(tmp, ignore_errors=True)
print("SELFTEST %s" % ("FAILED (%d)" % bad if bad else "PASSED"))
sys.exit(1 if bad else 0)
