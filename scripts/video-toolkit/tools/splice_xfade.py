#!/usr/bin/env python3
"""splice_xfade.py A B OUT A_LAST_FRAME B_FIRST_FRAME [XF=3]
Keeps A frames 0..A_LAST_FRAME+XF-1 and B frames from B_FIRST_FRAME on, with an XF-frame video crossfade (and matching audio crossfade).
Use where A and B share a pinned frame (pixel diff < ~5) (ledger G-17, W4, W39). 24 fps. Afterwards prints the consecutive-frame diffs around the seam
(a spike > thresholds.seam_diff_warn is a visible jump; a scdet score on the first frame of a select range is only an artifact).
Order rule: only splice ranges Vesper's card passed (LEO's order rule). Needs ffmpeg."""
import os, subprocess, sys, io
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vtk.common import load_rules
import os as _o, sys as _s; _s.path.insert(0, _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__))))
from vtk.gate import guard_cli
guard_cli("splice_xfade")  # pipeline gate: Tessera only (G-51)
A, B, OUT, a_last, b_first = sys.argv[1:6]; xf = int(sys.argv[6]) if len(sys.argv) > 6 else load_rules()["thresholds"]["crossfade_frames"]
a_last = int(a_last); b_first = int(b_first); fps = 24
a_end = a_last + xf
off = (a_end - xf) / fps; d = xf / fps
fc = ("[0:v]trim=end_frame=%d,setpts=PTS-STARTPTS,fps=24,settb=AVTB[va];[1:v]trim=start_frame=%d,setpts=PTS-STARTPTS,fps=24,settb=AVTB[vb];" % (a_end, b_first) +
      "[va][vb]xfade=transition=fade:duration=%s:offset=%s,format=yuv420p[v];" % (d, off) +
      "[0:a]atrim=end=%s,asetpts=PTS-STARTPTS[aa];[1:a]atrim=start=%s,asetpts=PTS-STARTPTS[ab];[aa][ab]acrossfade=d=%s[a]" % (a_end / fps, b_first / fps, d))
subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", A, "-i", B, "-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "14", "-preset", "slow", "-r", "24", "-c:a", "aac", "-b:a", "256k", OUT], check=True)
print("wrote", OUT)
lo, hi = max(0, a_last - 4), a_last + xf + 4
p = subprocess.run(["ffmpeg", "-v", "error", "-i", OUT, "-vf", "select='between(n,%d,%d)',scale=424:240" % (lo, hi), "-vsync", "0", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True)
F = np.frombuffer(p.stdout, np.uint8).reshape(-1, 240, 424).astype(float)
ds = [float(np.abs(F[i + 1] - F[i]).mean()) for i in range(len(F) - 1)]
lim = load_rules()["thresholds"]["seam_diff_warn"]
print("consecutive-frame diffs around the seam (frames %d-%d): %s" % (lo, hi, " ".join("%.1f" % x for x in ds)))
print("SEAM WARN: jump above %.1f" % lim if max(ds) > lim else "seam ok (max %.1f <= %.1f)" % (max(ds), lim))
