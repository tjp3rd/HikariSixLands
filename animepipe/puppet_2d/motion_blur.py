"""Deterministic directional and shutter-angle frame-blend motion blur (animepipe v1.4).

Two complementary motion-blur operations for PuppetRoute frames, built only on
NumPy and Pillow:

* apply_directional_blur smears a single frame along a straight line (a "line
  blur"), approximating the streak left by fast motion in one direction.
* blend_shutter_frames averages neighbouring frames of a sequence over the
  exposure window implied by a camera shutter angle, approximating temporal
  motion blur between rendered frames.

Determinism
-----------
No randomness, clock, network, or file I/O is used. Directional taps are
spaced evenly along the blur line, each tap is sampled with bilinear interpolation using edge clamping,
and all accumulation runs in float64 in a fixed order, so the same inputs
yield bit-identical RGBA pixels on the same library versions. Caller frames
and arrays are never modified; every function returns new images.

Coordinate and angle model
--------------------------
Pixel coordinates: x grows right, y grows down. angle_deg is measured in
degrees clockwise from screen right: 0 points right, 90 points down,
180 points left, 270 points up.

Shutter model
-------------
A shutter angle of S degrees exposes for S / 360 of one frame interval.
The exposure window for output frame i is centred on frame i and spans
S / 360 frame intervals, and frames are reconstructed between integer frame
times by linear interpolation, then integrated over the window. Consequently
0 degrees returns the frame unchanged, and 360 degrees blends one eighth of
each neighbour with three quarters of the current frame.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image

__all__ = [
    "MotionBlurSpec",
    "apply_directional_blur",
    "blend_shutter_frames",
]

_MAX_LENGTH_PX = 4096.0
_MAX_SAMPLES = 1024
_MAX_AUTO_SAMPLES = 256


@dataclass(frozen=True)
class MotionBlurSpec:
    """Configuration for motion blur.

    length_px is the total length of the directional smear in pixels (0 leaves
    the frame unchanged). angle_deg is the smear direction in degrees clockwise
    from screen right. samples is the number of directional taps; 0 selects an
    automatic count based on length_px. centered True smears symmetrically
    around each pixel; False trails the smear backwards, opposite the motion
    direction. shutter_angle_deg is the camera shutter angle in degrees in
    [0, 360] used by blend_shutter_frames.
    """

    length_px: float = 0.0
    angle_deg: float = 0.0
    samples: int = 0
    centered: bool = True
    shutter_angle_deg: float = 180.0


def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _check_float(name: str, value: object, minimum: float, maximum: float) -> float:
    numeric = (int, float, np.floating, np.integer)
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numeric):
        raise ValueError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if fvalue < minimum or fvalue > maximum:
        raise ValueError(f"{name} must be in [{minimum}, {maximum}], got {fvalue}")
    return fvalue


def _resolve_spec(spec: object) -> MotionBlurSpec:
    if not isinstance(spec, MotionBlurSpec):
        raise ValueError(f"spec must be a MotionBlurSpec, got {type(spec).__name__}")
    length = _check_float("length_px", spec.length_px, 0.0, _MAX_LENGTH_PX)
    angle = _check_float("angle_deg", spec.angle_deg, -1.0e6, 1.0e6)
    if not _is_int(spec.samples):
        raise ValueError(f"samples must be an integer, got {spec.samples!r}")
    samples = int(spec.samples)
    if samples < 0 or samples > _MAX_SAMPLES or samples == 1:
        raise ValueError(
            f"samples must be 0 (automatic) or an integer in [2, {_MAX_SAMPLES}], "
            f"got {samples}"
        )
    if not isinstance(spec.centered, (bool, np.bool_)):
        raise ValueError(f"centered must be a bool, got {spec.centered!r}")
    shutter = _check_float("shutter_angle_deg", spec.shutter_angle_deg, 0.0, 360.0)
    return MotionBlurSpec(length, angle % 360.0, samples, bool(spec.centered), shutter)


def _to_rgba_array(frame: object, name: str) -> np.ndarray:
    """Return a new (H, W, 4) uint8 RGBA array copied from frame."""
    if isinstance(frame, Image.Image):
        return np.array(frame.convert("RGBA"), dtype=np.uint8)
    if isinstance(frame, np.ndarray):
        if frame.dtype != np.uint8:
            raise ValueError(f"{name} array must be uint8, got {frame.dtype}")
        if frame.ndim == 2:
            rgb = np.repeat(frame[:, :, None], 3, axis=2)
            alpha = np.full(frame.shape + (1,), 255, dtype=np.uint8)
            return np.concatenate([rgb, alpha], axis=2).astype(np.uint8)
        if frame.ndim == 3 and frame.shape[2] in (3, 4):
            if frame.shape[2] == 4:
                return np.array(frame, dtype=np.uint8)
            alpha = np.full(frame.shape[:2] + (1,), 255, dtype=np.uint8)
            return np.concatenate([frame, alpha], axis=2).astype(np.uint8)
        raise ValueError(
            f"{name} array must have shape (H, W), (H, W, 3) or (H, W, 4), got {frame.shape}"
        )
    raise ValueError(f"{name} must be a PIL image or uint8 ndarray, got {type(frame).__name__}")


def _check_non_empty(arr: np.ndarray, name: str) -> None:
    if arr.shape[0] < 1 or arr.shape[1] < 1:
        raise ValueError(f"{name} must be non-empty, got shape {arr.shape}")


def _premultiply(rgba: np.ndarray) -> np.ndarray:
    out = rgba.astype(np.float64)
    out[..., :3] *= out[..., 3:4] / 255.0
    return out


def _unpremultiply_to_image(premul: np.ndarray) -> Image.Image:
    alpha = np.clip(premul[..., 3], 0.0, 255.0)
    rgb = np.zeros_like(premul[..., :3])
    safe = alpha > 0.0
    rgb[safe] = premul[..., :3][safe] * (255.0 / alpha[safe])[:, None]
    out = np.empty(premul.shape, dtype=np.uint8)
    out[..., :3] = np.rint(np.clip(rgb, 0.0, 255.0)).astype(np.uint8)
    out[..., 3] = np.rint(alpha).astype(np.uint8)
    out[..., :3][out[..., 3] == 0] = 0
    return Image.fromarray(out, "RGBA")


def _bilinear_sample(src: np.ndarray, dx: float, dy: float) -> np.ndarray:
    """Sample src at (x - dx, y - dy) for every pixel, clamping at the edges."""
    height, width = int(src.shape[0]), int(src.shape[1])
    xs = np.clip(np.arange(width, dtype=np.float64) - dx, 0.0, float(width - 1))
    ys = np.clip(np.arange(height, dtype=np.float64) - dy, 0.0, float(height - 1))
    x0 = np.floor(xs).astype(np.int64)
    y0 = np.floor(ys).astype(np.int64)
    x1 = np.minimum(x0 + 1, width - 1)
    y1 = np.minimum(y0 + 1, height - 1)
    wx = (xs - x0)[None, :, None]
    wy = (ys - y0)[:, None, None]
    top = src[y0][:, x0] * (1.0 - wx) + src[y0][:, x1] * wx
    bottom = src[y1][:, x0] * (1.0 - wx) + src[y1][:, x1] * wx
    return top * (1.0 - wy) + bottom * wy


def _auto_samples(length: float) -> int:
    return int(min(_MAX_AUTO_SAMPLES, max(2, math.ceil(length * 2.0) + 1)))


def _tap_offsets(length: float, samples: int, centered: bool) -> list[float]:
    offsets: list[float] = []
    for k in range(samples):
        t = k / (samples - 1)
        offsets.append((t - 0.5) * length if centered else -t * length)
    return offsets


def apply_directional_blur(
    frame: Image.Image | np.ndarray, spec: MotionBlurSpec
) -> Image.Image:
    """Apply a straight-line directional motion blur to one frame.

    frame may be a PIL image (any mode) or a uint8 ndarray shaped (H, W),
    (H, W, 3) or (H, W, 4). Returns a new RGBA PIL image of the same size; the
    input is never modified. A length_px of 0 returns an RGBA copy of frame.
    Blending is done on premultiplied alpha so transparent edges do not bleed
    colour.
    """
    res = _resolve_spec(spec)
    rgba = _to_rgba_array(frame, "frame")
    _check_non_empty(rgba, "frame")
    if res.length_px == 0.0:
        return Image.fromarray(rgba.copy(), "RGBA")
    samples = res.samples if res.samples else _auto_samples(res.length_px)
    theta = math.radians(res.angle_deg)
    dir_x = math.cos(theta)
    dir_y = math.sin(theta)
    premul = _premultiply(rgba)
    acc = np.zeros_like(premul)
    offsets = _tap_offsets(res.length_px, samples, res.centered)
    for offset in offsets:
        acc += _bilinear_sample(premul, dir_x * offset, dir_y * offset)
    acc /= float(len(offsets))
    return _unpremultiply_to_image(acc)


def _tent_integral(lo: float, hi: float, j: int) -> float:
    """Integral over [lo, hi] of the linear-interpolation tent weight centred at j."""
    total = 0.0
    # Rising part on [j - 1, j]: weight = t - (j - 1).
    a, b = max(lo, j - 1.0), min(hi, float(j))
    if b > a:
        total += ((b - (j - 1.0)) ** 2 - (a - (j - 1.0)) ** 2) / 2.0
    # Falling part on [j, j + 1]: weight = (j + 1) - t.
    a, b = max(lo, float(j)), min(hi, j + 1.0)
    if b > a:
        total += (((j + 1.0) - a) ** 2 - ((j + 1.0) - b) ** 2) / 2.0
    return total


def _shutter_weights(index: int, count: int, window: float) -> dict[int, float]:
    """Weights of source frames for output frame index over a centred exposure window.

    Frames outside [0, count - 1] are folded onto the nearest end frame (clamp).
    """
    half = window / 2.0
    lo, hi = index - half, index + half
    weights: dict[int, float] = {}
    for j in range(int(math.floor(lo)) - 1, int(math.ceil(hi)) + 2):
        w = _tent_integral(lo, hi, j)
        if w > 0.0:
            clamped = min(count - 1, max(0, j))
            weights[clamped] = weights.get(clamped, 0.0) + w / window
    return weights


def blend_shutter_frames(
    frames: Sequence[Image.Image | np.ndarray], spec: MotionBlurSpec
) -> list[Image.Image]:
    """Blend a frame sequence with shutter-angle temporal motion blur.

    Each frame may be a PIL image (any mode) or a uint8 ndarray shaped (H, W),
    (H, W, 3) or (H, W, 4); all frames must share one size. Returns a new list
    of RGBA PIL images, one per input frame. Frames beyond either end of the
    sequence are clamped to the nearest end frame. A shutter angle of 0 returns
    RGBA copies of the inputs. Inputs are never modified.
    """
    res = _resolve_spec(spec)
    if isinstance(frames, (str, bytes, np.ndarray, Image.Image)) or not isinstance(
        frames, Sequence
    ):
        raise ValueError(f"frames must be a sequence of frames, got {type(frames).__name__}")
    if len(frames) == 0:
        raise ValueError("frames must contain at least one frame")
    arrays: list[np.ndarray] = []
    for i, frame in enumerate(frames):
        arr = _to_rgba_array(frame, f"frames[{i}]")
        _check_non_empty(arr, f"frames[{i}]")
        if arrays and arr.shape != arrays[0].shape:
            raise ValueError(
                f"frames[{i}] has shape {arr.shape}, expected {arrays[0].shape}"
            )
        arrays.append(arr)
    if res.shutter_angle_deg == 0.0:
        return [Image.fromarray(arr.copy(), "RGBA") for arr in arrays]
    window = res.shutter_angle_deg / 360.0
    premul = [_premultiply(arr) for arr in arrays]
    count = len(arrays)
    out: list[Image.Image] = []
    for i in range(count):
        weights = _shutter_weights(i, count, window)
        acc = np.zeros_like(premul[0])
        total = 0.0
        for j in sorted(weights):
            acc += premul[j] * weights[j]
            total += weights[j]
        acc /= total
        out.append(_unpremultiply_to_image(acc))
    return out
