"""Deterministic ControlPass preprocessors from HeroFrame stills (NumPy + Pillow, $0, offline).

Derives three single-channel ControlPass maps from a pinned HeroFrame still
without any machine-learning weights, network access, or external binaries:

* ``canny`` (edge map): white edges on black, from Sobel gradient magnitude with
  double-threshold hysteresis. Mirrors the Sobel filter used for the ``canny``
  pass in the Blender bridge.
* ``lineart``: black lines on white, from the absolute 8-neighbour Laplacian,
  per-image normalized and thresholded. Mirrors the Laplacian filter used for
  the ``lineart`` pass in the Blender bridge.
* ``depth`` (luma depth proxy): a normalized luminance map used as a stand-in
  depth ControlPass, optionally blurred and optionally inverted.

Determinism rules:
* Inputs are reduced to float64 Rec. 601 luma; every convolution uses fixed
  3x3 kernels, edge padding, and a fixed accumulation order.
* Maps are quantized to uint8 with round-half-up.
* PNGs are saved in mode ``L`` with a fixed ``compress_level`` and an empty
  ``PngInfo`` (no text/time chunks), so repeated runs are byte-identical.
* Receipts record output-directory-relative POSIX paths and SHA-256 digests only.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image, UnidentifiedImageError
from PIL.PngImagePlugin import PngInfo

STAGE = "control_pass_preprocess"
PREPROCESSOR_PASSES: tuple[str, ...] = ("depth", "canny", "lineart")

DEFAULT_EDGE_LOW = 0.10
DEFAULT_EDGE_HIGH = 0.25
DEFAULT_LINEART_THRESHOLD = 0.08
DEFAULT_LINEART_BLUR_SIGMA = 0.8
DEFAULT_DEPTH_BLUR_SIGMA = 1.0

_LUMA_WEIGHTS = (0.299, 0.587, 0.114)
_PNG_COMPRESS_LEVEL = 6
_CHUNK = 1 << 20
_SHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MAX_BLUR_RADIUS = 64

FloatArray = NDArray[np.float64]
UInt8Array = NDArray[np.uint8]

_SOBEL_X: FloatArray = np.array([[-1.0, 0.0, 1.0], [-2.0, 0.0, 2.0], [-1.0, 0.0, 1.0]])
_SOBEL_Y: FloatArray = np.array([[-1.0, -2.0, -1.0], [0.0, 0.0, 0.0], [1.0, 2.0, 1.0]])
_LAPLACIAN_8: FloatArray = np.array([[-1.0, -1.0, -1.0], [-1.0, 8.0, -1.0], [-1.0, -1.0, -1.0]])


class PreprocessorError(ValueError):
    """Raised when a HeroFrame input or preprocessor option is invalid."""


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_number(name: str, value: Any, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PreprocessorError(f"{name} must be a number")
    out = float(value)
    if not math.isfinite(out) or not low <= out <= high:
        raise PreprocessorError(f"{name} must be a finite number in [{low:g}, {high:g}]")
    return out


def _check_bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise PreprocessorError(f"{name} must be a boolean")
    return value


def _check_path(name: str, value: Any) -> Path:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip():
        raise PreprocessorError(f"{name} must be a non-empty path")
    if "\x00" in value:
        raise PreprocessorError(f"{name} must not contain NUL characters")
    return Path(value)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def _rgb_to_luma(rgb: FloatArray) -> FloatArray:
    r, g, b = _LUMA_WEIGHTS
    return rgb[..., 0] * r + rgb[..., 1] * g + rgb[..., 2] * b


def _image_to_luma(image: Image.Image) -> FloatArray:
    if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        flat = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        image = Image.alpha_composite(flat, rgba)
    rgb = np.asarray(image.convert("RGB"), dtype=np.float64)
    return _rgb_to_luma(rgb)


def _array_to_luma(array: NDArray[Any]) -> FloatArray:
    if array.dtype == np.bool_ or not (
        np.issubdtype(array.dtype, np.integer) or np.issubdtype(array.dtype, np.floating)
    ):
        raise PreprocessorError("HeroFrame array must have an integer or floating dtype")
    if array.ndim not in (2, 3):
        raise PreprocessorError("HeroFrame array must have shape (H, W), (H, W, 1), (H, W, 3), or (H, W, 4)")
    if array.shape[0] < 1 or array.shape[1] < 1:
        raise PreprocessorError("HeroFrame must be at least 1x1 pixels")
    data = array.astype(np.float64)
    if not np.all(np.isfinite(data)):
        raise PreprocessorError("HeroFrame array must contain only finite values")
    if np.issubdtype(array.dtype, np.floating) and float(data.max()) <= 1.0:
        data = data * 255.0
    if array.ndim == 2:
        luma = data
    elif array.shape[2] == 1:
        luma = data[..., 0]
    elif array.shape[2] in (3, 4):
        rgb = data[..., :3]
        if array.shape[2] == 4:
            alpha = np.clip(data[..., 3], 0.0, 255.0) / 255.0
            rgb = rgb * alpha[..., None] + 255.0 * (1.0 - alpha[..., None])
        luma = _rgb_to_luma(rgb)
    else:
        raise PreprocessorError("HeroFrame array must have shape (H, W), (H, W, 1), (H, W, 3), or (H, W, 4)")
    return np.clip(luma, 0.0, 255.0)


def load_hero_frame_luma(source: Any) -> FloatArray:
    """Load a HeroFrame still as a float64 luma array in [0, 255] with shape (H, W).

    ``source`` may be a path (``str`` or ``os.PathLike``), a Pillow ``Image``, or a
    NumPy array of shape (H, W), (H, W, 1), (H, W, 3) or (H, W, 4). Floating arrays
    whose maximum value is at most 1.0 are treated as 0..1 and scaled to 0..255
   
    Images with transparency are composited over white.
    """
    if isinstance(source, Image.Image):
        return np.clip(_image_to_luma(source), 0.0, 255.0)
    if isinstance(source, np.ndarray):
        return _array_to_luma(source)
    if isinstance(source, (str, os.PathLike)):
        path = _check_path("hero_frame", source)
        if not path.is_file():
            raise PreprocessorError(f"HeroFrame file not found: {path.name}")
        try:
            with Image.open(path) as image:
                image.load()
                return np.clip(_image_to_luma(image), 0.0, 255.0)
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise PreprocessorError(f"HeroFrame file cannot be read as an image: {path.name}") from exc
    raise PreprocessorError("HeroFrame must be a path, a Pillow Image, or a NumPy array")


class _Luma:
    """Marker wrapper for an already-computed float64 luma array in [0, 255]."""

    __slots__ = ("data",)

    def __init__(self, data: FloatArray) -> None:
        self.data = data


def _coerce_luma(source: Any) -> FloatArray:
    if isinstance(source, _Luma):
        return source.data
    return load_hero_frame_luma(source)


# --------------------------------------------------------------------------- #
# Numeric kernels
# --------------------------------------------------------------------------- #
def _convolve3(image: FloatArray, kernel: FloatArray) -> FloatArray:
    padded = np.pad(image, 1, mode="edge")
    h, w = image.shape
    out = np.zeros((h, w), dtype=np.float64)
    for ky in range(3):
        for kx in range(3):
            weight = float(kernel[ky, kx])
            if weight != 0.0:
                out += weight * padded[ky : ky + h, kx : kx + w]
    return out


def _gaussian_kernel_1d(sigma: float) -> FloatArray:
    radius = min(_MAX_BLUR_RADIUS, max(1, math.ceil(3.0 * sigma)))
    x = np.arange(-radius, radius + 1, dtype=np.float64)
    k = np.exp(-(x * x) / (2.0 * sigma * sigma))
    return k / float(k.sum())


def _convolve_1d(image: FloatArray, kernel: FloatArray, axis: int) -> FloatArray:
    radius = len(kernel) // 2
    pad = [(0, 0), (0, 0)]
    pad[axis] = (radius, radius)
    padded = np.pad(image, pad, mode="edge")
    n = image.shape[axis]
    out = np.zeros(image.shape, dtype=np.float64)
    for i, weight in enumerate(kernel):
        if axis == 0:
            out += float(weight) * padded[i : i + n, :]
        else:
            out += float(weight) * padded[:, i : i + n]
    return out


def _gaussian_blur(image: FloatArray, sigma: float) -> FloatArray:
    if sigma <= 0.0:
        return image.astype(np.float64, copy=True)
    k = _gaussian_kernel_1d(sigma)
    return _convolve_1d(_convolve_1d(image, k, axis=1), k, axis=0)


def _to_uint8(values: FloatArray) -> UInt8Array:
    """Round half up and clip to [0, 255] as uint8."""
    return np.clip(np.floor(values + 0.5), 0.0, 255.0).astype(np.uint8)


def _hysteresis(strong: NDArray[np.bool_], weak: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """Keep weak pixels 8-connected (through other weak pixels) to a strong pixel."""
    kept = strong.copy()
    candidate = weak & ~strong
    if not candidate.any():
        return kept
    while True:
        grown = np.zeros_like(kept)
        padded = np.pad(kept, 1, mode="constant", constant_values=False)
        h, w = kept.shape
        for dy in range(3):
            for dx in range(3):
                grown |= padded[dy : dy + h, dx : dx + w]
        new = kept | (candidate & grown)
        if np.array_equal(new, kept):
            return kept
        kept = new


# --------------------------------------------------------------------------- #
# Maps
# --------------------------------------------------------------------------- #
def extract_edge_map(
    hero_frame: Any,
    *,
    low: float = DEFAULT_EDGE_LOW,
    high: float = DEFAULT_EDGE_HIGH,
    blur_sigma: float = DEFAULT_LINEART_BLUR_SIGMA,
) -> UInt8Array:
    """Return the ``canny`` edge ControlPass: uint8 (H, W), 255 = edge, 0 = background.

    Sobel gradients are computed on the optionally blurred luma; magnitude is
    normalized by its own maximum, then double-thresholded (``low`` < ``high``,
    both fractions of the maximum) with 8-connected hysteresis.
    """
    low_f = _check_number("low", low, 0.0, 1.0)
    high_f = _check_number("high", high, 0.0, 1.0)
    if not low_f < high_f:
        raise PreprocessorError("low must be less than high")
    sigma = _check_number("blur_sigma", blur_sigma, 0.0, 20.0)
    luma = _gaussian_blur(_coerce_luma(hero_frame), sigma)
    gx = _convolve3(luma, _SOBEL_X)
    gy = _convolve3(luma, _SOBEL_Y)
    mag = np.hypot(gx, gy)
    peak = float(mag.max()) if mag.size else 0.0
    if peak <= 0.0:
        return np.zeros(luma.shape, dtype=np.uint8)
    norm = mag / peak
    strong = norm >= high_f
    weak = norm >= low_f
    edges = _hysteresis(strong, weak)
    return np.where(edges, 255, 0).astype(np.uint8)


def extract_lineart_map(
    hero_frame: Any,
    *,
    threshold: float = DEFAULT_LINEART_THRESHOLD,
    blur_sigma: float = DEFAULT_LINEART_BLUR_SIGMA,
) -> UInt8Array:
    """Return the ``lineart`` ControlPass: uint8 (H, W), 0 = line, 255 = paper.

    The absolute 8-neighbour Laplacian of the optionally blurred luma is
    normalized by its own maximum; pixels at or above ``threshold`` (a fraction
    of the maximum) become black lines. With ``threshold`` 0 every non-zero
    response becomes a line.
    """
    thr = _check_number("threshold", threshold, 0.0, 1.0)
    sigma = _check_number("blur_sigma", blur_sigma, 0.0, 20.0)
    luma = _gaussian_blur(_coerce_luma(hero_frame), sigma)
    response = np.abs(_convolve3(luma, _LAPLACIAN_8))
    peak = float(response.max()) if response.size else 0.0
    if peak <= 0.0:
        return np.full(luma.shape, 255, dtype=np.uint8)
    if thr <= 0.0:
        lines = response > 0.0
    else:
        lines = (response / peak) >= thr
    return np.where(lines, 0, 255).astype(np.uint8)


def extract_luma_depth_proxy(
    hero_frame: Any,
    *,
    invert: bool = False,
    normalize: bool = True,
    blur_sigma: float = DEFAULT_DEPTH_BLUR_SIGMA,
) -> UInt8Array:
    """Return the ``depth`` luma-proxy ControlPass: uint8 (H, W) grayscale.

    By default brighter pixels mean brighter luma. With ``normalize`` the blurred
    luma is min-max stretched to 0..255 (a flat image maps to its own constant
    level); ``invert`` flips the polarity (255 - value).
    """
    inv = _check_bool("invert", invert)
    norm = _check_bool("normalize", normalize)
    sigma = _check_number("blur_sigma", blur_sigma, 0.0, 20.0)
    luma = _gaussian_blur(_coerce_luma(hero_frame), sigma)
    if norm:
        lo = float(luma.min())
        hi = float(luma.max())
        if hi - lo > 0.0:
            luma = (luma - lo) / (hi - lo) * 255.0
    out = _to_uint8(luma)
    if inv:
        out = (255 - out.astype(np.int16)).astype(np.uint8)
    return out


_EXTRACTORS = {
    "canny": extract_edge_map,
    "lineart": extract_lineart_map,
    "depth": extract_luma_depth_proxy,
}


def extract_control_pass_map(hero_frame: Any, pass_name: str) -> UInt8Array:
    """Return the default map for one pass name in ``PREPROCESSOR_PASSES``."""
    if not isinstance(pass_name, str) or pass_name not in _EXTRACTORS:
        raise PreprocessorError(
            f"unknown pass {pass_name!r}; valid: {', '.join(PREPROCESSOR_PASSES)}"
        )
    return _EXTRACTORS[pass_name](hero_frame)


# --------------------------------------------------------------------------- #
# Saving and receipts
# --------------------------------------------------------------------------- #
def save_control_pass_png(array: NDArray[Any], path: str | Path) -> str:
    """Save a uint8 (H, W) map as a deterministic grayscale PNG; return its SHA-256."""
    out = _check_path("path", path)
    arr = np.asarray(array)
    if arr.ndim != 2 or arr.dtype != np.uint8:
        raise PreprocessorError("ControlPass map must be a 2-D uint8 array")
    if arr.shape[0] < 1 or arr.shape[1] < 1:
        raise PreprocessorError("ControlPass map must be at least 1x1 pixels")
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr).save(
        out, format="PNG", compress_level=_PNG_COMPRESS_LEVEL, pnginfo=PngInfo(), optimize=False
    )
    return _sha256(out)


def _normalize_passes(passes: Any) -> tuple[str, ...]:
    if isinstance(passes, (str, bytes)) or not isinstance(passes, Sequence):
        raise PreprocessorError("passes must be a sequence of pass names")
    seen: set[str] = set()
    for p in passes:
        if not isinstance(p, str) or p not in PREPROCESSOR_PASSES:
            raise PreprocessorError(f"unknown pass {p!r}; valid: {', '.join(PREPROCESSOR_PASSES)}")
        if p in seen:
            raise PreprocessorError(f"duplicate pass {p!r}")
        seen.add(p)
    if not seen:
        raise PreprocessorError("passes must name at least one pass")
    return tuple(p for p in PREPROCESSOR_PASSES if p in seen)


@dataclass(frozen=True)
class ControlPassPreprocessResult:
    """Portable receipt of the ControlPass maps derived from one HeroFrame."""

    shot_id: str
    hero_frame: str
    width: int
    height: int
    frame: int
    passes: tuple[str, ...]
    output_paths: tuple[str, ...]
    output_hashes: tuple[str, ...]
    source_sha256: str | None = None
    stage: str = field(default=STAGE)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready receipt with relative output paths only."""
        return {
            "shot_id": self.shot_id,
            "stage": self.stage,
            "hero_frame": self.hero_frame,
            "source_sha256": self.source_sha256,
            "width": self.width,
            "height": self.height,
            "frame": self.frame,
            "passes": list(self.passes),
            "output_paths": list(self.output_paths),
            "output_hashes": list(self.output_hashes),
            "passed": bool(self.output_paths) and len(self.output_paths) == len(self.output_hashes),
            "cost_usd": 0.0,
            "stochastic": False,
        }


def generate_control_passes(
    hero_frame: Any,
    output_dir: str | Path,
    *,
    shot_id: str = "shot",
    passes: Sequence[str] = PREPROCESSOR_PASSES,
    frame: int = 1,
) -> ControlPassPreprocessResult:
    """Derive and save ControlPass maps from a HeroFrame still.

    Files are written to ``<output_dir>/<pass>/<shot_id>_<pass>_<frame:04d>.png``,
    matching the Blender ControlPass naming. ``passes`` is reordered to
    ``PREPROCESSOR_PASSES`` order. Returns a portable receipt.
    """
    if not isinstance(shot_id, str) or not _SHOT_ID_RE.match(shot_id):
        raise PreprocessorError("shot_id must match [A-Za-z0-9][A-Za-z0-9_.-]*")
    if not _is_int(frame) or frame < 0:
        raise PreprocessorError("frame must be an integer >= 0")
    ordered = _normalize_passes(passes)
    out_dir = _check_path("output_dir", output_dir)
    luma = np.ascontiguousarray(load_hero_frame_luma(hero_frame), dtype=np.float64)

    source_label = "<memory>"
    source_sha: str | None = None
    if isinstance(hero_frame, (str, os.PathLike)):
        src_path = _check_path("hero_frame", hero_frame)
        source_label = src_path.name
        source_sha = _sha256(src_path)

    width_pad = max(4, len(str(frame)))
    rel_paths: list[str] = []
    hashes: list[str] = []
    for p in ordered:
        arr = _EXTRACTORS[p](_Luma(luma))
        rel = f"{p}/{shot_id}_{p}_{frame:0{width_pad}d}.png"
        hashes.append(save_control_pass_png(arr, out_dir / rel))
        rel_paths.append(rel)
    h, w = luma.shape
    return ControlPassPreprocessResult(
        shot_id=shot_id,
        hero_frame=source_label,
        width=int(w),
        height=int(h),
        frame=int(frame),
        passes=ordered,
        output_paths=tuple(rel_paths),
        output_hashes=tuple(hashes),
        source_sha256=source_sha,
    )


__all__ = [
    "DEFAULT_DEPTH_BLUR_SIGMA",
    "DEFAULT_EDGE_HIGH",
    "DEFAULT_EDGE_LOW",
    "DEFAULT_LINEART_BLUR_SIGMA",
    "DEFAULT_LINEART_THRESHOLD",
    "PREPROCESSOR_PASSES",
    "STAGE",
    "ControlPassPreprocessResult",
    "PreprocessorError",
    "extract_control_pass_map",
    "extract_edge_map",
    "extract_lineart_map",
    "extract_luma_depth_proxy",
    "generate_control_passes",
    "load_hero_frame_luma",
    "save_control_pass_png",
]
