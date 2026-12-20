"""Deterministic 2D cel-shading quantization and rim-light compositor (animepipe v1.4).

Two pure NumPy/Pillow operations for PuppetRoute frames:

* apply_cel_quantization: flattens continuous shading into a small number of
  hard tone bands (classic cel / toon look) while preserving each pixel's hue.
* apply_rim_light: paints a directional rim-light band along the lit side of a
  silhouette (the alpha edge) or, for fully opaque frames, along luminance edges.

Determinism
-----------
Both operations are closed-form array math with no randomness, clock, network,
or file I/O. The same input and spec always produce bit-identical pixels on the
same library versions. Inputs (PIL images or ndarrays) are never mutated; a new
PIL image is always returned.

Accepted frames
---------------
A PIL image in mode "L", "LA", "RGB", "RGBA", or "P", or a uint8 ndarray shaped
(H, W), (H, W, 3), or (H, W, 4). The returned image keeps the input's channel
layout: "L" or (H, W) in gives mode "L", RGB or (H, W, 3) in gives "RGB",
and LA, RGBA, (H, W, 4), or palette "P" with transparency gives "RGBA"
(palette "P" without transparency gives "RGB"). Alpha is always passed through
unchanged.

Coordinate model
----------------
Pixel x grows right, y grows down. Light angles are degrees measured
counter-clockwise from the positive x axis in screen terms: 0 = light from the
right, 90 = light from above, 180 = light from the left, 270 = light from below.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from PIL import Image

__all__ = [
    "CelShadeSpec",
    "apply_cel_quantization",
    "apply_rim_light",
]

MIN_LEVELS = 2
MAX_LEVELS = 16
MAX_RIM_WIDTH = 64

_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float64)
_EPS = 1.0e-6
SHADOW_TINT_FLOOR = 64.0 / 255.0
_GRAY_MODES = frozenset({"L", "LA"})
_ALPHA_MODES = frozenset({"LA", "RGBA", "P", "PA"})
_ALLOWED_MODES = frozenset({"L", "LA", "RGB", "RGBA", "P"})


@dataclass(frozen=True)
class CelShadeSpec:
    """Configuration shared by cel quantization and rim lighting.

    levels: number of tone bands, integer in [2, 16].
    shadow_tint / highlight_tint: optional (r, g, b) colours (0..255 ints)
        that recolour the darkest / brightest band by blending it toward
        tint * max(band luminance, SHADOW_TINT_FLOOR), so even a black shadow
        band takes on the tint's hue; None leaves the band untinted.
    tint_strength: blend amount of the tints, in [0, 1].
    rim_width_px: rim band thickness in pixels, integer in [0, 64]; 0 disables.
    rim_color: (r, g, b) rim colour, 0..255 ints.
    rim_strength: rim opacity, in [0, 1].
    light_angle_deg: direction the light comes FROM (see module docstring).
    rim_facing_threshold: minimum cosine between the edge's outward normal and
        the light direction for the edge to receive rim light, in [-1, 1].
    edge_threshold: minimum luminance gradient for an opaque-frame edge, in (0, 1].
    """

    levels: int = 3
    shadow_tint: tuple[int, int, int] | None = None
    highlight_tint: tuple[int, int, int] | None = None
    tint_strength: float = 0.35
    rim_width_px: int = 2
    rim_color: tuple[int, int, int] = (255, 236, 196)
    rim_strength: float = 0.8
    light_angle_deg: float = 135.0
    rim_facing_threshold: float = 0.15
    edge_threshold: float = 0.08


def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _check_int(name: str, value: object, minimum: int, maximum: int) -> int:
    if not _is_int(value):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if not minimum <= ivalue <= maximum:
        raise ValueError(f"{name} must be in [{minimum}, {maximum}], got {ivalue}")
    return ivalue


def _check_float(name: str, value: object, minimum: float | None, maximum: float | None) -> float:
    numeric = (int, float, np.floating, np.integer)
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numeric):
        raise ValueError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if minimum is not None and fvalue < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {fvalue}")
    if maximum is not None and fvalue > maximum:
        raise ValueError(f"{name} must be <= {maximum}, got {fvalue}")
    return fvalue


def _check_color(name: str, value: object, optional: bool) -> tuple[int, int, int] | None:
    if value is None:
        if optional:
            return None
        raise ValueError(f"{name} must be an (r, g, b) tuple, got None")
    bad = ValueError(f"{name} must be an (r, g, b) tuple of integers in [0, 255], got {value!r}")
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


@dataclass(frozen=True)
class _Resolved:
    levels: int
    shadow_tint: tuple[int, int, int] | None
    highlight_tint: tuple[int, int, int] | None
    tint_strength: float
    rim_width_px: int
    rim_color: tuple[int, int, int]
    rim_strength: float
    light_angle_deg: float
    rim_facing_threshold: float
    edge_threshold: float


def _resolve_spec(spec: object) -> _Resolved:
    if spec is None:
        spec = CelShadeSpec()
    if not isinstance(spec, CelShadeSpec):
        raise ValueError(f"spec must be a CelShadeSpec or None, got {type(spec).__name__}")
    edge = _check_float("edge_threshold", spec.edge_threshold, 0.0, 1.0)
    if edge <= 0.0:
        raise ValueError(f"edge_threshold must be > 0, got {edge}")
    return _Resolved(
        levels=_check_int("levels", spec.levels, MIN_LEVELS, MAX_LEVELS),
        shadow_tint=_check_color("shadow_tint", spec.shadow_tint, True),
        highlight_tint=_check_color("highlight_tint", spec.highlight_tint, True),
        tint_strength=_check_float("tint_strength", spec.tint_strength, 0.0, 1.0),
        rim_width_px=_check_int("rim_width_px", spec.rim_width_px, 0, MAX_RIM_WIDTH),
        rim_color=_check_color("rim_color", spec.rim_color, False) or (0, 0, 0),
        rim_strength=_check_float("rim_strength", spec.rim_strength, 0.0, 1.0),
        light_angle_deg=_check_float("light_angle_deg", spec.light_angle_deg, None, None) % 360.0,
        rim_facing_threshold=_check_float(
            "rim_facing_threshold", spec.rim_facing_threshold, -1.0, 1.0
        ),
        edge_threshold=edge,
    )


@dataclass(frozen=True)
class _Frame:
    rgb: np.ndarray  # float64 (H, W, 3) in [0, 1]
    alpha: np.ndarray | None  # uint8 (H, W) or None
    gray: bool


def _decode_frame(frame: object) -> _Frame:
    if isinstance(frame, Image.Image):
        if frame.mode not in _ALLOWED_MODES:
            allowed = ", ".join(sorted(_ALLOWED_MODES))
            raise ValueError(f"frame mode must be one of {allowed}; got {frame.mode!r}")
        if frame.width < 1 or frame.height < 1:
            raise ValueError("frame must be non-empty")
        gray = frame.mode in _GRAY_MODES
        has_alpha = frame.mode in _ALPHA_MODES
        if frame.mode == "P":
            has_alpha = "transparency" in frame.info
        rgba = np.asarray(frame.convert("RGBA"), dtype=np.uint8)
    elif isinstance(frame, np.ndarray):
        if frame.dtype != np.uint8:
            raise ValueError(f"frame array must be uint8, got {frame.dtype}")
        if frame.ndim == 2:
            if frame.shape[0] < 1 or frame.shape[1] < 1:
                raise ValueError("frame must be non-empty")
            return _Frame(np.repeat(frame[:, :, None], 3, axis=2).astype(np.float64) / 255.0, None, True)
        if frame.ndim != 3 or frame.shape[2] not in (3, 4):
            raise ValueError(
                f"frame array must have shape (H, W), (H, W, 3) or (H, W, 4), got {frame.shape}"
            )
        if frame.shape[0] < 1 or frame.shape[1] < 1:
            raise ValueError("frame must be non-empty")
        gray = False
        has_alpha = frame.shape[2] == 4
        rgba = np.array(frame, dtype=np.uint8)
        if not has_alpha:
            rgb = rgba[:, :, :3].astype(np.float64) / 255.0
            return _Frame(rgb, None, gray)
    else:
        raise ValueError(f"frame must be a PIL image or uint8 ndarray, got {type(frame).__name__}")
    rgb = rgba[:, :, :3].astype(np.float64) / 255.0
    alpha = rgba[:, :, 3].copy() if has_alpha else None
    return _Frame(rgb, alpha, gray)


def _encode_frame(rgb: np.ndarray, alpha: np.ndarray | None, gray: bool) -> Image.Image:
    out = np.clip(np.rint(rgb * 255.0), 0, 255).astype(np.uint8)
    if gray:
        lum = np.clip(np.rint(out.astype(np.float64) @ _LUMA), 0, 255).astype(np.uint8)
        if alpha is None:
            return Image.fromarray(lum, "L")
        return Image.fromarray(np.dstack([lum, alpha]), "LA").convert("RGBA")
    if alpha is None:
        return Image.fromarray(out, "RGB")
    return Image.fromarray(np.dstack([out, alpha]), "RGBA")


def _tint(rgb: np.ndarray, weight: np.ndarray, tint: tuple[int, int, int], strength: float) -> np.ndarray:
    tint_arr = np.array(tint, dtype=np.float64) / 255.0
    amount = (weight * strength)[:, :, None]
    lum = np.maximum(rgb @ _LUMA, SHADOW_TINT_FLOOR)[:, :, None]
    return rgb * (1.0 - amount) + (lum * tint_arr[None, None, :]) * amount


def apply_cel_quantization(
    frame: Image.Image | np.ndarray, spec: CelShadeSpec | None = None
) -> Image.Image:
    """Flatten frame shading into spec.levels hard tone bands.

    Luminance (Rec. 709) is snapped to the nearest of spec.levels evenly spaced
    levels from 0 to 1, and each pixel's colour is rescaled by the ratio of the
    snapped to the original luminance, which keeps hue and saturation. Optional
    shadow_tint / highlight_tint recolour the darkest / brightest band.
    Returns a new image; frame is never modified.
    """
    res = _resolve_spec(spec)
    decoded = _decode_frame(frame)
    rgb = decoded.rgb
    lum = rgb @ _LUMA
    steps = res.levels - 1
    idx = np.clip(np.rint(lum * steps), 0, steps)
    quant = idx / steps
    scale = np.ones_like(lum)
    np.divide(quant, lum, out=scale, where=lum > _EPS)
    out = np.clip(rgb * scale[:, :, None], 0.0, 1.0)
    out = np.where((lum <= _EPS)[:, :, None], quant[:, :, None], out)
    band = idx / steps
    if res.shadow_tint is not None:
        out = _tint(out, (idx == 0).astype(np.float64), res.shadow_tint, res.tint_strength)
    if res.highlight_tint is not None:
        top = (idx == steps) & (band > 0)
        out = _tint(out, top.astype(np.float64), res.highlight_tint, res.tint_strength)
    return _encode_frame(np.clip(out, 0.0, 1.0), decoded.alpha, decoded.gray)


def _erode(mask: np.ndarray, radius: int) -> np.ndarray:
    height, width = mask.shape
    padded = np.pad(mask, radius, mode="constant", constant_values=False)
    out = np.ones_like(mask, dtype=bool)
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dx * dx + dy * dy <= radius * radius:
                out &= padded[radius + dy : radius + dy + height, radius + dx : radius + dx + width]
    return out


def _dilate(mask: np.ndarray, radius: int) -> np.ndarray:
    return ~_erode(~mask, radius)


def apply_rim_light(
    frame: Image.Image | np.ndarray, spec: CelShadeSpec | None = None
) -> Image.Image:
    """Paint a directional rim light on the lit side of the frame's edges.

    If the frame has any transparent pixel (alpha < 128), the silhouette is the
    opaque region and the rim band is the silhouette minus its erosion by
    rim_width_px. Otherwise the frame counts as fully opaque and edges are
    luminance-gradient pixels dilated to rim_width_px. An edge pixel is lit when
    the cosine between its outward normal (negative gradient of the silhouette
    or luminance field) and the direction toward the light is at least
    rim_facing_threshold. Lit pixels blend toward rim_color by
    rim_strength * facing. Alpha is unchanged; frame is never modified.
    """
    res = _resolve_spec(spec)
    decoded = _decode_frame(frame)
    rgb = decoded.rgb
    if res.rim_width_px == 0 or res.rim_strength == 0.0:
        return _encode_frame(rgb, decoded.alpha, decoded.gray)

    alpha = decoded.alpha
    lum = rgb @ _LUMA
    if alpha is not None and bool(np.any(alpha < 128)):
        field = (alpha >= 128).astype(np.float64)
        band = (field > 0.5) & ~_erode(field > 0.5, res.rim_width_px)
    else:
        field = lum
        gy0, gx0 = np.gradient(lum)
        edges = np.hypot(gx0, gy0) >= res.edge_threshold
        band = _dilate(edges, res.rim_width_px - 1) if res.rim_width_px > 1 else edges

    gy, gx = np.gradient(field)
    out_x, out_y = -gx, -gy
    norm = np.hypot(out_x, out_y)
    angle = math.radians(res.light_angle_deg)
    light_x, light_y = math.cos(angle), -math.sin(angle)
    facing = np.zeros_like(norm)
    valid = norm > _EPS
    facing[valid] = (out_x[valid] * light_x + out_y[valid] * light_y) / norm[valid]
    lit = band & (facing >= res.rim_facing_threshold) & (norm > _EPS)
    weight = np.where(lit, res.rim_strength * np.clip(facing, 0.0, 1.0), 0.0)
    color = np.array(res.rim_color, dtype=np.float64) / 255.0
    out = rgb * (1.0 - weight[:, :, None]) + color[None, None, :] * weight[:, :, None]
    return _encode_frame(np.clip(out, 0.0, 1.0), decoded.alpha, decoded.gray)
