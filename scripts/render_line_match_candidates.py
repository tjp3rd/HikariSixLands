#!/usr/bin/env python3
"""Render deterministic side-by-side line-match candidate outputs on a placeholder mouth pack.

For LEO's first look-match test (W2A-LINE-MATCH-SPEC.md §6.3, OPEN-1..OPEN-8).
Strictly $0, local-only, and synthetic placeholder shapes only (no real characters,
no lore). Produces one contact-sheet PNG comparing:
  1. skip (line match OFF, default)
  2. Candidate A: recolor_dark_lines
  3. Candidate B (inside): outline_band, band_placement="inside"
  4. Candidate B (outside): outline_band, band_placement="outside"
  5. Candidate B (centered): outline_band, band_placement="centered"
  6. Candidate C: recolor_and_outline
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from animepipe.mouthset.post import LineMatchOptions, apply_line_match, encode_png


def make_placeholder_patches(size: tuple[int, int] = (96, 64)) -> dict[str, np.ndarray]:
    """Build deterministic synthetic placeholder mouth patches (closed, half, open)."""
    w, h = size
    patches: dict[str, np.ndarray] = {}
    ys, xs = np.mgrid[0:h, 0:w]
    cx, cy = w // 2, h // 2
    for name, ry in (("closed", 5), ("half", 12), ("open", 20)):
        arr = np.zeros((h, w, 4), dtype=np.uint8)
        rx = 26
        # Normalized ellipse distance squared
        dist2 = ((xs - cx) / rx) ** 2 + ((ys - cy) / max(ry, 1)) ** 2
        inside = dist2 <= 1.0
        border = (dist2 <= 1.0) & (dist2 >= 0.72)
        interior = dist2 < 0.72
        # Lip fill (muted rose) and dark mouth interior + dark ink outline
        arr[inside, :3] = (190, 120, 118)
        arr[inside, 3] = 255
        if name != "closed":
            arr[interior, :3] = (52, 22, 28)
        arr[border, :3] = (24, 18, 22)
        patches[name] = arr
    return patches


def render_candidates_sheet(
    output_path: str | Path,
    *,
    line_color: tuple[int, int, int] = (36, 20, 48),
    line_width_px: int = 2,
) -> Path:
    """Render side-by-side placeholder candidate comparison PNG and return its path."""
    patches = make_placeholder_patches()
    candidates: list[tuple[str, LineMatchOptions | None]] = [
        ("skip (OFF)", None),
        (
            "A: recolor",
            LineMatchOptions(
                operation="recolor_dark_lines",
                line_color=line_color,
                line_width_px=line_width_px,
            ),
        ),
        (
            "B: inside",
            LineMatchOptions(
                operation="outline_band",
                line_color=line_color,
                line_width_px=line_width_px,
                band_placement="inside",
            ),
        ),
        (
            "B: outside",
            LineMatchOptions(
                operation="outline_band",
                line_color=line_color,
                line_width_px=line_width_px,
                band_placement="outside",
            ),
        ),
        (
            "B: centered",
            LineMatchOptions(
                operation="outline_band",
                line_color=line_color,
                line_width_px=line_width_px,
                band_placement="centered",
            ),
        ),
        (
            "C: A+B",
            LineMatchOptions(
                operation="recolor_and_outline",
                line_color=line_color,
                line_width_px=line_width_px,
                band_placement="inside",
            ),
        ),
    ]
    shapes = ("closed", "half", "open")
    pw, ph = 96, 64
    pad = 12
    label_h = 20
    cols = len(candidates)
    rows = len(shapes)
    sheet_w = pad + cols * (pw + pad)
    sheet_h = pad + label_h + rows * (ph + pad)

    canvas = Image.new("RGBA", (sheet_w, sheet_h), (235, 224, 212, 255))
    draw = ImageDraw.Draw(canvas)
    for c_idx, (label, opt) in enumerate(candidates):
        x0 = pad + c_idx * (pw + pad)
        draw.text((x0, pad // 2), label, fill=(20, 20, 20, 255))
        for r_idx, shape in enumerate(shapes):
            y0 = pad + label_h + r_idx * (ph + pad)
            arr = patches[shape] if opt is None else apply_line_match(patches[shape], opt)
            tile = Image.fromarray(arr, mode="RGBA")
            canvas.alpha_composite(tile, (x0, y0))

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(encode_png(np.asarray(canvas, dtype=np.uint8)))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("line_match_candidates_placeholder.png"),
        help="Destination PNG path.",
    )
    args = parser.parse_args()
    out = render_candidates_sheet(args.output)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
