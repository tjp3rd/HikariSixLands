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
LINE_MATCH_OPERATIONS = ("recolor_dark_lines", "outline_band", "recolor_and_outline")
LINE_MATCH_PLACEMENTS = ("inside", "outside", "centered")
LINE_MATCH_SOURCES = ("explicit", "base_still")


def _strict_int(value: Any, name: str, *, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PostError(f"{name}: expected an integer, got {value!r}")
    if value < minimum:
        raise PostError(f"{name}: expected >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise PostError(f"{name}: expected <= {maximum}, got {value}")
    return value


@dataclass(frozen=True)
class LineMatchOptions:
    """Explicit settings for deterministic post-color line matching (W2-A, OFF by default).

    Only source-backed candidate operations are implemented (W2A-LINE-MATCH-SPEC.md §6.3):
    - 'recolor_dark_lines' (Candidate A): recolor dark pixels inside the mouth silhouette.
    - 'outline_band' (Candidate B): add an ink band along the alpha silhouette using the
      deterministic integer disc erode/dilate from 'animepipe.mouthset.morphology'.
    - 'recolor_and_outline' (Candidate C): Candidate A followed by Candidate B.
    """

    operation: str
    line_color: tuple[int, int, int]
    line_width_px: int = 1
    band_placement: str = "inside"
    luma_threshold: int = 64
    alpha_threshold: int = 128
    color_source: str = "explicit"
    width_source: str = "explicit"

    def __post_init__(self) -> None:
        if self.operation not in LINE_MATCH_OPERATIONS:
            raise PostError(
                f"line_match.operation must be one of {LINE_MATCH_OPERATIONS}, got {self.operation!r}"
            )
        if self.color_source not in LINE_MATCH_SOURCES:
            raise PostError(
                f"line_match.color_source must be one of {LINE_MATCH_SOURCES}, got {self.color_source!r}"
            )
        if self.width_source not in LINE_MATCH_SOURCES:
            raise PostError(
                f"line_match.width_source must be one of {LINE_MATCH_SOURCES}, got {self.width_source!r}"
            )
        if self.color_source == "base_still" or self.width_source == "base_still":
            raise PostError(
                "line_match base_still derivation is OPEN (W2A-LINE-MATCH-SPEC.md OPEN-3); "
                "provide explicit line_color and line_width_px"
            )
        if (
            not isinstance(self.line_color, (tuple, list))
            or len(self.line_color) != 3
        ):
            raise PostError("line_match.line_color must be a 3-tuple of RGB ints in 0..255")
        rgb = tuple(_strict_int(c, f"line_match.line_color[{i}]", minimum=0, maximum=255) for i, c in enumerate(self.line_color))
        object.__setattr__(self, "line_color", rgb)
        _strict_int(self.line_width_px, "line_match.line_width_px", minimum=0, maximum=64)
        if self.band_placement not in LINE_MATCH_PLACEMENTS:
            raise PostError(
                f"line_match.band_placement must be one of {LINE_MATCH_PLACEMENTS}, got {self.band_placement!r}"
            )
        _strict_int(self.luma_threshold, "line_match.luma_threshold", minimum=0, maximum=255)
        _strict_int(self.alpha_threshold, "line_match.alpha_threshold", minimum=1, maximum=255)

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "line_color": list(self.line_color),
            "line_width_px": int(self.line_width_px),
            "band_placement": self.band_placement,
            "luma_threshold": int(self.luma_threshold),
            "alpha_threshold": int(self.alpha_threshold),
            "color_source": self.color_source,
            "width_source": self.width_source,
        }


def apply_line_match(patch: np.ndarray, options: LineMatchOptions) -> np.ndarray:
    """Apply deterministic integer line matching to one RGBA mouth patch.

    Runs after the optional color transform and before anchor registration.
    Uses integer luma and the integer disc '_erode' / '_dilate' primitives
    from 'animepipe.mouthset.morphology' so output bytes are identical
    across runs and CPU counts.
    """
    if not isinstance(options, LineMatchOptions):
        raise PostError(f"line_match options must be LineMatchOptions, got {type(options).__name__}")
    arr = _as_rgba(patch, "patch")
    out = arr.copy()
    alpha = arr[..., 3]
    color = np.array(options.line_color, dtype=np.uint8)

    if options.operation in ("recolor_dark_lines", "recolor_and_outline"):
        r = out[..., 0].astype(np.int32)
        g = out[..., 1].astype(np.int32)
        b = out[..., 2].astype(np.int32)
        luma = (77 * r + 150 * g + 29 * b + 128) >> 8
        is_line = (alpha >= options.alpha_threshold) & (luma <= options.luma_threshold)
        out[is_line, :3] = color

    if options.operation in ("outline_band", "recolor_and_outline") and options.line_width_px > 0:
        from animepipe.mouthset.morphology import _dilate, _erode

        mask = alpha >= options.alpha_threshold
        w = int(options.line_width_px)
        def _zero_dilate(m: np.ndarray, r: int) -> np.ndarray:
            padded = np.pad(m, r, mode="constant", constant_values=False)
            return _dilate(padded, r)[r:-r, r:-r]

        if options.band_placement == "inside":
            band = mask & ~_erode(mask, w)
            out[band, :3] = color
        elif options.band_placement == "outside":
            band = _zero_dilate(mask, w) & ~mask
            out[band, :3] = color
            out[band, 3] = 255
        else:  # centered
            r_out = w // 2
            r_in = w - r_out
            outer = _zero_dilate(mask, r_out) if r_out > 0 else mask
            inner = _erode(mask, r_in) if r_in > 0 else mask
            band = outer & ~inner
            in_band = band & mask
            out_band = band & ~mask
            out[in_band, :3] = color
            out[out_band, :3] = color
            out[out_band, 3] = 255

    return out


def build_mic_mask(
    box: PatchBox, *, source_path: str | Path | None = None
) -> tuple[np.ndarray, dict[str, Any]]:
    """Build a deterministic separate microphone mask PNG array of 'box' size.

    Encoded as RGBA uint8 with 'R=G=B=mask' (255 = microphone occlusion,
    0 = mouth visible) and 'A=255' so it shares the deterministic PNG writer
    and exact patch dimensions with the mouth patches.
    """
    out = np.zeros((box.h, box.w, 4), dtype=np.uint8)
    out[..., 3] = 255
    if source_path is None:
        return out, {"source": "empty_placeholder", "occluded_pixels": 0}
    src = Path(source_path)
    if src.is_symlink():
        raise PostError(f"mic_mask_source: symbolic link not allowed: {src}")
    arr = read_rgba_png(src)
    h, w = arr.shape[:2]
    if (w, h) == (box.w, box.h):
        cropped = arr
    elif w >= box.x + box.w and h >= box.y + box.h:
        cropped = crop_patch(arr, box)
    else:
        raise PostError(
            f"mic_mask_source size {w}x{h} does not match patch {box.w}x{box.h} "
            f"and cannot cover patch box ({box.x},{box.y},{box.w},{box.h})"
        )
    alpha = cropped[..., 3]
    if int(alpha.min()) < 255:
        occluded = alpha >= 128
    else:
        r = cropped[..., 0].astype(np.int32)
        g = cropped[..., 1].astype(np.int32)
        b = cropped[..., 2].astype(np.int32)
        luma = (77 * r + 150 * g + 29 * b + 128) >> 8
        occluded = luma >= 128
    val = np.where(occluded, np.uint8(255), np.uint8(0))
    out[..., 0] = val
    out[..., 1] = val
    out[..., 2] = val
    return out, {
        "source": "explicit_mask",
        "source_sha256": sha256_bytes(src.read_bytes()),
        "occluded_pixels": int(occluded.sum()),
    }
