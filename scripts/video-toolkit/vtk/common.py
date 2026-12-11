"""vtk.common - shared helpers for the video toolkit. No scene facts in here.
Everything scene-specific comes from scenes/<name>/scene.json (see scenes/_template)."""
import io, json, os, re, subprocess, sys, hashlib
import numpy as np
from PIL import Image

TOOLKIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCENES = os.path.join(TOOLKIT, "scenes")
RULES_JSON = os.path.join(TOOLKIT, "rules", "rules.json")

LEVELS = ["BLOCK", "FAIL", "ASK", "WARN", "INFO", "PASS"]   # strongest first


class Report:
    """Collects findings so every tool prints the same way and returns the same exit codes.
    BLOCK/FAIL -> exit 1.  ASK = a conflict only LEO can settle (ASK, NEVER GUESS).  WARN/INFO/PASS -> exit 0."""
    def __init__(self, title):
        self.title = title
        self.rows = []

    def add(self, level, check, msg, ledger=""):
        assert level in LEVELS, level
        self.rows.append({"level": level, "check": check, "msg": msg, "ledger": ledger})

    def worst(self):
        for lv in LEVELS:
            if any(r["level"] == lv for r in self.rows):
                return lv
        return "PASS"

    def print(self):
        print("== " + self.title)
        for r in sorted(self.rows, key=lambda r: LEVELS.index(r["level"])):
            led = ("  [" + r["ledger"] + "]") if r["ledger"] else ""
            print("  %-5s %-22s %s%s" % (r["level"], r["check"], r["msg"], led))
        print("  => " + self.worst())

    def code(self):
        return 1 if self.worst() in ("BLOCK", "FAIL") else 0


def load_json(path):
    with open(path) as f:
        return json.load(f)


def load_rules():
    return load_json(RULES_JSON)


def scene_dir(name):
    d = os.path.join(SCENES, name)
    if not os.path.isdir(d):
        raise SystemExit("no such scene folder: " + d + "  (copy scenes/_template to start one)")
    return d


def load_scene(name):
    d = scene_dir(name)
    sc = load_json(os.path.join(d, "scene.json"))
    sc["_dir"] = d
    # resolve relative paths
    for k in ("canon_file",):
        if sc.get(k) and not os.path.isabs(sc[k]):
            sc[k] = os.path.join(d, sc[k])
    return sc


def probe(path):
    """width, height, fps, duration for a video; width, height for an image."""
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,r_frame_rate,nb_frames:format=duration", "-of", "json", path],
                       capture_output=True, text=True)
    j = json.loads(p.stdout or "{}")
    s = (j.get("streams") or [{}])[0]
    n, d = (s.get("r_frame_rate") or "0/1").split("/")
    fps = float(n) / float(d) if float(d) else 0.0
    dur = float((j.get("format") or {}).get("duration") or 0) if (j.get("format") or {}).get("duration") not in (None, "N/A") else 0.0
    is_video = path.lower().endswith((".mp4", ".mkv", ".mov", ".webm", ".avi"))
    return {"w": int(s.get("width", 0)), "h": int(s.get("height", 0)), "fps": fps if is_video else 0.0,
            "duration": dur if is_video else 0.0, "video": is_video}


def is_video(path):
    return path.lower().endswith((".mp4", ".mkv", ".mov", ".webm", ".avi"))


def grab(clip, t, size=None):
    """One frame of a video at time t (s) as RGB PIL image; a still image is returned as is (t ignored)."""
    if not is_video(clip):
        im = Image.open(clip).convert("RGB")
    else:
        p = subprocess.run(["ffmpeg", "-v", "error", "-ss", "%.3f" % t, "-i", clip, "-frames:v", "1",
                            "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
        if not p.stdout:
            raise RuntimeError("could not read frame at %.3fs from %s" % (t, clip))
        im = Image.open(io.BytesIO(p.stdout)).convert("RGB")
    if size and im.size != tuple(size):
        im = im.resize(tuple(size), Image.LANCZOS)
    return im


def sample_times(duration, step):
    n = int(duration / step)
    ts = [round(i * step, 3) for i in range(n + 1)]
    return [t for t in ts if t <= duration - 0.05] or [0.0]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def parse_box(s):
    v = [float(x) for x in s.split(",")]
    assert len(v) == 4, "box must be x0,y0,x1,y1 (normalized 0-1)"
    return tuple(v)
