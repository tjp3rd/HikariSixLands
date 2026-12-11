"""vtk.pieces - usable-pieces manifest (Vesper -> Tessera) and key-stills manifest (Tessera) validation, segment and candidate-still extraction.
General (no scene facts). Used by tools/usable_pieces.py and vtk/gate.py. Schemas are documented in PLAYBOOK.md.
"""
import hashlib, json, os, subprocess
import numpy as np

SCHEMA_PIECES = "usable-pieces/1"
SCHEMA_STILLS = "key-stills/1"
BOT_ARMY = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the shared working folder (bot-army/ in the agents' runtime)
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def resolve(p, base):
    return p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))


def probe(path):
    """width, height, fps, duration (s), frames. Raises RuntimeError when ffprobe cannot read the file."""
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                        "stream=width,height,r_frame_rate,nb_read_packets:format=duration", "-of", "json", path],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[-300:] or "ffprobe failed")
    j = json.loads(p.stdout); s = j["streams"][0]
    n, d = (s.get("r_frame_rate") or "24/1").split("/")
    fps = float(n) / float(d or 1)
    frames = int(s.get("nb_read_packets") or 0)
    dur = float(j.get("format", {}).get("duration") or (frames / fps if fps else 0))
    return {"width": int(s["width"]), "height": int(s["height"]), "fps": fps, "duration": dur, "frames": frames}


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def validate_pieces(path):
    """Validate a usable-pieces manifest. Returns (errors, warnings, data). Errors block the rebuild stage."""
    err, warn = [], []
    if not os.path.isfile(path):
        return ["manifest not found: " + path], warn, None
    try:
        data = json.load(open(path))
    except Exception as e:
        return ["manifest is not valid JSON: %s" % e], warn, None
    base = resolve(data.get("base_dir", BOT_ARMY), os.path.dirname(os.path.abspath(path)))
    if data.get("schema") != SCHEMA_PIECES:
        err.append("schema must be %r (got %r)" % (SCHEMA_PIECES, data.get("schema")))
    for k in ("scene", "created", "created_by"):
        if not data.get(k):
            err.append("missing top-level field: " + k)
    if "vesper" not in str(data.get("created_by", "")).lower():
        err.append("created_by must be Vesper: only the Reviewer selects usable pieces (PLAYBOOK.md step 2); got %r" % data.get("created_by"))
    if not isinstance(data.get("reading"), dict):
        err.append("top-level 'reading' must be an object naming the rulings the selection assumes (for example {\"<ruling>\": \"<value>\"}); use {} when none apply")
    pieces = data.get("pieces")
    if not isinstance(pieces, list) or not pieces:
        err.append("pieces must be a non-empty list")
        return err, warn, data
    seen, spans = set(), {}
    for i, p in enumerate(pieces):
        tag = "piece[%d] %s" % (i, p.get("id", "?") if isinstance(p, dict) else "?")
        if not isinstance(p, dict):
            err.append(tag + ": not an object"); continue
        for k in ("id", "file", "in", "out", "beat", "good_for", "reason", "vesper_card"):
            if p.get(k) in (None, ""):
                err.append("%s: missing %s" % (tag, k))
        if p.get("id") in seen:
            err.append(tag + ": duplicate id")
        seen.add(p.get("id"))
        if not (_num(p.get("in")) and _num(p.get("out"))):
            err.append(tag + ": in/out must be numbers (seconds)"); continue
        if not p["in"] < p["out"] or p["in"] < 0:
            err.append("%s: need 0 <= in < out (got %s, %s)" % (tag, p["in"], p["out"])); continue
        card = resolve(p["vesper_card"], base) if p.get("vesper_card") else None
        if card and not os.path.isfile(card):
            err.append("%s: vesper_card not found: %s (no selection without her card)" % (tag, card))
        f = resolve(p["file"], base) if p.get("file") else None
        if not f or not os.path.isfile(f):
            err.append("%s: file not found: %s" % (tag, f)); continue
        try:
            m = probe(f)
        except RuntimeError as e:
            err.append("%s: cannot read %s (%s)" % (tag, f, e)); continue
        if abs(m["width"] / m["height"] - 16 / 9) > 0.02:
            err.append("%s: not 16:9 (%dx%d). 16:9 is the default (LEO 2026-12-10); bring non-16:9 material to 16:9 first" % (tag, m["width"], m["height"]))
        elif m["height"] != 480:
            warn.append("%s: %dx%d, not 480p (480p until LEO converts the finished product)" % (tag, m["width"], m["height"]))
        if p["out"] > m["duration"] + 1.0 / m["fps"]:
            err.append("%s: out %.3f is past the end of the file (%.3f s)" % (tag, p["out"], m["duration"]))
        for k in ("in", "out"):
            fr = p[k] * m["fps"]
            if abs(fr - round(fr)) > 0.02:
                warn.append("%s: %s=%.4f is not on the %.3f fps frame grid (cut will snap to frame %d)" % (tag, k, p[k], m["fps"], round(fr)))
        for j, dsc in enumerate(p.get("discard", []) or []):
            if not (isinstance(dsc, dict) and _num(dsc.get("in")) and _num(dsc.get("out")) and dsc.get("why")):
                err.append("%s: discard[%d] needs in, out, why" % (tag, j))
            elif dsc["in"] < p["out"] and dsc["out"] > p["in"]:
                err.append("%s: discard[%d] %.3f-%.3f overlaps the kept range %.3f-%.3f" % (tag, j, dsc["in"], dsc["out"], p["in"], p["out"]))
        for other_in, other_out, oid in spans.get(f, []):
            if p["in"] < other_out and p["out"] > other_in:
                warn.append("%s overlaps %s in the same file (%.3f-%.3f vs %.3f-%.3f)" % (tag, oid, p["in"], p["out"], other_in, other_out))
        spans.setdefault(f, []).append((p["in"], p["out"], p.get("id")))
        if p.get("rank") is not None and not isinstance(p.get("rank"), int):
            warn.append(tag + ": rank should be an integer (1 = best)")
    return err, warn, data


def validate_stills(path):
    """Validate a key-stills manifest (Tessera). Returns (errors, warnings, data)."""
    err, warn = [], []
    if not os.path.isfile(path):
        return ["key-stills manifest not found: " + path], warn, None
    try:
        data = json.load(open(path))
    except Exception as e:
        return ["key-stills manifest is not valid JSON: %s" % e], warn, None
    base = resolve(data.get("base_dir", BOT_ARMY), os.path.dirname(os.path.abspath(path)))
    if data.get("schema") != SCHEMA_STILLS:
        err.append("schema must be %r (got %r)" % (SCHEMA_STILLS, data.get("schema")))
    for k in ("scene", "created", "created_by", "usable_pieces_manifest"):
        if not data.get(k):
            err.append("missing top-level field: " + k)
    if "tessera" not in str(data.get("created_by", "")).lower():
        err.append("created_by must be Tessera (only she builds the key stills); got %r" % data.get("created_by"))
    ids = set()
    if data.get("usable_pieces_manifest"):
        e2, _, pm = validate_pieces(resolve(data["usable_pieces_manifest"], base))
        if e2:
            err.append("the usable-pieces manifest it points to does not validate (%d errors; run usable_pieces.py validate)" % len(e2))
        if pm:
            ids = {p.get("id") for p in pm.get("pieces", [])}
    segs = []
    for b in data.get("beats", []) or []:
        for s in b.get("segments", []) or []:
            segs.append((b.get("beat", "?"), s))
    if not segs:
        err.append("beats[].segments[] is empty: nothing to rebuild")
    prev_end = None
    for beat, s in segs:
        tag = "segment %s/%s" % (beat, s.get("id", "?"))
        for k in ("id", "start", "end", "duration_s", "prompt_file"):
            if s.get(k) in (None, ""):
                err.append("%s: missing %s" % (tag, k))
        stills = []
        for role in ("start", "end"):
            st = s.get(role)
            if not isinstance(st, dict):
                continue
            stills.append((role, st))
        for st in s.get("mid", []) or []:
            stills.append(("mid", st))
        for role, st in stills:
            f = st.get("still")
            if not f:
                err.append("%s: %s has no still" % (tag, role)); continue
            fp = resolve(f, base)
            if not os.path.isfile(fp) or not fp.lower().endswith(IMG_EXT):
                err.append("%s: %s still missing or not an image: %s" % (tag, role, fp)); continue
            try:
                from PIL import Image
                w, h = Image.open(fp).size
                if abs(w / h - 16 / 9) > 0.02:
                    err.append("%s: %s still is %dx%d, not 16:9" % (tag, role, w, h))
            except Exception as e:
                err.append("%s: cannot open %s (%s)" % (tag, fp, e))
            sp = st.get("source_piece")
            if sp is None:
                warn.append("%s: %s still has no source_piece (a rebuilt still, e.g. an edited pin, must still name the piece it came from)" % (tag, role))
            elif ids and sp not in ids:
                err.append("%s: %s source_piece %r is not in the usable-pieces manifest" % (tag, role, sp))
            if not st.get("fixes") and st.get("fixes") != []:
                warn.append("%s: %s still lists no 'fixes' (use [] if untouched)" % (tag, role))
        if _num(s.get("duration_s")) and not (0 < s["duration_s"] <= 10):
            err.append("%s: duration_s must be in (0, 10]" % tag)
        if prev_end and isinstance(s.get("start"), dict) and s["start"].get("still"):
            a, b2 = resolve(prev_end, base), resolve(s["start"]["still"], base)
            if a != b2 and os.path.isfile(a) and os.path.isfile(b2) and sha256(a) != sha256(b2):
                warn.append("%s: start still differs from the previous segment's end still: the join is not a shared pin, so it is a seam (F58/F59)" % tag)
        prev_end = (s.get("end") or {}).get("still") if isinstance(s.get("end"), dict) else None
    return err, warn, data


# ------------------------------------------------------------------ extraction
def gray_frames(path, w=160, h=90):
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", "scale=%d:%d:flags=area,format=gray" % (w, h),
                        "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode()[-300:])
    a = np.frombuffer(p.stdout, np.uint8)
    n = a.size // (w * h)
    return a[: n * w * h].reshape(n, h, w).astype(np.float32)


def candidates(g, fps, pose_thresh=6.0, scene_thresh=14.0, min_gap_s=0.25, max_stills=12, roi=None):
    """Candidate key-still frame indices for a clip of gray frames g[n,h,w].
    Always: first, middle, last. Then scene-change peaks (frame-to-frame diff spikes) and pose-change points (the frame whose mean
    difference to the previous chosen still first exceeds pose_thresh, minimum spacing min_gap_s). roi = (x0,y0,x1,y1) normalized.
    Each carries motion = mean frame diff within +-2 frames (low = settled pose, a better still) and sharp (laplacian variance)."""
    n = len(g)
    if roi:
        h, w = g.shape[1:]
        g = g[:, int(roi[1] * h):int(roi[3] * h), int(roi[0] * w):int(roi[2] * w)]
    d = np.zeros(n, np.float32)
    if n > 1:
        d[1:] = np.abs(g[1:] - g[:-1]).mean(axis=(1, 2))
    lap = np.zeros(n, np.float32)
    for i in range(n):
        f = g[i]
        lap[i] = float(np.var(f[1:-1, 1:-1] * 4 - f[:-2, 1:-1] - f[2:, 1:-1] - f[1:-1, :-2] - f[1:-1, 2:]))
    gap = max(1, int(round(min_gap_s * fps)))
    out = {}

    def add(i, kind, score=0.0):
        if i not in out or kind == "scene-change":
            out[i] = {"frame": int(i), "kind": kind, "score": round(float(score), 2)}
    add(0, "first"); add(n // 2, "middle"); add(n - 1, "last")
    for i in range(1, n - 1):
        if d[i] >= scene_thresh and d[i] >= d[i - 1] and d[i] >= d[i + 1]:
            add(i, "scene-change", d[i])
    last = 0
    for i in range(1, n):
        if i - last >= gap and float(np.abs(g[i] - g[last]).mean()) >= pose_thresh:
            j = min(range(i, min(n, i + 3)), key=lambda k: d[max(0, k - 1):k + 2].sum())   # settle on the calmest of the next 3 frames
            add(j, "pose-change", float(np.abs(g[j] - g[last]).mean())); last = j
    order = {"first": 0, "last": 0, "middle": 1, "scene-change": 2, "pose-change": 3}
    keep = sorted(out.values(), key=lambda c: (order[c["kind"]], -c["score"]))[:max_stills]
    for c in keep:
        i = c["frame"]
        c["motion"] = round(float(d[max(0, i - 2):i + 3].mean()), 2)
        c["sharp"] = round(float(lap[i]), 1)
        c["t_local"] = round(i / fps, 3)
    return sorted(keep, key=lambda c: c["frame"])
