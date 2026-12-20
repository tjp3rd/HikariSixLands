"""Deterministic 2D camera motion curves for PuppetRoute (animepipe v0).

Computes per-frame crop boxes (left, top, right, bottom) (PIL convention:
right / bottom are exclusive) that describe a virtual 2D camera move over
a source image of size width x height.

Modes (CAMERA_MODES):

* static    - constant centered crop at zoom for every frame.
* slow_push - zoom in from 1.0 to zoom, centered.
* slow_pull - zoom out from zoom to 1.0, centered.
* pan       - constant zoom while the crop window travels across the
  available slack in the direction (pan_x, pan_y).
* ken_burns - zoom in from 1.0 to zoom while panning in the
  direction (pan_x, pan_y).

Easings (CAMERA_EASINGS): linear, ease_in, ease_out, ease_in_out.

Guarantees:

* Deterministic: pure arithmetic only, no randomness, no I/O.
* Safe overscan bounds: every crop box satisfies
  0 <= left < right <= width and 0 <= top < bottom <= height.
* zoom is a magnification factor; zoom >= 1.0 keeps the crop inside the
  source image. zoom == 1.0 yields the full frame (and disables panning).
* Normalized progress p = frame_idx / (total_frames - 1) (0.0 when
  total_frames == 1).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

CAMERA_MODES: tuple[str, ...] = ("static", "slow_push", "slow_pull", "pan", "ken_burns")
CAMERA_EASINGS: tuple[str, ...] = ("linear", "ease_in", "ease_out", "ease_in_out")
_PAN_MODES = frozenset({"pan", "ken_burns"})

__all__ = [
    "CAMERA_EASINGS",
    "CAMERA_MODES",
    "CameraCurve",
    "compute_frame_crop",
    "ease_progress",
]


def _check_int(name: str, value: int, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if ivalue < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {ivalue}")
    return ivalue


def _check_float(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.floating, np.integer)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return fvalue


def _check_zoom(zoom: float) -> float:
    z = _check_float("zoom", zoom)
    if z < 1.0:
        raise ValueError(f"zoom must be >= 1.0, got {z}")
    return z


def _check_choice(name: str, value: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"unsupported {name} {value!r}; expected one of {list(choices)}")
    return value


def ease_progress(progress: float, easing: str = "ease_in_out") -> float:
    """Map normalized progress in [0, 1] through easing."""
    _check_choice("easing", easing, CAMERA_EASINGS)
    p = float(np.clip(_check_float("progress", progress), 0.0, 1.0))
    if easing == "linear":
        eased = p
    elif easing == "ease_in":
        eased = p * p
    elif easing == "ease_out":
        eased = 1.0 - (1.0 - p) * (1.0 - p)
    else:  # ease_in_out: smoothstep
        eased = p * p * (3.0 - 2.0 * p)
    return float(np.clip(eased, 0.0, 1.0))


def _normalized_progress(frame_idx: int, total_frames: int) -> float:
    total = _check_int("total_frames", total_frames, minimum=1)
    idx = _check_int("frame_idx", frame_idx, minimum=0)
    if idx >= total:
        raise ValueError(f"frame_idx must be in [0, {total}), got {idx}")
    if total == 1:
        return 0.0
    return idx / (total - 1)


def _crop_extent(size: int, zoom: float) -> int:
    return int(np.clip(int(round(size / zoom)), 1, size))


def _axis_origin(size: int, extent: int, offset: float) -> int:
    """Place a window of extent pixels; offset in [-1, 1] (0 = centered)."""
    slack = size - extent
    off = float(np.clip(offset, -1.0, 1.0))
    origin = int(round((slack / 2.0) * (1.0 + off)))
    return int(np.clip(origin, 0, slack))


@dataclass(frozen=True)
class CameraCurve:
    """A deterministic 2D camera move.

    pan_x / pan_y are direction components; only their signs and relative
    magnitudes matter (they are normalized to the largest magnitude, so values
    stay within [-1, 1]). For pan / ken_burns, both zero means the
    default left-to-right pan (pan_x = 1). They are ignored by the other
    modes.
    """

    mode: str
    easing: str = "ease_in_out"
    zoom: float = 1.08
    pan_x: float = 0.0
    pan_y: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", _check_choice("mode", self.mode, CAMERA_MODES))
        object.__setattr__(self, "easing", _check_choice("easing", self.easing, CAMERA_EASINGS))
        object.__setattr__(self, "zoom", _check_zoom(self.zoom))
        object.__setattr__(self, "pan_x", _check_float("pan_x", self.pan_x))
        object.__setattr__(self, "pan_y", _check_float("pan_y", self.pan_y))

    def evaluate(self, frame_idx: int, total_frames: int) -> float:
        """Return the eased progress in [0, 1] for frame_idx."""
        return ease_progress(_normalized_progress(frame_idx, total_frames), self.easing)

    def _pan_direction(self) -> tuple[float, float]:
        if self.mode not in _PAN_MODES:
            return 0.0, 0.0
        vec = np.array([self.pan_x, self.pan_y], dtype=np.float64)
        scale = float(np.max(np.abs(vec)))
        if scale == 0.0:
            return 1.0, 0.0
        vec = vec / scale
        return float(vec[0]), float(vec[1])

    def _zoom_and_offset(self, t: float) -> tuple[float, float, float]:
        dx, dy = self._pan_direction()
        if self.mode == "static":
            return self.zoom, 0.0, 0.0
        if self.mode == "slow_push":
            return 1.0 + (self.zoom - 1.0) * t, 0.0, 0.0
        if self.mode == "slow_pull":
            return 1.0 + (self.zoom - 1.0) * (1.0 - t), 0.0, 0.0
        travel = 2.0 * t - 1.0  # -1 (start side) .. +1 (end side)
        zoom = self.zoom if self.mode == "pan" else 1.0 + (self.zoom - 1.0) * t
        return zoom, dx * travel, dy * travel

    def crop_box(
        self, width: int, height: int, frame_idx: int, total_frames: int
    ) -> tuple[int, int, int, int]:
        """Return the clamped crop box (left, top, right, bottom) for a frame."""
        w = _check_int("width", width, minimum=1)
        h = _check_int("height", height, minimum=1)
        t = self.evaluate(frame_idx, total_frames)
        zoom, off_x, off_y = self._zoom_and_offset(t)
        crop_w = _crop_extent(w, zoom)
        crop_h = _crop_extent(h, zoom)
        left = _axis_origin(w, crop_w, off_x)
        top = _axis_origin(h, crop_h, off_y)
        right = int(np.clip(left + crop_w, left + 1, w))
        bottom = int(np.clip(top + crop_h, top + 1, h))
        return left, top, right, bottom


def compute_frame_crop(
    width: int,
    height: int,
    frame_idx: int,
    total_frames: int,
    mode: str,
    easing: str = "ease_in_out",
    zoom: float = 1.08,
) -> tuple[int, int, int, int]:
    """Return the crop box for frame_idx of a mode camera move.

    pan / ken_burns use the default left-to-right direction; build a
    CameraCurve directly to choose another pan direction.
    """
    curve = CameraCurve(mode=mode, easing=easing, zoom=zoom)
    return curve.crop_box(width, height, frame_idx, total_frames)
