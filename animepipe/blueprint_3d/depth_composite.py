"""Deterministic Z-depth atmospheric fog and depth-of-field compositor (NumPy + Pillow, $0, offline).

Two pure per-frame compositing operations for Blueprint 3D renders, driven by a
single-channel Z-depth map:

* ``apply_depth_fog``: blends pixels toward a fog colour as depth increases.
  Fog is an opt-in, per-place choice: ``DepthCompSpec.fog_strength`` defaults to
  ``0.0``, so the default spec (and ``spec=None``) returns an unchanged copy of
  the frame. Clear air with crisp distance is the default look.
* ``apply_depth_dof``: depth-of-field blur whose radius grows with the distance
  of each pixel's depth from the focus band. The in-focus subject keeps its
  original pixels.

Depth convention
----------------
Depth values are normalized to ``[0, 1]`` where ``0`` is nearest to the camera
and ``1`` is farthest (the same ordering as a normalized Blender Z pass). Set
``DepthCompSpec.invert_depth=True`` for maps where white means near.

Depth-of-field algorithm
-----------------------
The circle-of-confusion (CoC) radius is ``0`` inside
``[focus_depth - focus_range, focus_depth + focus_range]`` and grows linearly
with the depth distance outside that band, reaching ``max_blur_radius`` at the
farthest out-of-band depth on each side. The blurred frame is built as a stack
of pre-blurred levels (radii evenly spaced from 0 to ``max_blur_radius``). Each
pixel takes the level matching its CoC radius. Levels are blended from sharp to
blurry, and each level contributes only where its own blur radius does not
exceed the pixel's CoC. This keeps sharp foreground pixels from bleeding into
blurred backgrounds. Each blur is a normalized Gaussian with replicate
(edge-clamped) padding, computed with separable kernels.

Determinism and safety
----------------------
All math is float64 in a fixed order, results are quantized to uint8 with
round-half-up, and there is no randomness, clock, network, or file I/O. Inputs
(PIL images or ndarrays) are only read, never mutated. Output keeps the input's
container type, mode (RGB or RGBA), and alpha channel.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from PIL import Image

__all__ = [
    "DepthCompSpec",
    "apply_depth_dof",
    "apply_depth_fog",
]

FloatArray = NDArray[np.float64]

_MAX_BLUR_RADIUS = 64.0
_MAX_BLUR_LEVELS = 33
_GAUSS_TRUNCATE = 3.0
_SUPPORTED_MODES = ("RGB", "RGBA")


@dataclass(frozen=True)
class DepthCompSpec:
    """Settings for depth fog and depth of field.

    fog_strength: maximum fog blend in [0, 1]; 0.0 (default) means no fog.
    fog_color: fog RGB colour, three integers in [0, 255].
    fog_start: depth at or below which no fog is applied.
    fog_end: depth at or above which fog_strength is fully applied; must be
        greater than fog_start.
    fog_gamma: shapes the fog ramp between fog_start and fog_end (1.0 linear,
        above 1.0 keeps the near and middle distance clearer for longer).
    focus_depth: depth that is in sharp focus.
    focus_range: half-width of the sharp focus band around focus_depth.
    max_blur_radius: blur radius in pixels at the farthest out-of-band depth;
        0.0 disables depth of field.
    blur_levels: number of pre-blurred levels, including the sharp level.
    invert_depth: True when the depth map stores near as 1 and far as 0.
    """

    fog_strength: float = 0.0
    fog_color: tuple[int, int, int] = (176, 186, 196)
    fog_start: float = 0.3
    fog_end: float = 1.0
    fog_gamma: float = 1.0
    focus_depth: float = 0.25
    focus_range: float = 0.1
    max_blur_radius: float = 6.0
    blur_levels: int = 7
    invert_depth: bool = False


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _check_int(name: str, value: object, minimum: int, maximum: int) -> int:
    if not _is_int(value):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if not minimum <= ivalue <= maximum:
        raise ValueError(f"{name} must be in [{minimum}, {maximum}], got {ivalue}")
    return ivalue


def _check_float(name: str, value: object, minimum: float, maximum: float) -> float:
    numeric = (int, float, np.floating, np.integer)
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numeric):
        raise ValueError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if not minimum <= fvalue <= maximum:
        raise ValueError(f"{name} must be in [{minimum}, {maximum}], got {fvalue}")
    return fvalue


def _check_color(value: object) -> tuple[int, int, int]:
    bad = ValueError(f"fog_color must be an (r, g, b) tuple of integers in [0, 255], got {value!r}")
    if isinstance(value, (str, bytes)):
        raise bad
    try:
        channels = tuple(value)
    except TypeError:
        raise bad from None
    if len(channels) != 3:
        raise bad
    for channel in channels:
        if not _is_int(channel) or not 0 <= int(channel) <= 255:
            raise bad
    return (int(channels[0]), int(channels[1]), int(channels[2]))


def _resolve_spec(spec: object) -> DepthCompSpec:
    if spec is None:
        return DepthCompSpec()
    if not isinstance(spec, DepthCompSpec):
        raise ValueError(f"spec must be a DepthCompSpec or None, got {type(spec).__name__}")
    if not isinstance(spec.invert_depth, (bool, np.bool_)):
        raise ValueError(f"invert_depth must be a bool, got {spec.invert_depth!r}")
    fog_start = _check_float("fog_start", spec.fog_start, 0.0, 1.0)
    fog_end = _check_float("fog_end", spec.fog_end, 0.0, 1.0)
    if fog_end <= fog_start:
        raise ValueError(f"fog_end must be greater than fog_start, got {fog_end} <= {fog_start}")
    return DepthCompSpec(
        fog_strength=_check_float("fog_strength", spec.fog_strength, 0.0, 1.0),
        fog_color=_check_color(spec.fog_color),
        fog_start=fog_start,
        fog_end=fog_end,
        fog_gamma=_check_float("fog_gamma", spec.fog_gamma, 0.01, 100.0),
        focus_depth=_check_float("focus_depth", spec.focus_depth, 0.0, 1.0),
        focus_range=_check_float("focus_range", spec.focus_range, 0.0, 1.0),
        max_blur_radius=_check_float("max_blur_radius", spec.max_blur_radius, 0.0, _MAX_BLUR_RADIUS),
        blur_levels=_check_int("blur_levels", spec.blur_levels, 2, _MAX_BLUR_LEVELS),
        invert_depth=bool(spec.invert_depth),
    )


# --------------------------------------------------------------------------- #
# Input conversion
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class _Frame:
    rgb: FloatArray
    alpha: NDArray[np.uint8] | None
    mode: str
    is_array: bool
    height: int
    width: int


def _read_frame(frame: object) -> _Frame:
    if isinstance(frame, Image.Image):
        if frame.mode not in _SUPPORTED_MODES:
            raise ValueError(f"frame image mode must be RGB or RGBA, got {frame.mode!r}")
        arr = np.array(frame, dtype=np.uint8)
        is_array = False
    elif isinstance(frame, np.ndarray):
        if frame.dtype != np.uint8:
            raise ValueError(f"frame array must be uint8, got {frame.dtype}")
        if frame.ndim != 3 or frame.shape[2] not in (3, 4):
            raise ValueError(
                f"frame array must have shape (H, W, 3) or (H, W, 4), got {frame.shape}"
            )
        arr = frame
        is_array = True
    else:
        raise ValueError(f"frame must be a PIL image or uint8 ndarray, got {type(frame).__name__}")
    height, width = int(arr.shape[0]), int(arr.shape[1])
    if height < 1 or width < 1:
        raise ValueError("frame must be non-empty")
    mode = "RGBA" if arr.shape[2] == 4 else "RGB"
    alpha = np.array(arr[:, :, 3], dtype=np.uint8) if mode == "RGBA" else None
    rgb = np.array(arr[:, :, :3], dtype=np.float64)
    return _Frame(rgb, alpha, mode, is_array, height, width)


def _depth_to_float(depth: object) -> FloatArray:
    if isinstance(depth, Image.Image):
        img = depth if depth.mode in ("L", "I", "I;16", "F") else depth.convert("L")
        arr = np.asarray(img)
    elif isinstance(depth, np.ndarray):
        arr = depth
    else:
        raise ValueError(f"depth must be a PIL image or ndarray, got {type(depth).__name__}")
    if arr.ndim == 3 and arr.shape[2] == 1:
        arr = arr[:, :, 0]
    if arr.ndim != 2:
        raise ValueError(f"depth must be single-channel with shape (H, W), got {arr.shape}")
    if arr.dtype == np.bool_ or not (
        np.issubdtype(arr.dtype, np.integer) or np.issubdtype(arr.dtype, np.floating)
    ):
        raise ValueError(f"depth must be an integer or float array, got {arr.dtype}")
    if arr.shape[0] < 1 or arr.shape[1] < 1:
        raise ValueError("depth must be non-empty")
    values = np.array(arr, dtype=np.float64)
    if not np.all(np.isfinite(values)):
        raise ValueError("depth values must be finite")
    if np.issubdtype(arr.dtype, np.floating):
        if values.min() < 0.0 or values.max() > 1.0:
            raise ValueError("float depth values must be normalized to [0, 1]")
        return values
    info = np.iinfo(arr.dtype)
    if info.min < 0 and values.min() < 0.0:
        raise ValueError("integer depth values must be non-negative")
    scale = 65535.0 if info.max > 255 else 255.0
    if values.max() > scale:
        raise ValueError("integer depth values exceed the supported range")
    return values / scale


def _read_depth(depth: object, frame: _Frame, invert: bool) -> FloatArray:
    values = _depth_to_float(depth)
    if values.shape != (frame.height, frame.width):
        raise ValueError(
            f"depth shape {values.shape} does not match frame size "
            f"({frame.height}, {frame.width})"
        )
    return 1.0 - values if invert else values


def _pack(frame: _Frame, rgb: FloatArray) -> Image.Image | NDArray[np.uint8]:
    quantized = np.floor(np.clip(rgb, 0.0, 255.0) + 0.5).astype(np.uint8)
    if frame.alpha is not None:
        quantized = np.concatenate([quantized, frame.alpha[:, :, None]], axis=2)
    if frame.is_array:
        return np.ascontiguousarray(quantized)
    return Image.fromarray(quantized, frame.mode)


# --------------------------------------------------------------------------- #
# Blur helpers
# --------------------------------------------------------------------------- #
def _gaussian_kernel(sigma: float) -> FloatArray:
    radius = max(1, int(math.ceil(_GAUSS_TRUNCATE * sigma)))
    offsets = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (offsets / sigma) ** 2)
    return kernel / kernel.sum()


def _convolve_axis(arr: FloatArray, kernel: FloatArray, axis: int) -> FloatArray:
    radius = kernel.shape[0] // 2
    pad_width = [(0, 0)] * arr.ndim
    pad_width[axis] = (radius, radius)
    padded = np.pad(arr, pad_width, mode="edge")
    out = np.zeros_like(arr)
    length = arr.shape[axis]
    for k in range(kernel.shape[0]):
        window = [slice(None)] * arr.ndim
        window[axis] = slice(k, k + length)
        out += kernel[k] * padded[tuple(window)]
    return out


def _gaussian_blur(arr: FloatArray, sigma: float) -> FloatArray:
    if sigma <= 0.0:
        return np.array(arr, dtype=np.float64, copy=True)
    kernel = _gaussian_kernel(sigma)
    return _convolve_axis(_convolve_axis(arr, kernel, 0), kernel, 1)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def apply_depth_fog(
    frame: Image.Image | np.ndarray,
    depth: Image.Image | np.ndarray,
    spec: DepthCompSpec | None = None,
) -> Image.Image | NDArray[np.uint8]:
    """Blend frame toward the spec fog colour by depth.

    frame is an RGB/RGBA PIL image or a uint8 ndarray shaped (H, W, 3) or
    (H, W, 4). depth is a single-channel map of the same size: uint8 (0..255),
    uint16 (0..65535), or float in [0, 1]. Fog is off by default
    (fog_strength 0.0), in which case an exact copy of frame is returned.
    Returns the same container type and mode as frame; inputs are not mutated.
    """
    resolved = _resolve_spec(spec)
    src = _read_frame(frame)
    if resolved.fog_strength == 0.0:
        return _pack(src, src.rgb)
    z = _read_depth(depth, src, resolved.invert_depth)
    ramp = np.clip((z - resolved.fog_start) / (resolved.fog_end - resolved.fog_start), 0.0, 1.0)
    amount = (ramp**resolved.fog_gamma) * resolved.fog_strength
    fog = np.array(resolved.fog_color, dtype=np.float64)
    out = src.rgb * (1.0 - amount[:, :, None]) + fog[None, None, :] * amount[:, :, None]
    return _pack(src, out)


def _coc_radius(z: FloatArray, spec: DepthCompSpec) -> FloatArray:
    near_edge = spec.focus_depth - spec.focus_range
    far_edge = spec.focus_depth + spec.focus_range
    coc = np.zeros_like(z)
    if near_edge > 0.0:
        near = z < near_edge
        coc[near] = (near_edge - z[near]) / near_edge
    if far_edge < 1.0:
        far = z > far_edge
        coc[far] = (z[far] - far_edge) / (1.0 - far_edge)
    return np.clip(coc, 0.0, 1.0) * spec.max_blur_radius


def apply_depth_dof(
    frame: Image.Image | np.ndarray,
    depth: Image.Image | np.ndarray,
    spec: DepthCompSpec | None = None,
) -> Image.Image | NDArray[np.uint8]:
    """Apply depth-of-field blur to frame using depth.

    Inputs follow the same rules as apply_depth_fog. Pixels inside the focus
    band keep their original values. When max_blur_radius is 0.0 an exact copy
    of frame is returned. Returns the same container type and mode as frame;
    inputs are not mutated.
    """
    resolved = _resolve_spec(spec)
    src = _read_frame(frame)
    if resolved.max_blur_radius == 0.0:
        return _pack(src, src.rgb)
    z = _read_depth(depth, src, resolved.invert_depth)
    coc = _coc_radius(z, resolved)
    radii = np.linspace(0.0, resolved.max_blur_radius, resolved.blur_levels)
    out = np.array(src.rgb, dtype=np.float64, copy=True)
    for radius in radii[1:]:
        blurred = _gaussian_blur(src.rgb, float(radius))
        weight = np.clip(coc / float(radius), 0.0, 1.0)[:, :, None]
        out = out * (1.0 - weight) + blurred * weight
    out[coc <= 0.0] = src.rgb[coc <= 0.0]
    return _pack(src, out)
