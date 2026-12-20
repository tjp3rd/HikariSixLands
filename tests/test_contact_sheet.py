"""Tests for deterministic contact-sheet rendering (animepipe.blueprint_3d.contact_sheet).

All fixtures are synthetic solid-colour PNGs generated in tmp_path; no lore content.
Everything is offline: no network calls and no external binaries.
"""

from __future__ import annotations

import hashlib
import os
import socket
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from animepipe.blueprint_3d import contact_sheet as cs

ROOT = Path(__file__).resolve().parents[1]
GREY = (128, 128, 128)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*args, **kwargs):
        raise AssertionError("network access attempted during offline test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _png(path: Path, w: int = 64, h: int = 36, color: tuple[int, int, int] = GREY, mode: str = "RGB") -> Path:
    Image.new(mode, (w, h), color if mode == "RGB" else (*color, 255)).save(path, format="PNG")
    return path


def _tiles(tmp_path: Path, n: int, statuses: list[str] | None = None) -> list[cs.ContactSheetTile]:
    out = []
    for i in range(n):
        p = _png(tmp_path / f"tile_{i:02d}.png", color=(90 + i, 100, 110))
        status = statuses[i] if statuses else ""
        out.append(
            cs.ContactSheetTile(
                image_path=p,
                shot_id=f"shot_{i + 1:03d}",
                timecode=f"00:00:{i:02d}:00",
                beat_label=f"beat {i + 1}",
                qa_status=status,
            )
        )
    return out


def _count_color(img: Image.Image, color: tuple[int, int, int], box: tuple[int, int, int, int] | None = None) -> int:
    region = img.crop(box) if box else img
    return sum(1 for px in region.convert("RGB").get_flattened_data() if px == color)


def _tile_origin(idx: int, cols: int, tw: int = 320, th: int = 180) -> tuple[int, int]:
    col, row = idx % cols, idx // cols
    x = cs.OUTER_MARGIN + col * (tw + cs.GUTTER)
    y = cs.HEADER_HEIGHT + cs.OUTER_MARGIN + row * (th + cs.CAPTION_HEIGHT + cs.GUTTER)
    return x, y


def _png_chunks(path: Path) -> list[str]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, names = 8, []
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        names.append(data[pos + 4 : pos + 8].decode("ascii"))
        pos += 12 + length
    return names


# --------------------------------------------------------------------------- #
# Dataclasses
# --------------------------------------------------------------------------- #
def test_tile_defaults_and_path_normalization(tmp_path):
    t = cs.ContactSheetTile(image_path=tmp_path / "a.png", shot_id="shot_001")
    assert t.image_path == (tmp_path / "a.png").as_posix()
    assert t.timecode == "00:00:00:00"
    assert t.beat_label == ""
    assert t.qa_status == ""
    with pytest.raises(Exception):
        t.shot_id = "other"  # frozen


@pytest.mark.parametrize("status", ["", "PASS", "WARN", "FAIL"])
def test_tile_accepts_valid_qa_statuses(status):
    assert cs.ContactSheetTile("a.png", "shot_001", qa_status=status).qa_status == status


@pytest.mark.parametrize("status", ["pass", "OK", "WARN ", None, 1])
def test_tile_rejects_invalid_qa_status(status):
    with pytest.raises(cs.ContactSheetError):
        cs.ContactSheetTile("a.png", "shot_001", qa_status=status)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"image_path": "", "shot_id": "s"},
        {"image_path": "   ", "shot_id": "s"},
        {"image_path": 5, "shot_id": "s"},
        {"image_path": "a.png", "shot_id": ""},
        {"image_path": "a.png", "shot_id": "  "},
        {"image_path": "a.png", "shot_id": None},
        {"image_path": "a.png", "shot_id": "s", "timecode": 3},
        {"image_path": "a.png", "shot_id": "s", "beat_label": None},
    ],
)
def test_tile_rejects_invalid_fields(kwargs):
    with pytest.raises(cs.ContactSheetError):
        cs.ContactSheetTile(**kwargs)


def test_contact_sheet_error_is_value_error():
    assert issubclass(cs.ContactSheetError, ValueError)


# --------------------------------------------------------------------------- #
# Dimensions and layout
# --------------------------------------------------------------------------- #
def test_single_tile_default_dimensions(tmp_path):
    tiles = _tiles(tmp_path, 1)
    out = tmp_path / "sheet.png"
    res = cs.build_contact_sheet(tiles, out)
    assert isinstance(res, cs.ContactSheetResult)
    exp_w = 2 * cs.OUTER_MARGIN + 320
    exp_h = cs.HEADER_HEIGHT + 2 * cs.OUTER_MARGIN + 180 + cs.CAPTION_HEIGHT
    assert (res.width, res.height) == (exp_w, exp_h)
    assert (res.columns, res.rows, res.tile_count) == (1, 1, 1)
    with Image.open(out) as im:
        assert im.size == (exp_w, exp_h)
        assert im.format == "PNG"
        assert im.mode == "RGB"
    assert res.output_path == out.as_posix()
    assert res.sha256 == _sha(out)


def test_full_row_of_four_uses_four_columns(tmp_path):
    res = cs.build_contact_sheet(_tiles(tmp_path, 4), tmp_path / "s.png")
    assert (res.columns, res.rows) == (4, 1)
    assert res.width == 2 * cs.OUTER_MARGIN + 4 * 320 + 3 * cs.GUTTER


def test_multi_row_layout_six_tiles(tmp_path):
    out = tmp_path / "s.png"
    res = cs.build_contact_sheet(_tiles(tmp_path, 6), out)
    assert (res.columns, res.rows, res.tile_count) == (4, 2, 6)
    assert res.width == 2 * cs.OUTER_MARGIN + 4 * 320 + 3 * cs.GUTTER
    cell = 180 + cs.CAPTION_HEIGHT
    assert res.height == cs.HEADER_HEIGHT + 2 * cs.OUTER_MARGIN + 2 * cell + cs.GUTTER
    with Image.open(out) as im:
        img = im.convert("RGB")
        # Row 2, tile index 4 holds its own source colour; the unused slots to its right are background.
        x, y = _tile_origin(4, 4)
        assert img.getpixel((x + 160, y + 90)) == (94, 100, 110)
        x5, y5 = _tile_origin(5, 4)
        assert img.getpixel((x5 + 160, y5 + 90)) == (95, 100, 110)
        x6, y6 = _tile_origin(6, 4)
        assert img.getpixel((x6 + 160, y6 + 90)) == cs.BACKGROUND_COLOR
        x7, _ = _tile_origin(7, 4)
        assert img.getpixel((x7 + 160, y6 + 90)) == cs.BACKGROUND_COLOR


def test_custom_columns_and_tile_size(tmp_path):
    res = cs.build_contact_sheet(_tiles(tmp_path, 5), tmp_path / "s.png", columns=2, tile_width=160, tile_height=90)
    assert (res.columns, res.rows) == (2, 3)
    assert res.width == 2 * cs.OUTER_MARGIN + 2 * 160 + cs.GUTTER
    cell = 90 + cs.CAPTION_HEIGHT
    assert res.height == cs.HEADER_HEIGHT + 2 * cs.OUTER_MARGIN + 3 * cell + 2 * cs.GUTTER


def test_columns_larger_than_tile_count_is_clamped(tmp_path):
    res = cs.build_contact_sheet(_tiles(tmp_path, 3), tmp_path / "s.png", columns=10)
    assert (res.columns, res.rows) == (3, 1)


def test_contact_sheet_size_matches_result(tmp_path):
    for n in (1, 2, 4, 5, 9):
        w, h, c, r = cs.contact_sheet_size(n)
        res = cs.build_contact_sheet(_tiles(tmp_path, n), tmp_path / f"s{n}.png")
        assert (res.width, res.height, res.columns, res.rows) == (w, h, c, r)


def test_tiles_placed_in_given_order(tmp_path):
    tiles = _tiles(tmp_path, 3)
    out = tmp_path / "s.png"
    cs.build_contact_sheet(list(reversed(tiles)), out)
    with Image.open(out) as im:
        img = im.convert("RGB")
        x0, y0 = _tile_origin(0, 3)
        x1, _ = _tile_origin(1, 3)
        assert img.getpixel((x0 + 160, y0 + 90)) == (92, 100, 110)
        assert img.getpixel((x1 + 160, y0 + 90)) == (91, 100, 110)


def test_non_matching_aspect_ratio_is_letterboxed(tmp_path):
    tall = _png(tmp_path / "tall.png", 36, 64, (200, 50, 50))
    out = tmp_path / "s.png"
    cs.build_contact_sheet([cs.ContactSheetTile(tall, "shot_001")], out)
    with Image.open(out) as im:
        img = im.convert("RGB")
        x, y = _tile_origin(0, 1)
        assert img.getpixel((x + 160, y + 90)) == (200, 50, 50)
        assert img.getpixel((x + 3, y + 90)) == cs.TILE_MATTE_COLOR
        assert img.getpixel((x + 316, y + 90)) == cs.TILE_MATTE_COLOR


def test_rgba_and_palette_inputs_are_accepted(tmp_path):
    rgba = _png(tmp_path / "rgba.png", mode="RGBA", color=(10, 200, 30))
    pal = tmp_path / "pal.png"
    p_img = Image.new("P", (64, 36), 1)
    p_img.putpalette([0, 0, 0, 30, 40, 200] + [0] * (768 - 6))
    p_img.save(pal)
    out = tmp_path / "s.png"
    res = cs.build_contact_sheet([cs.ContactSheetTile(rgba, "shot_001"), cs.ContactSheetTile(pal, "shot_002")], out)
    with Image.open(out) as im:
        img = im.convert("RGB")
        x0, y0 = _tile_origin(0, 2)
        x1, _ = _tile_origin(1, 2)
        assert img.getpixel((x0 + 160, y0 + 90)) == (10, 200, 30)
        assert img.getpixel((x1 + 160, y0 + 90)) == (30, 40, 200)
    assert res.tile_count == 2


# --------------------------------------------------------------------------- #
# Header, captions, QA badges
# --------------------------------------------------------------------------- #
def test_header_is_dark_slate_with_title_text(tmp_path):
    out = tmp_path / "s.png"
    cs.build_contact_sheet(_tiles(tmp_path, 4), out)
    with Image.open(out) as im:
        img = im.convert("RGB")
        w = img.size[0]
        assert img.getpixel((w - 2, 2)) == cs.HEADER_COLOR
        assert img.getpixel((w // 2, cs.HEADER_HEIGHT - 1)) == cs.HEADER_COLOR
        assert img.getpixel((w // 2, cs.HEADER_HEIGHT)) == cs.BACKGROUND_COLOR
        header = img.crop((0, 0, w, cs.HEADER_HEIGHT))
        assert _count_color(header, cs.HEADER_TEXT_COLOR) > 20
    r, g, b = cs.HEADER_COLOR
    assert b > r and max(cs.HEADER_COLOR) < 80  # dark, bluish slate


def test_caption_renders_shot_id_and_metadata(tmp_path):
    p = _png(tmp_path / "a.png")
    out_a, out_b = tmp_path / "a_sheet.png", tmp_path / "b_sheet.png"
    cs.build_contact_sheet([cs.ContactSheetTile(p, "shot_001", beat_label="beat 1")], out_a)
    cs.build_contact_sheet([cs.ContactSheetTile(p, "shot_002", beat_label="beat 1")], out_b)
    x, y = _tile_origin(0, 1)
    cap = (x, y + 180, x + 320, y + 180 + cs.CAPTION_HEIGHT)
    with Image.open(out_a) as im:
        img = im.convert("RGB")
        assert img.getpixel((x + 318, y + 180 + cs.CAPTION_HEIGHT - 2)) == cs.CAPTION_COLOR
        assert _count_color(img, cs.SHOT_ID_COLOR, cap) > 5
        assert _count_color(img, cs.META_TEXT_COLOR, cap) > 5
    assert _sha(out_a) != _sha(out_b)


def test_beat_label_and_timecode_change_output(tmp_path):
    p = _png(tmp_path / "a.png")
    hashes = set()
    variants = [
        cs.ContactSheetTile(p, "shot_001"),
        cs.ContactSheetTile(p, "shot_001", beat_label="beat A"),
        cs.ContactSheetTile(p, "shot_001", beat_label="beat B"),
        cs.ContactSheetTile(p, "shot_001", timecode="00:00:05:12"),
    ]
    for i, t in enumerate(variants):
        hashes.add(cs.build_contact_sheet([t], tmp_path / f"v{i}.png").sha256)
    assert len(hashes) == len(variants)


@pytest.mark.parametrize("status", ["PASS", "WARN", "FAIL"])
def test_qa_badge_rendered_in_status_color(tmp_path, status):
    p = _png(tmp_path / "a.png")
    out = tmp_path / "s.png"
    cs.build_contact_sheet([cs.ContactSheetTile(p, "shot_001", qa_status=status)], out)
    x, y = _tile_origin(0, 1)
    thumb = (x, y, x + 320, y + 180)
    with Image.open(out) as im:
        img = im.convert("RGB")
        assert _count_color(img, cs.QA_BADGE_COLORS[status], thumb) > 100
        for other, color in cs.QA_BADGE_COLORS.items():
            if other != status:
                assert _count_color(img, color, thumb) == 0
        # Badge sits in the top-right corner of the thumbnail.
        corner = (x + 320 - 60, y, x + 320, y + 40)
        assert _count_color(img, cs.QA_BADGE_COLORS[status], corner) > 100
        assert _count_color(img, cs.BADGE_TEXT_COLOR, corner) > 3


def test_empty_qa_status_draws_no_badge(tmp_path):
    p = _png(tmp_path / "a.png")
    out = tmp_path / "s.png"
    cs.build_contact_sheet([cs.ContactSheetTile(p, "shot_001")], out)
    with Image.open(out) as im:
        img = im.convert("RGB")
        for color in cs.QA_BADGE_COLORS.values():
            assert _count_color(img, color) == 0
        x, y = _tile_origin(0, 1)
        assert img.getpixel((x + 310, y + 12)) == GREY


def test_each_tile_gets_its_own_badge(tmp_path):
    statuses = ["PASS", "WARN", "FAIL", "", "FAIL"]
    out = tmp_path / "s.png"
    cs.build_contact_sheet(_tiles(tmp_path, 5, statuses), out)
    with Image.open(out) as im:
        img = im.convert("RGB")
        for idx, status in enumerate(statuses):
            x, y = _tile_origin(idx, 4)
            thumb = (x, y, x + 320, y + 180)
            counts = {s: _count_color(img, c, thumb) for s, c in cs.QA_BADGE_COLORS.items()}
            if status:
                assert counts[status] > 100
                assert all(v == 0 for s, v in counts.items() if s != status)
            else:
                assert all(v == 0 for v in counts.values())


def test_long_labels_are_truncated_without_overflow(tmp_path):
    p = _png(tmp_path / "a.png")
    long = "x" * 400
    out = tmp_path / "s.png"
    res = cs.build_contact_sheet(
        [cs.ContactSheetTile(p, long, timecode=long, beat_label=long)], out, header_title=long
    )
    assert out.is_file() and res.tile_count == 1
    with Image.open(out) as im:
        img = im.convert("RGB")
        # Right outer margin column stays background below the header.
        for yy in range(cs.HEADER_HEIGHT, img.size[1]):
            assert img.getpixel((img.size[0] - 1, yy)) == cs.BACKGROUND_COLOR


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("tiles", [[], ()])
def test_empty_tiles_rejected(tmp_path, tiles):
    out = tmp_path / "s.png"
    with pytest.raises(cs.ContactSheetError, match="at least one"):
        cs.build_contact_sheet(tiles, out)
    assert not out.exists()


@pytest.mark.parametrize("tiles", [None, "shot", b"shot", 3, {"a": 1}])
def test_non_sequence_tiles_rejected(tmp_path, tiles):
    with pytest.raises(cs.ContactSheetError):
        cs.build_contact_sheet(tiles, tmp_path / "s.png")


def test_non_tile_items_rejected(tmp_path):
    p = _png(tmp_path / "a.png")
    with pytest.raises(cs.ContactSheetError, match=r"tiles\[1\]"):
        cs.build_contact_sheet([cs.ContactSheetTile(p, "shot_001"), {"image_path": str(p)}], tmp_path / "s.png")


@pytest.mark.parametrize("name", ["columns", "tile_width", "tile_height"])
@pytest.mark.parametrize("bad", [0, -1, 2.5, True, "4", None])
def test_invalid_layout_numbers_rejected(tmp_path, name, bad):
    with pytest.raises(cs.ContactSheetError, match=name):
        cs.build_contact_sheet(_tiles(tmp_path, 1), tmp_path / "s.png", **{name: bad})


def test_invalid_header_title_rejected(tmp_path):
    with pytest.raises(cs.ContactSheetError, match="header_title"):
        cs.build_contact_sheet(_tiles(tmp_path, 1), tmp_path / "s.png", header_title=None)


@pytest.mark.parametrize("bad", ["", "   ", None])
def test_invalid_output_path_rejected(tmp_path, bad):
    with pytest.raises(cs.ContactSheetError, match="output_path"):
        cs.build_contact_sheet(_tiles(tmp_path, 1), bad)


def test_output_path_directory_rejected(tmp_path):
    with pytest.raises(cs.ContactSheetError, match="directory"):
        cs.build_contact_sheet(_tiles(tmp_path, 1), tmp_path)


def test_missing_tile_image_rejected_and_no_output(tmp_path):
    good = _png(tmp_path / "a.png")
    out = tmp_path / "nested" / "s.png"
    tiles = [cs.ContactSheetTile(good, "shot_001"), cs.ContactSheetTile(tmp_path / "missing.png", "shot_002")]
    with pytest.raises(cs.ContactSheetError, match="not found"):
        cs.build_contact_sheet(tiles, out)
    assert not out.exists()
    assert not out.parent.exists()


def test_unreadable_tile_image_rejected(tmp_path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(cs.ContactSheetError, match="could not be read"):
        cs.build_contact_sheet([cs.ContactSheetTile(bad, "shot_001")], tmp_path / "s.png")


def test_creates_parent_directories(tmp_path):
    out = tmp_path / "a" / "b" / "sheet.png"
    res = cs.build_contact_sheet(_tiles(tmp_path, 2), str(out))
    assert out.is_file()
    assert res.output_path == out.as_posix()


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #
def test_repeated_runs_are_byte_identical(tmp_path):
    tiles = _tiles(tmp_path, 7, ["PASS", "WARN", "FAIL", "", "PASS", "WARN", "FAIL"])
    a = cs.build_contact_sheet(tiles, tmp_path / "a" / "sheet.png")
    b = cs.build_contact_sheet(tiles, tmp_path / "b" / "sheet.png")
    c = cs.build_contact_sheet(tuple(tiles), tmp_path / "a" / "sheet.png")  # overwrite same path
    assert a.sha256 == b.sha256 == c.sha256
    assert (tmp_path / "a" / "sheet.png").read_bytes() == (tmp_path / "b" / "sheet.png").read_bytes()
    assert a.sha256 == _sha(tmp_path / "b" / "sheet.png")


def test_output_is_identical_across_processes_and_cwd(tmp_path):
    tiles = _tiles(tmp_path, 5, ["PASS", "", "FAIL", "WARN", "PASS"])
    ref = cs.build_contact_sheet(tiles, tmp_path / "ref.png")
    script = (
        "import sys\n"
        "from animepipe.blueprint_3d.contact_sheet import ContactSheetTile, build_contact_sheet\n"
        "tiles = [ContactSheetTile(sys.argv[i], f'shot_{(i - 1):03d}', f'00:00:{i - 2:02d}:00', "
        "f'beat {i - 1}', s) for i, s in zip(range(2, 7), ['PASS', '', 'FAIL', 'WARN', 'PASS'])]\n"
        "print(build_contact_sheet(tiles, sys.argv[1]).sha256)\n"
    )
    other = tmp_path / "elsewhere"
    other.mkdir()
    hashes = []
    for seed in ("0", "12345"):
        env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONHASHSEED=seed)
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script, str(other / f"out_{seed}.png"), *[str(t.image_path) for t in tiles]],
            cwd=other,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        hashes.append(proc.stdout.strip())
    assert hashes == [ref.sha256, ref.sha256]


def test_png_has_no_timestamp_or_text_metadata(tmp_path):
    out = tmp_path / "s.png"
    cs.build_contact_sheet(_tiles(tmp_path, 2), out)
    chunks = _png_chunks(out)
    assert chunks[0] == "IHDR" and chunks[-1] == "IEND"
    assert not ({"tIME", "tEXt", "iTXt", "zTXt", "eXIf"} & set(chunks))
    with Image.open(out) as im:
        assert "tIME" not in im.info


def test_different_inputs_produce_different_hashes(tmp_path):
    tiles = _tiles(tmp_path, 3)
    a = cs.build_contact_sheet(tiles, tmp_path / "a.png")
    b = cs.build_contact_sheet(tiles, tmp_path / "b.png", header_title="Other Title")
    c = cs.build_contact_sheet(tiles, tmp_path / "c.png", columns=2)
    assert len({a.sha256, b.sha256, c.sha256}) == 3
