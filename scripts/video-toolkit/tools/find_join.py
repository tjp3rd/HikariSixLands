#!/usr/bin/env python3
"""find_join.py - find the lowest-difference frame pair between two EXISTING takes (for cut/crossfade seams).
Lesson G-44/G-45 (2026-12-11 assembly): seams between different takes are only clean where the poses match;
search a window in each take and put the best pair in the middle of the crossfade.
Usage: python3 find_join.py A.mp4 a0 a1 B.mp4 b0 b1 [--box x0,y0,x1,y1] [--top 5]
  a0/a1, b0/b1 = seconds. Prints full-frame and box mean-abs diff (on 4x-downscaled RGB) for the best pairs.
Reading (480p, this toolkit's calibration): <=5.5 clean with a 3-frame crossfade; 5.5-8 use 6+ frames;
10-15 visible pose change, long dissolve only; >15 pose pop, pick another pair or another take.
"""
import argparse, subprocess, numpy as np
def grab(path, t0, t1, fps=24):
    w,h = [int(x) for x in subprocess.run(["ffprobe","-v","error","-select_streams","v:0","-show_entries","stream=width,height","-of","csv=p=0",path],capture_output=True,text=True).stdout.strip().split(",")]
    raw = subprocess.run(["ffmpeg","-v","error","-ss","%.3f"%max(0,t0-0.001),"-t","%.3f"%(t1-t0+0.05),"-i",path,"-f","rawvideo","-pix_fmt","rgb24","-"],capture_output=True).stdout
    a = np.frombuffer(raw,np.uint8).reshape(-1,h,w,3)
    return a, w, h
ap = argparse.ArgumentParser()
ap.add_argument("A"); ap.add_argument("a0",type=float); ap.add_argument("a1",type=float)
ap.add_argument("B"); ap.add_argument("b0",type=float); ap.add_argument("b1",type=float)
ap.add_argument("--box",default="250,40,600,330"); ap.add_argument("--top",type=int,default=5); ap.add_argument("--fps",type=float,default=24)
a = ap.parse_args()
A,w,h = grab(a.A,a.a0,a.a1); B,_,_ = grab(a.B,a.b0,a.b1)
x0,y0,x1,y1 = [int(v)//4 for v in a.box.split(",")]
As = A[:,::4,::4].astype(np.float32); Bs = B[:,::4,::4].astype(np.float32)
res = []
for i in range(len(As)):
    for j in range(len(Bs)):
        d = np.abs(As[i]-Bs[j]); res.append((float(d.mean()), float(d[y0:y1,x0:x1].mean()), a.a0+i/a.fps, a.b0+j/a.fps))
res.sort()
for r in res[:a.top]:
    lvl = "CLEAN-3f" if r[0] <= 5.5 else ("XFADE-6f+" if r[0] <= 8 else ("DISSOLVE-ONLY" if r[0] <= 15 else "POP"))
    print("A %.3fs (f%d)  B %.3fs (f%d)  full %.2f  box %.2f  %s" % (r[2], round(r[2]*a.fps), r[3], round(r[3]*a.fps), r[0], r[1], lvl))
