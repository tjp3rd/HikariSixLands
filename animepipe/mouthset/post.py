"""Deterministic post steps for mouth-set renders.

Backends deliver one raw RGBA PNG per shape, a full frame at the job
resolution with the same camera, lights and pose for every shape. This module:

- checks that pixels outside the mouth patch are identical across shapes
  (``check_outside_consistency``); any difference fails the set;
- crops one fixed patch centred on the mouth, the same size for every shape
  (``crop_patch``);
- colour-matches each patch to a reference with one fixed transform computed
  from the reference and the reference shape's patch (``compute_color_match``,
  ``apply_color_match``), so every shape gets the same transform;
- registers the patch to the locked base still by anchors (``register_anchors``).

All arithmetic is integer or exactly specified rounding, so the same inputs
give byte-identical outputs. Nothing here calls a network or paid service.
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, UnidentifiedImageError

PNG_COMPRESS_LEVEL = 6
MAX_IMAGE_BYTES = 256 * 1024 * 1024
COORDINATE_SPACES: tuple[str, ...] = ("patch_px", "base_still_px", "base_still_normalized")


class PostError(ValueError):
    """A post step failed or received invalid input."""


class ConsistencyError(PostError):
    """Pixels outside the mouth patch differ between shapes."""


def _round_half_up(value: float) -> int:
    return int(math.floor(value + 0.5))


def read_rgba_png(path: str | Path) -> np.ndarray:
    """Read a regular, non-symlink PNG file as an (h, w, 4) uint8 array.

    The file must be a PNG stored as RGBA; other modes are rejected so both
    backends are held to the same raw output format.
    """
    source = Path(path)
    name = source.name
    try:
        info = source.lstat()
    except OSError as exc:
        raise PostError(f"{name}: cannot read image: {exc.strerror or exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise PostError(f"{name}: symbolic links are not allowed")
    if not stat.S_ISREG(info.st_mode):
        raise PostError(f"{name}: expected a regular file")
    if info.st_size > MAX_IMAGE_BYTES:
        raise PostError(f"{name}: image exceeds the {MAX_IMAGE_BYTES}-byte limit")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise PostError(f"{name}: cannot read image: {exc.strerror or exc}") from exc
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise PostError(f"{name}: image exceeds the {MAX_IMAGE_BYTES}-byte limit")
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format != "PNG":
                raise PostError(f"{name}: expected a PNG, got {img.format}")
            if img.mode != "RGBA":
                raise PostError(f"{name}: expected an RGBA PNG, got mode {img.mode}")
            img.load()
            return np.asarray(img, dtype=np.uint8).copy()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        if isinstance(exc, PostError):
            raise
        raise PostError(f"{name}: cannot decode PNG: {type(exc).__name__}") from exc


def encode_png(array: np.ndarray) -> bytes:
    """Encode an RGBA array as a deterministic PNG (fixed compression, no metadata)."""
    arr = _as_rgba(array, "image")
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGBA").save(
        buf, format="PNG", compress_level=PNG_COMPRESS_LEVEL, optimize=False
    )
    return buf.getvalue()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _as_rgba(array: Any, where: str) -> np.ndarray:
    arr = np.asarray(array)
    if arr.dtype != np.uint8 or arr.ndim != 3 or arr.shape[2] != 4:
        raise PostError(f"{where}: expected an (h, w, 4) uint8 RGBA array")
    return np.ascontiguousarray(arr)


def _int_pair(value: Any, where: str, *, minimum: int) -> tuple[int, int]:
    if (
        not isinstance(value, (tuple, list))
        or len(value) != 2
        or any(isinstance(v, bool) or not isinstance(v, (int, np.integer)) for v in value)
    ):
        raise PostError(f"{where}: expected two integers")
    a, b = int(value[0]), int(value[1])
    if a < minimum or b < minimum:
        raise PostError(f"{where}: values must be >= {minimum}")
    return a, b


@dataclass(frozen=True)
class PatchBox:
    """Crop rectangle in render pixels: left/top inclusive origin, size."""

    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}


def patch_box(mouth_center: tuple[int, int], patch_size: tuple[int, int], frame_size: tuple[int, int]) -> PatchBox:
    """Fixed crop centred on the mouth.

    The patch pixel that PuppetRoute aligns with the mouth centre is
    (w // 2, h // 2) (renderer paste at ``cx - sw // 2``), so the crop starts at
    ``center - size // 2``. The whole patch must lie inside the frame.
    """
    cx, cy = _int_pair(mouth_center, "mouth_center", minimum=0)
    pw, ph = _int_pair(patch_size, "patch_size", minimum=1)
    fw, fh = _int_pair(frame_size, "frame_size", minimum=1)
    box = PatchBox(x=cx - pw // 2, y=cy - ph // 2, w=pw, h=ph)
    if box.x < 0 or box.y < 0 or box.right > fw or box.bottom > fh:
        raise PostError(
            f"patch {pw}x{ph} centred at ({cx}, {cy}) does not fit inside the {fw}x{fh} frame"
        )
    return box


def crop_patch(frame: np.ndarray, box: PatchBox) -> np.ndarray:
    arr = _as_rgba(frame, "frame")
    fh, fw = arr.shape[:2]
    if box.x < 0 or box.y < 0 or box.right > fw or box.bottom > fh:
        raise PostError("patch box lies outside the frame")
    return arr[box.y : box.bottom, box.x : box.right].copy()


def outside_mask(frame_size: tuple[int, int], box: PatchBox) -> np.ndarray:
    fw, fh = frame_size
    mask = np.ones((fh, fw), dtype=bool)
    mask[max(box.y, 0) : box.bottom, max(box.x, 0) : box.right] = False
    return mask


@dataclass(frozen=True)
class ConsistencyResult:
    passed: bool
    reference_shape: str
    outside_pixels: int
    differences: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": "outside_patch_identical",
            "passed": self.passed,
            "reference_shape": self.reference_shape,
            "outside_pixels": self.outside_pixels,
            "differences": [dict(d) for d in self.differences],
        }


def check_outside_consistency(
    frames: Mapping[str, np.ndarray], box: PatchBox, * , reference_shape: str | None = None
) -> ConsistencyResult:
    """Compare pixels outside ``box`` of every shape with the reference shape.

    Frames must share one size. Returns a result; ``passed`` is False when any
    outside pixel differs in any channel.
    """
    if not frames:
        raise PostError("consistency check: no frames")
    order = list(frames)
    ref = reference_shape if reference_shape is not None else order[0]
    if ref not in frames:
        raise PostError(f"consistency check: reference shape {ref!r} missing")
    ref_arr = _as_rgba(frames[ref], f"frame {ref}")
    fh, fw = ref_arr.shape[:2]
    if box.x < 0 or box.y < 0 or box.right > fw or box.bottom > fh:
        raise PostError("consistency check: patch box lies outside the frame")
    mask = outside_mask((fw, fh), box)
    diffs: list[dict[str, Any]] = []
    for shape in order:
        arr = _as_rgba(frames[shape], f"frame {shape}")
        if arr.shape != ref_arr.shape:
            diffs.append(
                {
                    "shape": shape,
                    "reason": "frame size differs",
                    "size": [int(arr.shape[1]), int(arr.shape[0])],
                    "reference_size": [fw, fh],
                }
            )
            continue
        if shape == ref:
            continue
        changed = np.any(arr != ref_arr, axis=2) & mask
        count = int(changed.sum())
        if count:
            ys, xs = np.nonzero(changed)
            diffs.append(
                {
                    "shape": shape,
                    "reason": "pixels outside the mouth patch differ",
                    "changed_pixels": count,
                    "first_pixel": [int(xs[0]), int(ys[0])],
                }
            )
    return ConsistencyResult(
        passed=not diffs,
        reference_shape=ref,
        outside_pixels=int(mask.sum()),
        differences=tuple(diffs),
    )


def require_outside_consistency(
    frames: Mapping[str, np.ndarray], box: PatchBox, *, reference_shape: str | None = None
) -> ConsistencyResult:
    result = check_outside_consistency(frames, box, reference_shape=reference_shape)
    if not result.passed:
        detail = "; ".join(
            f"{d['shape']}: {d['reason']}"
            + (f" ({d['changed_pixels']} pixels)" if "changed_pixels" in d else "")
            for d in result.differences
        )
        raise ConsistencyError(f"outside-patch consistency check failed: {detail}")
    return result


@dataclass(frozen=True)
class ColorMatch:
    """Fixed per-channel affine transform ``out = gain * in + offset``."""

    gain: tuple[float, float, float]
    offset: tuple[float, float, float]
    reference_shape: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": "per_channel_mean_std",
            "gain": [float(g) for g in self.gain],
            "offset": [float(o) for o in self.offset],
            "reference_shape": self.reference_shape,
        }


IDENTITY_COLOR_MATCH = ColorMatch(gain=(1.0, 1.0, 1.0), offset=(0.0, 0.0, 0.0))


def _visible_rgb(arr: np.ndarray) -> np.ndarray:
    rgb = arr[..., :3].astype(np.float64)
    visible = arr[..., 3] > 0
    if not visible.any():
        return rgb.reshape(-1, 3)
    return rgb[visible]


def compute_color_match(
    patch: np.ndarray, reference: np.ndarray, *, reference_shape: str | None = None
) -> ColorMatch:
    """Match mean and standard deviation of visible pixels per channel.

    ``patch`` is the reference shape's cropped patch; ``reference`` is the
    locked base still's mouth region (or any RGBA reference). Channels with a
    zero source deviation keep gain 1.
    """
    src = _visible_rgb(_as_rgba(patch, "patch"))
    ref = _visible_rgb(_as_rgba(reference, "reference"))
    gains: list[float] = []
    offsets: list[float] = []
    for c in range(3):
        s_mean, s_std = float(src[:, c].mean()), float(src[:, c].std())
        r_mean, r_std = float(ref[:, c].mean()), float(ref[:, c].std())
        gain = 1.0 if s_std == 0.0 else r_std / s_std
        gains.append(round(gain, 9))
        offsets.append(round(r_mean - gain * s_mean, 9))
    return ColorMatch(
        gain=(gains[0], gains[1], gains[2]),
        offset=(offsets[0], offsets[1], offsets[2]),
        reference_shape=reference_shape,
    )


def apply_color_match(patch: np.ndarray, match: ColorMatch) -> np.ndarray:
    """Apply the transform to RGB, keep alpha, round half up, clip to [0, 255]."""
    arr = _as_rgba(patch, "patch")
    out = arr.copy()
    rgb = arr[..., :3].astype(np.float64)
    for c in range(3):
        vals = rgb[..., c] * float(match.gain[c]) + float(match.offset[c])
        vals = np.floor(vals + 0.5)
        out[..., c] = np.clip(vals, 0, 255).astype(np.uint8)
    return out


def register_anchors(
    box: PatchBox,
    *,
    mouth_center: tuple[int, int],
    coordinate_space: str = "patch_px",
    base_still: tuple[str, str] | None = None,
    base_still_size: tuple[int, int] | None = None,
    base_mouth_center: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Build manifest ``anchors`` for the set.

    - ``patch_px``: mouth centre at (w // 2, h // 2) of every patch.
    - ``base_still_px``: mouth centre in base-still pixels (defaults to the
      render mouth centre, i.e. renders at the base still's resolution and framing).
    - ``base_still_normalized``: fractions of the base still, within [0, 1].

    ``mouth_box`` uses centre coordinates (x, y = centre; w, h = size) to match
    ``puppet.mouth_box`` in ``shot_contract.schema.json`` and
    ``animepipe/puppet_2d/renderer.py`` (_feature_box / _draw_mouth).
    """
    if coordinate_space not in COORDINATE_SPACES:
        raise PostError(f"unknown coordinate_space {coordinate_space!r}")
    cx, cy = _int_pair(mouth_center, "mouth_center", minimum=0)
    anchors: dict[str, Any]
    if coordinate_space == "patch_px":
        anchors = {
            "mouth_center": {"x": box.w // 2, "y": box.h // 2},
            "mouth_box": {"x": box.w // 2, "y": box.h // 2, "w": box.w, "h": box.h},
            "coordinate_space": "patch_px",
        }
    else:
        # base_still is optional in the manifest schema; it is included only
        # when its name can be written without "..".
        if base_mouth_center is not None:
            bx, by = (float(v) for v in base_mouth_center)
        else:
            bx, by = float(cx), float(cy)
        if coordinate_space == "base_still_px":
            anchors = {
                "mouth_center": {"x": bx, "y": by},
                "mouth_box": {"x": bx, "y": by, "w": box.w, "h": box.h},
                "coordinate_space": "base_still_px",
            }
        else:
            if base_still_size is None:
                raise PostError("base_still_normalized anchors need the base still size")
            sw, sh = _int_pair(base_still_size, "base_still_size", minimum=1)
            vals = {
                "cx": bx / sw,
                "cy": by / sh,
                "x": bx / sw,
                "y": by / sh,
                "w": box.w / sw,
                "h": box.h / sh,
            }
            bad = sorted(k for k, v in vals.items() if not 0.0 <= v <= 1.0)
            if bad:
                raise PostError(
                    "base_still_normalized anchors outside [0, 1]: " + ", ".join(bad)
                )
            anchors = {
                "mouth_center": {"x": round(vals["cx"], 6), "y": round(vals["cy"], 6)},
                "mouth_box": {
                    "x": round(vals["x"], 6),
                    "y": round(vals["y"], 6),
                    "w": round(vals["w"], 6),
                    "h": round(vals["h"], 6),
                },
                "coordinate_space": "base_still_normalized",
            }
    if base_still is not None:
        anchors["base_still"] = {"name": base_still[0], "sha256": base_still[1]}
    return anchors
