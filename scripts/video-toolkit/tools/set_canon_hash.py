#!/usr/bin/env python3
"""set_canon_hash.py SCENE : record the sha256 of scenes/SCENE/canon.txt in scene.json (run after the owner gives or changes the canon)."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import scene_dir, sha256
d = scene_dir(sys.argv[1]); p = os.path.join(d, "scene.json")
sc = json.load(open(p)); sc["canon_sha256"] = sha256(os.path.join(d, sc.get("canon_file", "canon.txt")))
json.dump(sc, open(p, "w"), indent=1); print("canon_sha256 =", sc["canon_sha256"])
