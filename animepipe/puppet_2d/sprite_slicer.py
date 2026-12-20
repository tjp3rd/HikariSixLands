"""Deterministic sprite-sheet grid and alpha bounding-box slicer (animepipe v1.5).

Two complementary ways to cut a sprite sheet into ordered sprite regions,
built only on NumPy and Pillow:

* slice_sprite_grid cuts a sheet that is laid out on a regular grid of cells
  of cell_width x cell_height pixels. The first cell starts margin pixels
  from the top-left corner, and neighbouring cells are separated by spacing
  pixels. A cell is only emitted when it fits completely inside the sheet.
  Cells are visited in row-major order (left to right, then top to bottom).
  With skip_empty=True (the default) cells whose pixels are all below the
  alpha threshold are dropped; with skip_empty=False every grid cell is kept.

* detect_sprite_bboxes finds every group of connected non-transparent pixels
  (8-connectivity: pixels that touch by an edge or a corner belong to the
  same sprite) and returns the tight bounding box of each group. Boxes are
  sorted top to bottom by their top edge, then left to right by their left
  edge, then by height and width. Optional padding expands every box and is
  clamped to the sheet bounds; min_area drops boxes whose (unpadded) pixel
  area width * height is smaller than min_area.

Transparency
------------
A pixel is non-transparent when its alpha is greater than or equal to
alpha_threshold. Images without an alpha channel (RGB, L, palette without
transparency, and so on) are treated as fully opaque, so every pixel counts.

Inputs
------
Functions accept a Pillow image (any mode), a uint8 NumPy array shaped
(H, W), (H, W, 3) or (H, W, 4), or a filesystem path (str or os.PathLike)
to an image file. A path is refused when it or any of its ancestor
directories is a symbolic link; that check runs before the path is resolved.
Inputs are never modified, and no pixels are copied out: results only
describe rectangles.

Determinism
-----------
No randomness, clock, or network is used. Every scan runs in a fixed order,
so the same inputs always produce identical regions.

SpriteRegion fields
-------------------
index is the zero-based position of the region in the returned order. For
grid slicing, row and col are the cell position in the grid and name is
"cell_r<row>_c<col>". For bounding-box detection, row and col are -1 and name
is "sprite_<index>". non_empty_pixels counts the non-transparent pixels
inside the returned rectangle.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, UnidentifiedImageError

__all__ = [
    "SpriteRegion",
    "SliceResult",
    "slice_sprite_grid",
    "detect_sprite_bboxes",
]

MODE_GRID = "grid"
MODE_BBOX = "bbox"
_MAX_CELLS = 1_000_000


@dataclass(frozen=True)
class SpriteRegion:
    """One sprite rectangle cut from a sheet.

    Attributes:
        index: Zero-based position in the returned, ordered region list.
        name: Stable label ("cell_r<row>_c<col>" or "sprite_<index>").
        x: Left edge in sheet pixels.
        y: Top edge in sheet pixels.
        width: Rectangle width in pixels.
        height: Rectangle height in pixels.
        row: Grid row for grid slicing, -1 for bounding-box detection.
        col: Grid column for grid slicing, -1 for bounding-box detection.
        non_empty_pixels: Number of non-transparent pixels in the rectangle.
    """

    index: int
    name: str
    x: int
    y: int
    width: int
    height: int
    row: int
    col: int
    non_empty_pixels: int

    def to_dict(self) -> dict[str, int | str]:
        """Return a JSON-serialisable dict of this region."""
        return {
            "index": self.index,
            "name": self.name,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "row": self.row,
            "col": self.col,
            "non_empty_pixels": self.non_empty_pixels,
        }


@dataclass(frozen=True)
class SliceResult:
    """Ordered sprite regions found in one sheet.

    Attributes:
        source_width: Sheet width in pixels.
        source_height: Sheet height in pixels.
        regions: Tuple of SpriteRegion in deterministic order.
        mode: "grid" for slice_sprite_grid, "bbox" for detect_sprite_bboxes.
    """

    source_width: int
    source_height: int
    regions: tuple[SpriteRegion, ...]
    mode: str

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serialisable dict of this result."""
        return {
            "source_width": self.source_width,
            "source_height": self.source_height,
            "mode": self.mode,
            "regions": [region.to_dict() for region in self.regions],
        }


def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _check_int(name: str, value: object, minimum: int) -> int:
    if not _is_int(value):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    ivalue = int(value)
    if ivalue < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {ivalue}")
    return ivalue


def _check_alpha_threshold(value: object) -> int:
    threshold = _check_int("alpha_threshold", value, 0)
    if threshold > 255:
        raise ValueError(f"alpha_threshold must be in [0, 255], got {threshold}")
    return threshold


def _refuse_symlinks(path: Path) -> None:
    """Refuse path when it or any ancestor directory is a symbolic link."""
    absolute = Path(os.path.abspath(path))
    for candidate in (absolute, *absolute.parents):
        if candidate.is_symlink():
            raise ValueError(f"refusing symlink image path: {path.name!r}")


def _load_path(path: Path) -> np.ndarray:
    _refuse_symlinks(path)
    resolved = path.resolve()
    if not resolved.exists():
        raise ValueError(f"image path does not exist: {path.name!r}")
    if not resolved.is_file():
        raise ValueError(f"image path is not a regular file: {path.name!r}")
    try:
        with Image.open(resolved) as img:
            img.load()
            return np.array(img.convert("RGBA"), dtype=np.uint8)
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError(f"could not read image: {path.name!r}") from exc


def _to_rgba_array(source: object, name: str) -> np.ndarray:
    """Return a new (H, W, 4) uint8 RGBA array copied from source."""
    if isinstance(source, (str, os.PathLike)):
        if isinstance(source, bytes):
            raise ValueError(f"{name} path must be str or os.PathLike[str], got bytes")
        return _load_path(Path(os.fspath(source)))
    if isinstance(source, Image.Image):
        return np.array(source.convert("RGBA"), dtype=np.uint8)
    if isinstance(source, np.ndarray):
        if source.dtype != np.uint8:
            raise ValueError(f"{name} array must be uint8, got {source.dtype}")
        if source.ndim == 2:
            rgb = np.repeat(source[:, :, None], 3, axis=2)
            alpha = np.full(source.shape + (1,), 255, dtype=np.uint8)
            return np.concatenate([rgb, alpha], axis=2).astype(np.uint8)
        if source.ndim == 3 and source.shape[2] in (3, 4):
            if source.shape[2] == 4:
                return np.array(source, dtype=np.uint8)
            alpha = np.full(source.shape[:2] + (1,), 255, dtype=np.uint8)
            return np.concatenate([source, alpha], axis=2).astype(np.uint8)
        raise ValueError(
            f"{name} array must have shape (H, W), (H, W, 3) or (H, W, 4), got {source.shape}"
        )
    raise ValueError(
        f"{name} must be a PIL image, uint8 ndarray or image path, got {type(source).__name__}"
    )


def _check_non_empty(arr: np.ndarray, name: str) -> None:
    if arr.shape[0] < 1 or arr.shape[1] < 1:
        raise ValueError(f"{name} must be non-empty, got shape {arr.shape}")


def _grid_starts(size: int, cell: int, margin: int, spacing: int) -> list[int]:
    starts: list[int] = []
    pos = margin
    while pos + cell <= size:
        starts.append(pos)
        pos += cell + spacing
    return starts


def slice_sprite_grid(
    image_or_array: Image.Image | np.ndarray | str | os.PathLike[str],
    *,
    cell_width: int,
    cell_height: int,
    margin: int = 0,
    spacing: int = 0,
    skip_empty: bool = True,
    alpha_threshold: int = 1,
) -> SliceResult:
    """Slice a sprite sheet laid out on a regular grid into SpriteRegions.

    image_or_array may be a Pillow image, a uint8 ndarray shaped (H, W),
    (H, W, 3) or (H, W, 4), or a path to an image file (symlinks refused).
    cell_width and cell_height must be positive integers; margin and spacing
    must be non-negative integers; alpha_threshold must be in [0, 255].
    Cells are returned in row-major order. Empty cells (no pixel with alpha
    >= alpha_threshold) are dropped when skip_empty is True. Returns a
    SliceResult with mode "grid"; the input is never modified.
    """
    cw = _check_int("cell_width", cell_width, 1)
    ch = _check_int("cell_height", cell_height, 1)
    mg = _check_int("margin", margin, 0)
    sp = _check_int("spacing", spacing, 0)
    if not isinstance(skip_empty, (bool, np.bool_)):
        raise ValueError(f"skip_empty must be a bool, got {skip_empty!r}")
    threshold = _check_alpha_threshold(alpha_threshold)

    rgba = _to_rgba_array(image_or_array, "image_or_array")
    _check_non_empty(rgba, "image_or_array")
    height, width = int(rgba.shape[0]), int(rgba.shape[1])
    mask = rgba[..., 3] >= threshold

    xs = _grid_starts(width, cw, mg, sp)
    ys = _grid_starts(height, ch, mg, sp)
    if len(xs) * len(ys) > _MAX_CELLS:
        raise ValueError(
            f"grid would contain {len(xs) * len(ys)} cells, more than {_MAX_CELLS}"
        )

    regions: list[SpriteRegion] = []
    for row, y in enumerate(ys):
        for col, x in enumerate(xs):
            count = int(np.count_nonzero(mask[y : y + ch, x : x + cw]))
            if skip_empty and count == 0:
                continue
            regions.append(
                SpriteRegion(
                    index=len(regions),
                    name=f"cell_r{row}_c{col}",
                    x=x,
                    y=y,
                    width=cw,
                    height=ch,
                    row=row,
                    col=col,
                    non_empty_pixels=count,
                )
            )
    return SliceResult(width, height, tuple(regions), MODE_GRID)


class _UnionFind:
    def __init__(self) -> None:
        self.parent: list[int] = []

    def add(self) -> int:
        label = len(self.parent)
        self.parent.append(label)
        return label

    def find(self, a: int) -> int:
        root = a
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[a] != root:
            self.parent[a], a = root, self.parent[a]
        return root

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def _label_components(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    """Two-pass 8-connected labelling; return (label, x0, y0, x1, y1) per component.

    x1 and y1 are exclusive. Components are listed in order of first discovery
    (row-major), which is deterministic.
    """
    height, width = int(mask.shape[0]), int(mask.shape[1])
    labels = np.full((height, width), -1, dtype=np.int64)
    uf = _UnionFind()
    for y in range(height):
        row = mask[y]
        prev = mask[y - 1] if y > 0 else None
        for x in range(width):
            if not row[x]:
                continue
            neighbours: list[int] = []
            if x > 0 and labels[y, x - 1] >= 0:
                neighbours.append(int(labels[y, x - 1]))
            if prev is not None:
                for nx in (x - 1, x, x + 1):
                    if 0 <= nx < width and prev[nx]:
                        neighbours.append(int(labels[y - 1, nx]))
            if not neighbours:
                labels[y, x] = uf.add()
            else:
                first = min(neighbours)
                labels[y, x] = first
                for other in neighbours:
                    uf.union(first, other)

    boxes: dict[int, list[int]] = {}
    order: list[int] = []
    ys_idx, xs_idx = np.nonzero(labels >= 0)
    for y, x in zip(ys_idx.tolist(), xs_idx.tolist(), strict=True):
        root = uf.find(int(labels[y, x]))
        box = boxes.get(root)
        if box is None:
            boxes[root] = [x, y, x + 1, y + 1]
            order.append(root)
        else:
            if x < box[0]:
                box[0] = x
            if y < box[1]:
                box[1] = y
            if x + 1 > box[2]:
                box[2] = x + 1
            if y + 1 > box[3]:
                box[3] = y + 1
    return [(root, *boxes[root]) for root in order]


def detect_sprite_bboxes(
    rgba_image_or_array: Image.Image | np.ndarray | str | os.PathLike[str],
    *,
    alpha_threshold: int = 1,
    min_area: int = 1,
    padding: int = 0,
) -> SliceResult:
    """Find bounding boxes of connected non-transparent sprites in a sheet.

    rgba_image_or_array may be a Pillow image, a uint8 ndarray shaped (H, W),
    (H, W, 3) or (H, W, 4), or a path to an image file (symlinks refused).
    Pixels with alpha >= alpha_threshold (in [0, 255]) count as
    non-transparent; groups are formed with 8-connectivity. min_area (a
    positive integer) drops boxes whose unpadded width * height is smaller.
    padding (a non-negative integer) expands each box on every side, clamped
    to the sheet. Boxes are sorted by (y, x, height, width). Returns a
    SliceResult with mode "bbox"; the input is never modified.
    """
    threshold = _check_alpha_threshold(alpha_threshold)
    area_min = _check_int("min_area", min_area, 1)
    pad = _check_int("padding", padding, 0)

    rgba = _to_rgba_array(rgba_image_or_array, "rgba_image_or_array")
    _check_non_empty(rgba, "rgba_image_or_array")
    height, width = int(rgba.shape[0]), int(rgba.shape[1])
    mask = rgba[..., 3] >= threshold

    found: list[tuple[int, int, int, int]] = []
    for _root, x0, y0, x1, y1 in _label_components(mask):
        if (x1 - x0) * (y1 - y0) < area_min:
            continue
        found.append((x0, y0, x1, y1))
    found.sort(key=lambda b: (b[1], b[0], b[3] - b[1], b[2] - b[0]))

    regions: list[SpriteRegion] = []
    for x0, y0, x1, y1 in found:
        px0 = max(0, x0 - pad)
        py0 = max(0, y0 - pad)
        px1 = min(width, x1 + pad)
        py1 = min(height, y1 + pad)
        count = int(np.count_nonzero(mask[py0:py1, px0:px1]))
        index = len(regions)
        regions.append(
            SpriteRegion(
                index=index,
                name=f"sprite_{index}",
                x=px0,
                y=py0,
                width=px1 - px0,
                height=py1 - py0,
                row=-1,
                col=-1,
                non_empty_pixels=count,
            )
        )
    return SliceResult(width, height, tuple(regions), MODE_BBOX)
