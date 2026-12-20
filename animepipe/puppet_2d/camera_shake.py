"""Seeded deterministic 2D camera shake and impact-jolt compositor (animepipe v1.5).

Two operations for PuppetRoute frames, built only on the standard library,
NumPy and Pillow (no OpenCV, no network, no file I/O):

* generate_shake_offsets turns a ShakeSpec into one ShakeOffset per frame.
* apply_shake_to_frame warps one frame by one ShakeOffset.

Shake model
-----------
Frames before impact_frame are perfectly still (all offsets 0, intensity 0).
From the impact frame on, the shake age is k = frame - impact_frame and the
damped impact envelope is

    intensity(k) = exp(-decay * k) * (1 - k / span) ** 2

where span = duration_frames - 1 - impact_frame is the number of frame steps
from the impact frame to the final frame (a single shaken frame keeps
intensity 1.0).
The envelope is exactly 1.0 at the impact frame (the impact-jolt peak) and
exactly 0.0 at the final frame index duration_frames - 1, so the shake always
settles to rest by the end of the shot. decay >= 0 is the exponential damping
rate per frame.

Each axis oscillates as a damped sinusoid:

    dx(k)         = amplitude_x  * intensity(k) * cos(w * k + phase_x)
    dy(k)         = amplitude_y  * intensity(k) * cos(w * k + phase_y)
    dtheta_deg(k) = rotation_deg * intensity(k) * cos(w * k + phase_r)

with w = 2 * pi * frequency_hz / fps and phases drawn from a private
random.Random(seed) instance. The phases therefore depend only on the seed,
the global RNG state is never read or changed, and the same spec always
produces bit-identical offsets.

Frame application model
-----------------------
Pixel coordinates: x grows right, y grows down. A positive dx moves the
picture right, a positive dy moves it down, and a positive dtheta_deg rotates
it clockwise on screen around the frame centre. Pixels are sampled with
inverse mapping and bilinear interpolation. border_mode "clamp" repeats edge
pixels outside the source, "reflect" mirrors at the edges, and "constant"
fills outside pixels with zeros. A zero offset (dx = dy = dtheta_deg = 0)
returns an exact copy of the input.

Outputs keep the input's exact shape and dtype. Arrays may be (H, W) or
(H, W, C) with dtype uint8, uint16, float32 or float64; PIL images are
returned in their original mode. The input is never modified.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

import numpy as np
from PIL import Image

__all__ = [
    "BORDER_MODES",
    "ShakeOffset",
    "ShakeSpec",
    "apply_shake_to_frame",
    "generate_shake_offsets",
]

BORDER_MODES: tuple[str, ...] = ("clamp", "reflect", "constant")

_MAX_FRAMES = 1_000_000
_MAX_AMPLITUDE_PX = 1.0e6
_MAX_ROTATION_DEG = 360.0
_UINT_DTYPES = (np.dtype(np.uint8), np.dtype(np.uint16))
_FLOAT_DTYPES = (np.dtype(np.float32), np.dtype(np.float64))


@dataclass(frozen=True)
class ShakeSpec:
    """Configuration for a seeded impact camera shake.

    amplitude_x and amplitude_y are the peak translation amplitudes in pixels.
    rotation_deg is the peak rotation amplitude in degrees. frequency_hz is the
    oscillation frequency in hertz, decay is the exponential damping rate per
    frame, seed drives the private RNG that picks the axis phases, impact_frame
    is the first shaken frame, duration_frames is the number of offsets
    produced, and fps is the frame rate used to convert frequency to frames.
    """

    amplitude_x: float = 8.0
    amplitude_y: float = 8.0
    rotation_deg: float = 1.0
    frequency_hz: float = 12.0
    decay: float = 0.15
    seed: int = 0
    impact_frame: int = 0
    duration_frames: int = 24
    fps: float = 24.0


@dataclass(frozen=True)
class ShakeOffset:
    """Camera offset for one frame: translation (dx, dy), rotation and intensity."""

    frame: int
    dx: float
    dy: float
    dtheta_deg: float
    intensity: float


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _check_int(name: str, value: object, minimum: int, maximum: int) -> int:
    if not _is_int(value):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if ivalue < minimum or ivalue > maximum:
        raise ValueError(f"{name} must be in [{minimum}, {maximum}], got {ivalue}")
    return ivalue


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


def _resolve_spec(spec: object) -> ShakeSpec:
    if not isinstance(spec, ShakeSpec):
        raise ValueError(f"spec must be a ShakeSpec, got {type(spec).__name__}")
    amp_x = _check_float("amplitude_x", spec.amplitude_x, 0.0, _MAX_AMPLITUDE_PX)
    amp_y = _check_float("amplitude_y", spec.amplitude_y, 0.0, _MAX_AMPLITUDE_PX)
    rot = _check_float("rotation_deg", spec.rotation_deg, 0.0, _MAX_ROTATION_DEG)
    freq = _check_float("frequency_hz", spec.frequency_hz, 0.0, 1.0e6)
    decay = _check_float("decay", spec.decay, 0.0, 1.0e6)
    seed = _check_int("seed", spec.seed, -(2**63), 2**63 - 1)
    duration = _check_int("duration_frames", spec.duration_frames, 1, _MAX_FRAMES)
    impact = _check_int("impact_frame", spec.impact_frame, 0, duration - 1)
    fps = _check_float("fps", spec.fps, 1.0e-3, 1.0e6)
    return ShakeSpec(amp_x, amp_y, rot, freq, decay, seed, impact, duration, fps)


# --------------------------------------------------------------------------- #
# Offset generation
# --------------------------------------------------------------------------- #
def _envelope(k: int, span: int, decay: float) -> float:
    """span is the number of frame steps from impact to the final frame."""
    if span <= 0:
        return 1.0
    if k >= span:
        return 0.0
    taper = 1.0 - k / span
    return float(math.exp(-decay * k) * taper * taper)


def generate_shake_offsets(spec: ShakeSpec) -> tuple[ShakeOffset, ...]:
    """Return duration_frames deterministic ShakeOffsets for spec.

    Frames before impact_frame have zero offsets and zero intensity. The
    impact frame has intensity 1.0 and the last frame has intensity 0.0.
    Invalid specs (non-finite values, negative amplitudes, out-of-range
    frames) raise ValueError.
    """
    res = _resolve_spec(spec)
    rng = random.Random(res.seed)
    phase_x = rng.uniform(0.0, 2.0 * math.pi)
    phase_y = rng.uniform(0.0, 2.0 * math.pi)
    phase_r = rng.uniform(0.0, 2.0 * math.pi)
    omega = 2.0 * math.pi * res.frequency_hz / res.fps
    span = res.duration_frames - 1 - res.impact_frame
    offsets: list[ShakeOffset] = []
    for frame in range(res.duration_frames):
        if frame < res.impact_frame:
            offsets.append(ShakeOffset(frame, 0.0, 0.0, 0.0, 0.0))
            continue
        k = frame - res.impact_frame
        intensity = _envelope(k, span, res.decay)
        angle = omega * k
        offsets.append(
            ShakeOffset(
                frame=frame,
                dx=float(res.amplitude_x * intensity * math.cos(angle + phase_x)),
                dy=float(res.amplitude_y * intensity * math.cos(angle + phase_y)),
                dtheta_deg=float(res.rotation_deg * intensity * math.cos(angle + phase_r)),
                intensity=intensity,
            )
        )
    return tuple(offsets)


# --------------------------------------------------------------------------- #
# Frame application
# --------------------------------------------------------------------------- #
def _check_offset(offset: object) -> tuple[float, float, float]:
    if not isinstance(offset, ShakeOffset):
        raise ValueError(f"offset must be a ShakeOffset, got {type(offset).__name__}")
    dx = _check_float("offset.dx", offset.dx, -_MAX_AMPLITUDE_PX, _MAX_AMPLITUDE_PX)
    dy = _check_float("offset.dy", offset.dy, -_MAX_AMPLITUDE_PX, _MAX_AMPLITUDE_PX)
    theta = _check_float("offset.dtheta_deg", offset.dtheta_deg, -_MAX_ROTATION_DEG * 1.0e3,
                         _MAX_ROTATION_DEG * 1.0e3)
    return dx, dy, theta


def _check_border_mode(border_mode: object) -> str:
    if not isinstance(border_mode, str) or border_mode not in BORDER_MODES:
        raise ValueError(
            f"unsupported border_mode {border_mode!r}; expected one of {list(BORDER_MODES)}"
        )
    return border_mode


def _check_array(arr: np.ndarray) -> None:
    if arr.ndim not in (2, 3):
        raise ValueError(f"frame array must have shape (H, W) or (H, W, C), got {arr.shape}")
    if arr.shape[0] < 1 or arr.shape[1] < 1:
        raise ValueError(f"frame must be non-empty, got shape {arr.shape}")
    if arr.ndim == 3 and not 1 <= arr.shape[2] <= 4:
        raise ValueError(f"frame array channels must be in [1, 4], got {arr.shape[2]}")
    if arr.dtype not in _UINT_DTYPES + _FLOAT_DTYPES:
        raise ValueError(
            f"frame array dtype must be uint8, uint16, float32 or float64, got {arr.dtype}"
        )
    if arr.dtype in _FLOAT_DTYPES and not bool(np.all(np.isfinite(arr))):
        raise ValueError("frame array must contain only finite values")


def _map_index(idx: np.ndarray, size: int, border_mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Map integer indices for a border mode; return (mapped, valid mask)."""
    if border_mode == "clamp":
        return np.clip(idx, 0, size - 1), np.ones(idx.shape, dtype=bool)
    if border_mode == "reflect":
        if size == 1:
            return np.zeros(idx.shape, dtype=np.int64), np.ones(idx.shape, dtype=bool)
        period = 2 * size
        m = np.mod(idx, period)
        m = np.where(m >= size, period - 1 - m, m)
        return m.astype(np.int64), np.ones(idx.shape, dtype=bool)
    valid = (idx >= 0) & (idx < size)
    return np.clip(idx, 0, size - 1), valid


def _warp(src: np.ndarray, dx: float, dy: float, theta_deg: float, border_mode: str) -> np.ndarray:
    """Inverse-map bilinear warp of a float64 (H, W, C) array."""
    height, width = int(src.shape[0]), int(src.shape[1])
    cx = (width - 1) / 2.0
    cy = (height - 1) / 2.0
    theta = math.radians(theta_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    gx = np.arange(width, dtype=np.float64)[None, :] - cx - dx
    gy = np.arange(height, dtype=np.float64)[:, None] - cy - dy
    # Inverse of a clockwise (screen) rotation is counter-clockwise.
    sx = cx + cos_t * gx + sin_t * gy
    sy = cy - sin_t * gx + cos_t * gy
    sx = np.broadcast_to(sx, (height, width))
    sy = np.broadcast_to(sy, (height, width))
    x0 = np.floor(sx).astype(np.int64)
    y0 = np.floor(sy).astype(np.int64)
    wx = (sx - x0)[..., None]
    wy = (sy - y0)[..., None]

    def gather(xi: np.ndarray, yi: np.ndarray) -> np.ndarray:
        mx, vx = _map_index(xi, width, border_mode)
        my, vy = _map_index(yi, height, border_mode)
        vals = src[my, mx]
        if border_mode == "constant":
            vals = np.where((vx & vy)[..., None], vals, 0.0)
        return vals

    top = gather(x0, y0) * (1.0 - wx) + gather(x0 + 1, y0) * wx
    bottom = gather(x0, y0 + 1) * (1.0 - wx) + gather(x0 + 1, y0 + 1) * wx
    return top * (1.0 - wy) + bottom * wy


def _restore_dtype(warped: np.ndarray, dtype: np.dtype) -> np.ndarray:
    if dtype in _UINT_DTYPES:
        info = np.iinfo(dtype)
        return np.rint(np.clip(warped, 0.0, float(info.max))).astype(dtype)
    return warped.astype(dtype)


def apply_shake_to_frame(
    frame_array_or_image: np.ndarray | Image.Image,
    offset: ShakeOffset,
    *,
    border_mode: str = "clamp",
) -> np.ndarray | Image.Image:
    """Apply one shake offset to a frame, preserving exact shape and dtype.

    frame_array_or_image may be a NumPy array shaped (H, W) or (H, W, C) with
    C in [1, 4] and dtype uint8, uint16, float32 or float64, or a PIL image
    whose mode converts losslessly to one of those layouts (L, RGB, RGBA, F). Arrays return arrays and PIL images return PIL images of the same
    mode. Invalid inputs raise ValueError.
    """
    mode = _check_border_mode(border_mode)
    dx, dy, theta = _check_offset(offset)

    pil_mode: str | None = None
    if isinstance(frame_array_or_image, Image.Image):
        pil_mode = frame_array_or_image.mode
        if pil_mode not in ("L", "RGB", "RGBA", "F"):
            raise ValueError(f"unsupported PIL image mode {pil_mode!r}")
        arr = np.asarray(frame_array_or_image)
    elif isinstance(frame_array_or_image, np.ndarray):
        arr = frame_array_or_image
    else:
        raise ValueError(
            "frame must be a NumPy array or PIL image, got "
            f"{type(frame_array_or_image).__name__}"
        )
    _check_array(arr)

    if dx == 0.0 and dy == 0.0 and theta == 0.0:
        out = arr.copy()
    else:
        work = arr.astype(np.float64)
        if work.ndim == 2:
            work = work[..., None]
        warped = _warp(work, dx, dy, theta, mode)
        if arr.ndim == 2:
            warped = warped[..., 0]
        out = _restore_dtype(warped, arr.dtype)

    if pil_mode is None:
        return out
    return Image.fromarray(out, mode=pil_mode)
