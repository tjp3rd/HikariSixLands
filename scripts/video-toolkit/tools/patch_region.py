#!/usr/bin/env python3
"""patch_region.py - NOT THE DEFAULT PATH (long-range patches fail, F60/G-50; the default is Tessera's still-based rebuild, PLAYBOOK.md). GATED: run only as
Tessera: --actor tessera --scene NAME (or a "scene" key in the config), vtk/gate.py. Kept for transient contact in ONE take.
remove an occluder (e.g. a prop) from part of a subject in ONE continuous take, in code.
No generation, no other takes. Fill = the same take's own clean frames (refs), aligned to each frame with an
ECC affine estimated on a region the occluder never touches, blended by time between refs.
Mask per frame = occluder-coloured pixels that are NOT occluder-coloured in the aligned ref, kept only as
connected blobs (>= min_area, so the subject's own line art is not touched), inside the subject polygon
(defined in ref-0 coordinates and warped with the same affine), dilated, temporally smoothed and feathered.
The occluder outside the polygon (e.g. the part in a hand) is never touched, so it reads as passing BEHIND
the subject instead of vanishing.  Lessons: F59 / G-49 (one continuous base + local patches), G-50.

Config JSON:
{ "video": "in.mp4", "out": "out.mp4", "frames": [62, 76],          # patched frames [a, b)
  "refs": [60], "align_box": [415,230,560,420],                     # refs = clean frames of the same take
  "polygon": [[372,195],[366,250],...],                             # subject area in refs[0] coordinates
  "occluder": {"v_max": 70, "s_max": 150}, "min_area": 60, "dilate": 5, "feather": 1.2,
  "temporal": 1, "ramp_in": 0, "ramp_out": 6, "sheets": "checks/dir", "sheet_box": [320,190,480,320], "sheet_scale": 3 }
Needs OpenCV (run it in a python venv that has it). Audio is copied from the input untouched.
Usage: python patch_region.py CONFIG.json
"""
import json, os, subprocess, sys
import cv2, numpy as np

def read_all(path):
    cap = cv2.VideoCapture(path); fr = []
    while True:
        ok, f = cap.read()
        if not ok: break
        fr.append(f)
    fps = cap.get(cv2.CAP_PROP_FPS); return fr, fps

def ecc(ref, cur, box):
    x0,y0,x1,y1 = box
    g1 = cv2.cvtColor(cur,cv2.COLOR_BGR2GRAY).astype(np.float32); g2 = cv2.cvtColor(ref,cv2.COLOR_BGR2GRAY).astype(np.float32)
    m = np.zeros(g1.shape,np.uint8); m[y0:y1,x0:x1] = 255; w = np.eye(2,3,dtype=np.float32)
    try: cc, w = cv2.findTransformECC(g1,g2,w,cv2.MOTION_AFFINE,(cv2.TERM_CRITERIA_EPS|cv2.TERM_CRITERIA_COUNT,100,1e-5),m,5)
    except cv2.error: cc = -1.0
    return w, cc

def occl(img, o):
    h = cv2.cvtColor(img,cv2.COLOR_BGR2HSV); return (h[...,2] < o.get("v_max",70)) & (h[...,1] < o.get("s_max",150))

def main(cfgp):
    C = json.load(open(cfgp)); fr, fps = read_all(C["video"]); H, W = fr[0].shape[:2]
    a, b = C["frames"]; refs = C["refs"]; box = C["align_box"]
    poly0 = np.zeros((H,W),np.uint8); cv2.fillPoly(poly0,[np.array(C["polygon"],np.int32)],1)
    # polygon is in refs[0] coords: map refs[0] -> each other ref once
    raw = {}; log = []
    for i in range(a, b):
        cur = fr[i]; warped = []; wts = []
        for r in refs:
            w, cc = ecc(fr[r], cur, box)
            warped.append(cv2.warpAffine(fr[r], w, (W,H), flags=cv2.INTER_LINEAR+cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REFLECT))
            wts.append(1.0/(1+abs(i-r)))
            if r == refs[0]: poly = cv2.warpAffine(poly0, w, (W,H), flags=cv2.INTER_NEAREST+cv2.WARP_INVERSE_MAP); cc0 = cc
        wts = np.array(wts)/sum(wts); ref = sum(wi*wf.astype(np.float32) for wi,wf in zip(wts,warped)).astype(np.uint8)
        nd = (occl(cur,C.get("occluder",{})) & ~occl(ref,C.get("occluder",{}))).astype(np.uint8)
        nd = cv2.morphologyEx(nd, cv2.MORPH_OPEN, np.ones((3,3),np.uint8))
        n, lab, st, _ = cv2.connectedComponentsWithStats(nd, 8); keep = np.zeros_like(nd)
        for k in range(1,n):
            if st[k,4] >= C.get("min_area",60): keep[lab==k] = 1
        keep = cv2.morphologyEx(keep, cv2.MORPH_CLOSE, np.ones((5,5),np.uint8))
        d = C.get("dilate",5); m = cv2.dilate(keep, np.ones((d,d),np.uint8)) & poly
        raw[i] = (m.astype(np.float32), ref, poly); log.append((i, round(float(cc0),3), int(m.sum())))
    T = C.get("temporal",1); out = list(fr)
    for i in range(a, b):
        acc = [raw[j][0] for j in range(i-T, i+T+1) if j in raw]
        m = np.maximum(raw[i][0], np.mean(acc,0)) * raw[i][2]     # never weaker than this frame's own mask
        ri, ro = C.get("ramp_in",0), C.get("ramp_out",0)          # fade the patch in/out at the range ends (no pop)
        g = 1.0
        if ri: g = min(g, (i-a+1)/float(ri+1))
        if ro: g = min(g, (b-i)/float(ro+1))
        m = m * g
        mf = cv2.GaussianBlur(m,(0,0),C.get("feather",1.2))[...,None]
        out[i] = (fr[i]*(1-mf) + raw[i][1]*mf).astype(np.uint8)
    tmp = C["out"] + ".v.mp4"
    p = subprocess.Popen(["ffmpeg","-y","-v","error","-f","rawvideo","-pix_fmt","bgr24","-s","%dx%d"%(W,H),"-r",str(fps),"-i","-",
                          "-c:v","libx264","-preset","slow","-crf","14","-pix_fmt","yuv420p",tmp],stdin=subprocess.PIPE)
    for f in out: p.stdin.write(f.tobytes())
    p.stdin.close(); p.wait()
    subprocess.run(["ffmpeg","-y","-v","error","-i",tmp,"-i",C["video"],"-map","0:v","-map","1:a?","-c:v","copy","-c:a","copy","-movflags","+faststart",C["out"]],check=True)
    os.remove(tmp)
    if C.get("sheets"):
        os.makedirs(C["sheets"], exist_ok=True); x0,y0,x1,y1 = C.get("sheet_box",[0,0,W,H]); s = C.get("sheet_scale",2)
        rows = []
        for i in range(a, b):
            bf = cv2.resize(fr[i][y0:y1,x0:x1],None,fx=s,fy=s,interpolation=cv2.INTER_CUBIC)
            af = cv2.resize(out[i][y0:y1,x0:x1],None,fx=s,fy=s,interpolation=cv2.INTER_CUBIC)
            ov = bf.copy(); mm = cv2.resize((raw[i][0]>0.5).astype(np.uint8)[y0:y1,x0:x1],None,fx=s,fy=s,interpolation=cv2.INTER_NEAREST); ov[mm>0] = (0,0,255)
            cs,_ = cv2.findContours(cv2.resize(raw[i][2][y0:y1,x0:x1],None,fx=s,fy=s,interpolation=cv2.INTER_NEAREST),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE); cv2.drawContours(ov,cs,-1,(0,255,0),1)
            cv2.putText(bf,"%.3fs before"%(i/fps),(4,16),0,0.5,(0,255,255),1); cv2.putText(ov,"mask",(4,16),0,0.5,(0,255,255),1); cv2.putText(af,"after",(4,16),0,0.5,(0,255,255),1)
            rows.append(np.hstack([bf,ov,af]))
        for k in range(0,len(rows),5):
            cv2.imwrite(os.path.join(C["sheets"],"patch-%05.2fs-%05.2fs.png"%((a+k)/fps,(a+min(k+5,len(rows))-1)/fps)), np.vstack(rows[k:k+5]))
    json.dump({"frames":C["frames"],"log":log}, open(C["out"]+".patchlog.json","w"))
    print("WROTE", C["out"]); [print(*l) for l in log]

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from vtk.gate import guard_cli
    guard_cli("patch_region")  # pipeline gate: Tessera only (G-51). Long-range patching is NOT the default path (G-52, G-50, F60).
    main(sys.argv[1])
