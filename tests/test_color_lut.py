"""Tests for post/color_lut.py: .cube 3D LUT parsing, validation, and lut3d filter specs.

Offline and deterministic. Files are only written under tmp_path. The optional
FFmpeg check runs only when ffmpeg is installed.
"""

from __future__ import annotations

import dataclasses
import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from animepipe.post import color_lut, subtitles
from animepipe.post.color_lut import (
    LUT3D_INTERP_MODES,
    ColorLutError,
    CubeLut,
    build_lut3d_filter,
    cube_lut_sha256,
    format_cube_lut,
    load_cube_lut,
    parse_cube_lut,
    validate_cube_lut,
)


def identity_lines(size: int = 2) -> list[str]:
    lines = []
    denom = size - 1
    for b in range(size):
        for g in range(size):
            for r in range(size):
                lines.append(f"{r / denom:.6f} {g / denom:.6f} {b / denom:.6f}")
    return lines


def cube_text(size: int = 2, header: list[str] | None = None, data: list[str] | None = None) -> str:
    head = [f"LUT_3D_SIZE {size}"] if header is None else header
    body = identity_lines(size) if data is None else data
    return "\n".join([*head, *body]) + "\n"


def test_parse_identity_defaults() -> None:
    text = cube_text()
    lut = parse_cube_lut(text)
    assert lut.size == 2
    assert lut.entry_count == 8
    assert lut.domain_min == (0.0, 0.0, 0.0)
    assert lut.domain_max == (1.0, 1.0, 1.0)
    assert lut.title is None
    assert lut.table[0] == (0.0, 0.0, 0.0)
    assert lut.table[1] == (1.0, 0.0, 0.0)
    assert lut.table[2] == (0.0, 1.0, 0.0)
    assert lut.table[4] == (0.0, 0.0, 1.0)
    assert lut.sha256 == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_parse_bytes_bom_comments_and_title() -> None:
    text = (
        "# leading comment\n"
        'TITLE "Look #1"  # inline comment\n'
        "LUT_3D_SIZE 2\n"
        "DOMAIN_MIN -0.5 0 0\n"
        "DOMAIN_MAX 2 1.5 1\n"
        "\n"
    ) + "\n".join(identity_lines()) + "\n"
    lut = parse_cube_lut(b"\xef\xbb\xbf" + text.encode("utf-8"))
    assert lut.title == "Look #1"
    assert lut.domain_min == (-0.5, 0.0, 0.0)
    assert lut.domain_max == (2.0, 1.5, 1.0)
    assert lut.sha256 == cube_lut_sha256(b"\xef\xbb\xbf" + text.encode("utf-8"))


def test_parse_is_deterministic() -> None:
    text = cube_text(3)
    assert parse_cube_lut(text) == parse_cube_lut(text)
    assert parse_cube_lut(text.encode()) == parse_cube_lut(text)


def test_load_cube_lut(tmp_path: Path) -> None:
    path = tmp_path / "grade.cube"
    path.write_text(cube_text(), encoding="utf-8")
    lut = load_cube_lut(path)
    assert lut == parse_cube_lut(path.read_bytes())
    assert lut.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_load_rejects_wrong_suffix_and_missing(tmp_path: Path) -> None:
    other = tmp_path / "grade.txt"
    other.write_text(cube_text(), encoding="utf-8")
    with pytest.raises(ColorLutError, match=r"\.cube"):
        load_cube_lut(other)
    with pytest.raises(ColorLutError, match="cannot read"):
        load_cube_lut(tmp_path / "missing.cube")


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("\n".join(identity_lines()) + "\n", "data before LUT_3D_SIZE"),
        (cube_text(data=identity_lines()[:-1]), "expected exactly 8"),
        (cube_text(data=[*identity_lines(), "0 0 0"]), "too many data lines"),
        (cube_text(header=["LUT_3D_SIZE 1"], data=["0 0 0"]), "outside"),
        (cube_text(header=["LUT_3D_SIZE 257"], data=[]), "outside"),
        (cube_text(header=["LUT_3D_SIZE two"]), "one integer"),
        ("LUT_3D_SIZE 2\n", "expected exactly 8"),
        ('TITLE "x"\n', "missing LUT_3D_SIZE"),
        (cube_text(header=["LUT_3D_SIZE 2", "LUT_3D_SIZE 2"]), "duplicate LUT_3D_SIZE"),
        (cube_text(header=["LUT_1D_SIZE 2"]), "1D LUTs"),
        (cube_text(header=["LUT_3D_SIZE 2", "LUT_3D_INPUT_RANGE 0 1"]), "unknown keyword"),
        (cube_text(header=["LUT_3D_SIZE 2", "DOMAIN_MIN 0 0"]), "expected 3 numbers"),
        (cube_text(header=["LUT_3D_SIZE 2", "DOMAIN_MIN 1 0 0", "DOMAIN_MAX 1 1 1"]), "below"),
        (cube_text(header=["LUT_3D_SIZE 2", "DOMAIN_MIN 0 0 0", "DOMAIN_MIN 0 0 0"]), "duplicate"),
        (cube_text(header=['TITLE "a"', 'TITLE "b"', "LUT_3D_SIZE 2"]), "duplicate TITLE"),
        (cube_text(data=["nan 0 0", *identity_lines()[1:]]), "non-finite"),
        (cube_text(data=["NaN 0 0", *identity_lines()[1:]]), "non-finite"),
        (cube_text(data=["inf 0 0", *identity_lines()[1:]]), "non-finite"),
        (cube_text(data=["-Infinity 0 0", *identity_lines()[1:]]), "non-finite"),
        (cube_text(data=["1e999 0 0", *identity_lines()[1:]]), "non-finite"),
        (cube_text(data=["0 0", *identity_lines()[1:]]), "expected 3 numbers"),
        (cube_text(data=["0 0 0 0", *identity_lines()[1:]]), "expected 3 numbers"),
        (cube_text(data=["x 0 0", *identity_lines()[1:]]), "unknown keyword"),
        (cube_text() + "TITLE \"late\"\n", "after data lines"),
        ("0 0 0\n" + cube_text(), "data before LUT_3D_SIZE"),
    ],
)
def test_parse_rejects_invalid(text: str, match: str) -> None:
    with pytest.raises(ColorLutError, match=match):
        parse_cube_lut(text)


def test_parse_rejects_bad_bytes_and_types() -> None:
    with pytest.raises(ColorLutError, match="UTF-8"):
        parse_cube_lut(b"\xff\xfe LUT_3D_SIZE 2")
    with pytest.raises(ColorLutError, match="NUL"):
        parse_cube_lut(cube_text() + "\x00")
    with pytest.raises(ColorLutError, match="str or bytes"):
        parse_cube_lut(5)


def test_validate_ok_and_checksum() -> None:
    lut = parse_cube_lut(cube_text())
    assert validate_cube_lut(lut) is lut
    assert validate_cube_lut(lut, expected_sha256=lut.sha256) is lut
    with pytest.raises(ColorLutError, match="checksum"):
        validate_cube_lut(lut, expected_sha256="0" * 64)
    with pytest.raises(ColorLutError, match="expected_sha256"):
        validate_cube_lut(lut, expected_sha256="XYZ")


def test_validate_rejects_tampered() -> None:
    lut = parse_cube_lut(cube_text())
    with pytest.raises(ColorLutError, match="exactly 8"):
        validate_cube_lut(dataclasses.replace(lut, table=lut.table[:-1]))
    bad = (*lut.table[:-1], (float("nan"), 0.0, 0.0))
    with pytest.raises(ColorLutError, match="non-finite"):
        validate_cube_lut(dataclasses.replace(lut, table=bad))
    bad_inf = (*lut.table[:-1], (float("inf"), 0.0, 0.0))
    with pytest.raises(ColorLutError, match="non-finite"):
        validate_cube_lut(dataclasses.replace(lut, table=bad_inf))
    with pytest.raises(ColorLutError, match="below"):
        validate_cube_lut(dataclasses.replace(lut, domain_min=(1.0, 0.0, 0.0)))
    with pytest.raises(ColorLutError, match="outside"):
        validate_cube_lut(dataclasses.replace(lut, size=1))
    with pytest.raises(ColorLutError, match="sha256"):
        validate_cube_lut(dataclasses.replace(lut, sha256="nope"))
    with pytest.raises(ColorLutError, match="CubeLut"):
        validate_cube_lut("not a lut")


def test_format_round_trip() -> None:
    lut = parse_cube_lut('TITLE "Grade"\n' + cube_text(3))
    text = format_cube_lut(lut)
    again = parse_cube_lut(text)
    assert again.size == lut.size
    assert again.table == lut.table
    assert again.title == "Grade"
    assert format_cube_lut(again) == text
    with pytest.raises(ColorLutError):
        format_cube_lut(dataclasses.replace(lut, title='bad "quote"'))


def test_cube_lut_is_frozen() -> None:
    lut = parse_cube_lut(cube_text())
    with pytest.raises(dataclasses.FrozenInstanceError):
        lut.size = 3


def test_build_filter_default_and_modes() -> None:
    assert build_lut3d_filter("luts/grade.cube") == "lut3d=file=luts/grade.cube:interp=tetrahedral"
    for mode in LUT3D_INTERP_MODES:
        assert build_lut3d_filter(Path("a.CUBE"), interp=mode).endswith(f":interp={mode}")


def test_build_filter_escapes_like_subtitles() -> None:
    tricky = "dir a/it's:[x],y;.cube"
    spec = build_lut3d_filter(tricky)
    assert spec == f"lut3d=file={subtitles._escape_filter_option(tricky)}:interp=tetrahedral"
    assert "\\:" in spec


@pytest.mark.parametrize(
    "kwargs",
    [
        {"interp": "cubic"},
        {"interp": 3},
        {"validate": "yes"},
    ],
)
def test_build_filter_rejects_bad_options(kwargs: dict) -> None:
    with pytest.raises(ColorLutError):
        build_lut3d_filter("a.cube", **kwargs)


@pytest.mark.parametrize("path", ["", "a.3dl", "a\nb.cube", 5, b"a.cube"])
def test_build_filter_rejects_bad_paths(path: object) -> None:
    with pytest.raises(ColorLutError):
        build_lut3d_filter(path)


def test_build_filter_validate(tmp_path: Path) -> None:
    good = tmp_path / "good.cube"
    good.write_text(cube_text(), encoding="utf-8")
    assert build_lut3d_filter(good, validate=True).startswith("lut3d=file=")
    bad = tmp_path / "bad.cube"
    bad.write_text(cube_text(data=identity_lines()[:-1]), encoding="utf-8")
    with pytest.raises(ColorLutError):
        build_lut3d_filter(bad, validate=True)


def test_public_symbols() -> None:
    for name in color_lut.__all__:
        assert hasattr(color_lut, name)
    assert issubclass(ColorLutError, ValueError)
    assert CubeLut.__dataclass_params__.frozen


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_ffmpeg_applies_lut_with_tricky_path(tmp_path: Path) -> None:
    folder = tmp_path / "it's: [x],y"
    folder.mkdir()
    lut_path = folder / "grade.cube"
    lut_path.write_text(cube_text(2), encoding="utf-8")
    out = tmp_path / "out.rgb"
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", "color=c=0x336699:s=4x4:d=1",
        "-vf", f"format=rgb24,{build_lut3d_filter(lut_path, interp='trilinear', validate=True)}",
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", str(out),
    ]
    subprocess.run(cmd, check=True, timeout=60, cwd=tmp_path)
    pixels = out.read_bytes()
    assert len(pixels) == 4 * 4 * 3
    # An identity LUT round trip may shift values by a few levels (range conversion).
    assert all(abs(a - b) <= 4 for a, b in zip(pixels[:3], (0x33, 0x66, 0x99), strict=True))
