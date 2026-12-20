"""Deterministic contact-sheet rendering for HeroFrame / ControlPass thumbnails.

Builds a single PNG grid that lays out shot thumbnails in row-major order, with a
dark-slate title header, and per tile: the shot ID, timecode, optional beat
label, and an optional colour-coded QA badge (``PASS`` / ``WARN`` / ``FAIL``).

Determinism rules:
* Only Pillow is used; text uses Pillow's bundled default font (never a system
  font), so output does not depend on installed fonts.
* Tiles are fitted with integer placement and a fixed resampling filter.
* The PNG is saved as RGB with a fixed ``compress_level`` and an empty
  ``PngInfo`` (no text/time chunks), so repeated runs are byte-identical.
* Tiles are rendered in the order given; the input order is never sorted.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError
from PIL.PngImagePlugin import PngInfo

VALID_QA_STATUSES = ("", "PASS", "WARN", "FAIL")

DEFAULT_COLUMNS = 4
DEFAULT_TILE_WIDTH = 320
DEFAULT_TILE_HEIGHT = 180
DEFAULT_HEADER_TITLE = "animepipe Contact Sheet"
DEFAULT_TIMECODE = "00:00:00:00"

# Layout constants (pixels).
OUTER_MARGIN = 12
GUTTER = 8
HEADER_HEIGHT = 48
CAPTION_HEIGHT = 40
BADGE_MARGIN = 6

# Palette.
BACKGROUND_COLOR = (15, 23, 42)  # slate-900
HEADER_COLOR = (30, 41, 59)  # slate-800 (dark slate)
TILE_MATTE_COLOR = (2, 6, 23)  # slate-950 letterbox bars
CAPTION_COLOR = (51, 65, 85)  # slate-700
HEADER_TEXT_COLOR = (241, 245, 249)
SHOT_ID_COLOR = (241, 245, 249)
META_TEXT_COLOR = (203, 213, 225)
BADGE_TEXT_COLOR = (15, 23, 42)

QA_BADGE_COLORS: dict[str, tuple[int, int, int]] = {
    "PASS": (34, 197, 94),  # green
    "WARN": (234, 179, 8),  # amber
    "FAIL": (239, 68, 68),  # red
}

_HEADER_FONT_SIZE = 22
_SHOT_FONT_SIZE = 15
_META_FONT_SIZE = 13
_BADGE_FONT_SIZE = 13
_PNG_COMPRESS_LEVEL = 6
_CHUNK = 1 << 20
_ELLIPSIS = "..."


class ContactSheetError(ValueError):
    """Raised when contact-sheet inputs are invalid or a tile image cannot be read."""


def _is_pos_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _check_str(name: str, value: Any, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ContactSheetError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise ContactSheetError(f"{name} must be a non-empty string")
    return value


def _check_path(name: str, value: Any) -> Path:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip():
        raise ContactSheetError(f"{name} must be a non-empty path")
    if "\x00" in value:
        raise ContactSheetError(f"{name} must not contain NUL characters")
    return Path(value)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class ContactSheetTile:
    """One thumbnail to place on the contact sheet."""

    image_path: str | Path
    shot_id: str
    timecode: str = DEFAULT_TIMECODE
    beat_label: str = ""
    qa_status: str = ""

    def __post_init__(self) -> None:
        put = object.__setattr__
        put(self, "image_path", _check_path("image_path", self.image_path).as_posix())
        _check_str("shot_id", self.shot_id, allow_empty=False)
        _check_str("timecode", self.timecode)
        _check_str("beat_label", self.beat_label)
        if self.qa_status not in VALID_QA_STATUSES:
            raise ContactSheetError(
                f"qa_status must be one of {', '.join(repr(s) for s in VALID_QA_STATUSES)}; got {self.qa_status!r}"
            )


@dataclass(frozen=True)
class ContactSheetResult:
    """Description of a written contact sheet."""

    output_path: str
    width: int
    height: int
    columns: int
    rows: int
    tile_count: int
    sha256: str


def contact_sheet_size(
    tile_count: int,
    *,
    columns: int = DEFAULT_COLUMNS,
    tile_width: int = DEFAULT_TILE_WIDTH,
    tile_height: int = DEFAULT_TILE_HEIGHT,
) -> tuple[int, int, int, int]:
    """Return ``(width, height, columns_used, rows)`` for a sheet of ``tile_count`` tiles.

    ``columns_used`` is ``min(columns, tile_count)`` so a short sheet is not padded
    with empty columns.
    """
    if not _is_pos_int(tile_count):
        raise ContactSheetError("tile_count must be a positive integer")
    for name, value in (("columns", columns), ("tile_width", tile_width), ("tile_height", tile_height)):
        if not _is_pos_int(value):
            raise ContactSheetError(f"{name} must be a positive integer")
    cols_used = min(columns, tile_count)
    rows = -(-tile_count // cols_used)
    width = 2 * OUTER_MARGIN + cols_used * tile_width + (cols_used - 1) * GUTTER
    cell_h = tile_height + CAPTION_HEIGHT
    height = HEADER_HEIGHT + OUTER_MARGIN + rows * cell_h + (rows - 1) * GUTTER + OUTER_MARGIN
    return width, height, cols_used, rows


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: Any) -> int:
    if not text:
        return 0
    left, _, right, _ = draw.textbbox((0, 0), text, font=font)
    return int(right - left)


def _fit_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> str:
    """Truncate ``text`` with an ellipsis so it fits within ``max_width`` pixels."""
    if max_width <= 0:
        return ""
    if _text_width(draw, text, font) <= max_width:
        return text
    if _text_width(draw, _ELLIPSIS, font) > max_width:
        return ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _text_width(draw, text[:mid].rstrip() + _ELLIPSIS, font) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + _ELLIPSIS


def _load_tile_image(path: Path, tile_width: int, tile_height: int) -> Image.Image:
    if not path.is_file():
        raise ContactSheetError(f"tile image not found: {path.as_posix()}")
    try:
        with Image.open(path) as im:
            im.load()
            src = im.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ContactSheetError(f"tile image could not be read: {path.as_posix()}") from exc
    sw, sh = src.size
    scale = min(tile_width / sw, tile_height / sh)
    nw = max(1, min(tile_width, int(sw * scale)))
    nh = max(1, min(tile_height, int(sh * scale)))
    resized = src.resize((nw, nh), Image.Resampling.LANCZOS) if (nw, nh) != (sw, sh) else src
    box = Image.new("RGB", (tile_width, tile_height), TILE_MATTE_COLOR)
    box.paste(resized, ((tile_width - nw) // 2, (tile_height - nh) // 2))
    return box


def _draw_badge(draw: ImageDraw.ImageDraw, status: str, right: int, top: int, font: Any) -> None:
    color = QA_BADGE_COLORS[status]
    tw = _text_width(draw, status, font)
    pad_x, pad_y = 6, 3
    bw = tw + 2 * pad_x
    bh = _BADGE_FONT_SIZE + 2 * pad_y + 2
    x1 = right - BADGE_MARGIN
    x0 = x1 - bw
    y0 = top + BADGE_MARGIN
    draw.rounded_rectangle((x0, y0, x1, y0 + bh), radius=4, fill=color)
    draw.text((x0 + pad_x, y0 + bh / 2), status, font=font, fill=BADGE_TEXT_COLOR, anchor="lm")


def build_contact_sheet(
    tiles: Sequence[ContactSheetTile],
    output_path: str | Path,
    *,
    columns: int = DEFAULT_COLUMNS,
    tile_width: int = DEFAULT_TILE_WIDTH,
    tile_height: int = DEFAULT_TILE_HEIGHT,
    header_title: str = DEFAULT_HEADER_TITLE,
) -> ContactSheetResult:
    """Render ``tiles`` into a deterministic PNG contact sheet at ``output_path``.

    Tiles are placed left-to-right, top-to-bottom in the given order. Missing
    parent directories of ``output_path`` are created. Returns a
    ContactSheetResult with the final dimensions and SHA-256 of the file.
    """
    if isinstance(tiles, (str, bytes)) or not isinstance(tiles, Sequence):
        raise ContactSheetError("tiles must be a sequence of ContactSheetTile")
    if not tiles:
        raise ContactSheetError("tiles must contain at least one ContactSheetTile")
    for i, tile in enumerate(tiles):
        if not isinstance(tile, ContactSheetTile):
            raise ContactSheetError(f"tiles[{i}] must be a ContactSheetTile")
    for name, value in (("columns", columns), ("tile_width", tile_width), ("tile_height", tile_height)):
        if not _is_pos_int(value):
            raise ContactSheetError(f"{name} must be a positive integer")
    _check_str("header_title", header_title)
    out = _check_path("output_path", output_path)
    if out.is_dir():
        raise ContactSheetError("output_path must be a file path, not a directory")

    tile_count = len(tiles)
    width, height, cols_used, rows = contact_sheet_size(
        tile_count, columns=columns, tile_width=tile_width, tile_height=tile_height
    )

    # Load every tile before touching the output so a bad input never leaves a partial file.
    images = [_load_tile_image(Path(str(t.image_path)), tile_width, tile_height) for t in tiles]

    canvas = Image.new("RGB", (width, height), BACKGROUND_COLOR)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, width, HEADER_HEIGHT - 1), fill=HEADER_COLOR)
    header_font = _font(_HEADER_FONT_SIZE)
    title = _fit_text(draw, header_title, header_font, width - 2 * OUTER_MARGIN)
    draw.text((OUTER_MARGIN, HEADER_HEIGHT / 2), title, font=header_font, fill=HEADER_TEXT_COLOR, anchor="lm")

    shot_font = _font(_SHOT_FONT_SIZE)
    meta_font = _font(_META_FONT_SIZE)
    badge_font = _font(_BADGE_FONT_SIZE)
    cell_h = tile_height + CAPTION_HEIGHT

    for idx, (tile, img) in enumerate(zip(tiles, images, strict=True)):
        col, row = idx % cols_used, idx // cols_used
        x = OUTER_MARGIN + col * (tile_width + GUTTER)
        y = HEADER_HEIGHT + OUTER_MARGIN + row * (cell_h + GUTTER)
        canvas.paste(img, (x, y))
        if tile.qa_status:
            _draw_badge(draw, tile.qa_status, x + tile_width, y, badge_font)

        cap_top = y + tile_height
        draw.rectangle((x, cap_top, x + tile_width - 1, cap_top + CAPTION_HEIGHT - 1), fill=CAPTION_COLOR)
        pad = 6
        avail = tile_width - 2 * pad
        shot = _fit_text(draw, tile.shot_id, shot_font, avail)
        draw.text((x + pad, cap_top + 11), shot, font=shot_font, fill=SHOT_ID_COLOR, anchor="lm")
        if tile.beat_label:
            meta = f"{tile.timecode}  |  {tile.beat_label}" if tile.timecode else tile.beat_label
        else:
            meta = tile.timecode
        meta = _fit_text(draw, meta, meta_font, avail)
        draw.text((x + pad, cap_top + 29), meta, font=meta_font, fill=META_TEXT_COLOR, anchor="lm")

    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, format="PNG", compress_level=_PNG_COMPRESS_LEVEL, pnginfo=PngInfo(), optimize=False)

    return ContactSheetResult(
        output_path=out.as_posix(),
        width=width,
        height=height,
        columns=cols_used,
        rows=rows,
        tile_count=tile_count,
        sha256=_sha256(out),
    )


__all__ = [
    "BADGE_MARGIN",
    "CAPTION_HEIGHT",
    "DEFAULT_COLUMNS",
    "DEFAULT_HEADER_TITLE",
    "DEFAULT_TILE_HEIGHT",
    "DEFAULT_TILE_WIDTH",
    "GUTTER",
    "HEADER_COLOR",
    "HEADER_HEIGHT",
    "OUTER_MARGIN",
    "QA_BADGE_COLORS",
    "VALID_QA_STATUSES",
    "ContactSheetError",
    "ContactSheetResult",
    "ContactSheetTile",
    "build_contact_sheet",
    "contact_sheet_size",
]
