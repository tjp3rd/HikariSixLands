"""PuppetRoute renderer (animepipe v0).

Deterministic 2D rendering for three ``PuppetRoute`` modes selected by
``contract["puppet"]["mode"]``:

* ``harmony_hold`` - zero-credit dramatic still hold: one crisp composite frame
  (background plate + character sprite) with an optional subtle camera drift/zoom.
* ``parallax``     - 2-layer parallax: background plate and foreground character
  sprite pan at different rates (``camera_pan_px``).
* ``dialogue``     - 2-layer parallax + deterministic 3-shape ``kuchi-paku`` mouth
  flap (WAV amplitude envelope, or a fixed-seed PRNG pattern when silent) and a
  deterministic periodic eye blink.

Determinism rules (``stochastic: False``):
* Only integer-pixel placement and integer nearest-neighbour scaling are used, so
  no floating-point resampling can differ between runs or platforms.
* Every random draw comes from ``numpy.random.default_rng(seed)``.
* ``cadence`` (``on_1s`` / ``on_2s`` / ``on_3s``) holds each drawing for 1 / 2 / 3
  frames; the source frame is ``k - (k % hold)``.
* Frames are piped as raw RGB to ffmpeg with bit-exact flags and a single thread.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import threading
import wave
from datetime import datetime, timezone
from pathlib import Path

from animepipe.cache.dag_cache import contract_input_hash, hash_bytes, hash_file
from typing import Any

import numpy as np
from PIL import Image
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

STAGE = "puppet_2d"
PUPPET_MODES = ("harmony_hold", "parallax", "dialogue")
CADENCE_HOLD = {"on_1s": 1, "on_2s": 2, "on_3s": 3}
MOUTH_SHAPES = ("closed", "half", "open")

_BG_PARALLAX_RATE = 0.5  # background moves at half the foreground pan rate
_DEFAULT_BLINK_PERIOD_S = 3.0
_DEFAULT_BLINK_HOLD_S = 0.125


class PuppetRenderError(ValueError):
    """Raised when a ShotContract cannot be rendered by PuppetRoute."""


# --------------------------------------------------------------------------- #
# Input helpers
# --------------------------------------------------------------------------- #

ENCODE_TIMEOUT_S = 900
PROBE_TIMEOUT_S = 60
DECODE_TIMEOUT_S = 300

class _DeadlineWatchdog:
    """Kill a child process if it has not finished within timeout_s (deadline watchdog).

    Guards blocking pipe reads/writes that happen before proc.wait(timeout=...).
    Call cancel() in a finally block; expired is True when the deadline fired.
    """

    def __init__(self, proc: subprocess.Popen, timeout_s: float) -> None:
        self.proc = proc
        self.timeout_s = float(timeout_s)
        self._expired = threading.Event()
        self._timer = threading.Timer(self.timeout_s, self._expire)
        self._timer.daemon = True

    def _expire(self) -> None:
        self._expired.set()
        try:
            self.proc.kill()
        except OSError:
            pass

    def start(self) -> "_DeadlineWatchdog":
        self._timer.start()
        return self

    def cancel(self) -> None:
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self._expired.is_set()


def _resolve_path(value: str | Path, base_dir: Path | None) -> Path:
    p = Path(value)
    if not p.is_absolute() and base_dir is not None:
        p = Path(base_dir) / p
    return p


def _puppet_cfg(contract: dict) -> dict:
    cfg = contract.get("puppet")
    return dict(cfg) if isinstance(cfg, dict) else {}


def _pack_root(contract: dict, base_dir: Path | None) -> Path | None:
    """Resolve the AssetPack directory named by ``contract["asset_pack"]``."""
    pack = contract.get("asset_pack")
    if isinstance(pack, dict):
        pack = pack.get("path") or pack.get("pack_dir")
    if not isinstance(pack, (str, Path)) or not str(pack):
        return None
    root = _resolve_path(pack, base_dir)
    if root.is_file():
        root = root.parent
    return root if root.is_dir() else None


def _sheet_slots(root: Path) -> list[tuple[str, str, Path]]:
    """Return (category, slot_name, path) for every AssetPack slot (sheet.json or folders)."""
    sheet_path = root / "sheet.json"
    out: list[tuple[str, str, Path]] = []
    if sheet_path.is_file():
        try:
            sheet = json.loads(sheet_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PuppetRenderError(f"cannot read AssetPack sheet {sheet_path}: {exc}") from exc
        for cat in ("props", "deltas", "angles", "expressions"):
            slots = sheet.get(cat) or {}
            if isinstance(slots, dict):
                for name in sorted(slots):
                    out.append((cat, name, root / slots[name]))
        return out
    for cat in ("props", "deltas", "angles", "expressions"):
        folder = root / cat
        if folder.is_dir():
            for f in sorted(folder.iterdir(), key=lambda q: q.name):
                if f.is_file() and f.suffix.lower() in (".png", ".webp", ".jpg", ".jpeg"):
                    out.append((cat, f.stem, f))
    return out


def _pack_layer(contract: dict, base_dir: Path | None, role: str) -> Path | None:
    """Find a PuppetRoute layer inside the AssetPack by slot-name convention.

    ``role`` is ``background`` (slot named background / bg / *_background / *_bg, else the
    first ``props`` slot) or ``foreground`` (slot named foreground / character / sprite /
    fg, else the first ``angles`` slot).
    """
    root = _pack_root(contract, base_dir)
    if root is None:
        return None
    slots = _sheet_slots(root)
    if role == "background":
        names, fallback_cat = ("background", "bg"), "props"
    else:
        names, fallback_cat = ("foreground", "character", "sprite", "fg"), "angles"
    for _cat, name, path in slots:
        low = name.lower()
        if low in names or any(low.endswith("_" + n) for n in names):
            return path
    for cat, _name, path in slots:
        if cat == fallback_cat:
            return path
    return None


def _asset_lookup(contract: dict, keys: tuple[str, ...], role: str | None = None,
                  base_dir: Path | None = None) -> Any:
    """Find an explicit layer path in the contract, else fall back to the AssetPack."""
    cfg = _puppet_cfg(contract)
    sources: list[dict] = [cfg]
    for container_key in ("assets", "layers"):
        container = contract.get(container_key)
        if isinstance(container, dict):
            sources.append(container)
    for src in sources:
        for key in keys:
            val = src.get(key)
            if isinstance(val, dict):
                val = val.get("path")
            if isinstance(val, (str, Path)) and str(val):
                return val
    if role is not None:
        return _pack_layer(contract, base_dir, role)
    return None


def _load_rgba(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGBA"), dtype=np.uint8).copy()


def _scale_nearest_int(arr: np.ndarray, factor: int) -> np.ndarray:
    if factor <= 1:
        return arr
    return np.repeat(np.repeat(arr, factor, axis=0), factor, axis=1)


def _cover_background(arr: np.ndarray, width: int, height: int, margin_x: int) -> np.ndarray:
    """Scale the background (integer factor, nearest) to cover the frame plus pan margin."""
    need_w = width + 2 * margin_x
    h, w = arr.shape[:2]
    factor = max(1, math.ceil(need_w / w), math.ceil(height / h))
    arr = _scale_nearest_int(arr, factor)
    alpha = arr[..., 3:4].astype(np.uint16)
    rgb = (arr[..., :3].astype(np.uint16) * alpha + 127) // 255
    return rgb.astype(np.uint8)


# --------------------------------------------------------------------------- #
# Compositing primitives (integer only)
# --------------------------------------------------------------------------- #
def _paste_rgba(canvas: np.ndarray, sprite: np.ndarray, x: int, y: int) -> None:
    """Alpha-composite ``sprite`` onto RGB ``canvas`` with top-left at (x, y); clipped."""
    ch, cw = canvas.shape[:2]
    sh, sw = sprite.shape[:2]
    x0, y0 = max(x, 0), max(y, 0)
    x1, y1 = min(x + sw, cw), min(y + sh, ch)
    if x0 >= x1 or y0 >= y1:
        return
    src = sprite[y0 - y : y1 - y, x0 - x : x1 - x]
    dst = canvas[y0:y1, x0:x1]
    a = src[..., 3:4].astype(np.uint16)
    blended = (src[..., :3].astype(np.uint16) * a + dst.astype(np.uint16) * (255 - a) + 127) // 255
    dst[...] = blended.astype(np.uint8)


def _fill_rect(canvas: np.ndarray, x0: int, y0: int, x1: int, y1: int, color: np.ndarray) -> None:
    ch, cw = canvas.shape[:2]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(cw, x1), min(ch, y1)
    if x0 < x1 and y0 < y1:
        canvas[y0:y1, x0:x1] = color


# --------------------------------------------------------------------------- #
# Dialogue drivers: mouth envelope + blink schedule
# --------------------------------------------------------------------------- #
def read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    """Read a PCM WAV with stdlib ``wave``; return (float mono samples in [-1, 1], rate)."""
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
    elif width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        vals = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        vals = np.where(vals >= 1 << 23, vals - (1 << 24), vals)
        data = vals.astype(np.float64) / float(1 << 23)
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float64) / float(1 << 31)
    else:
        raise PuppetRenderError(f"unsupported WAV sample width: {width} bytes")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def mouth_shapes_from_wav(path: Path, frame_count: int, fps: int, hold: int) -> list[str]:
    """Map per-drawing RMS amplitude to the 3 kuchi-paku shapes (closed / half / open)."""
    samples, rate = read_wav_mono(path)
    drawing_rms: dict[int, float] = {}
    for k in range(0, frame_count, hold):
        start = int(round(k * rate / fps))
        end = int(round(min(k + hold, frame_count) * rate / fps))
        seg = samples[start:end]
        drawing_rms[k] = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0
    peak = max(drawing_rms.values()) if drawing_rms else 0.0
    shapes: list[str] = []
    for k in range(frame_count):
        src = k - (k % hold)
        level = drawing_rms[src] / peak if peak > 0 else 0.0
        if level < 0.15:
            shapes.append("closed")
        elif level < 0.55:
            shapes.append("half")
        else:
            shapes.append("open")
    return shapes


def mouth_shapes_silent(seed: int, frame_count: int, hold: int) -> list[str]:
    """Silent dialogue: deterministic mouth pattern from the fixed-seed PRNG."""
    rng = np.random.default_rng(seed)
    n_drawings = (frame_count + hold - 1) // hold
    picks = rng.integers(0, 3, size=n_drawings)
    return [MOUTH_SHAPES[int(picks[k // hold])] for k in range(frame_count)]


def blink_schedule(
    frame_count: int, fps: int, hold: int, period_s: float, blink_hold_s: float
) -> list[bool]:
    """True on frames where the eyes are closed. Periodic, cadence-aligned, deterministic."""
    period = max(hold, int(round(period_s * fps)))
    length = max(hold, int(round(blink_hold_s * fps)))
    length = min(length, period - 1) if period > 1 else 1
    out = []
    for k in range(frame_count):
        src = k - (k % hold)
        phase = src % period
        # Each blink sits at the end of a period; never on the very first drawing.
        out.append(src > 0 and phase >= period - length)
    return out


# --------------------------------------------------------------------------- #
# Frame rendering
# --------------------------------------------------------------------------- #
def _frame_count(duration_s: float, fps: int) -> int:
    return max(1, int(math.floor(duration_s * fps + 0.5)))


def _progress(k: int, frame_count: int) -> float:
    return 0.0 if frame_count <= 1 else k / (frame_count - 1)


def _base_canvas(
    bg: np.ndarray | None, width: int, height: int, x_off: int
) -> np.ndarray:
    if bg is None:
        return np.zeros((height, width, 3), dtype=np.uint8)
    bh, bw = bg.shape[:2]
    x = min(max((bw - width) // 2 + x_off, 0), bw - width)
    y = (bh - height) // 2
    return bg[y : y + height, x : x + width].copy()


def _fg_anchor(cfg: dict, fg: np.ndarray, width: int, height: int) -> tuple[int, int]:
    fh, fw = fg.shape[:2]
    pos = cfg.get("foreground_position")
    if isinstance(pos, (list, tuple)) and len(pos) == 2:
        return int(pos[0]), int(pos[1])
    return (width - fw) // 2, height - fh  # centred horizontally, standing on the bottom edge


def _render_parallax(
    bg,
    fg,
    width,
    height,
    n,
    hold,
    pan,
    cfg,
    mouths,
    blinks,
    mouth_sprites,
    eyes_closed,
    extra_speaker_mouths=None,
) -> list[np.ndarray]:
    frames = []
    for k in range(n):
        src = k - (k % hold)
        t = _progress(src, n)
        fg_shift = int(round(-pan * t))  # camera pans right => content slides left
        bg_shift = int(round(-pan * _BG_PARALLAX_RATE * t))
        canvas = _base_canvas(bg, width, height, bg_shift)
        if fg is not None:
            x, y = _fg_anchor(cfg, fg, width, height)
            x += fg_shift
            _paste_rgba(canvas, fg, x, y)
            if extra_speaker_mouths is not None:
                for sp_shapes, sp_box in extra_speaker_mouths:
                    sp_shape = sp_shapes[k]
                    if sp_shape is not None:
                        sp_cfg = {**cfg, "mouth_box": sp_box} if sp_box is not None else cfg
                        _draw_mouth(canvas, fg, x, y, sp_shape, sp_cfg, mouth_sprites.get(sp_shape))
                if blinks[k]:
                    _draw_blink(canvas, fg, x, y, cfg, eyes_closed)
            elif mouths[k] is not None:
                _draw_mouth(canvas, fg, x, y, mouths[k], cfg, mouth_sprites.get(mouths[k]))
                if blinks[k]:
                    _draw_blink(canvas, fg, x, y, cfg, eyes_closed)
        frames.append(canvas)
    return frames


def _zoom_level(composite: np.ndarray, width: int, height: int, level: int) -> np.ndarray:
    """harmony_hold drift frame for one zoom ``level`` without materialising the upscaled image.

    Pixel-exact equivalent of: nearest-upscale ``composite`` by ``_ZOOM_STEPS + level``,
    centre-crop a ``width * _ZOOM_STEPS`` x ``height * _ZOOM_STEPS`` window, then take every
    ``_ZOOM_STEPS``-th pixel starting at ``_ZOOM_STEPS // 2``. Index arithmetic replaces the
    huge intermediate array (a 32x upscale of a 1080p frame would need several GB).
    """
    s = _ZOOM_STEPS
    f = s + level
    bh, bw = composite.shape[0] * f, composite.shape[1] * f
    y0 = (bh - height * s) // 2
    x0 = (bw - width * s) // 2
    half = s // 2
    rows = (y0 + half + s * np.arange(height)) // f
    cols = (x0 + half + s * np.arange(width)) // f
    return composite[rows][:, cols].copy()


_ZOOM_STEPS = 16  # harmony_hold drift: integer zoom levels, exact integer upscale + centre crop


def _render_harmony_hold(bg, fg, width, height, n, hold, drift: bool) -> list[np.ndarray]:
    composite = _base_canvas(bg, width, height, 0)
    if fg is not None:
        fh, fw = fg.shape[:2]
        _paste_rgba(composite, fg, (width - fw) // 2, height - fh)
    frames = []
    cache: dict[int, np.ndarray] = {}
    for k in range(n):
        src = k - (k % hold)
        t = _progress(src, n) if drift else 0.0
        level = int(math.floor(t * _ZOOM_STEPS + 1e-9))
        if level not in cache:
            if level <= 0:
                cache[level] = composite
            else:
                cache[level] = _zoom_level(composite, width, height, level)
        frames.append(cache[level].copy())
    return frames


def _feature_box(cfg: dict, key: str, fg: np.ndarray, default: tuple[float, float, float, float]):
    fh, fw = fg.shape[:2]
    spec = cfg.get(key)
    if isinstance(spec, dict):
        cx = float(spec.get("x", default[0] * fw))
        cy = float(spec.get("y", default[1] * fh))
        w = float(spec.get("w", default[2] * fw))
        h = float(spec.get("h", default[3] * fh))
    elif isinstance(spec, (list, tuple)) and len(spec) == 4:
        cx, cy, w, h = (float(v) for v in spec)
    else:
        cx, cy, w, h = default[0] * fw, default[1] * fh, default[2] * fw, default[3] * fh
    return int(round(cx)), int(round(cy)), max(2, int(round(w))), max(1, int(round(h)))


def _draw_mouth(canvas, fg, fx, fy, shape: str, cfg: dict, sprite: np.ndarray | None) -> None:
    cx, cy, w, h = _feature_box(cfg, "mouth_box", fg, (0.5, 0.30, 0.18, 0.10))
    cx, cy = cx + fx, cy + fy
    if sprite is not None:
        sh, sw = sprite.shape[:2]
        _paste_rgba(canvas, sprite, cx - sw // 2, cy - sh // 2)
        return
    dark = np.array([28, 12, 14], dtype=np.uint8)
    if shape not in MOUTH_SHAPES:
        from animepipe.performance import viseme_to_puppet

        shape = viseme_to_puppet(shape)
    if shape == "closed":
        _fill_rect(canvas, cx - w // 2, cy, cx + w // 2, cy + max(1, h // 4), dark)
    elif shape == "half":
        _fill_rect(canvas, cx - w // 2, cy - h // 4, cx + w // 2, cy + h // 4 + 1, dark)
    else:  # open
        _fill_rect(canvas, cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2 + 1, dark)


def _draw_blink(canvas, fg, fx, fy, cfg: dict, sprite: np.ndarray | None) -> None:
    fh, fw = fg.shape[:2]
    if sprite is not None:
        sh, sw = sprite.shape[:2]
        _paste_rgba(canvas, sprite, fx + (fw - sw) // 2, fy)
        return
    lid = np.array(cfg.get("eyelid_rgb", [40, 30, 28]), dtype=np.uint8)
    for key, dx in (("eye_left_box", -0.12), ("eye_right_box", 0.12)):
        cx, cy, w, h = _feature_box(cfg, key, fg, (0.5 + dx, 0.20, 0.10, 0.05))
        cx, cy = cx + fx, cy + fy
        ch, cw = canvas.shape[:2]
        tone = canvas[min(max(cy - h, 0), ch - 1), min(max(cx, 0), cw - 1)].copy()
        _fill_rect(canvas, cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2 + 1, tone)
        _fill_rect(canvas, cx - w // 2, cy, cx + w // 2, cy + max(1, h // 4), lid)


def _render_frames(contract: dict, base_dir: Path | None) -> tuple[list[np.ndarray], dict]:
    shot_id = contract.get("shot_id")
    if not isinstance(shot_id, str) or not shot_id:
        raise PuppetRenderError("contract.shot_id is required")
    cfg = _puppet_cfg(contract)
    mode = cfg.get("mode", contract.get("puppet_mode"))
    if mode not in PUPPET_MODES:
        raise PuppetRenderError(f"puppet.mode must be one of {PUPPET_MODES}, got {mode!r}")

    fps = int(contract.get("fps", 24))
    if fps <= 0:
        raise PuppetRenderError("fps must be positive")
    res = contract.get("resolution") or {}
    width, height = int(res.get("width", 1920)), int(res.get("height", 1080))
    if width <= 0 or height <= 0:
        raise PuppetRenderError("resolution width/height must be positive")
    if width % 2 or height % 2:
        raise PuppetRenderError("resolution width/height must be even for yuv420p encoding")
    duration_s = float(contract.get("duration_s", 2.0))
    if duration_s <= 0:
        raise PuppetRenderError("duration_s must be positive")
    cadence = contract.get("cadence", "on_1s")
    if cadence not in CADENCE_HOLD:
        raise PuppetRenderError(f"cadence must be one of {tuple(CADENCE_HOLD)}, got {cadence!r}")
    hold = CADENCE_HOLD[cadence]
    seed = int(contract.get("seed", 0))
    n = _frame_count(duration_s, fps)

    pan = cfg.get("camera_pan_px", contract.get("camera_pan_px", 0))
    if isinstance(pan, (list, tuple)):
        pan = pan[0] if pan else 0
    pan = int(round(float(pan or 0)))
    if mode == "parallax" and pan == 0:
        pan = width // 8  # a parallax shot with no declared pan still separates the layers
    pan_margin = abs(pan) if mode in ("parallax", "dialogue") else 0

    bg_path = _asset_lookup(contract, ("background_path", "background", "bg_path", "bg"), "background", base_dir)
    fg_path = _asset_lookup(
        contract,
        ("foreground_path", "foreground", "character_path", "sprite_path", "fg_path", "fg"),
        "foreground",
        base_dir,
    )
    if bg_path is None and fg_path is None:
        raise PuppetRenderError("PuppetRoute needs a background plate and/or a foreground sprite")
    bg = None
    if bg_path is not None:
        bg_file = _resolve_path(bg_path, base_dir)
        if not bg_file.is_file():
            raise PuppetRenderError(f"background plate not found: {bg_file}")
        bg = _cover_background(_load_rgba(bg_file), width, height, pan_margin + 2)
    fg = None
    if fg_path is not None:
        fg_file = _resolve_path(fg_path, base_dir)
        if not fg_file.is_file():
            raise PuppetRenderError(f"foreground sprite not found: {fg_file}")
        fg = _load_rgba(fg_file)

    meta: dict[str, Any] = {"mode": mode, "cadence": cadence, "frame_count": n, "fps": fps}

    if mode == "harmony_hold":
        drift = cfg.get("camera_drift", contract.get("camera_drift", True))
        frames = _render_harmony_hold(bg, fg, width, height, n, hold, bool(drift))
        meta["camera_drift"] = bool(drift)
        return frames, meta

    blinks = [False] * n
    mouths: list[str | None] = [None] * n
    mouth_sprites: dict[str, np.ndarray] = {}
    eyes_closed = None
    extra_speaker_mouths = None
    if mode == "dialogue":
        lip_sync = contract.get("lip_sync")
        use_track_driver = (
            isinstance(lip_sync, dict)
            and lip_sync.get("enabled", True) is not False
            and lip_sync.get("driver") == "track"
        )
        if use_track_driver:
            from animepipe.puppet_2d.track_driver import drive_mouths_from_contract

            drive = drive_mouths_from_contract(contract, cfg, base_dir, n, fps, hold)
            mouths = list(drive.primary_mouths)
            mouth_sprites = dict(drive.sprites)
            meta["mouth_driver"] = drive.mouth_driver
            meta["mouth_detail_level"] = "extended" if drive.use_extended else "basic_3"
            meta["speakers"] = [
                {
                    "speaker_id": sp.speaker_id,
                    "visible": sp.visible,
                    "mouth_occluded": sp.mouth_occluded,
                    "mouth_target": sp.mouth_target,
                    "shapes": list(sp.shapes),
                }
                for sp in drive.speakers
            ]
            visible_speakers = [sp for sp in drive.speakers if sp.visible is not False]
            if len(visible_speakers) > 1 or (
                len(visible_speakers) == 1 and visible_speakers[0].mouth_box is not None
            ):
                extra_speaker_mouths = [
                    (sp.shapes, sp.mouth_box) for sp in visible_speakers
                ]
        else:
            audio = contract.get("audio") or {}
            audio_path = audio.get("path") if isinstance(audio, dict) else None
            audio_file = _resolve_path(audio_path, base_dir) if audio_path else None
            if audio_file is not None and audio_file.is_file():
                mouths = list(mouth_shapes_from_wav(audio_file, n, fps, hold))
                meta["mouth_driver"] = "wav_envelope"
            else:
                mouths = mouth_shapes_silent(seed, n, hold)
                meta["mouth_driver"] = "seeded_prng"
            for shape in MOUTH_SHAPES:
                p = cfg.get(f"mouth_{shape}_path")
                if p:
                    mouth_sprites[shape] = _load_rgba(_resolve_path(p, base_dir))
        blinks = blink_schedule(
            n,
            fps,
            hold,
            float(cfg.get("blink_period_s", _DEFAULT_BLINK_PERIOD_S)),
            float(cfg.get("blink_hold_s", _DEFAULT_BLINK_HOLD_S)),
        )
        if cfg.get("eyes_closed_path"):
            eyes_closed = _load_rgba(_resolve_path(cfg["eyes_closed_path"], base_dir))
    frames = _render_parallax(
        bg,
        fg,
        width,
        height,
        n,
        hold,
        pan,
        cfg,
        mouths,
        blinks,
        mouth_sprites,
        eyes_closed,
        extra_speaker_mouths=extra_speaker_mouths,
    )
    return frames, meta


# --------------------------------------------------------------------------- #
# Encoding
# --------------------------------------------------------------------------- #
def encode_frames_mp4(frames: list[np.ndarray], fps: int, out_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise PuppetRenderError("ffmpeg not found on PATH")
    h, w = frames[0].shape[:2]
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
        "-an", "-c:v", "libx264", "-preset", "medium", "-qp", "0",
        "-pix_fmt", "yuv420p", "-threads", "1",
        "-flags:v", "+bitexact", "-fflags", "+bitexact",
        "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
        "-map_metadata", "-1",
        "-movflags", "+faststart",
        str(out_path),
    ]
    proc = subprocess.Popen(pin_ffmpeg_args(cmd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    watchdog = _DeadlineWatchdog(proc, ENCODE_TIMEOUT_S).start()
    try:
        try:
            for fr in frames:
                proc.stdin.write(np.ascontiguousarray(fr, dtype=np.uint8).tobytes())
            proc.stdin.close()
        except BrokenPipeError:
            pass
        err = proc.stderr.read() if proc.stderr else b""
    finally:
        watchdog.cancel()
    if watchdog.expired:
        proc.wait(timeout=ENCODE_TIMEOUT_S)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None and not pipe.closed:
                pipe.close()
        raise PuppetRenderError(f"ffmpeg encode timed out after {ENCODE_TIMEOUT_S:g} s")
    try:
        rc = proc.wait(timeout=ENCODE_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.wait()
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
        raise PuppetRenderError(f"ffmpeg encode timed out after {ENCODE_TIMEOUT_S:g} s") from exc
    # Close the captured pipes explicitly so no unclosed-file ResourceWarning leaks.
    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            pipe.close()
    if rc != 0:
        raise PuppetRenderError(f"ffmpeg encode failed ({rc}): {err.decode(errors='replace')}")


def decode_frame_hashes(video_path: Path) -> list[str]:
    """Decode a video to RGB frames and return the sha256 of each frame's pixels."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise PuppetRenderError("ffmpeg not found on PATH")
    probe = subprocess.run(
        pin_ffmpeg_args(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "json", str(video_path)]),
        capture_output=True, check=True, text=True, timeout=PROBE_TIMEOUT_S,
    )
    st = json.loads(probe.stdout)["streams"][0]
    w, h = int(st["width"]), int(st["height"])
    raw = subprocess.run(
        pin_ffmpeg_args([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(video_path),
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]),
        capture_output=True, check=True, timeout=DECODE_TIMEOUT_S,
    ).stdout
    size = w * h * 3
    return [hash_bytes(raw[i : i + size]) for i in range(0, len(raw) - size + 1, size)]




# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def render_puppet_shot(contract: dict, output_dir: Path, base_dir: Path | None = None) -> dict:
    """Render a PuppetRoute shot and return a StageReceipt-compatible dict.

    ``base_dir`` optionally resolves relative asset paths (defaults to
    ``contract["_contract_dir"]`` when present, else the current directory).
    """
    output_dir = Path(output_dir)
    if base_dir is None and contract.get("_contract_dir"):
        base_dir = Path(contract["_contract_dir"])
    shot_id = contract.get("shot_id")
    receipt: dict[str, Any] = {
        "shot_id": shot_id,
        "stage": STAGE,
        "input_hash": contract_input_hash(contract),
        "output_paths": [],
        "output_hashes": [],
        "stochastic": False,
        "passed": False,
        "errors": [],
        "cost_usd": 0.0,
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    try:
        frames, meta = _render_frames(contract, base_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        out_path = output_dir / f"{shot_id}_puppet.mp4"
        encode_frames_mp4(frames, meta["fps"], out_path)
        receipt["output_paths"] = [str(out_path)]
        receipt["output_hashes"] = [hash_file(out_path)]
        receipt["passed"] = True
    except Exception as exc:  # report as a failed receipt instead of crashing the runner
        receipt["errors"].append(f"{type(exc).__name__}: {exc}")
    return receipt
