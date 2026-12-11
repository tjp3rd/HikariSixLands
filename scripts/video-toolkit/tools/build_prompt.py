#!/usr/bin/env python3
"""build_prompt.py BODY.txt OUT_PROMPT.txt --scene NAME
Writes OUT = scene canon (verbatim) + blank line + BODY, then runs prompt_lint on it. Refuses to write when lint BLOCKs/FAILs
(the file is written to OUT.rejected instead so you can read it). Scene facts come only from scenes/NAME/."""
import argparse, os, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import load_scene, read_text
ap = argparse.ArgumentParser(); ap.add_argument("body"); ap.add_argument("out"); ap.add_argument("--scene", required=True)
a = ap.parse_args()
sc = load_scene(a.scene)
full = read_text(sc["canon_file"]).strip() + "\n\n" + read_text(a.body).strip() + "\n"
tmp = a.out + ".candidate"
open(tmp, "w").write(full)
p = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompt_lint.py"), tmp, "--scene", a.scene])
if p.returncode:
    os.replace(tmp, a.out + ".rejected"); print("NOT WRITTEN; see", a.out + ".rejected"); sys.exit(1)
os.replace(tmp, a.out); print("OK ->", a.out)
