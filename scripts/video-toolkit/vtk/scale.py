"""vtk.scale - figure size by FACE/HEAD TEMPLATE matching (ledger W43) and head-top headroom.

Method agreed with manual eye-distance checks (W43): take a face/head crop from a reference frame that is AT the target figure scale,
slide it over the target frame at many template scales with grayscale zero-mean NCC, and take the scale with the best NCC.
NCC >= 0.75 trustworthy, 0.55-0.75 rough, below that a guess. The crop must keep the same pose in both frames, so a scene lists several
references (front face, profile, ...) and the best-NCC one wins. A WIDE box with background and moving figures is NOT reliable (F47,
the retired track mode gave 1.01x / 1.23x where face crops gave 1.3x / 1.6x on roll I2)."""
import numpy as np
from PIL import Image

W, H = 848, 480
TRUST_HI, TRUST_MID = 0.75, 0.55


def gray(img):
    return np.asarray(img.convert("L").resize((W, H), Image.LANCZOS)).astype(np.float32)


def trust(n):
    return "trusted" if n >= TRUST_HI else ("rough" if n >= TRUST_MID else "guess")


class Target:
    """Caches the target frame's FFTs so many template scales are cheap."""
    def __init__(self, g):
        self.g = g
        self.S = (1024, 1024)
        pad = np.zeros(self.S, np.float32); pad[:H, :W] = g
        self.F = np.fft.rfft2(pad)
        pad2 = np.zeros(self.S, np.float32); pad2[:H, :W] = g * g
        self.F2 = np.fft.rfft2(pad2)

    def ncc(self, tpl):
        th, tw = tpl.shape
        if th >= H - 2 or tw >= W - 2 or th < 10 or tw < 10:
            return None
        t0 = tpl - tpl.mean()
        tn = float(np.sqrt((t0 ** 2).sum())) + 1e-6
        pt = np.zeros(self.S, np.float32); pt[:th, :tw] = t0
        num = np.fft.irfft2(self.F * np.conj(np.fft.rfft2(pt)), self.S)[: H - th + 1, : W - tw + 1]
        ones = np.zeros(self.S, np.float32); ones[:th, :tw] = 1
        Fo = np.conj(np.fft.rfft2(ones))
        s1 = np.fft.irfft2(self.F * Fo, self.S)[: H - th + 1, : W - tw + 1]
        s2 = np.fft.irfft2(self.F2 * Fo, self.S)[: H - th + 1, : W - tw + 1]
        var = np.maximum(s2 - s1 ** 2 / tpl.size, 1e-3)
        return num / (tn * np.sqrt(var))


def _eval(T, tpl_img, s):
    w, h = int(round(tpl_img.width * s)), int(round(tpl_img.height * s))
    t = np.asarray(tpl_img.resize((max(4, w), max(4, h)), Image.LANCZOS)).astype(np.float32)
    m = T.ncc(t)
    if m is None:
        return None
    k = int(np.argmax(m)); y, x = divmod(k, m.shape[1])
    return float(m[y, x]), x, y, w, h


def face_scale(ref_gray_img, box_px, T, smin=0.6, smax=1.9, window=None):
    """box_px = (x0,y0,x1,y1) in 848x480 reference pixels. Returns dict(scale, ncc, x, y, trust) of the best template scale."""
    tpl = Image.fromarray(ref_gray_img.astype(np.uint8)).crop(box_px)
    coarse = [(s, _eval(T, tpl, s)) for s in np.arange(smin, smax + 1e-9, 0.06)]
    coarse = [(s, r) for s, r in coarse if r]
    if not coarse:
        return {"scale": 0.0, "ncc": -1.0, "x": 0, "y": 0, "trust": "guess"}
    s0 = max(coarse, key=lambda c: c[1][0])[0]
    fine = [(s, _eval(T, tpl, s)) for s in np.arange(max(smin, s0 - 0.06), min(smax, s0 + 0.06) + 1e-9, 0.01)]
    fine = [(s, r) for s, r in fine if r]
    s, r = max(fine, key=lambda c: c[1][0])
    tr = trust(r[0])
    if s <= smin + 0.03 or s >= smax - 0.03:   # best match pinned at the search limit = no real match
        tr = "guess"
    return {"scale": float(round(s, 3)), "ncc": r[0], "x": r[1], "y": r[2], "trust": tr}


def head_top(img, xr, rule, rows_frac=0.6):
    """first row (px at 848x480) from the top whose watched x-range is >=15% figure-coloured (rule from scene edge_watch.rule:
    sky is blue-dominant, hair/coat are not). Returns row index (headroom in px) or None if never found in the upper rows_frac."""
    a = np.asarray(img.convert("RGB").resize((W, H), Image.LANCZOS)).astype(int)
    x0, x1 = int(xr[0] * W), int(xr[1] * W)
    r, b = a[:, x0:x1, 0], a[:, x0:x1, 2]
    fig = (r >= rule["min_r"]) & ((r - b) >= rule["r_minus_b_min"])
    frac = fig.mean(1)
    k = np.convolve(frac, np.ones(3) / 3, mode="same")
    for y in range(0, int(H * rows_frac)):
        if k[y] >= 0.15:
            return y
    return None
