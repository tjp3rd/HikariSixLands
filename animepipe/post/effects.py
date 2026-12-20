"""Deterministic anime finishing filters for still frames (NumPy + Pillow only).

Pure per-image effects with no temporal state, no network, and no randomness
other than explicitly seeded NumPy generators:

  * apply_speed_lines           radial anime speed lines, weighted toward the edges
  * apply_motion_blur           directional linear blur along an angle
  * apply_dark_fantasy_vignette edge-only darkening; the center stays crisp with
                                clear air (no fog, haze, or wash is ever added)
  * apply_seeded_grain          seeded monochrome film grain

Every function returns a new image with the same size and mode as the input
(RGB or RGBA; the alpha channel of RGBA images is never modified), validates its
numeric parameters (raising ValueError on invalid values), and is bit-exact
reproducible for identical inputs, seeds, and parameters.
"""

from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw

__all__ = [
    "apply_speed_lines",
    "apply_motion_blur",
    "apply_dark_fantasy_vignette",
    "apply_seeded_grain",
]

_SUPPORTED_MODES = ("RGB", "RGBA")
_SPEED_LINE_COLOR = (245, 245, 245)
_SPEED_LINE_CLEAR_RADIUS = 0.3
_VIGNETTE_CLEAR_RADIUS = 0.35
_VIGNETTE_EDGE_POWER = 1.5


def _check_image(img: Image.Image) -> None:
    if not isinstance(img, Image.Image):
        raise ValueError("img must be a PIL.Image.Image")
    if img.mode not in _SUPPORTED_MODES:
        raise ValueError(f"img mode must be one of {_SUPPORTED_MODES}, got {img.mode!r}")
    if img.width < 1 or img.height < 1:
        raise ValueError("img must be at least 1x1 pixels")


def _check_real(value: object, name: str, low: float | None, high: float | None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(f"{name} must be a real number")
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"{name} must be finite")
    if low is not None and v < low:
        raise ValueError(f"{name} must be >= {low}, got {v}")
    if high is not None and v > high:
        raise ValueError(f"{name} must be <= {high}, got {v}")
    return v


def _check_int(value: object, name: str, low: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an integer")
    v = int(value)
    if v < low:
        raise ValueError(f"{name} must be >= {low}, got {v}")
    return v


def _split(img: Image.Image) -> tuple[np.ndarray, np.ndarray | None]:
    arr = np.asarray(img, dtype=np.uint8)
    if img.mode == "RGBA":
        return arr[..., :3].copy(), arr[..., 3].copy()
    return arr.copy(), None


def _merge(rgb: np.ndarray, alpha: np.ndarray | None) -> Image.Image:
    rgb_u8 = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
    if alpha is None:
        return Image.fromarray(rgb_u8, mode="RGB")
    return Image.fromarray(np.dstack([rgb_u8, alpha]).astype(np.uint8), mode="RGBA")


def _normalized_radius(height: int, width: int) -> np.ndarray:
    """Distance from the image center: 0.0 at the center, 1.0 at the corners."""
    half_h = max((height - 1) / 2.0, 0.5)
    half_w = max((width - 1) / 2.0, 0.5)
    ys = np.arange(height, dtype=np.float64) - (height - 1) / 2.0
    xs = np.arange(width, dtype=np.float64) - (width - 1) / 2.0
    yy, xx = np.meshgrid(ys, xs, indexing="ij")
    return np.clip(np.hypot(yy, xx) / math.hypot(half_h, half_w), 0.0, 1.0)


def apply_speed_lines(img: Image.Image, seed: int, density: float = 0.35) -> Image.Image:
    """Draw seeded radial anime speed lines that concentrate toward the outer edges.

    density is in [0.0, 1.0] and scales the number of lines relative to the
    image size; density == 0 returns an unchanged copy. Lines begin outside a
    clear central region so the subject stays readable.
    """
    _check_image(img)
    seed_v = _check_int(seed, "seed", -(2**63))
    dens = _check_real(density, "density", 0.0, 1.0)
    rgb, alpha = _split(img)
    if dens == 0.0:
        return _merge(rgb.astype(np.float64), alpha)

    h, w = rgb.shape[:2]
    rng = np.random.default_rng(np.random.SeedSequence([seed_v % (2**64), 0x5EED]))
    diag = math.hypot(w, h)
    count = int(round(dens * diag * 0.6))
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    outer = diag * 0.6

    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    for _ in range(count):
        angle = float(rng.uniform(0.0, 2.0 * math.pi))
        inner = float(rng.uniform(0.45, 0.8)) * outer
        width = 1 + int(rng.integers(0, 2))
        shade = 140 + int(rng.integers(0, 116))
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        draw.line(
            [(cx + cos_a * inner, cy + sin_a * inner),
             (cx + cos_a * outer * 1.2, cy + sin_a * outer * 1.2)],
            fill=shade,
            width=width,
        )

    line_mask = np.asarray(mask, dtype=np.float64) / 255.0
    radius = _normalized_radius(h, w)
    edge_weight = np.clip(
        (radius - _SPEED_LINE_CLEAR_RADIUS) / (1.0 - _SPEED_LINE_CLEAR_RADIUS), 0.0, 1.0
    ) ** 1.5
    blend = (line_mask * edge_weight)[..., None]
    color = np.asarray(_SPEED_LINE_COLOR, dtype=np.float64)[None, None, :]
    out = rgb.astype(np.float64) * (1.0 - blend) + color * blend
    return _merge(out, alpha)


def apply_motion_blur(img: Image.Image, angle_deg: float, radius: int = 5) -> Image.Image:
    """Apply a directional linear motion blur along angle_deg (0 = horizontal).

    radius is a non-negative integer giving the half-length of the blur kernel
    in pixels (the kernel spans 2 * radius + 1 samples). radius == 0
    returns an unchanged copy. Borders are extended by edge replication, and
    samples between pixels use bilinear interpolation.
    """
    _check_image(img)
    angle = _check_real(angle_deg, "angle_deg", None, None)
    rad = _check_int(radius, "radius", 0)
    rgb, alpha = _split(img)
    if rad == 0:
        return _merge(rgb.astype(np.float64), alpha)

    h, w = rgb.shape[:2]
    theta = math.radians(angle % 360.0)
    dx, dy = math.cos(theta), math.sin(theta)
    src = rgb.astype(np.float64)
    padded = np.pad(src, ((rad + 1, rad + 1), (rad + 1, rad + 1), (0, 0)), mode="edge")
    acc = np.zeros_like(src)
    base_y = np.arange(h)[:, None] + rad + 1
    base_x = np.arange(w)[None, :] + rad + 1
    for k in range(-rad, rad + 1):
        ox, oy = k * dx, k * dy
        x0f, y0f = math.floor(ox), math.floor(oy)
        fx, fy = ox - x0f, oy - y0f
        ys = base_y + y0f
        xs = base_x + x0f
        acc += (
            padded[ys, xs] * (1.0 - fx) * (1.0 - fy)
            + padded[ys, xs + 1] * fx * (1.0 - fy)
            + padded[ys + 1, xs] * (1.0 - fx) * fy
            + padded[ys + 1, xs + 1] * fx * fy
        )
    return _merge(acc / float(2 * rad + 1), alpha)


def apply_dark_fantasy_vignette(img: Image.Image, strength: float = 0.35) -> Image.Image:
    """Darken only the outer edges with a smooth radial falloff.

    The center of the frame is left untouched and crisp, and no fog, haze, or
    atmospheric wash is added anywhere. strength is in [0.0, 1.0]: at 1.0 the
    corners become black; strength == 0 returns an unchanged copy.
    """
    _check_image(img)
    s = _check_real(strength, "strength", 0.0, 1.0)
    rgb, alpha = _split(img)
    if s == 0.0:
        return _merge(rgb.astype(np.float64), alpha)

    h, w = rgb.shape[:2]
    radius = _normalized_radius(h, w)
    t = np.clip((radius - _VIGNETTE_CLEAR_RADIUS) / (1.0 - _VIGNETTE_CLEAR_RADIUS), 0.0, 1.0)
    smooth = t * t * (3.0 - 2.0 * t)
    falloff = smooth**_VIGNETTE_EDGE_POWER
    factor = (1.0 - s * falloff)[..., None]
    return _merge(rgb.astype(np.float64) * factor, alpha)


def apply_seeded_grain(img: Image.Image, seed: int, sigma: float = 4.0) -> Image.Image:
    """Add seeded monochrome Gaussian film grain with standard deviation sigma.

    sigma must be a finite number >= 0 (in 8-bit levels); sigma == 0
    returns an unchanged copy. The same noise value is added to R, G, and B.
    """
    _check_image(img)
    seed_v = _check_int(seed, "seed", -(2**63))
    sig = _check_real(sigma, "sigma", 0.0, None)
    rgb, alpha = _split(img)
    if sig == 0.0:
        return _merge(rgb.astype(np.float64), alpha)

    h, w = rgb.shape[:2]
    rng = np.random.default_rng(np.random.SeedSequence([seed_v % (2**64), 0x62A1]))
    noise = rng.standard_normal((h, w)) * sig
    return _merge(rgb.astype(np.float64) + noise[..., None], alpha)
