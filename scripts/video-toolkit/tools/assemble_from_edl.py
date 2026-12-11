#!/usr/bin/env python3
"""assemble_from_edl.py - build one video from EXISTING takes, driven by an EDL (JSON). No generation.
NOT THE DEFAULT PATH (LEO 2026-12-11: the v1 multi-take splice was "all mismatched and not blending together"; G-52, F59). The default way to combine the best
parts is Tessera's still-based rebuild (PLAYBOOK.md). Kept as a tool for single-take trims/retimes. GATED: run only as Tessera:  --actor tessera --scene NAME
(the gate refuses any other actor or an out-of-order stage; vtk/gate.py).

Why (LEO 2026-12-11/LEO): "go back through what we have already made and put it together" /
"just work off this video data set... if we need to completely replace the word prompts with code script".
Every fix is code: cut, crossfade, retime (frame blending), small masked fixes. Reusable for any scene.

EDL JSON (frame numbers are SOURCE frames at the source fps; 'out' is exclusive):
{
  "fps": 24, "width": 854, "height": 480, "base_dir": "/path/to/takes",
  "audio": true,
  "segments": [
    {"label": "lift", "src": "takeA.mp4", "in": 0, "out": 19},
    {"label": "exit", "src": "takeB.mp4", "in": 8, "out": 31, "xfade_in": 3,
     "retime": [{"from": 82, "to": 88, "factor": 2.0}],
     "fx": [{"type": "teeth_suppress", "frames": [18, 64], "box": [380, 212, 520, 300]},
            {"type": "patch", "frames": [14, 16], "box": [x0,y0,x1,y1], "from_frame": 13, "feather": 6}]}
  ]
}
- xfade_in = frames that overlap (linear crossfade) with the end of the previous segment. 0 = hard cut.
  Rule (W4/G-17): pick the seam where the two sources match best (lowest full-frame/face diff) and put
  the best-matching pair in the MIDDLE of the overlap. Diff ~4-5.5 = clean with 3 frames; 6-8 needs 6+; >10 = pose pop.
- retime: source frames [from,to) play 'factor' times slower (factor 2 = twice as long), frames blended.
- fx teeth_suppress: inside box, bright low-saturation pixels sandwiched between a dark lip line above and
  dark/red mouth interior below are recoloured to the mouth-interior shade (no new content, only darkening).
- fx patch: copy box from another frame of the SAME source (feathered) over frames [a,b) - e.g. to
  hide a 1-2 frame prop touch. Only use where the region is otherwise static.
Output: H.264 yuv420p mp4 at width x height, fps; AAC audio cut/crossfaded/retimed the same way.
Also writes OUT.map.csv (output frame -> source, frame, weight) used by the sheet maker.
Usage: python3 assemble_from_edl.py EDL.json OUT.mp4 [--sheets DIR] [--sheet-step 0.5]
"""
import argparse, json, os, subprocess, sys
import numpy as np

def probe(path):
    o = subprocess.run(["ffprobe","-v","error","-select_streams","v:0","-show_entries","stream=width,height",
                        "-of","csv=p=0",path],capture_output=True,text=True).stdout.strip().split(",")
    return int(o[0]), int(o[1])

def read_frames(path, lo, hi):
    """Return dict frame_index -> uint8 HxWx3 for lo<=i<hi (decodes sequentially, keeps only the range)."""
    w,h = probe(path); n = w*h*3
    p = subprocess.Popen(["ffmpeg","-v","error","-i",path,"-f","rawvideo","-pix_fmt","rgb24","-"],stdout=subprocess.PIPE)
    out = {}; i = 0
    while True:
        buf = p.stdout.read(n)
        if len(buf) < n: break
        if lo <= i < hi: out[i] = np.frombuffer(buf,np.uint8).reshape(h,w,3).copy()
        i += 1
        if i >= hi: break
    p.stdout.close(); p.kill(); p.wait()
    return out, i

def read_audio(path, sr=48000):
    raw = subprocess.run(["ffmpeg","-v","error","-i",path,"-f","f32le","-ac","2","-ar",str(sr),"-"],capture_output=True).stdout
    return np.frombuffer(raw,np.float32).reshape(-1,2).copy()

def positions(seg):
    """Fractional source positions, one per output frame of this segment."""
    pos = []; f = float(seg["in"]); rt = seg.get("retime",[])
    while f < seg["out"] - 1e-6:
        pos.append(f)
        step = 1.0
        for r in rt:
            if r["from"] <= f < r["to"]: step = 1.0/r["factor"]
        f += step
    return pos

def _largest_blob(mask, cx, cy):
    """4-connected component of mask with the most pixels, ties broken by closeness to (cx,cy). Pure numpy/BFS."""
    H,W = mask.shape; lab = np.zeros((H,W),np.int32); best = None; nid = 0
    for y in range(H):
        for x in range(W):
            if mask[y,x] and not lab[y,x]:
                nid += 1; st = [(y,x)]; lab[y,x] = nid; px = []
                while st:
                    a,b = st.pop(); px.append((a,b))
                    for c,d in ((a+1,b),(a-1,b),(a,b+1),(a,b-1)):
                        if 0 <= c < H and 0 <= d < W and mask[c,d] and not lab[c,d]:
                            lab[c,d] = nid; st.append((c,d))
                p = np.array(px); dist = np.hypot(p[:,1].mean()-cx, p[:,0].mean()-cy)
                key = (len(px) - 2*dist)
                if best is None or key > best[0]: best = (key, nid, len(px))
    return (lab == best[1]) if best else np.zeros_like(mask), (best[2] if best else 0)

def teeth_suppress(img, box, min_blob=25):
    """Find the open mouth (largest dark/red blob near the box centre); recolour bright, low-saturation pixels
    enclosed by that blob column-wise (= teeth) to a darkened mouth-interior shade. Darkening only, no new content.
    A closed mouth (small blob) is left untouched."""
    x0,y0,x1,y1 = box
    c = img[y0:y1,x0:x1].astype(np.int16)
    mx = c.max(-1); mn = c.min(-1); r,g,b = c[...,0],c[...,1],c[...,2]
    bright = (mn > 130) & ((mx-mn) < 75)
    dark = (mx < 100)
    inter = (r > 70) & (r-g > 45) & (g < 110)
    H,W = bright.shape
    # bridge thin teeth bands so lip line + interior form one blob
    lower = dark | inter
    cand = lower | bright
    blob, n = _largest_blob(lower | (bright & np.roll(lower,1,0)) | (bright & np.roll(lower,-1,0)), W/2, H/2)
    if n < min_blob: return img, 0
    m = np.zeros_like(bright)
    cols = np.nonzero(blob.any(0))[0]
    for xx in cols:
        ys = np.nonzero(blob[:,xx] & lower[:,xx])[0]
        if len(ys) < 2: continue
        top, bot = ys.min(), ys.max()
        m[top:bot+1,xx] = bright[top:bot+1,xx]
    if m.sum() == 0: return img, 0
    ic = c[inter & blob] if (inter & blob).sum() > 5 else np.array([[110,40,50]])
    shade = (np.median(ic,0)*0.7).astype(np.int16)
    c2 = c.copy(); c2[m] = shade
    out = img.copy(); out[y0:y1,x0:x1] = c2.clip(0,255).astype(np.uint8)
    return out, int(m.sum())

def track_box(img, tmpl, tbox, search):
    """Brute-force NCC: where is template tmpl (grey) near tbox in img? returns (dx,dy,score)."""
    from numpy.lib.stride_tricks import sliding_window_view as swv
    g = img.astype(np.float32).mean(-1); x0,y0,x1,y1 = tbox; h,w = tmpl.shape
    X0,Y0 = max(0,x0-search), max(0,y0-search); X1,Y1 = min(g.shape[1],x1+search), min(g.shape[0],y1+search)
    win = swv(g[Y0:Y1,X0:X1],(h,w))
    t = (tmpl-tmpl.mean())/(tmpl.std()+1e-6)
    m = win.mean((-1,-2),keepdims=True); s = win.std((-1,-2),keepdims=True)+1e-6
    ncc = (((win-m)/s)*t).mean((-1,-2))
    iy,ix = np.unravel_index(np.argmax(ncc), ncc.shape)
    return X0+ix-x0, Y0+iy-y0, float(ncc[iy,ix])

def feather_mask(h,w,f):
    yy = np.minimum(np.arange(h), np.arange(h)[::-1])[:,None]; xx = np.minimum(np.arange(w), np.arange(w)[::-1])[None,:]
    return np.clip(np.minimum(yy,xx)/max(f,1),0,1)[...,None]

def apply_fx(img, fi, seg, frames, stats):
    for fx in seg.get("fx",[]):
        a,b = fx["frames"]
        if not (a <= fi < b): continue
        if fx["type"] == "teeth_suppress":
            box = fx["box"]
            if "track" in fx:   # {"frame": F, "box": [x0,y0,x1,y1], "search": 30}: follow the mouth with NCC
                tr = fx["track"]
                if "_tmpl" not in tr:
                    tf = frames.get(tr["frame"])
                    if tf is None: raise SystemExit("track frame %d not inside segment range" % tr["frame"])
                    x0,y0,x1,y1 = tr["box"]; tr["_tmpl"] = tf[y0:y1,x0:x1].astype(np.float32).mean(-1)
                dx,dy,sc = track_box(img, tr["_tmpl"], tr["box"], tr.get("search",30))
                if sc < tr.get("min_ncc",0.5): stats.setdefault("track_lost",[]).append(fi); continue
                box = [box[0]+dx, box[1]+dy, box[2]+dx, box[3]+dy]
            for _ in range(int(fx.get("passes",1))):
                img, n = teeth_suppress(img, box); stats["teeth_px"] += n
        elif fx["type"] == "patch":
            x0,y0,x1,y1 = fx["box"]; src = frames[fx["from_frame"]]
            m = feather_mask(y1-y0,x1-x0,fx.get("feather",6))
            reg = img[y0:y1,x0:x1].astype(np.float32)*(1-m) + src[y0:y1,x0:x1].astype(np.float32)*m
            img = img.copy(); img[y0:y1,x0:x1] = reg.astype(np.uint8)
    return img

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("edl"); ap.add_argument("out")
    ap.add_argument("--sheets"); ap.add_argument("--sheet-step",type=float,default=0.5)
    a = ap.parse_args()
    E = json.load(open(a.edl)); fps = E.get("fps",24); W,H = E.get("width",854),E.get("height",480)
    base = E.get("base_dir","."); segs = E["segments"]; sr = 48000
    tmpv = a.out + ".video.mp4"
    enc = subprocess.Popen(["ffmpeg","-y","-v","error","-f","rawvideo","-pix_fmt","rgb24","-s","%dx%d"%(W,H),
        "-r",str(fps),"-i","-","-c:v","libx264","-preset","slow","-crf","16","-pix_fmt","yuv420p",tmpv],stdin=subprocess.PIPE)
    rows = []; tail = []; audio = np.zeros((0,2),np.float32); stats = {"teeth_px":0}; seams = []
    outn = 0
    for si,seg in enumerate(segs):
        path = os.path.join(base,seg["src"]); pos = positions(seg)
        frames,_ = read_frames(path, int(seg["in"]), int(seg["out"])+1)
        def get(p):
            i0 = int(np.floor(p)); t = p - i0
            f0 = frames[i0]; f1 = frames.get(i0+1, f0)
            img = f0 if t < 1e-6 else (f0.astype(np.float32)*(1-t)+f1.astype(np.float32)*t).astype(np.uint8)
            img = apply_fx(img, i0, seg, frames, stats)
            if img.shape[1] != W or img.shape[0] != H:
                from PIL import Image
                img = np.asarray(Image.fromarray(img).resize((W,H),Image.LANCZOS))
            return img
        x = int(seg.get("xfade_in",0)) if si > 0 else 0
        x = min(x, len(tail))
        # flush the part of the previous tail not overlapped
        for (img,row) in tail[:len(tail)-x]:
            enc.stdin.write(img.tobytes()); rows.append(row); outn += 1
        if si > 0: seams.append({"out_frame": outn, "x": x, "label": seg.get("label","")})
        ov = tail[len(tail)-x:]
        body = []
        for k,p in enumerate(pos):
            img = get(p); row = (seg["src"], round(p,3), 1.0)
            if k < x:
                w = (k+1)/(x+1); pimg,prow = ov[k]
                img = (pimg.astype(np.float32)*(1-w) + img.astype(np.float32)*w).astype(np.uint8)
                row = (prow[0]+" > "+seg["src"], "%s>%s"%(prow[1],round(p,3)), round(w,3))
            body.append((img,row))
        nx = int(segs[si+1].get("xfade_in",0)) if si+1 < len(segs) else 0
        keep = body[:len(body)-nx] if nx else body
        for (img,row) in keep:
            enc.stdin.write(img.tobytes()); rows.append(row); outn += 1
        tail = body[len(body)-nx:] if nx else []
        # audio for this segment: resample source samples at the same positions
        if E.get("audio",True):
            src_a = read_audio(path, sr); spf = sr/fps
            t_out = np.arange(int(round(len(pos)*spf)))/spf          # output time in frames
            p_arr = np.array(pos + [pos[-1]+1.0])
            src_pos = np.interp(t_out, np.arange(len(p_arr)), p_arr)*spf
            seg_a = np.stack([np.interp(src_pos, np.arange(len(src_a)), src_a[:,c], right=0) for c in range(2)],1).astype(np.float32) if len(src_a) else np.zeros((len(t_out),2),np.float32)
            xs = int(round(x*spf))
            if xs and len(audio) >= xs:
                ramp = np.linspace(0,1,xs)[:,None]
                audio[-xs:] = audio[-xs:]*(1-ramp) + seg_a[:xs]*ramp
                audio = np.concatenate([audio, seg_a[xs:]])
            else:
                audio = np.concatenate([audio, seg_a])
        del frames
    for (img,row) in tail:
        enc.stdin.write(img.tobytes()); rows.append(row); outn += 1
    enc.stdin.close(); enc.wait()
    if E.get("audio",True) and len(audio):
        audio = audio[:int(round(outn*sr/fps))]
        tmpa = a.out + ".audio.f32"; audio.astype(np.float32).tofile(tmpa)
        subprocess.run(["ffmpeg","-y","-v","error","-i",tmpv,"-f","f32le","-ar",str(sr),"-ac","2","-i",tmpa,
                        "-c:v","copy","-c:a","aac","-b:a","160k","-shortest","-movflags","+faststart",a.out],check=True)
        os.remove(tmpa); os.remove(tmpv)
    else:
        os.replace(tmpv, a.out)
    with open(a.out + ".map.csv","w") as f:
        f.write("out_frame,out_time,source,source_frame,weight\n")
        for i,r in enumerate(rows): f.write("%d,%.3f,%s,%s,%s\n"%(i,i/fps,r[0],r[1],r[2]))
    json.dump({"frames":outn,"seconds":round(outn/fps,3),"seams":seams,"teeth_px_recoloured":stats["teeth_px"],"track_lost":stats.get("track_lost",[])},
              open(a.out + ".summary.json","w"), indent=1)
    print("WROTE", a.out, outn, "frames", round(outn/fps,3), "s; seams", seams, "; teeth px", stats["teeth_px"])
    if a.sheets: make_sheets(a.out, a.sheets, seams, fps, a.sheet_step)

def make_sheets(video, outdir, seams, fps, step):
    from PIL import Image, ImageDraw
    os.makedirs(outdir, exist_ok=True); stem = os.path.splitext(os.path.basename(video))[0]
    frames,n = read_frames(video, 0, 10**6)
    tw,th = 284,160
    idx = [int(round(t*fps)) for t in np.arange(0, n/fps, step) if int(round(t*fps)) < n]
    cols = 6; rows = (len(idx)+cols-1)//cols
    S = Image.new("RGB",(tw*cols,th*rows)); d = ImageDraw.Draw(S)
    for k,i in enumerate(idx):
        S.paste(Image.fromarray(frames[i]).resize((tw,th)),((k%cols)*tw,(k//cols)*th))
        d.text(((k%cols)*tw+4,(k//cols)*th+4),"%.2fs"%(i/fps),fill=(255,255,0))
    S.save(os.path.join(outdir, stem+"-contact-%.1fs.png"%step))
    for s in seams:
        c = s["out_frame"]; rng = [j for j in range(c-4, c+s["x"]+4) if 0 <= j < n]
        S = Image.new("RGB",(tw*len(rng),th)); d = ImageDraw.Draw(S)
        for k,j in enumerate(rng):
            S.paste(Image.fromarray(frames[j]).resize((tw,th)),(k*tw,0)); d.text((k*tw+4,4),"%d %.3fs"%(j,j/fps),fill=(255,255,0))
        S.save(os.path.join(outdir, stem+"-seam-%05.2fs-%s.png"%(c/fps, s["label"].replace(" ","_")[:30])))
    print("SHEETS", outdir)

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from vtk.gate import guard_cli
    guard_cli("assemble_from_edl")  # pipeline gate: Tessera only (G-51). Multi-take splicing is NOT the default path (G-52, F59).
    main()
