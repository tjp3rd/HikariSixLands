"""Tests for the deterministic sprite-sheet slicer (animepipe.puppet_2d.sprite_slicer).

All inputs are synthetic RGBA/RGB arrays, Pillow images and PNG files written
under tmp_path; everything runs offline and at zero cost.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.puppet_2d import sprite_slicer
from animepipe.puppet_2d.sprite_slicer import (
    SliceResult,
    SpriteRegion,
    detect_sprite_bboxes,
    slice_sprite_grid,
)


def _sheet(height: int, width: int) -> np.ndarray:
    return np.zeros((height, width, 4), dtype=np.uint8)


def _fill(arr: np.ndarray, x: int, y: int, w: int, h: int, alpha: int = 255) -> None:
    arr[y : y + h, x : x + w] = (200, 100, 50, alpha)


def _grid_sheet() -> np.ndarray:
    """4x3 grid of 4x4 cells with margin 2 and spacing 1 (sheet 21 wide, 16 tall).

    Occupied cells: (0, 0), (0, 2), (1, 1), (2, 3).
    """
    sheet = _sheet(16, 21)
    for row, col in ((0, 0), (0, 2), (1, 1), (2, 3)):
        x = 2 + col * 5
        y = 2 + row * 5
        _fill(sheet, x, y, 4, 4)
    return sheet


def _rects(result: SliceResult) -> list[tuple[int, int, int, int]]:
    return [(r.x, r.y, r.width, r.height) for r in result.regions]


# --------------------------------------------------------------------------- #
# Module surface
# --------------------------------------------------------------------------- #


def test_exported_symbols() -> None:
    assert sprite_slicer.__all__ == [
        "SpriteRegion",
        "SliceResult",
        "slice_sprite_grid",
        "detect_sprite_bboxes",
    ]
    for name in sprite_slicer.__all__:
        assert hasattr(sprite_slicer, name)


def test_dataclasses_are_frozen() -> None:
    region = SpriteRegion(0, "cell_r0_c0", 0, 0, 2, 2, 0, 0, 4)
    with pytest.raises(dataclasses.FrozenInstanceError):
        region.x = 5
    result = SliceResult(2, 2, (region,), "grid")
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.mode = "bbox"


def test_to_dict_is_json_serialisable() -> None:
    result = slice_sprite_grid(_grid_sheet(), cell_width=4, cell_height=4, margin=2, spacing=1)
    data = result.to_dict()
    assert data["source_width"] == 21
    assert data["source_height"] == 16
    assert data["mode"] == "grid"
    assert len(data["regions"]) == 4
    assert data["regions"][0] == {
        "index": 0,
        "name": "cell_r0_c0",
        "x": 2,
        "y": 2,
        "width": 4,
        "height": 4,
        "row": 0,
        "col": 0,
        "non_empty_pixels": 16,
    }
    assert json.loads(json.dumps(data)) == data


# --------------------------------------------------------------------------- #
# Grid slicing
# --------------------------------------------------------------------------- #


def test_grid_plain_row_major() -> None:
    sheet = _sheet(8, 12)
    _fill(sheet, 0, 0, 4, 4)
    _fill(sheet, 8, 0, 4, 4)
    _fill(sheet, 4, 4, 4, 4)
    result = slice_sprite_grid(sheet, cell_width=4, cell_height=4)
    assert result.mode == "grid"
    assert [(r.row, r.col) for r in result.regions] == [(0, 0), (0, 2), (1, 1)]
    assert [r.index for r in result.regions] == [0, 1, 2]
    assert [r.name for r in result.regions] == ["cell_r0_c0", "cell_r0_c2", "cell_r1_c1"]
    assert _rects(result) == [(0, 0, 4, 4), (8, 0, 4, 4), (4, 4, 4, 4)]


def test_grid_margin_and_spacing() -> None:
    result = slice_sprite_grid(
        _grid_sheet(), cell_width=4, cell_height=4, margin=2, spacing=1
    )
    assert [(r.row, r.col) for r in result.regions] == [(0, 0), (0, 2), (1, 1), (2, 3)]
    assert _rects(result) == [(2, 2, 4, 4), (12, 2, 4, 4), (7, 7, 4, 4), (17, 12, 4, 4)]
    assert all(r.non_empty_pixels == 16 for r in result.regions)


def test_grid_without_margin_misaligns_and_skips_empty() -> None:
    result = slice_sprite_grid(_grid_sheet(), cell_width=4, cell_height=4)
    # Without margin/spacing the cells straddle the drawn sprites, but any cell
    # touching a sprite is still non-empty, and cells are in row-major order.
    keys = [(r.row, r.col) for r in result.regions]
    assert keys == sorted(keys)
    assert len(keys) > 0


def test_grid_skip_empty_false_keeps_all_cells() -> None:
    result = slice_sprite_grid(
        _grid_sheet(), cell_width=4, cell_height=4, margin=2, spacing=1, skip_empty=False
    )
    assert len(result.regions) == 12
    assert [(r.row, r.col) for r in result.regions] == [(r, c) for r in range(3) for c in range(4)]
    empty = [r for r in result.regions if r.non_empty_pixels == 0]
    assert len(empty) == 8
    assert [r.index for r in result.regions] == list(range(12))


def test_grid_partial_trailing_cell_is_dropped() -> None:
    sheet = _sheet(4, 10)
    sheet[..., 3] = 255
    result = slice_sprite_grid(sheet, cell_width=4, cell_height=4)
    assert _rects(result) == [(0, 0, 4, 4), (4, 0, 4, 4)]


def test_grid_cell_larger_than_sheet_returns_no_regions() -> None:
    sheet = _sheet(3, 3)
    sheet[..., 3] = 255
    result = slice_sprite_grid(sheet, cell_width=4, cell_height=4, skip_empty=False)
    assert result.regions == ()
    assert result.source_width == 3


def test_grid_alpha_threshold() -> None:
    sheet = _sheet(4, 8)
    _fill(sheet, 0, 0, 4, 4, alpha=3)
    _fill(sheet, 4, 0, 4, 4, alpha=200)
    low = slice_sprite_grid(sheet, cell_width=4, cell_height=4, alpha_threshold=1)
    assert [(r.col, r.non_empty_pixels) for r in low.regions] == [(0, 16), (1, 16)]
    high = slice_sprite_grid(sheet, cell_width=4, cell_height=4, alpha_threshold=4)
    assert [(r.col, r.non_empty_pixels) for r in high.regions] == [(1, 16)]


def test_grid_rgb_input_is_fully_opaque() -> None:
    rgb = np.zeros((4, 8, 3), dtype=np.uint8)
    result = slice_sprite_grid(rgb, cell_width=4, cell_height=4)
    assert len(result.regions) == 2
    gray = np.zeros((4, 4), dtype=np.uint8)
    assert len(slice_sprite_grid(gray, cell_width=4, cell_height=4).regions) == 1


def test_grid_pil_image_input_and_no_mutation() -> None:
    sheet = _grid_sheet()
    before = sheet.copy()
    image = Image.fromarray(sheet, "RGBA")
    from_array = slice_sprite_grid(sheet, cell_width=4, cell_height=4, margin=2, spacing=1)
    from_pil = slice_sprite_grid(image, cell_width=4, cell_height=4, margin=2, spacing=1)
    assert from_array == from_pil
    assert np.array_equal(sheet, before)


def test_grid_deterministic() -> None:
    a = slice_sprite_grid(_grid_sheet(), cell_width=4, cell_height=4, margin=2, spacing=1)
    b = slice_sprite_grid(_grid_sheet(), cell_width=4, cell_height=4, margin=2, spacing=1)
    assert a == b


def test_grid_fully_transparent_sheet() -> None:
    sheet = _sheet(8, 8)
    assert slice_sprite_grid(sheet, cell_width=4, cell_height=4).regions == ()
    kept = slice_sprite_grid(sheet, cell_width=4, cell_height=4, skip_empty=False)
    assert len(kept.regions) == 4
    assert all(r.non_empty_pixels == 0 for r in kept.regions)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cell_width": 0, "cell_height": 4},
        {"cell_width": 4, "cell_height": -1},
        {"cell_width": 2.0, "cell_height": 4},
        {"cell_width": True, "cell_height": 4},
        {"cell_width": 4, "cell_height": 4, "margin": -1},
        {"cell_width": 4, "cell_height": 4, "spacing": -2},
        {"cell_width": 4, "cell_height": 4, "spacing": 1.5},
        {"cell_width": 4, "cell_height": 4, "skip_empty": 1},
        {"cell_width": 4, "cell_height": 4, "alpha_threshold": 256},
        {"cell_width": 4, "cell_height": 4, "alpha_threshold": -1},
    ],
)
def test_grid_invalid_dimensions(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        slice_sprite_grid(_sheet(8, 8), **kwargs)


def test_grid_invalid_image_inputs() -> None:
    with pytest.raises(ValueError):
        slice_sprite_grid(np.zeros((0, 4, 4), dtype=np.uint8), cell_width=2, cell_height=2)
    with pytest.raises(ValueError):
        slice_sprite_grid(np.zeros((4, 4, 4), dtype=np.float32), cell_width=2, cell_height=2)
    with pytest.raises(ValueError):
        slice_sprite_grid(np.zeros((4, 4, 2), dtype=np.uint8), cell_width=2, cell_height=2)
    with pytest.raises(ValueError):
        slice_sprite_grid([1, 2, 3], cell_width=2, cell_height=2)


# --------------------------------------------------------------------------- #
# Alpha bounding boxes
# --------------------------------------------------------------------------- #


def _multi_sprite_sheet() -> np.ndarray:
    sheet = _sheet(20, 30)
    _fill(sheet, 20, 2, 5, 3)  # top right
    _fill(sheet, 2, 2, 4, 4)  # top left
    _fill(sheet, 10, 10, 1, 1)  # single pixel
    _fill(sheet, 3, 12, 6, 5)  # bottom left
    return sheet


def test_bbox_multiple_disconnected_sprites_sorted() -> None:
    result = detect_sprite_bboxes(_multi_sprite_sheet())
    assert result.mode == "bbox"
    assert _rects(result) == [
        (2, 2, 4, 4),
        (20, 2, 5, 3),
        (10, 10, 1, 1),
        (3, 12, 6, 5),
    ]
    assert [r.index for r in result.regions] == [0, 1, 2, 3]
    assert [r.name for r in result.regions] == ["sprite_0", "sprite_1", "sprite_2", "sprite_3"]
    assert all(r.row == -1 and r.col == -1 for r in result.regions)
    assert [r.non_empty_pixels for r in result.regions] == [16, 15, 1, 30]


def test_bbox_diagonal_pixels_are_one_sprite() -> None:
    sheet = _sheet(6, 6)
    sheet[1, 1, 3] = 255
    sheet[2, 2, 3] = 255
    sheet[3, 3, 3] = 255
    result = detect_sprite_bboxes(sheet)
    assert _rects(result) == [(1, 1, 3, 3)]
    assert result.regions[0].non_empty_pixels == 3


def test_bbox_l_shape_is_one_sprite() -> None:
    sheet = _sheet(8, 8)
    _fill(sheet, 1, 1, 1, 5)
    _fill(sheet, 1, 5, 4, 1)
    result = detect_sprite_bboxes(sheet)
    assert _rects(result) == [(1, 1, 4, 5)]
    assert result.regions[0].non_empty_pixels == 8


def test_bbox_min_area_filter() -> None:
    sheet = _multi_sprite_sheet()
    result = detect_sprite_bboxes(sheet, min_area=2)
    assert _rects(result) == [(2, 2, 4, 4), (20, 2, 5, 3), (3, 12, 6, 5)]
    big = detect_sprite_bboxes(sheet, min_area=16)
    assert _rects(big) == [(2, 2, 4, 4), (3, 12, 6, 5)]
    none = detect_sprite_bboxes(sheet, min_area=1000)
    assert none.regions == ()


def test_bbox_padding_and_clamping() -> None:
    result = detect_sprite_bboxes(_multi_sprite_sheet(), padding=2)
    assert _rects(result) == [
        (0, 0, 8, 8),
        (18, 0, 9, 7),
        (8, 8, 5, 5),
        (1, 10, 10, 9),
    ]


def test_bbox_padding_can_include_neighbour_pixels_in_count() -> None:
    sheet = _sheet(5, 9)
    _fill(sheet, 1, 1, 2, 2)
    _fill(sheet, 5, 1, 2, 2)
    plain = detect_sprite_bboxes(sheet)
    assert [r.non_empty_pixels for r in plain.regions] == [4, 4]
    padded = detect_sprite_bboxes(sheet, padding=1)
    assert _rects(padded) == [(0, 0, 4, 4), (4, 0, 4, 4)]


def test_bbox_alpha_threshold() -> None:
    sheet = _sheet(4, 8)
    _fill(sheet, 0, 0, 2, 2, alpha=5)
    _fill(sheet, 5, 0, 2, 2, alpha=250)
    assert len(detect_sprite_bboxes(sheet, alpha_threshold=1).regions) == 2
    strict = detect_sprite_bboxes(sheet, alpha_threshold=6)
    assert _rects(strict) == [(5, 0, 2, 2)]


def test_bbox_empty_transparent_image() -> None:
    result = detect_sprite_bboxes(_sheet(6, 7))
    assert result.regions == ()
    assert result.source_width == 7
    assert result.source_height == 6
    assert result.to_dict()["regions"] == []


def test_bbox_full_opaque_image_is_one_box() -> None:
    image = Image.new("RGB", (5, 3), (10, 20, 30))
    result = detect_sprite_bboxes(image)
    assert _rects(result) == [(0, 0, 5, 3)]


def test_bbox_deterministic() -> None:
    assert detect_sprite_bboxes(_multi_sprite_sheet()) == detect_sprite_bboxes(
        _multi_sprite_sheet()
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_area": 0},
        {"min_area": -3},
        {"min_area": 2.5},
        {"padding": -1},
        {"padding": True},
        {"alpha_threshold": 300},
    ],
)
def test_bbox_invalid_parameters(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        detect_sprite_bboxes(_multi_sprite_sheet(), **kwargs)


def test_bbox_zero_size_image_rejected() -> None:
    with pytest.raises(ValueError):
        detect_sprite_bboxes(np.zeros((4, 0, 4), dtype=np.uint8))
    with pytest.raises(ValueError):
        detect_sprite_bboxes("not an image object".encode("utf-8"))


# --------------------------------------------------------------------------- #
# Path loading and symlink refusal
# --------------------------------------------------------------------------- #


def test_path_inputs_load_png(tmp_path: Path) -> None:
    target = tmp_path / "sheet.png"
    Image.fromarray(_multi_sprite_sheet(), "RGBA").save(target)
    from_str = detect_sprite_bboxes(str(target))
    from_path = slice_sprite_grid(target, cell_width=30, cell_height=20)
    expected = detect_sprite_bboxes(_multi_sprite_sheet())
    assert from_str == expected
    assert len(from_path.regions) == 1
    assert from_path.regions[0].non_empty_pixels == 16 + 15 + 1 + 30


def test_symlink_file_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.png"
    Image.fromarray(_multi_sprite_sheet(), "RGBA").save(real)
    link = tmp_path / "link.png"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        detect_sprite_bboxes(link)
    with pytest.raises(ValueError, match="symlink"):
        slice_sprite_grid(str(link), cell_width=4, cell_height=4)


def test_symlink_ancestor_directory_refused(tmp_path: Path) -> None:
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    Image.fromarray(_multi_sprite_sheet(), "RGBA").save(real_dir / "sheet.png")
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        detect_sprite_bboxes(link_dir / "sheet.png")


def test_broken_symlink_refused(tmp_path: Path) -> None:
    link = tmp_path / "broken.png"
    link.symlink_to(tmp_path / "missing.png")
    with pytest.raises(ValueError, match="symlink"):
        detect_sprite_bboxes(link)


def test_missing_and_non_image_paths(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        detect_sprite_bboxes(tmp_path / "nope.png")
    with pytest.raises(ValueError, match="not a regular file"):
        detect_sprite_bboxes(tmp_path)
    text = tmp_path / "text.png"
    text.write_text("not an image", encoding="utf-8")
    with pytest.raises(ValueError, match="could not read"):
        slice_sprite_grid(text, cell_width=2, cell_height=2)


def test_source_has_no_host_paths_or_suppressions() -> None:
    module_path = Path(sprite_slicer.__file__)
    text = module_path.read_text(encoding="utf-8")
    own = Path(__file__).read_text(encoding="utf-8")
    for content in (text, own):
        assert ("/" + "workspace" + "/") not in content
        assert ("/" + "home" + "/" + "box" + "/") not in content
        assert ("# " + "noqa") not in content
        assert ("type:" + " ignore") not in content
