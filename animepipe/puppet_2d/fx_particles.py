"""Deterministic seeded 2D atmospheric particle overlays for PuppetRoute (animepipe v1.3).

Renders transparent RGBA overlay frames of rain, snow, embers, dust, or
speedlines with NumPy and Pillow, and composites them over an existing RGBA
frame.

Determinism
-----------
Every particle attribute is drawn once from a private numpy Generator seeded
only by spec.seed and the preset name. The global NumPy and random states are
never read or mutated. A particle's position at frame_idx is a closed-form
function of its attributes and frame_idx (wrapping toroidally around the
canvas), so frames can be rendered in any order and the same
(width, height, frame_idx, spec) always yields bit-identical RGBA pixels on the
same library versions. No clock, no network, no file I/O.

Coordinate model
----------------
Pixel coordinates: x grows right, y grows down. Angles are degrees measured
clockwise from straight down, so a positive angle slants falling rain toward
the right; 90 degrees travels to the right.
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass
from enum import Enum

import numpy as np
from PIL import Image

__all__ = [
    "ParticlePreset",
    "ParticleSpec",
    "composite_particles_on_frame",
    "render_particle_frame",
]

_ALPHA_CUTOFF = 1.0 / 512.0


class ParticlePreset(str, Enum):
    """Supported atmospheric particle presets."""

    RAIN = "rain"
    SNOW = "snow"
    EMBERS = "embers"
    DUST = "dust"
    SPEEDLINES = "speedlines"


@dataclass(frozen=True)
class _PresetDefaults:
    density_per_mpx: float
    speed_px: float
    angle_deg: float
    length_px: float
    radius_px: float
    color: tuple[int, int, int]
    opacity: float
    sway_px: float
    flicker: float


_DEFAULTS: dict[ParticlePreset, _PresetDefaults] = {
    ParticlePreset.RAIN: _PresetDefaults(
        900.0, 22.0, 8.0, 14.0, 0.6, (190, 210, 235), 0.55, 0.0, 0.0
    ),
    ParticlePreset.SNOW: _PresetDefaults(
        420.0, 2.2, 0.0, 0.0, 1.6, (240, 244, 255), 0.85, 6.0, 0.0
    ),
    ParticlePreset.EMBERS: _PresetDefaults(
        260.0, 1.6, 0.0, 0.0, 1.2, (255, 150, 50), 0.9, 3.0, 0.45
    ),
    ParticlePreset.DUST: _PresetDefaults(
        520.0, 0.35, 70.0, 0.0, 0.8, (214, 196, 160), 0.35, 2.0, 0.15
    ),
    ParticlePreset.SPEEDLINES: _PresetDefaults(
        160.0, 48.0, 90.0, 60.0, 0.7, (245, 245, 250), 0.7, 0.0, 0.0
    ),
}


@dataclass(frozen=True)
class ParticleSpec:
    """Configuration for one particle overlay.

    preset is a ParticlePreset or its lowercase name. density scales the preset
    particle count (0 disables particles), opacity multiplies the preset
    opacity, size scales particle radius and streak length, and speed
    multiplies the preset speed in pixels per frame. wind_deg replaces the
    preset travel angle; color replaces the preset RGB colour.
    """

    preset: ParticlePreset | str = ParticlePreset.RAIN
    seed: int = 0
    density: float = 1.0
    opacity: float = 1.0
    size: float = 1.0
    speed: float = 1.0
    wind_deg: float | None = None
    color: tuple[int, int, int] | None = None


def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _check_int(name: str, value: object, minimum: int) -> int:
    if not _is_int(value):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if ivalue < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {ivalue}")
    return ivalue


def _check_float(name: str, value: object, minimum: float, maximum: float | None) -> float:
    numeric = (int, float, np.floating, np.integer)
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numeric):
        raise ValueError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if fvalue < minimum or (maximum is not None and fvalue > maximum):
        bound = f">= {minimum}" if maximum is None else f"in [{minimum}, {maximum}]"
        raise ValueError(f"{name} must be {bound}, got {fvalue}")
    return fvalue


def _resolve_preset(value: object) -> ParticlePreset:
    if isinstance(value, ParticlePreset):
        return value
    if isinstance(value, str):
        try:
            return ParticlePreset(value)
        except ValueError:
            pass
    names = ", ".join(p.value for p in ParticlePreset)
    raise ValueError(f"preset must be one of: {names}; got {value!r}")


@dataclass(frozen=True)
class _Resolved:
    preset: ParticlePreset
    seed: int
    density: float
    opacity: float
    size: float
    speed: float
    angle_deg: float
    color: tuple[int, int, int]


def _resolve_spec(spec: object) -> _Resolved:
    if not isinstance(spec, ParticleSpec):
        raise ValueError(f"spec must be a ParticleSpec, got {type(spec).__name__}")
    preset = _resolve_preset(spec.preset)
    defaults = _DEFAULTS[preset]
    seed = _check_int("seed", spec.seed, 0)
    density = _check_float("density", spec.density, 0.0, 100.0)
    opacity = _check_float("opacity", spec.opacity, 0.0, 1.0)
    size = _check_float("size", spec.size, 0.0, 100.0)
    speed = _check_float("speed", spec.speed, 0.0, 1000.0)
    angle = (
        defaults.angle_deg
        if spec.wind_deg is None
        else _check_float("wind_deg", spec.wind_deg, -1.0e6, 1.0e6)
    )
    color = defaults.color
    if spec.color is not None:
        bad_color = ValueError(f"color must be an (r, g, b) tuple, got {spec.color!r}")
        if isinstance(spec.color, (str, bytes)):
            raise bad_color
        try:
            channels = tuple(spec.color)
        except TypeError:
            raise bad_color from None
        if len(channels) != 3:
            raise ValueError(f"color must have 3 channels, got {spec.color!r}")
        checked: list[int] = []
        for channel in channels:
            if not _is_int(channel) or not 0 <= int(channel) <= 255:
                raise ValueError(
                    f"color channels must be integers in [0, 255], got {spec.color!r}"
                )
            checked.append(int(channel))
        color = (checked[0], checked[1], checked[2])
    return _Resolved(preset, seed, density, opacity, size, speed, angle % 360.0, color)


def _particle_attributes(width: int, height: int, res: _Resolved) -> dict[str, np.ndarray]:
    defaults = _DEFAULTS[res.preset]
    megapixels = (width * height) / 1_000_000.0
    count = int(round(defaults.density_per_mpx * res.density * megapixels))
    if count == 0 and res.density > 0.0:
        count = 1
    seed_seq = np.random.SeedSequence(
        [res.seed, zlib.crc32(res.preset.value.encode("utf-8"))]
    )
    rng = np.random.Generator(np.random.PCG64(seed_seq))
    two_pi = 2.0 * math.pi
    return {
        "x0": rng.random(count) * width,
        "y0": rng.random(count) * height,
        "speed_mul": 0.7 + 0.6 * rng.random(count),
        "size_mul": 0.6 + 0.8 * rng.random(count),
        "phase": rng.random(count) * two_pi,
        "freq": 0.5 + rng.random(count),
        "alpha_mul": 0.6 + 0.4 * rng.random(count),
    }


def _blend_pixel(
    buf: np.ndarray, x: int, y: int, rgb: tuple[int, int, int], alpha: float
) -> None:
    dst = buf[y, x]
    dst_a = float(dst[3])
    out_a = alpha + dst_a * (1.0 - alpha)
    if out_a <= 0.0:
        return
    for c in range(3):
        src_c = rgb[c] / 255.0
        dst_c = float(dst[c])
        dst[c] = (src_c * alpha + dst_c * dst_a * (1.0 - alpha)) / out_a
    dst[3] = out_a


def _coverage_bounds(
    cx: float, cy: float, reach: float
) -> tuple[int, int, int, int]:
    return (
        int(math.floor(cx - reach)),
        int(math.ceil(cx + reach)),
        int(math.floor(cy - reach)),
        int(math.ceil(cy + reach)),
    )


def _stamp_disc(
    buf: np.ndarray,
    cx: float,
    cy: float,
    radius: float,
    rgb: tuple[int, int, int],
    alpha: float,
) -> None:
    height, width = int(buf.shape[0]), int(buf.shape[1])
    radius = max(radius, 0.35)
    x_lo, x_hi, y_lo, y_hi = _coverage_bounds(cx, cy, radius + 0.5)
    for py in range(y_lo, y_hi + 1):
        for px in range(x_lo, x_hi + 1):
            dist = math.hypot(px + 0.5 - cx, py + 0.5 - cy)
            a = alpha * min(1.0, max(0.0, radius + 0.5 - dist))
            if a > _ALPHA_CUTOFF:
                _blend_pixel(buf, px % width, py % height, rgb, min(1.0, a))


def _stamp_streak(
    buf: np.ndarray,
    cx: float,
    cy: float,
    dx: float,
    dy: float,
    length: float,
    radius: float,
    rgb: tuple[int, int, int],
    alpha: float,
) -> None:
    """Stamp a streak centred at (cx, cy) extending length/2 each way along (dx, dy)."""
    height, width = int(buf.shape[0]), int(buf.shape[1])
    radius = max(radius, 0.35)
    half = length / 2.0
    x_lo, x_hi, y_lo, y_hi = _coverage_bounds(cx, cy, half + radius + 0.5)
    for py in range(y_lo, y_hi + 1):
        for px in range(x_lo, x_hi + 1):
            vx = px + 0.5 - cx
            vy = py + 0.5 - cy
            along = min(half, max(-half, vx * dx + vy * dy))
            dist = math.hypot(vx - along * dx, vy - along * dy)
            a = alpha * min(1.0, max(0.0, radius + 0.5 - dist))
            if a > _ALPHA_CUTOFF:
                _blend_pixel(buf, px % width, py % height, rgb, min(1.0, a))


def render_particle_frame(
    width: int, height: int, frame_idx: int, spec: ParticleSpec
) -> Image.Image:
    """Render the particle overlay for frame_idx as a transparent RGBA image.

    Returns a new PIL RGBA image of size (width, height). Deterministic from
    spec.seed, the preset, and frame_idx.
    """
    w = _check_int("width", width, 1)
    h = _check_int("height", height, 1)
    t = _check_int("frame_idx", frame_idx, 0)
    res = _resolve_spec(spec)
    defaults = _DEFAULTS[res.preset]
    buf = np.zeros((h, w, 4), dtype=np.float64)
    if res.opacity <= 0.0 or res.size <= 0.0:
        return Image.fromarray(np.zeros((h, w, 4), dtype=np.uint8), "RGBA")

    attrs = _particle_attributes(w, h, res)
    theta = math.radians(res.angle_deg)
    dx = math.sin(theta)
    dy = math.cos(theta)
    perp_x = math.cos(theta)
    perp_y = -math.sin(theta)
    is_streak = defaults.length_px > 0.0
    two_pi = 2.0 * math.pi

    for i in range(int(attrs["x0"].shape[0])):
        travel = defaults.speed_px * res.speed * float(attrs["speed_mul"][i]) * t
        sway = (
            defaults.sway_px
            * res.size
            * math.sin(float(attrs["phase"][i]) + two_pi * float(attrs["freq"][i]) * t / 48.0)
        )
        cx = (float(attrs["x0"][i]) + dx * travel + perp_x * sway) % w
        cy = (float(attrs["y0"][i]) + dy * travel + perp_y * sway) % h
        size_mul = float(attrs["size_mul"][i])
        alpha = defaults.opacity * res.opacity * float(attrs["alpha_mul"][i])
        if defaults.flicker > 0.0:
            flick = 0.5 + 0.5 * math.sin(
                float(attrs["phase"][i]) * 3.0 + two_pi * float(attrs["freq"][i]) * t / 12.0
            )
            alpha *= 1.0 - defaults.flicker * flick
        alpha = min(1.0, max(0.0, alpha))
        if alpha <= _ALPHA_CUTOFF:
            continue
        if is_streak:
            _stamp_streak(
                buf,
                cx,
                cy,
                dx,
                dy,
                defaults.length_px * res.size * size_mul,
                defaults.radius_px * res.size * size_mul,
                res.color,
                alpha,
            )
        else:
            _stamp_disc(
                buf, cx, cy, defaults.radius_px * res.size * size_mul, res.color, alpha
            )

    out = np.rint(np.clip(buf, 0.0, 1.0) * 255.0).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def _to_rgba_image(frame: object) -> Image.Image:
    if isinstance(frame, Image.Image):
        return frame.convert("RGBA")
    if isinstance(frame, np.ndarray):
        if frame.dtype != np.uint8:
            raise ValueError(f"frame_rgba array must be uint8, got {frame.dtype}")
        if frame.ndim != 3 or frame.shape[2] not in (3, 4):
            raise ValueError(
                "frame_rgba array must have shape (H, W, 3) or (H, W, 4), "
                f"got {frame.shape}"
            )
        if frame.shape[0] < 1 or frame.shape[1] < 1:
            raise ValueError("frame_rgba array must be non-empty")
        mode = "RGBA" if frame.shape[2] == 4 else "RGB"
        return Image.fromarray(np.ascontiguousarray(frame), mode).convert("RGBA")
    raise ValueError(
        f"frame_rgba must be a PIL image or uint8 ndarray, got {type(frame).__name__}"
    )


def composite_particles_on_frame(
    frame_rgba: Image.Image | np.ndarray, frame_idx: int, spec: ParticleSpec
) -> Image.Image:
    """Composite the particle overlay for frame_idx over frame_rgba.

    frame_rgba may be a PIL image (any mode) or a uint8 ndarray shaped
    (H, W, 3) or (H, W, 4). Returns a new RGBA PIL image; the input is never
    modified.
    """
    base = _to_rgba_image(frame_rgba)
    overlay = render_particle_frame(base.width, base.height, frame_idx, spec)
    return Image.alpha_composite(base, overlay)
