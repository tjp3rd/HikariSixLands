"""Pure-Pillow printable storyboard / animatic PDF exporter.

Renders storyboard panels (shot frame, shot ID, duration, camera notes and
dialogue notes) onto printable US Letter pages and writes them as a multi-page
PDF using only Pillow (Image.save with format "PDF", save_all=True and
append_images=...). No external PDF binaries and no network access.

Determinism rules:
* Pagination is fixed: panels are placed in the given order, left-to-right,
  top-to-bottom, cols * rows panels per page (default 2 x 3 = 6).
* Text uses Pillow's bundled default font (never a system font).
* Frames are fitted with a fixed resampling filter and integer placement.
* PDF document dates are pinned to a fixed epoch value and the title is set
  explicitly, so repeated exports are byte-identical.
* Result paths are portable relative POSIX paths.
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

DEFAULT_COLS = 2
DEFAULT_ROWS = 3
DEFAULT_TITLE = "Storyboard"
DEFAULT_DPI = 150

# US Letter portrait, in pixels at DEFAULT_DPI.
PAGE_WIDTH = 1275
PAGE_HEIGHT = 1650

# Layout constants (pixels).
OUTER_MARGIN = 54
HEADER_HEIGHT = 84
FOOTER_HEIGHT = 40
GUTTER_X = 30
GUTTER_Y = 30
PANEL_PAD = 10
PANEL_HEADER_HEIGHT = 34
NOTES_LINE_HEIGHT = 22
NOTES_LINES = 4

# Palette (print-friendly light page).
PAGE_COLOR = (255, 255, 255)
HEADER_RULE_COLOR = (30, 41, 59)
TITLE_COLOR = (15, 23, 42)
PAGE_NUMBER_COLOR = (71, 85, 105)
PANEL_BORDER_COLOR = (51, 65, 85)
PANEL_HEADER_COLOR = (226, 232, 240)
FRAME_MATTE_COLOR = (241, 245, 249)
FRAME_BORDER_COLOR = (148, 163, 184)
PLACEHOLDER_TEXT_COLOR = (100, 116, 139)
SHOT_ID_COLOR = (15, 23, 42)
DURATION_COLOR = (51, 65, 85)
NOTE_LABEL_COLOR = (30, 41, 59)
NOTE_TEXT_COLOR = (30, 41, 59)

_TITLE_FONT_SIZE = 34
_PAGE_FONT_SIZE = 20
_SHOT_FONT_SIZE = 22
_DURATION_FONT_SIZE = 18
_NOTE_FONT_SIZE = 17
_PLACEHOLDER_FONT_SIZE = 20
_ELLIPSIS = "..."
_FIXED_PDF_DATE = time.gmtime(0)
_CAMERA_LABEL = "Camera: "
_DIALOGUE_LABEL = "Dialogue: "


class StoryboardPdfError(ValueError):
    """Raised when storyboard inputs are invalid or a panel image cannot be read."""


def _is_pos_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _check_str(name: str, value: Any, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise StoryboardPdfError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise StoryboardPdfError(f"{name} must be a non-empty string")
    return value


def _as_path_text(name: str, value: Any) -> str:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip():
        raise StoryboardPdfError(f"{name} must be a non-empty path")
    if "\x00" in value:
        raise StoryboardPdfError(f"{name} must not contain NUL characters")
    return value


def _portable(path_text: str) -> str:
    """Portable relative POSIX path: as given when relative, else relative to the cwd."""
    p = Path(path_text)
    if not p.is_absolute():
        return p.as_posix()
    return Path(os.path.relpath(p.resolve(), Path.cwd().resolve())).as_posix()


def _format_duration(seconds: float) -> str:
    return f"{seconds:.2f} s"


@dataclass(frozen=True)
class StoryboardPanel:
    """One storyboard panel: an optional shot frame plus shot ID, duration and notes."""

    shot_id: str
    duration_s: float = 0.0
    camera_notes: str = ""
    dialogue_notes: str = ""
    image_path: str | Path | None = None

    def __post_init__(self) -> None:
        _check_str("shot_id", self.shot_id, allow_empty=False)
        dur = self.duration_s
        if isinstance(dur, bool) or not isinstance(dur, (int, float)):
            raise StoryboardPdfError("duration_s must be a number")
        dur = float(dur)
        if not math.isfinite(dur) or dur < 0:
            raise StoryboardPdfError("duration_s must be a finite non-negative number")
        object.__setattr__(self, "duration_s", dur)
        _check_str("camera_notes", self.camera_notes)
        _check_str("dialogue_notes", self.dialogue_notes)
        if self.image_path is not None:
            object.__setattr__(self, "image_path", _as_path_text("image_path", self.image_path))


@dataclass(frozen=True)
class StoryboardSheetResult:
    """Description of a written storyboard PDF (paths are portable relative POSIX paths)."""

    output_path: str
    title: str
    page_count: int
    panel_count: int
    cols: int
    rows: int
    panels_per_page: int
    page_width: int
    page_height: int
    dpi: int
    sha256: str
    image_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict of the result."""
        return {
            "output_path": self.output_path,
            "title": self.title,
            "page_count": self.page_count,
            "panel_count": self.panel_count,
            "cols": self.cols,
            "rows": self.rows,
            "panels_per_page": self.panels_per_page,
            "page_width": self.page_width,
            "page_height": self.page_height,
            "dpi": self.dpi,
            "sha256": self.sha256,
            "image_paths": list(self.image_paths),
        }


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: Any) -> int:
    if not text:
        return 0
    left, _, right, _ = draw.textbbox((0, 0), text, font=font)
    return int(right - left)


def _fit_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> str:
    """Truncate text with an ellipsis so it fits within max_width pixels."""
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


def _break_word(draw: ImageDraw.ImageDraw, word: str, font: Any, max_width: int) -> list[str]:
    parts: list[str] = []
    cur = ""
    for ch in word:
        if cur and _text_width(draw, cur + ch, font) > max_width:
            parts.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        parts.append(cur)
    return parts


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> list[str]:
    """Greedy word wrap; explicit newlines start new lines; overlong words are split."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        words = raw.split()
        cur = ""
        for word in words:
            trial = word if not cur else f"{cur} {word}"
            if _text_width(draw, trial, font) <= max_width:
                cur = trial
                continue
            if cur:
                lines.append(cur)
                cur = ""
            if _text_width(draw, word, font) <= max_width:
                cur = word
            else:
                pieces = _break_word(draw, word, font, max_width)
                lines.extend(pieces[:-1])
                cur = pieces[-1] if pieces else ""
        if cur:
            lines.append(cur)
    return lines


def _check_panels(panels: Any) -> list[StoryboardPanel]:
    if isinstance(panels, (str, bytes)) or not isinstance(panels, Sequence):
        raise StoryboardPdfError("panels must be a sequence of StoryboardPanel")
    if not panels:
        raise StoryboardPdfError("panels must contain at least one StoryboardPanel")
    for i, panel in enumerate(panels):
        if not isinstance(panel, StoryboardPanel):
            raise StoryboardPdfError(f"panels[{i}] must be a StoryboardPanel")
    return list(panels)


def _check_grid(cols: Any, rows: Any) -> None:
    for name, value in (("cols", cols), ("rows", rows)):
        if not _is_pos_int(value):
            raise StoryboardPdfError(f"{name} must be a positive integer")


def _load_frame(path_text: str, shot_id: str) -> Image.Image:
    path = Path(path_text)
    if not path.is_file():
        raise StoryboardPdfError(f"panel image not found for shot {shot_id!r}: {_portable(path_text)}")
    try:
        with Image.open(path) as im:
            im.load()
            if im.mode in ("RGBA", "LA", "PA", "P"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (*FRAME_MATTE_COLOR, 255))
                bg.alpha_composite(rgba)
                return bg.convert("RGB")
            return im.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise StoryboardPdfError(
            f"panel image could not be read for shot {shot_id!r}: {_portable(path_text)}"
        ) from exc


def _panel_boxes(cols: int, rows: int) -> list[tuple[int, int, int, int]]:
    grid_top = OUTER_MARGIN + HEADER_HEIGHT
    grid_bottom = PAGE_HEIGHT - OUTER_MARGIN - FOOTER_HEIGHT
    grid_w = PAGE_WIDTH - 2 * OUTER_MARGIN
    grid_h = grid_bottom - grid_top
    cell_w = (grid_w - (cols - 1) * GUTTER_X) // cols
    cell_h = (grid_h - (rows - 1) * GUTTER_Y) // rows
    if cell_w < 4 * PANEL_PAD or cell_h < PANEL_HEADER_HEIGHT + 4 * PANEL_PAD:
        raise StoryboardPdfError("cols/rows produce panels too small to render")
    boxes: list[tuple[int, int, int, int]] = []
    for r in range(rows):
        for c in range(cols):
            x0 = OUTER_MARGIN + c * (cell_w + GUTTER_X)
            y0 = grid_top + r * (cell_h + GUTTER_Y)
            boxes.append((x0, y0, x0 + cell_w, y0 + cell_h))
    return boxes


def _draw_frame(
    page: Image.Image,
    draw: ImageDraw.ImageDraw,
    frame: Image.Image | None,
    box: tuple[int, int, int, int],
) -> None:
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=FRAME_MATTE_COLOR)
    if frame is None:
        font = _font(_PLACEHOLDER_FONT_SIZE)
        label = _fit_text(draw, "No frame", font, w - 2 * PANEL_PAD)
        draw.text(((x0 + x1) / 2, (y0 + y1) / 2), label, font=font, fill=PLACEHOLDER_TEXT_COLOR, anchor="mm")
    else:
        sw, sh = frame.size
        scale = min(w / sw, h / sh)
        nw = max(1, min(w, int(sw * scale)))
        nh = max(1, min(h, int(sh * scale)))
        resized = frame.resize((nw, nh), Image.Resampling.LANCZOS) if (nw, nh) != (sw, sh) else frame
        page.paste(resized, (x0 + (w - nw) // 2, y0 + (h - nh) // 2))
    draw.rectangle((x0, y0, x1 - 1, y1 - 1), outline=FRAME_BORDER_COLOR, width=1)


def _note_lines(
    draw: ImageDraw.ImageDraw,
    panel: StoryboardPanel,
    font: Any,
    avail: int,
) -> list[tuple[str, int, str]]:
    """Return (label, indent, text) lines for the camera and dialogue notes."""
    entries: list[tuple[str, str]] = []
    if panel.camera_notes.strip():
        entries.append((_CAMERA_LABEL, " ".join(panel.camera_notes.split())))
    if panel.dialogue_notes.strip():
        entries.append((_DIALOGUE_LABEL, " ".join(panel.dialogue_notes.split())))
    lines: list[tuple[str, int, str]] = []
    for label, text in entries:
        indent = _text_width(draw, label, font)
        for i, line in enumerate(_wrap_text(draw, text, font, max(1, avail - indent))):
            lines.append((label if i == 0 else "", indent, line))
    if len(lines) > NOTES_LINES:
        lines = lines[:NOTES_LINES]
        label, indent, text = lines[-1]
        room = max(1, avail - indent)
        trimmed = text
        while trimmed and _text_width(draw, trimmed.rstrip() + _ELLIPSIS, font) > room:
            trimmed = trimmed[:-1]
        lines[-1] = (label, indent, trimmed.rstrip() + _ELLIPSIS)
    return lines


def _draw_panel(
    page: Image.Image,
    draw: ImageDraw.ImageDraw,
    panel: StoryboardPanel,
    frame: Image.Image | None,
    box: tuple[int, int, int, int],
) -> None:
    x0, y0, x1, y1 = box
    draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=PAGE_COLOR, outline=PANEL_BORDER_COLOR, width=2)

    # Panel header: shot ID on the left, duration on the right.
    hx0, hy0, hx1 = x0 + 2, y0 + 2, x1 - 2
    draw.rectangle((hx0, hy0, hx1 - 1, hy0 + PANEL_HEADER_HEIGHT - 1), fill=PANEL_HEADER_COLOR)
    shot_font = _font(_SHOT_FONT_SIZE)
    dur_font = _font(_DURATION_FONT_SIZE)
    duration = _format_duration(panel.duration_s)
    dur_w = _text_width(draw, duration, dur_font)
    mid_y = hy0 + PANEL_HEADER_HEIGHT / 2
    draw.text((hx1 - PANEL_PAD, mid_y), duration, font=dur_font, fill=DURATION_COLOR, anchor="rm")
    shot_avail = (hx1 - hx0) - 3 * PANEL_PAD - dur_w
    shot = _fit_text(draw, panel.shot_id, shot_font, shot_avail)
    draw.text((hx0 + PANEL_PAD, mid_y), shot, font=shot_font, fill=SHOT_ID_COLOR, anchor="lm")

    # Notes block sits at the bottom; the frame fills the space above it.
    inner_x0 = x0 + PANEL_PAD
    inner_x1 = x1 - PANEL_PAD
    notes_h = NOTES_LINES * NOTES_LINE_HEIGHT + PANEL_PAD
    frame_top = hy0 + PANEL_HEADER_HEIGHT + PANEL_PAD
    frame_bottom = y1 - PANEL_PAD - notes_h
    if frame_bottom - frame_top >= 20 and inner_x1 - inner_x0 >= 20:
        _draw_frame(page, draw, frame, (inner_x0, frame_top, inner_x1, frame_bottom))
        notes_top = frame_bottom + PANEL_PAD
    else:
        notes_top = frame_top

    note_font = _font(_NOTE_FONT_SIZE)
    avail = inner_x1 - inner_x0
    max_lines = max(0, (y1 - PANEL_PAD - notes_top) // NOTES_LINE_HEIGHT)
    for i, (label, indent, text) in enumerate(_note_lines(draw, panel, note_font, avail)[:max_lines]):
        y = notes_top + i * NOTES_LINE_HEIGHT
        if label:
            draw.text((inner_x0, y), label, font=note_font, fill=NOTE_LABEL_COLOR, anchor="la")
        draw.text(
            (inner_x0 + indent, y),
            _fit_text(draw, text, note_font, max(1, avail - indent)),
            font=note_font,
            fill=NOTE_TEXT_COLOR,
            anchor="la",
        )


def _render_page(
    panels: Sequence[StoryboardPanel],
    frames: Sequence[Image.Image | None],
    boxes: Sequence[tuple[int, int, int, int]],
    *,
    title: str,
    page_index: int,
    page_count: int,
) -> Image.Image:
    page = Image.new("RGB", (PAGE_WIDTH, PAGE_HEIGHT), PAGE_COLOR)
    draw = ImageDraw.Draw(page)
    title_font = _font(_TITLE_FONT_SIZE)
    page_font = _font(_PAGE_FONT_SIZE)
    header_mid = OUTER_MARGIN + HEADER_HEIGHT / 2 - 8
    page_label = f"Page {page_index + 1} / {page_count}"
    label_w = _text_width(draw, page_label, page_font)
    draw.text(
        (PAGE_WIDTH - OUTER_MARGIN, header_mid), page_label, font=page_font, fill=PAGE_NUMBER_COLOR, anchor="rm"
    )
    shown_title = _fit_text(draw, title, title_font, PAGE_WIDTH - 2 * OUTER_MARGIN - label_w - 30)
    draw.text((OUTER_MARGIN, header_mid), shown_title, font=title_font, fill=TITLE_COLOR, anchor="lm")
    rule_y = OUTER_MARGIN + HEADER_HEIGHT - 16
    draw.line((OUTER_MARGIN, rule_y, PAGE_WIDTH - OUTER_MARGIN, rule_y), fill=HEADER_RULE_COLOR, width=3)

    for panel, frame, box in zip(panels, frames, boxes, strict=False):
        _draw_panel(page, draw, panel, frame, box)
    return page


def render_storyboard_pages(
    panels: Sequence[StoryboardPanel],
    cols: int = DEFAULT_COLS,
    rows: int = DEFAULT_ROWS,
    *,
    title: str = DEFAULT_TITLE,
) -> list[Image.Image]:
    """Render panels into printable page images (RGB, US Letter at 150 DPI).

    Panels are paginated deterministically in the given order, cols * rows per
    page. Each page shows title and a "Page i / n" label in its header.
    """
    items = _check_panels(panels)
    _check_grid(cols, rows)
    _check_str("title", title)
    boxes = _panel_boxes(cols, rows)
    frames = [None if p.image_path is None else _load_frame(str(p.image_path), p.shot_id) for p in items]
    per_page = cols * rows
    page_count = -(-len(items) // per_page)
    pages: list[Image.Image] = []
    for page_index in range(page_count):
        start = page_index * per_page
        pages.append(
            _render_page(
                items[start : start + per_page],
                frames[start : start + per_page],
                boxes,
                title=title,
                page_index=page_index,
                page_count=page_count,
            )
        )
    return pages


def export_storyboard_pdf(
    panels: Sequence[StoryboardPanel],
    out_pdf: str | Path,
    title: str = DEFAULT_TITLE,
    *,
    cols: int = DEFAULT_COLS,
    rows: int = DEFAULT_ROWS,
) -> StoryboardSheetResult:
    """Render panels and write a multi-page storyboard PDF at out_pdf.

    Missing parent directories are created. The PDF is written atomically via a
    temporary sibling file. Returns a StoryboardSheetResult whose paths are
    portable relative POSIX paths.
    """
    out_text = _as_path_text("out_pdf", out_pdf)
    out = Path(out_text)
    if out.is_dir():
        raise StoryboardPdfError("out_pdf must be a file path, not a directory")
    if out.suffix.lower() != ".pdf":
        raise StoryboardPdfError("out_pdf must end with .pdf")
    items = _check_panels(panels)
    pages = render_storyboard_pages(items, cols, rows, title=title)

    buf = io.BytesIO()
    pages[0].save(
        buf,
        "PDF",
        save_all=True,
        append_images=pages[1:],
        resolution=float(DEFAULT_DPI),
        title=title,
        creationDate=_FIXED_PDF_DATE,
        modDate=_FIXED_PDF_DATE,
    )
    data = buf.getvalue()

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            tmp.unlink()

    image_paths = tuple(_portable(str(p.image_path)) for p in items if p.image_path is not None)
    return StoryboardSheetResult(
        output_path=_portable(out_text),
        title=title,
        page_count=len(pages),
        panel_count=len(items),
        cols=cols,
        rows=rows,
        panels_per_page=cols * rows,
        page_width=PAGE_WIDTH,
        page_height=PAGE_HEIGHT,
        dpi=DEFAULT_DPI,
        sha256=hashlib.sha256(data).hexdigest(),
        image_paths=image_paths,
    )


__all__ = [
    "StoryboardPanel",
    "StoryboardSheetResult",
    "render_storyboard_pages",
    "export_storyboard_pdf",
]
