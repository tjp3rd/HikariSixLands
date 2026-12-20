"""Hierarchical 2D puppet rig compositor (PuppetRoute v1, animepipe).

Composes a tree of RGBA layer images (RigNode) into one RGBA frame with
parent-child world-transform propagation, deterministic sinusoidal breathing
bob, z-order sorting, and premultiplied-alpha compositing.

Coordinate and transform conventions
-----------------------------------
* Pixel coordinates: x grows right, y grows down; the canvas origin is its
  top-left corner.
* Each node has a pivot (a point in its own image pixels, default the image
  top-left) and an offset. A root node's offset is the canvas position of its
  pivot. A child node's offset is the position of its pivot relative to its
  parent's pivot, expressed in the parent's own (untransformed) image axes, so
  the child's attachment point inside the parent image is
  parent.pivot + child.offset.
* Per-frame animation comes from transforms[node.name] with optional keys dx,
  dy (pixels), rot_deg (degrees, positive = clockwise on screen) and scale
  (uniform, default 1.0). Rotation and scale act around the node's own pivot.
* Breathing bob is a deterministic vertical translation
  breath_amp_px * sin(2*pi*breath_hz*frame_idx/fps) added along the parent's
  y axis after the node's own rotation.
* Local matrix of a node (maps node image pixels to parent image pixels, or to
  canvas pixels for roots)::

      M_local = T(anchor + offset + (dx, dy + bob)) . R(rot_deg) . S(scale) . T(-pivot)

  where anchor is (0, 0) for roots and parent.pivot for children. The world
  matrix is M_world(parent) . M_local (M_world = M_local for roots), so
  rotating or scaling a parent carries all of its descendants.
* Each layer is inverse-mapped onto the canvas with bilinear resampling of
  premultiplied RGBA, then composited in ascending z_order (ties keep the
  input order). The same inputs always produce bit-identical pixels on the
  same library versions.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image

_TRANSFORM_KEYS = frozenset({"dx", "dy", "rot_deg", "scale"})


@dataclass
class RigNode:
    """One layer of a hierarchical 2D puppet rig.

    Attributes:
        name: Unique node name (referenced by children and transforms).
        image: Layer image (converted to RGBA when composited).
        parent: Name of the parent node, or None for a root node.
        pivot: Rotation/scale centre in this node's own image pixels.
        offset: Root: canvas position of the pivot. Child: pivot position
            relative to the parent pivot, in the parent's image axes.
        z_order: Draw order; lower values are drawn first (behind).
        breath_amp_px: Breathing bob amplitude in pixels (0 disables).
        breath_hz: Breathing frequency in cycles per second.
    """

    name: str
    image: Image.Image
    parent: str | None = None
    pivot: tuple[float, float] = (0.0, 0.0)
    offset: tuple[float, float] = (0.0, 0.0)
    z_order: int = 0
    breath_amp_px: float = 0.0
    breath_hz: float = 0.25


def _finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{label} must be finite, got {value!r}")
    return out


def _pair(value: object, label: str) -> tuple[float, float]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"{label} must be a pair of numbers, got {value!r}")
    return _finite(value[0], label + "[0]"), _finite(value[1], label + "[1]")


def _index_nodes(nodes: Sequence[RigNode]) -> dict[str, RigNode]:
    by_name: dict[str, RigNode] = {}
    for node in nodes:
        if not isinstance(node, RigNode):
            raise ValueError(f"nodes must contain RigNode instances, got {type(node).__name__}")
        if not isinstance(node.name, str) or not node.name:
            raise ValueError(f"RigNode.name must be a non-empty string, got {node.name!r}")
        if node.name in by_name:
            raise ValueError(f"duplicate RigNode name {node.name!r}")
        if not isinstance(node.image, Image.Image):
            raise ValueError(f"RigNode {node.name!r}: image must be a PIL Image")
        by_name[node.name] = node
    for node in nodes:
        if node.parent is not None and node.parent not in by_name:
            raise ValueError(f"RigNode {node.name!r} has unknown parent {node.parent!r}")
    for node in nodes:
        seen = [node.name]
        cur = node.parent
        while cur is not None:
            if cur in seen:
                chain = " -> ".join(seen + [cur])
                raise ValueError(f"cyclic parent chain in puppet rig: {chain}")
            seen.append(cur)
            cur = by_name[cur].parent
    return by_name


def _node_anim(
    name: str, transforms: Mapping[str, Mapping[str, float]] | None
) -> tuple[float, float, float, float]:
    dx = dy = rot = 0.0
    scale = 1.0
    if transforms is not None and name in transforms:
        spec = transforms[name]
        if not isinstance(spec, Mapping):
            raise ValueError(f"transforms[{name!r}] must be a mapping, got {spec!r}")
        unknown = sorted(set(spec) - _TRANSFORM_KEYS)
        if unknown:
            raise ValueError(f"transforms[{name!r}] has unknown keys {unknown}")
        if "dx" in spec:
            dx = _finite(spec["dx"], f"transforms[{name!r}].dx")
        if "dy" in spec:
            dy = _finite(spec["dy"], f"transforms[{name!r}].dy")
        if "rot_deg" in spec:
            rot = _finite(spec["rot_deg"], f"transforms[{name!r}].rot_deg")
        if "scale" in spec:
            scale = _finite(spec["scale"], f"transforms[{name!r}].scale")
            if scale <= 0.0:
                raise ValueError(f"transforms[{name!r}].scale must be > 0, got {scale!r}")
    return dx, dy, rot, scale


def _translate(tx: float, ty: float) -> np.ndarray:
    return np.array([[1.0, 0.0, tx], [0.0, 1.0, ty], [0.0, 0.0, 1.0]], dtype=np.float64)


def _local_matrix(
    node: RigNode,
    anchor: tuple[float, float],
    anim: tuple[float, float, float, float],
    bob: float,
) -> np.ndarray:
    dx, dy, rot_deg, scale = anim
    px, py = _pair(node.pivot, f"RigNode {node.name!r}.pivot")
    ox, oy = _pair(node.offset, f"RigNode {node.name!r}.offset")
    theta = math.radians(rot_deg)
    c, s = math.cos(theta), math.sin(theta)
    # Clockwise on screen (y down): [[c, -s], [s, c]].
    rot = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    scl = np.array([[scale, 0.0, 0.0], [0.0, scale, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    target = _translate(anchor[0] + ox + dx, anchor[1] + oy + dy + bob)
    return target @ rot @ scl @ _translate(-px, -py)


def _breath_bob(node: RigNode, frame_idx: int, fps: float) -> float:
    amp = _finite(node.breath_amp_px, f"RigNode {node.name!r}.breath_amp_px")
    if amp == 0.0:
        return 0.0
    hz = _finite(node.breath_hz, f"RigNode {node.name!r}.breath_hz")
    return amp * math.sin(2.0 * math.pi * hz * (frame_idx / fps))


def _world_matrices(
    nodes: Sequence[RigNode],
    by_name: Mapping[str, RigNode],
    transforms: Mapping[str, Mapping[str, float]] | None,
    frame_idx: int,
    fps: float,
) -> dict[str, np.ndarray]:
    world: dict[str, np.ndarray] = {}

    def resolve(node: RigNode) -> np.ndarray:
        if node.name in world:
            return world[node.name]
        if node.parent is None:
            anchor = (0.0, 0.0)
            parent_world = np.eye(3, dtype=np.float64)
        else:
            parent = by_name[node.parent]
            anchor = _pair(parent.pivot, f"RigNode {parent.name!r}.pivot")
            parent_world = resolve(parent)
        local = _local_matrix(
            node, anchor, _node_anim(node.name, transforms), _breath_bob(node, frame_idx, fps)
        )
        world[node.name] = parent_world @ local
        return world[node.name]

    for node in nodes:
        resolve(node)
    return world


def _warp_premultiplied(
    image: Image.Image, world: np.ndarray, size: tuple[int, int]
) -> np.ndarray:
    """Inverse-map image onto a canvas of size (width, height) via world."""
    rgba = np.asarray(image.convert("RGBA"), dtype=np.float64)
    alpha = rgba[..., 3:4] / 255.0
    prem = np.concatenate([rgba[..., :3] * alpha, rgba[..., 3:4]], axis=-1)
    inv = np.linalg.inv(world)
    coeffs = (
        float(inv[0, 0]), float(inv[0, 1]), float(inv[0, 2]),
        float(inv[1, 0]), float(inv[1, 1]), float(inv[1, 2]),
    )
    out = np.empty((size[1], size[0], 4), dtype=np.float64)
    for ch in range(4):
        plane = Image.fromarray(prem[..., ch].astype(np.float32), mode="F")
        warped = plane.transform(
            size,
            Image.Transform.AFFINE,
            coeffs,
            resample=Image.Resampling.BILINEAR,
            fillcolor=0.0,
        )
        out[..., ch] = np.asarray(warped, dtype=np.float64)
    return np.clip(out, 0.0, 255.0)


def _composite_over(canvas: np.ndarray, layer: np.ndarray) -> None:
    """Premultiplied 'over' of layer onto premultiplied canvas (in place)."""
    a = layer[..., 3:4] / 255.0
    canvas[...] = layer + canvas * (1.0 - a)


def compose_rig_frame(
    canvas_size: tuple[int, int],
    nodes: Sequence[RigNode],
    transforms: dict[str, dict[str, float]] | None,
    frame_idx: int,
    fps: float,
) -> Image.Image:
    """Compose one RGBA frame of a hierarchical 2D puppet rig.

    Args:
        canvas_size: (width, height) of the output frame in pixels.
        nodes: Rig layers; names must be unique and parents must exist and be acyclic.
        transforms: Optional {node_name: {"dx", "dy", "rot_deg", "scale"}} animation.
        frame_idx: Zero-based frame index (drives the breathing bob).
        fps: Frames per second (> 0; drives the breathing bob).

    Returns:
        A transparent-background RGBA image of canvas_size.

    Raises:
        ValueError: On invalid sizes, duplicate names, unknown or cyclic parents,
            unknown transform node names or keys, or non-finite numbers.
    """
    width, height = _pair(canvas_size, "canvas_size")
    if width != int(width) or height != int(height) or width < 1 or height < 1:
        raise ValueError(f"canvas_size must be positive integers, got {canvas_size!r}")
    size = (int(width), int(height))
    if isinstance(frame_idx, bool) or not isinstance(frame_idx, int) or frame_idx < 0:
        raise ValueError(f"frame_idx must be a non-negative int, got {frame_idx!r}")
    fps_f = _finite(fps, "fps")
    if fps_f <= 0.0:
        raise ValueError(f"fps must be > 0, got {fps!r}")
    if transforms is not None and not isinstance(transforms, Mapping):
        raise ValueError("transforms must be a mapping or None")

    node_list = list(nodes)
    by_name = _index_nodes(node_list)
    if transforms is not None:
        missing = sorted(str(k) for k in transforms if k not in by_name)
        if missing:
            raise ValueError(f"transforms reference unknown nodes {missing}")

    world = _world_matrices(node_list, by_name, transforms, frame_idx, fps_f)
    order = sorted(range(len(node_list)), key=lambda i: (node_list[i].z_order, i))

    canvas = np.zeros((size[1], size[0], 4), dtype=np.float64)
    for i in order:
        node = node_list[i]
        _composite_over(canvas, _warp_premultiplied(node.image, world[node.name], size))

    alpha = canvas[..., 3:4]
    rgb = np.divide(
        canvas[..., :3] * 255.0,
        alpha,
        out=np.zeros_like(canvas[..., :3]),
        where=alpha > 0.0,
    )
    out = np.concatenate([np.clip(rgb, 0.0, 255.0), np.clip(alpha, 0.0, 255.0)], axis=-1)
    return Image.fromarray(np.rint(out).astype(np.uint8), mode="RGBA")


__all__ = ["RigNode", "compose_rig_frame"]
