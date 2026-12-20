"""Multi-plane parallax compositor for PuppetRoute (animepipe v1.2).

Deterministically composites ordered depth planes (background, midground, rig,
foreground) into one RGBA frame, driven by a CameraCurve from
animepipe.puppet_2d.camera_curves and a per-layer parallax depth factor.

Camera model
------------
CameraCurve.crop_box(width, height, frame_idx, total_frames) returns the window
of the output frame the virtual camera shows. It is normalised into a
CameraPose::

    zoom_x = width  / (right - left)
    zoom_y = height / (bottom - top)
    pan_x  = (left + right) / 2 - width / 2      # crop-centre shift, frame px
    pan_y  = (top + bottom) / 2 - height / 2

A full-frame crop (zoom 1.0) gives zoom 1.0 and pan 0.0, the identity pose.
zoom_* >= 1.0 because camera_curves clamps zoom to >= 1.0.

Layer model
-----------
* Pixel coordinates: x grows right, y grows down; the canvas origin is its
  top-left corner.
* A layer is first placed on the canvas: fit="cover" scales it (aspect
  preserving) so it covers the canvas and centres it; fit="none" uses it at
  native size with its top-left at offset (canvas pixels).
* Per-layer parallax depth d >= 0: the camera magnification above 1.0 and the
  camera pan are scaled by d. A layer with d == 1 follows the camera exactly
  (the reference plane, e.g. the rig plane); d == 0 is locked to the canvas
  (distant sky); d > 1 moves and scales faster than the reference plane
  (near foreground).
* Layer scale: s = 1 + (zoom - 1) * d about the canvas centre.
* Layer shift: -(pan * zoom) * d. When the camera pans right the crop window
  moves right, so content slides left (same sign convention as the
  PuppetRoute renderer).
* Canvas mapping for a placed layer point p::

      p' = centre + (p - centre) * s - (pan * zoom) * d

Determinism
-----------
Pure arithmetic plus Pillow resampling on premultiplied RGBA (each channel
resampled separately in float mode), composited back-to-front with
premultiplied "over". No randomness, no network, no clock. The same inputs
produce bit-identical pixels on the same library versions.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from animepipe.puppet_2d.camera_curves import CameraCurve

PLANE_ROLES: tuple[str, ...] = ("background", "midground", "rig", "foreground")
DEFAULT_PLANE_DEPTHS: dict[str, float] = {
    "background": 0.25,
    "midground": 0.6,
    "rig": 1.0,
    "foreground": 1.35,
}
FIT_MODES: tuple[str, ...] = ("cover", "none")
RESAMPLE_MODES: tuple[str, ...] = ("bilinear", "nearest")

_RESAMPLE = {
    "bilinear": Image.Resampling.BILINEAR,
    "nearest": Image.Resampling.NEAREST,
}


class ParallaxError(ValueError):
    """Raised when a parallax scene, layer, or camera input is invalid."""


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _check_int(name: str, value: object, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ParallaxError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if ivalue < minimum:
        raise ParallaxError(f"{name} must be >= {minimum}, got {ivalue}")
    return ivalue


def _check_float(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.floating, np.integer)):
        raise ParallaxError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ParallaxError(f"{name} must be finite, got {value!r}")
    return fvalue


def _check_pair(name: str, value: object) -> tuple[float, float]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ParallaxError(f"{name} must be a pair of numbers, got {value!r}")
    return _check_float(f"{name}[0]", value[0]), _check_float(f"{name}[1]", value[1])


def _check_rgba(name: str, value: object) -> tuple[int, int, int, int]:
    if not isinstance(value, (tuple, list)) or len(value) not in (3, 4):
        raise ParallaxError(f"{name} must be an (r, g, b) or (r, g, b, a) tuple, got {value!r}")
    channels: list[int] = []
    for i, ch in enumerate(value):
        if isinstance(ch, bool) or not isinstance(ch, (int, np.integer)) or not 0 <= int(ch) <= 255:
            raise ParallaxError(f"{name}[{i}] must be an integer in [0, 255], got {ch!r}")
        channels.append(int(ch))
    if len(channels) == 3:
        channels.append(255)
    return channels[0], channels[1], channels[2], channels[3]


# --------------------------------------------------------------------------- #
# Public data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CameraPose:
    """Normalised camera state for one frame (derived from a camera_curves crop box)."""

    zoom_x: float
    zoom_y: float
    pan_x: float
    pan_y: float
    crop_box: tuple[int, int, int, int]


@dataclass
class ParallaxLayer:
    """One depth plane of a multi-plane parallax scene.

    Attributes:
        name: Unique (within the scene) layer name.
        image: Layer image; converted to RGBA when composited.
        depth: Parallax factor >= 0 (0 locked, 1 reference plane, > 1 near).
        role: Optional plane role, one of PLANE_ROLES.
        fit: "cover" (default) or "none".
        offset: Extra placement offset in canvas pixels (x, y).
        opacity: Layer opacity in [0, 1].
    """

    name: str
    image: Image.Image
    depth: float = 1.0
    role: str | None = None
    fit: str = "cover"
    offset: tuple[float, float] = (0.0, 0.0)
    opacity: float = 1.0


def make_plane_layer(
    role: str,
    image: Image.Image,
    *,
    name: str | None = None,
    depth: float | None = None,
    fit: str = "cover",
    offset: tuple[float, float] = (0.0, 0.0),
    opacity: float = 1.0,
) -> ParallaxLayer:
    """Build a ParallaxLayer for a plane role with its default depth."""
    if role not in PLANE_ROLES:
        raise ParallaxError(f"unsupported role {role!r}; expected one of {list(PLANE_ROLES)}")
    return ParallaxLayer(
        name=role if name is None else name,
        image=image,
        depth=DEFAULT_PLANE_DEPTHS[role] if depth is None else depth,
        role=role,
        fit=fit,
        offset=offset,
        opacity=opacity,
    )


@dataclass
class ParallaxScene:
    """An ordered stack of depth planes plus the camera move that drives them.

    layers are listed back-to-front (index 0 is drawn first, behind).
    camera=None means a static identity camera.
    """

    width: int
    height: int
    layers: Sequence[ParallaxLayer]
    camera: CameraCurve | None = None
    background: tuple[int, int, int, int] = (0, 0, 0, 0)
    resample: str = "bilinear"


def _validate_layer(layer: object, index: int) -> ParallaxLayer:
    if not isinstance(layer, ParallaxLayer):
        raise ParallaxError(f"layers[{index}] must be a ParallaxLayer, got {type(layer).__name__}")
    if not isinstance(layer.name, str) or not layer.name:
        raise ParallaxError(f"layers[{index}].name must be a non-empty string, got {layer.name!r}")
    label = f"layer {layer.name!r}"
    if not isinstance(layer.image, Image.Image):
        raise ParallaxError(f"{label}: image must be a PIL Image")
    if layer.image.size[0] < 1 or layer.image.size[1] < 1:
        raise ParallaxError(f"{label}: image must be non-empty")
    depth = _check_float(f"{label}.depth", layer.depth)
    if depth < 0.0:
        raise ParallaxError(f"{label}.depth must be >= 0, got {depth}")
    if layer.role is not None and layer.role not in PLANE_ROLES:
        raise ParallaxError(f"{label}.role must be one of {list(PLANE_ROLES)}, got {layer.role!r}")
    if layer.fit not in FIT_MODES:
        raise ParallaxError(f"{label}.fit must be one of {list(FIT_MODES)}, got {layer.fit!r}")
    _check_pair(f"{label}.offset", layer.offset)
    opacity = _check_float(f"{label}.opacity", layer.opacity)
    if not 0.0 <= opacity <= 1.0:
        raise ParallaxError(f"{label}.opacity must be in [0, 1], got {opacity}")
    return layer


def validate_parallax_scene(scene: ParallaxScene) -> None:
    """Validate a scene; raise ParallaxError on the first problem."""
    if not isinstance(scene, ParallaxScene):
        raise ParallaxError(f"scene must be a ParallaxScene, got {type(scene).__name__}")
    _check_int("scene.width", scene.width, minimum=1)
    _check_int("scene.height", scene.height, minimum=1)
    if isinstance(scene.layers, (str, bytes)) or not isinstance(scene.layers, Sequence):
        raise ParallaxError("scene.layers must be a sequence of ParallaxLayer")
    if len(scene.layers) == 0:
        raise ParallaxError("scene.layers must contain at least one ParallaxLayer")
    seen: set[str] = set()
    for i, layer in enumerate(scene.layers):
        checked = _validate_layer(layer, i)
        if checked.name in seen:
            raise ParallaxError(f"duplicate layer name {checked.name!r}")
        seen.add(checked.name)
    if scene.camera is not None and not isinstance(scene.camera, CameraCurve):
        raise ParallaxError(
            f"scene.camera must be a CameraCurve or None, got {type(scene.camera).__name__}"
        )
    _check_rgba("scene.background", scene.background)
    if scene.resample not in RESAMPLE_MODES:
        raise ParallaxError(
            f"scene.resample must be one of {list(RESAMPLE_MODES)}, got {scene.resample!r}"
        )


# --------------------------------------------------------------------------- #
# Camera
# --------------------------------------------------------------------------- #
def camera_pose_from_crop(
    width: int, height: int, crop_box: tuple[int, int, int, int]
) -> CameraPose:
    """Normalise a camera_curves crop box (left, top, right, bottom) into a CameraPose."""
    w = _check_int("width", width, minimum=1)
    h = _check_int("height", height, minimum=1)
    if not isinstance(crop_box, (tuple, list)) or len(crop_box) != 4:
        raise ParallaxError(f"crop_box must be a 4-tuple, got {crop_box!r}")
    left, top, right, bottom = (
        _check_int(f"crop_box[{i}]", v, minimum=0) for i, v in enumerate(crop_box)
    )
    if not (left < right <= w and top < bottom <= h):
        raise ParallaxError(f"crop_box {tuple(crop_box)!r} is outside a {w}x{h} frame")
    zoom_x = w / (right - left)
    zoom_y = h / (bottom - top)
    pan_x = (left + right) / 2.0 - w / 2.0
    pan_y = (top + bottom) / 2.0 - h / 2.0
    return CameraPose(zoom_x, zoom_y, pan_x, pan_y, (left, top, right, bottom))


def camera_pose_for_frame(scene: ParallaxScene, frame_idx: int, total_frames: int) -> CameraPose:
    """Return the CameraPose of the scene camera at frame_idx (identity if camera is None)."""
    idx = _check_int("frame_idx", frame_idx, minimum=0)
    total = _check_int("total_frames", total_frames, minimum=1)
    if idx >= total:
        raise ParallaxError(f"frame_idx must be in [0, {total}), got {idx}")
    w = _check_int("scene.width", scene.width, minimum=1)
    h = _check_int("scene.height", scene.height, minimum=1)
    if scene.camera is None:
        return CameraPose(1.0, 1.0, 0.0, 0.0, (0, 0, w, h))
    if not isinstance(scene.camera, CameraCurve):
        raise ParallaxError(
            f"scene.camera must be a CameraCurve or None, got {type(scene.camera).__name__}"
        )
    box = scene.camera.crop_box(w, h, idx, total)
    return camera_pose_from_crop(w, h, box)


def layer_transform(pose: CameraPose, depth: float) -> tuple[float, float, float, float]:
    """Return (scale_x, scale_y, shift_x, shift_y) applied to a layer of the given depth."""
    d = _check_float("depth", depth)
    if d < 0.0:
        raise ParallaxError(f"depth must be >= 0, got {d}")
    sx = 1.0 + (pose.zoom_x - 1.0) * d
    sy = 1.0 + (pose.zoom_y - 1.0) * d
    dx = -(pose.pan_x * pose.zoom_x) * d
    dy = -(pose.pan_y * pose.zoom_y) * d
    return sx, sy, dx, dy


# --------------------------------------------------------------------------- #
# Compositing
# --------------------------------------------------------------------------- #
def _premultiplied(image: Image.Image) -> np.ndarray:
    rgba = np.asarray(image.convert("RGBA"), dtype=np.float64)
    alpha = rgba[..., 3:4] / 255.0
    return np.concatenate([rgba[..., :3] * alpha, rgba[..., 3:4]], axis=-1)


def _placement(layer: ParallaxLayer, size: tuple[int, int]) -> tuple[float, float, float]:
    """Return (place_scale, left, top) of the layer on the canvas before the camera."""
    lw, lh = layer.image.size
    ox, oy = float(layer.offset[0]), float(layer.offset[1])
    if layer.fit == "cover":
        scale = max(size[0] / lw, size[1] / lh)
        left = (size[0] - lw * scale) / 2.0 + ox
        top = (size[1] - lh * scale) / 2.0 + oy
        return scale, left, top
    return 1.0, ox, oy


def _warp_layer(
    layer: ParallaxLayer,
    pose: CameraPose,
    size: tuple[int, int],
    resample: str,
) -> np.ndarray:
    prem = _premultiplied(layer.image)
    place_scale, left, top = _placement(layer, size)
    sx, sy, dx, dy = layer_transform(pose, float(layer.depth))
    cx, cy = size[0] / 2.0, size[1] / 2.0
    # Canvas = (place_scale * layer_px + (left, top)) mapped through the camera:
    # c = centre + (place_scale * l + origin - centre) * s + shift
    kx, ky = place_scale * sx, place_scale * sy
    tx = cx + (left - cx) * sx + dx
    ty = cy + (top - cy) * sy + dy
    # Inverse (canvas -> layer), Pillow AFFINE convention.
    coeffs = (1.0 / kx, 0.0, -tx / kx, 0.0, 1.0 / ky, -ty / ky)
    out = np.empty((size[1], size[0], 4), dtype=np.float64)
    for ch in range(4):
        plane = Image.fromarray(prem[..., ch].astype(np.float32), mode="F")
        warped = plane.transform(
            size,
            Image.Transform.AFFINE,
            coeffs,
            resample=_RESAMPLE[resample],
            fillcolor=0.0,
        )
        out[..., ch] = np.asarray(warped, dtype=np.float64)
    out = np.clip(out, 0.0, 255.0)
    opacity = float(layer.opacity)
    if opacity < 1.0:
        out = out * opacity
    return out


def _composite_over(canvas: np.ndarray, layer: np.ndarray) -> None:
    a = layer[..., 3:4] / 255.0
    canvas[...] = layer + canvas * (1.0 - a)


def _unpremultiply(canvas: np.ndarray) -> Image.Image:
    alpha = canvas[..., 3:4]
    rgb = np.divide(
        canvas[..., :3] * 255.0, alpha, out=np.zeros_like(canvas[..., :3]), where=alpha > 0.0
    )
    out = np.concatenate([np.clip(rgb, 0.0, 255.0), np.clip(alpha, 0.0, 255.0)], axis=-1)
    return Image.fromarray(np.rint(out).astype(np.uint8), mode="RGBA")


def _background_canvas(scene: ParallaxScene) -> np.ndarray:
    r, g, b, a = _check_rgba("scene.background", scene.background)
    canvas = np.zeros((int(scene.height), int(scene.width), 4), dtype=np.float64)
    canvas[...] = (r * a / 255.0, g * a / 255.0, b * a / 255.0, float(a))
    return canvas


def compose_parallax_frame(
    scene: ParallaxScene, frame_idx: int, total_frames: int
) -> Image.Image:
    """Compose one RGBA frame of a multi-plane parallax scene.

    Args:
        scene: ParallaxScene (layers back-to-front).
        frame_idx: Zero-based frame index.
        total_frames: Total frames in the camera move (>= 1).

    Returns:
        An RGBA image of size (scene.width, scene.height).

    Raises:
        ParallaxError: On invalid scene, layer, camera, or frame arguments.
    """
    validate_parallax_scene(scene)
    pose = camera_pose_for_frame(scene, frame_idx, total_frames)
    size = (int(scene.width), int(scene.height))
    canvas = _background_canvas(scene)
    for layer in scene.layers:
        if float(layer.opacity) == 0.0:
            continue
        _composite_over(canvas, _warp_layer(layer, pose, size, scene.resample))
    return _unpremultiply(canvas)


def render_parallax_sequence(
    scene: ParallaxScene,
    total_frames: int,
    output_dir: str | Path | None = None,
    *,
    prefix: str = "parallax",
) -> list[Image.Image]:
    """Compose every frame of a parallax scene, optionally writing PNG files.

    When output_dir is given, frames are written as
    <output_dir>/<prefix>_<frame_idx:04d>.png (directory created if needed).

    Returns:
        The list of RGBA frames in frame order.
    """
    total = _check_int("total_frames", total_frames, minimum=1)
    if not isinstance(prefix, str) or not prefix or "/" in prefix or "\\" in prefix:
        raise ParallaxError(f"prefix must be a non-empty file-name stem, got {prefix!r}")
    validate_parallax_scene(scene)
    out_dir = Path(output_dir) if output_dir is not None else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
    frames: list[Image.Image] = []
    for idx in range(total):
        frame = compose_parallax_frame(scene, idx, total)
        if out_dir is not None:
            frame.save(out_dir / f"{prefix}_{idx:04d}.png", format="PNG")
        frames.append(frame)
    return frames


__all__ = [
    "DEFAULT_PLANE_DEPTHS",
    "FIT_MODES",
    "PLANE_ROLES",
    "RESAMPLE_MODES",
    "CameraPose",
    "ParallaxError",
    "ParallaxLayer",
    "ParallaxScene",
    "camera_pose_for_frame",
    "camera_pose_from_crop",
    "compose_parallax_frame",
    "layer_transform",
    "make_plane_layer",
    "render_parallax_sequence",
    "validate_parallax_scene",
]
