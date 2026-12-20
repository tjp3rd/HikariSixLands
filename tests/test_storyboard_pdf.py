"""Tests for the pure-Pillow storyboard / animatic PDF exporter.

All fixtures are synthetic solid-colour images generated in tmp_path; no lore
content. Everything is offline: no network calls and no external PDF binaries.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import socket
from pathlib import Path

import pytest
from PIL import Image

from animepipe.blueprint_3d import storyboard_pdf as sb
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "animepipe" / "blueprint_3d" / "storyboard_pdf.py"
NAVY = (40, 60, 90)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*args, **kwargs):
        raise AssertionError("network access attempted during offline test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


def _png(path: Path, w: int = 320, h: int = 180, color=NAVY, mode: str = "RGB") -> Path:
    Image.new(mode, (w, h), color if mode == "RGB" else (*color, 128)).save(path, format="PNG")
    return path


def _panels(n: int, image: Path | None = None) -> list[sb.StoryboardPanel]:
    return [
        sb.StoryboardPanel(
            shot_id=f"SH{i:03d}",
            duration_s=1.0 + i,
            camera_notes="Slow push-in, low angle",
            dialogue_notes="A short line of dialogue",
            image_path=image,
        )
        for i in range(n)
    ]


def _pdf_page_count(data: bytes) -> int:
    m = re.search(rb"/Type /Pages\s*/Count (\d+)", data)
    assert m is not None
    return int(m.group(1))


def _pixels_differ(a: Image.Image, b: Image.Image) -> bool:
    return a.tobytes() != b.tobytes()


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def test_all_exports_exact():
    assert sb.__all__ == [
        "StoryboardPanel",
        "StoryboardSheetResult",
        "render_storyboard_pages",
        "export_storyboard_pdf",
    ]
    for name in sb.__all__:
        assert hasattr(sb, name)


def test_default_signature_grid_and_title(tmp_path):
    import inspect

    sig = inspect.signature(sb.render_storyboard_pages)
    assert sig.parameters["cols"].default == 2
    assert sig.parameters["rows"].default == 3
    sig2 = inspect.signature(sb.export_storyboard_pdf)
    assert list(sig2.parameters)[:3] == ["panels", "out_pdf", "title"]
    assert sig2.parameters["title"].default == "Storyboard"


# --------------------------------------------------------------------------- #
# Panel validation
# --------------------------------------------------------------------------- #
def test_panel_defaults_and_duration_normalised():
    p = sb.StoryboardPanel("SH001")
    assert p.duration_s == 0.0 and isinstance(p.duration_s, float)
    assert p.camera_notes == "" and p.dialogue_notes == "" and p.image_path is None
    assert sb.StoryboardPanel("SH002", 3).duration_s == 3.0


def test_panel_image_path_accepts_pathlike(tmp_path):
    p = sb.StoryboardPanel("SH001", image_path=tmp_path / "a.png")
    assert isinstance(p.image_path, str)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"shot_id": ""},
        {"shot_id": "   "},
        {"shot_id": 5},
        {"shot_id": "SH1", "duration_s": -0.1},
        {"shot_id": "SH1", "duration_s": float("nan")},
        {"shot_id": "SH1", "duration_s": float("inf")},
        {"shot_id": "SH1", "duration_s": True},
        {"shot_id": "SH1", "duration_s": "2"},
        {"shot_id": "SH1", "camera_notes": None},
        {"shot_id": "SH1", "dialogue_notes": 3},
        {"shot_id": "SH1", "image_path": ""},
        {"shot_id": "SH1", "image_path": 7},
    ],
)
def test_panel_rejects_invalid_fields(kwargs):
    with pytest.raises(sb.StoryboardPdfError):
        sb.StoryboardPanel(**kwargs)


def test_panel_is_frozen():
    p = sb.StoryboardPanel("SH001")
    with pytest.raises(AttributeError):
        p.shot_id = "SH002"


# --------------------------------------------------------------------------- #
# Rendering and pagination
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("n", "cols", "rows", "pages"),
    [
        (1, 2, 3, 1),
        (6, 2, 3, 1),
        (7, 2, 3, 2),
        (12, 2, 3, 2),
        (13, 2, 3, 3),
        (5, 1, 1, 5),
        (5, 3, 2, 1),
        (7, 3, 2, 2),
        (4, 4, 1, 1),
    ],
)
def test_deterministic_pagination(n, cols, rows, pages):
    out = sb.render_storyboard_pages(_panels(n), cols, rows)
    assert len(out) == pages
    for page in out:
        assert page.mode == "RGB"
        assert page.size == (sb.PAGE_WIDTH, sb.PAGE_HEIGHT)


def test_render_default_grid_is_six_per_page():
    assert len(sb.render_storyboard_pages(_panels(6))) == 1
    assert len(sb.render_storyboard_pages(_panels(7))) == 2


def test_render_is_deterministic():
    a = sb.render_storyboard_pages(_panels(8))
    b = sb.render_storyboard_pages(_panels(8))
    assert [p.tobytes() for p in a] == [p.tobytes() for p in b]


def test_render_accepts_tuple_sequence():
    assert len(sb.render_storyboard_pages(tuple(_panels(2)))) == 1


@pytest.mark.parametrize("panels", [[], (), "SH001", b"x", None, 3, [{"shot_id": "SH1"}], [sb.StoryboardPanel("A"), "B"]])
def test_render_rejects_bad_panels(panels):
    with pytest.raises(sb.StoryboardPdfError):
        sb.render_storyboard_pages(panels)


@pytest.mark.parametrize("cols,rows", [(0, 3), (2, 0), (-1, 3), (2, -2), (True, 3), (2.0, 3), (2, "3")])
def test_render_rejects_bad_grid(cols, rows):
    with pytest.raises(sb.StoryboardPdfError):
        sb.render_storyboard_pages(_panels(1), cols, rows)


def test_render_rejects_grid_too_dense():
    with pytest.raises(sb.StoryboardPdfError):
        sb.render_storyboard_pages(_panels(1), 60, 60)


def test_render_rejects_non_string_title():
    with pytest.raises(sb.StoryboardPdfError):
        sb.render_storyboard_pages(_panels(1), title=None)


def test_title_changes_header_pixels():
    a = sb.render_storyboard_pages(_panels(1), title="Storyboard")[0]
    b = sb.render_storyboard_pages(_panels(1), title="Animatic")[0]
    box = (0, 0, sb.PAGE_WIDTH, sb.OUTER_MARGIN + sb.HEADER_HEIGHT)
    assert _pixels_differ(a.crop(box), b.crop(box))


def test_page_numbers_differ_between_pages():
    pages = sb.render_storyboard_pages(_panels(7))
    box = (sb.PAGE_WIDTH // 2, 0, sb.PAGE_WIDTH, sb.OUTER_MARGIN + sb.HEADER_HEIGHT)
    assert _pixels_differ(pages[0].crop(box), pages[1].crop(box))


def _first_panel_box():
    return sb._panel_boxes(2, 3)[0]


def test_shot_id_duration_and_notes_are_drawn():
    box = _first_panel_box()
    base = sb.StoryboardPanel("SH001", 2.0, "Wide shot", "Hello")
    page = sb.render_storyboard_pages([base])[0].crop(box)
    for changed in (
        sb.StoryboardPanel("SH999", 2.0, "Wide shot", "Hello"),
        sb.StoryboardPanel("SH001", 4.5, "Wide shot", "Hello"),
        sb.StoryboardPanel("SH001", 2.0, "Close-up", "Hello"),
        sb.StoryboardPanel("SH001", 2.0, "Wide shot", "Goodbye"),
    ):
        other = sb.render_storyboard_pages([changed])[0].crop(box)
        assert _pixels_differ(page, other)


def test_panel_without_image_draws_placeholder_and_with_image_draws_frame(tmp_path):
    img = _png(tmp_path / "frame.png")
    box = _first_panel_box()
    blank = sb.render_storyboard_pages([sb.StoryboardPanel("SH001", 1.0)])[0].crop(box)
    framed = sb.render_storyboard_pages([sb.StoryboardPanel("SH001", 1.0, image_path=img)])[0].crop(box)
    assert _pixels_differ(blank, framed)
    colors = {c for _, c in framed.getcolors(maxcolors=1 << 20)}
    assert NAVY in colors


def test_rgba_and_palette_images_render(tmp_path):
    rgba = _png(tmp_path / "rgba.png", mode="RGBA")
    pal = tmp_path / "pal.png"
    Image.new("RGB", (100, 100), (10, 200, 10)).convert("P").save(pal, format="PNG")
    pages = sb.render_storyboard_pages(
        [sb.StoryboardPanel("SH001", 1, image_path=rgba), sb.StoryboardPanel("SH002", 1, image_path=pal)]
    )
    assert len(pages) == 1 and pages[0].mode == "RGB"


def test_portrait_frame_is_letterboxed(tmp_path):
    tall = _png(tmp_path / "tall.png", 200, 600, (200, 30, 30))
    page = sb.render_storyboard_pages([sb.StoryboardPanel("SH001", 1, image_path=tall)])[0]
    colors = {c for _, c in page.crop(_first_panel_box()).getcolors(maxcolors=1 << 20)}
    assert (200, 30, 30) in colors
    assert sb.FRAME_MATTE_COLOR in colors


def test_long_notes_and_ids_do_not_crash():
    p = sb.StoryboardPanel("SH" + "X" * 300, 1.0, "word " * 200, "supercalifragilistic" * 30)
    page = sb.render_storyboard_pages([p])[0]
    assert page.size == (sb.PAGE_WIDTH, sb.PAGE_HEIGHT)


def test_missing_image_raises(tmp_path):
    with pytest.raises(sb.StoryboardPdfError, match="not found"):
        sb.render_storyboard_pages([sb.StoryboardPanel("SH001", image_path=tmp_path / "nope.png")])


def test_unreadable_image_raises(tmp_path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(sb.StoryboardPdfError, match="could not be read"):
        sb.render_storyboard_pages([sb.StoryboardPanel("SH001", image_path=bad)])


def test_image_error_message_has_no_absolute_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(sb.StoryboardPdfError) as exc:
        sb.render_storyboard_pages([sb.StoryboardPanel("SH001", image_path=tmp_path / "nope.png")])
    assert str(tmp_path) not in str(exc.value)


# --------------------------------------------------------------------------- #
# PDF export
# --------------------------------------------------------------------------- #
def test_export_writes_multipage_letter_pdf(tmp_path):
    out = tmp_path / "board.pdf"
    res = sb.export_storyboard_pdf(_panels(8), out, "Storyboard - Seq 01")
    data = out.read_bytes()
    assert data.startswith(b"%PDF-")
    assert data.rstrip().endswith(b"%%EOF")
    assert _pdf_page_count(data) == 2
    assert b"/MediaBox [ 0 0 612.0 792.0 ]" in data or b"/MediaBox [ 0 0 612 792 ]" in data
    assert res.page_count == 2
    assert res.panel_count == 8
    assert (res.cols, res.rows, res.panels_per_page) == (2, 3, 6)
    assert (res.page_width, res.page_height, res.dpi) == (1275, 1650, 150)
    assert res.title == "Storyboard - Seq 01"
    assert res.sha256 == hashlib.sha256(data).hexdigest()


def test_export_default_title(tmp_path):
    res = sb.export_storyboard_pdf(_panels(1), tmp_path / "d.pdf")
    assert res.title == "Storyboard"


def test_export_single_page(tmp_path):
    out = tmp_path / "one.pdf"
    res = sb.export_storyboard_pdf(_panels(3), out)
    assert res.page_count == 1
    assert _pdf_page_count(out.read_bytes()) == 1


def test_export_custom_grid(tmp_path):
    out = tmp_path / "grid.pdf"
    res = sb.export_storyboard_pdf(_panels(5), out, cols=1, rows=2)
    assert (res.cols, res.rows, res.panels_per_page, res.page_count) == (1, 2, 2, 3)
    assert _pdf_page_count(out.read_bytes()) == 3


def test_export_is_byte_identical_across_runs_and_names(tmp_path):
    a = tmp_path / "a.pdf"
    b = tmp_path / "nested" / "b.pdf"
    ra = sb.export_storyboard_pdf(_panels(7), a)
    rb = sb.export_storyboard_pdf(_panels(7), b)
    assert a.read_bytes() == b.read_bytes()
    assert ra.sha256 == rb.sha256
    assert b.parent.is_dir()


def test_export_pins_pdf_dates_and_sets_title(tmp_path):
    out = tmp_path / "meta.pdf"
    sb.export_storyboard_pdf(_panels(1), out, "My Board")
    data = out.read_bytes()
    assert b"/CreationDate (D:19700101000000Z)" in data
    assert b"/ModDate (D:19700101000000Z)" in data
    assert b"/Title" in data


def test_export_leaves_no_temp_file(tmp_path):
    sb.export_storyboard_pdf(_panels(2), tmp_path / "t.pdf")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["t.pdf"]


def test_export_overwrites_existing(tmp_path):
    out = tmp_path / "o.pdf"
    out.write_bytes(b"old")
    sb.export_storyboard_pdf(_panels(1), out)
    assert out.read_bytes().startswith(b"%PDF-")


def test_export_relative_output_path_kept_relative(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    res = sb.export_storyboard_pdf(_panels(1), "rel/board.pdf")
    assert res.output_path == "rel/board.pdf"
    assert (tmp_path / "rel" / "board.pdf").is_file()


def test_export_absolute_output_path_becomes_portable_relative(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    res = sb.export_storyboard_pdf(_panels(1), tmp_path / "abs.pdf")
    assert res.output_path == "abs.pdf"
    assert not Path(res.output_path).is_absolute()


def test_export_image_paths_are_portable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rel = _png(tmp_path / "rel.png")
    panels = [
        sb.StoryboardPanel("SH001", 1, image_path="rel.png"),
        sb.StoryboardPanel("SH002", 1),
        sb.StoryboardPanel("SH003", 1, image_path=rel.resolve()),
    ]
    res = sb.export_storyboard_pdf(panels, "b.pdf")
    assert res.image_paths == ("rel.png", "rel.png")
    for p in (res.output_path, *res.image_paths):
        assert not os.path.isabs(p)


def test_result_to_dict_is_json_serialisable(tmp_path):
    res = sb.export_storyboard_pdf(_panels(2), tmp_path / "j.pdf")
    d = res.to_dict()
    assert json.loads(json.dumps(d)) == d
    assert d["page_count"] == 1


@pytest.mark.parametrize("out", ["", "   ", "board.png", "board", 5, None])
def test_export_rejects_bad_output_path(tmp_path, out):
    with pytest.raises(sb.StoryboardPdfError):
        sb.export_storyboard_pdf(_panels(1), out)


def test_export_rejects_directory_output(tmp_path):
    d = tmp_path / "dir.pdf"
    d.mkdir()
    with pytest.raises(sb.StoryboardPdfError):
        sb.export_storyboard_pdf(_panels(1), d)


def test_export_rejects_empty_panels_without_writing(tmp_path):
    out = tmp_path / "none.pdf"
    with pytest.raises(sb.StoryboardPdfError):
        sb.export_storyboard_pdf([], out)
    assert not out.exists()


def test_export_uppercase_pdf_suffix_allowed(tmp_path):
    res = sb.export_storyboard_pdf(_panels(1), tmp_path / "UP.PDF")
    assert res.page_count == 1


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_module_has_no_network_or_subprocess_imports():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned = {"urllib", "http", "requests", "httpx", "aiohttp", "socket", "subprocess", "ftplib"}
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
    assert not (found & banned)


def test_sources_have_no_private_retired_or_host_terms():
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest", "i" + "gs"]
    hosts = ["/" + "work" + "space/", "/" + "home" + "/box"]
    for path in (MODULE_PATH, Path(__file__).resolve()):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        for term in retired:
            assert term not in words
        for host in hosts:
            assert host not in text
        assert not re.search(r"#\s*(noqa|type:\s*ignore|pragma)", text, re.IGNORECASE)
