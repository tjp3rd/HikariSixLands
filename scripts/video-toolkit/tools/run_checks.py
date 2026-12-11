#!/usr/bin/env python3
"""run_checks.py --scene NAME [--prompt P.txt] [--roll ROLL.json] [--clip CLIP.mp4] [--quick] [--out report.txt]
Runs every automatic check that applies and prints one summary. Before a roll: --prompt and --roll (prompt_lint + input_check incl. pin_fit).
After a roll: --clip (edge_check, camera_check, figure_scale, prop_contact, motion_energy). These checks only STEER the next roll and mark
candidates; they never pick keepers (Vesper scores every roll first: LEO) and never replace Vesper's frame review (see 'manual_checks' in scene.json)."""
import argparse, json, os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
from vtk.common import load_scene
ap = argparse.ArgumentParser(); ap.add_argument("--scene", required=True); ap.add_argument("--prompt"); ap.add_argument("--roll"); ap.add_argument("--clip"); ap.add_argument("--out")
a = ap.parse_args(); sc = load_scene(a.scene); jobs = []
py = sys.executable
if a.prompt: jobs.append(("prompt_lint", [py, HERE + "/prompt_lint.py", a.prompt, "--scene", a.scene]))
if a.roll: jobs.append(("input_check", [py, HERE + "/input_check.py", a.roll]))
if a.clip:
    jobs += [("edge_check", [py, HERE + "/edge_check.py", a.clip, "--scene", a.scene, "--step", "0.5"]),
             ("camera_check", [py, HERE + "/camera_check.py", a.clip, "--scene", a.scene, "--step", "2"]),
             ("figure_scale", [py, HERE + "/figure_scale.py", a.clip, "--scene", a.scene, "--step", "1"]),
             ("prop_contact", [py, HERE + "/prop_contact.py", a.clip, "--scene", a.scene]),
             ("motion_energy", [py, HERE + "/motion_energy.py", a.clip, "--scene", a.scene])]
out = []; summary = []
for name, cmd in jobs:
    p = subprocess.run(cmd, capture_output=True, text=True); out.append("#### %s (exit %d)\n%s%s" % (name, p.returncode, p.stdout, p.stderr))
    last = [l for l in p.stdout.splitlines() if l.strip().startswith("=>")]
    summary.append("%-14s exit %d %s" % (name, p.returncode, last[-1].strip() if last else ""))
txt = "\n".join(out) + "\n#### SUMMARY\n" + "\n".join(summary) + "\nMANUAL (Vesper / human), from scene.json:\n" + "\n".join(" - " + m for m in sc.get("manual_checks", [])) + "\n"
print(txt)
if a.out: open(a.out, "w").write(txt)
sys.exit(1 if any(" exit 1" in s for s in summary) else 0)
