"""post/color_lut: deterministic .cube 3D LUT parser, validator, and FFmpeg lut3d filter builder.

Pure standard library, deterministic, offline. A .cube file is read only by
load_cube_lut(); nothing here writes files or runs FFmpeg.

Supported .cube 3D subset (one keyword per line, '#' starts a comment):
  - TITLE "..." (optional, at most once)
  - LUT_3D_SIZE N (required, exactly once, integer MIN_LUT_3D_SIZE..MAX_LUT_3D_SIZE)
  - DOMAIN_MIN r g b / DOMAIN_MAX r g b (optional, at most once each; defaults 0 0 0
    and 1 1 1). Each DOMAIN_MIN channel must be strictly below DOMAIN_MAX.
  - N**3 data lines of three finite floats "r g b". Data is ordered with red
    changing fastest, then green, then blue (the .cube convention).

Rejected: LUT_1D_SIZE and 1D LUTs, unknown keywords, keywords after the first data
line, duplicate keywords, NaN / Inf values (in any letter case), wrong column
counts, too few or too many data lines, and non-UTF-8 bytes.

The SHA-256 checksum is computed over the exact file bytes (or the UTF-8 encoding
of a text input), so it can be compared with a plain 'sha256sum' of the file.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "DEFAULT_INTERP",
    "LUT3D_INTERP_MODES",
    "MAX_LUT_3D_SIZE",
    "MIN_LUT_3D_SIZE",
    "ColorLutError",
    "CubeLut",
    "build_lut3d_filter",
    "cube_lut_sha256",
    "format_cube_lut",
    "load_cube_lut",
    "parse_cube_lut",
    "validate_cube_lut",
]

MIN_LUT_3D_SIZE = 2
MAX_LUT_3D_SIZE = 256
LUT3D_INTERP_MODES: tuple[str, ...] = ("nearest", "trilinear", "tetrahedral", "pyramid", "prism")
DEFAULT_INTERP = "tetrahedral"

_DEFAULT_DOMAIN_MIN = (0.0, 0.0, 0.0)
_DEFAULT_DOMAIN_MAX = (1.0, 1.0, 1.0)
_SIZE_RE = re.compile(r"[0-9]+")
_NUMBER_RE = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class ColorLutError(ValueError):
    """Raised when a .cube LUT or a lut3d filter request is invalid."""


@dataclass(frozen=True)
class CubeLut:
    """A parsed 3D LUT.

    table holds size**3 (r, g, b) triplets in .cube order (red fastest).
    sha256 is the lowercase hex digest of the source bytes.
    """

    size: int
    domain_min: tuple[float, float, float]
    domain_max: tuple[float, float, float]
    table: tuple[tuple[float, float, float], ...]
    sha256: str
    title: str | None = None

    @property
    def entry_count(self) -> int:
        return len(self.table)


def cube_lut_sha256(data: str | bytes) -> str:
    """Return the lowercase SHA-256 hex digest of data (text is UTF-8 encoded)."""
    return hashlib.sha256(_to_bytes(data)).hexdigest()


def _to_bytes(data: object) -> bytes:
    if isinstance(data, bytes):
        return data
    if isinstance(data, str):
        try:
            return data.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ColorLutError(f"LUT text is not valid UTF-8: {exc}") from exc
    raise ColorLutError("LUT data must be str or bytes")


def _decode(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ColorLutError(f"LUT file is not valid UTF-8: {exc}") from exc
    if "\x00" in text:
        raise ColorLutError("LUT contains a NUL byte")
    return text


def _strip_comment(line: str) -> str:
    out: list[str] = []
    in_quotes = False
    for ch in line:
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "#" and not in_quotes:
            break
        out.append(ch)
    return "".join(out).strip()


def _parse_number(token: str, where: str) -> float:
    if not _NUMBER_RE.fullmatch(token):
        raise ColorLutError(f"{where}: invalid or non-finite number {token!r}")
    value = float(token)
    if not math.isfinite(value):
        raise ColorLutError(f"{where}: non-finite number {token!r}")
    return 0.0 if value == 0.0 else value


def _parse_triplet(tokens: list[str], where: str) -> tuple[float, float, float]:
    if len(tokens) != 3:
        raise ColorLutError(f"{where}: expected 3 numbers, got {len(tokens)}")
    r, g, b = (_parse_number(tok, where) for tok in tokens)
    return (r, g, b)


def _parse_title(rest: str, where: str) -> str:
    rest = rest.strip()
    if len(rest) >= 2 and rest[0] == '"' and rest[-1] == '"':
        return rest[1:-1]
    if not rest:
        raise ColorLutError(f"{where}: TITLE needs a value")
    return rest


_NONFINITE_WORDS = frozenset({"nan", "inf", "infinity"})


def _is_data_line(tokens: list[str]) -> bool:
    if not tokens:
        return False
    first = tokens[0]
    if first[0].isdigit() or first[0] in "+-.":
        return True
    return first.lstrip("+-").lower() in _NONFINITE_WORDS


def parse_cube_lut(data: str | bytes) -> CubeLut:
    """Parse .cube 3D LUT text or bytes and return a validated CubeLut."""
    raw = _to_bytes(data)
    digest = hashlib.sha256(raw).hexdigest()
    text = _decode(raw)

    size: int | None = None
    title: str | None = None
    domain_min: tuple[float, float, float] | None = None
    domain_max: tuple[float, float, float] | None = None
    table: list[tuple[float, float, float]] = []

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = _strip_comment(raw_line)
        if not line:
            continue
        where = f"line {lineno}"
        tokens = line.split()
        if _is_data_line(tokens):
            if size is None:
                raise ColorLutError(f"{where}: data before LUT_3D_SIZE")
            if len(table) >= size ** 3:
                raise ColorLutError(
                    f"{where}: too many data lines (LUT_3D_SIZE {size} needs exactly {size ** 3})"
                )
            table.append(_parse_triplet(tokens, where))
            continue
        keyword = tokens[0]
        if table:
            raise ColorLutError(f"{where}: keyword {keyword!r} after data lines")
        rest = tokens[1:]
        if keyword == "LUT_3D_SIZE":
            if size is not None:
                raise ColorLutError(f"{where}: duplicate LUT_3D_SIZE")
            if len(rest) != 1 or not _SIZE_RE.fullmatch(rest[0]):
                raise ColorLutError(f"{where}: LUT_3D_SIZE needs one integer")
            size = int(rest[0])
            if not MIN_LUT_3D_SIZE <= size <= MAX_LUT_3D_SIZE:
                raise ColorLutError(
                    f"{where}: LUT_3D_SIZE {size} outside {MIN_LUT_3D_SIZE}..{MAX_LUT_3D_SIZE}"
                )
        elif keyword == "LUT_1D_SIZE":
            raise ColorLutError(f"{where}: 1D LUTs (LUT_1D_SIZE) are not supported")
        elif keyword == "TITLE":
            if title is not None:
                raise ColorLutError(f"{where}: duplicate TITLE")
            title = _parse_title(line[len(keyword):], where)
        elif keyword == "DOMAIN_MIN":
            if domain_min is not None:
                raise ColorLutError(f"{where}: duplicate DOMAIN_MIN")
            domain_min = _parse_triplet(rest, where)
        elif keyword == "DOMAIN_MAX":
            if domain_max is not None:
                raise ColorLutError(f"{where}: duplicate DOMAIN_MAX")
            domain_max = _parse_triplet(rest, where)
        else:
            raise ColorLutError(f"{where}: unknown keyword {keyword!r}")

    if size is None:
        raise ColorLutError("missing LUT_3D_SIZE")
    expected = size ** 3
    if len(table) != expected:
        raise ColorLutError(
            f"expected exactly {expected} data lines for LUT_3D_SIZE {size}, got {len(table)}"
        )
    lut = CubeLut(
        size=size,
        domain_min=_DEFAULT_DOMAIN_MIN if domain_min is None else domain_min,
        domain_max=_DEFAULT_DOMAIN_MAX if domain_max is None else domain_max,
        table=tuple(table),
        sha256=digest,
        title=title,
    )
    _check_domains(lut.domain_min, lut.domain_max)
    return lut


def _check_triplet(value: object, name: str) -> tuple[float, float, float]:
    if not isinstance(value, tuple) or len(value) != 3:
        raise ColorLutError(f"{name} must be a tuple of 3 numbers")
    out: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ColorLutError(f"{name} values must be numbers")
        number = float(item)
        if not math.isfinite(number):
            raise ColorLutError(f"{name} contains a non-finite value")
        out.append(number)
    return (out[0], out[1], out[2])


def _check_domains(
    domain_min: tuple[float, float, float], domain_max: tuple[float, float, float]
) -> None:
    for i, (lo, hi) in enumerate(zip(domain_min, domain_max, strict=True)):
        if not lo < hi:
            raise ColorLutError(
                f"DOMAIN_MIN channel {i} ({lo!r}) must be below DOMAIN_MAX ({hi!r})"
            )


def load_cube_lut(path: str | os.PathLike[str]) -> CubeLut:
    """Read a .cube file from disk and parse it."""
    file_path = Path(_text_path(path, "path"))
    if file_path.suffix.lower() != ".cube":
        raise ColorLutError(f"LUT path must end with .cube: {file_path.name!r}")
    try:
        raw = file_path.read_bytes()
    except OSError as exc:
        raise ColorLutError(f"cannot read LUT file {file_path.name!r}: {exc.strerror}") from exc
    return parse_cube_lut(raw)


def validate_cube_lut(lut: CubeLut, *, expected_sha256: str | None = None) -> CubeLut:
    """Re-check a CubeLut's invariants and return it unchanged, or raise ColorLutError.

    When expected_sha256 is given, the LUT checksum must match it exactly
    (lowercase hex).
    """
    if not isinstance(lut, CubeLut):
        raise ColorLutError("validate_cube_lut expects a CubeLut")
    if isinstance(lut.size, bool) or not isinstance(lut.size, int):
        raise ColorLutError("size must be an integer")
    if not MIN_LUT_3D_SIZE <= lut.size <= MAX_LUT_3D_SIZE:
        raise ColorLutError(f"LUT_3D_SIZE {lut.size} outside {MIN_LUT_3D_SIZE}..{MAX_LUT_3D_SIZE}")
    lo = _check_triplet(lut.domain_min, "domain_min")
    hi = _check_triplet(lut.domain_max, "domain_max")
    _check_domains(lo, hi)
    if not isinstance(lut.table, tuple):
        raise ColorLutError("table must be a tuple of triplets")
    expected = lut.size ** 3
    if len(lut.table) != expected:
        raise ColorLutError(f"expected exactly {expected} table entries, got {len(lut.table)}")
    for index, entry in enumerate(lut.table):
        _check_triplet(entry, f"table entry {index}")
    if not isinstance(lut.sha256, str) or not _SHA256_RE.fullmatch(lut.sha256):
        raise ColorLutError("sha256 must be 64 lowercase hex characters")
    if lut.title is not None and not isinstance(lut.title, str):
        raise ColorLutError("title must be a string or None")
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not _SHA256_RE.fullmatch(expected_sha256):
            raise ColorLutError("expected_sha256 must be 64 lowercase hex characters")
        if lut.sha256 != expected_sha256:
            raise ColorLutError("LUT checksum does not match expected_sha256")
    return lut


def _fmt(value: float) -> str:
    return format(float(value), ".6f")


def format_cube_lut(lut: CubeLut) -> str:
    """Return canonical .cube text for lut (LF line endings, 6 decimal places).

    The canonical text is deterministic for equal LUT contents but is a
    re-serialization, so its checksum differs from the original source checksum.
    """
    validate_cube_lut(lut)
    lines: list[str] = []
    if lut.title is not None:
        if '"' in lut.title or "\n" in lut.title or "\r" in lut.title:
            raise ColorLutError("title cannot be written with quotes or line breaks")
        lines.append(f'TITLE "{lut.title}"')
    lines.append(f"LUT_3D_SIZE {lut.size}")
    lines.append("DOMAIN_MIN " + " ".join(_fmt(v) for v in lut.domain_min))
    lines.append("DOMAIN_MAX " + " ".join(_fmt(v) for v in lut.domain_max))
    lines.extend(" ".join(_fmt(v) for v in entry) for entry in lut.table)
    return "\n".join(lines) + "\n"


def _text_path(path: object, name: str) -> str:
    if not isinstance(path, (str, os.PathLike)):
        raise ColorLutError(f"{name} must be a path")
    raw = os.fspath(path)
    if isinstance(raw, bytes):
        raise ColorLutError(f"{name} must be a text path")
    if not raw.strip():
        raise ColorLutError(f"{name} must not be empty")
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise ColorLutError(f"{name} must not contain NUL or line breaks")
    return raw


def _escape_filter_option(value: str) -> str:
    """Apply FFmpeg's two filtergraph escaping levels to one option value.

    Same rule as post/subtitles.py: level 1 (option value) escapes '\\', "'" and
    ':'; level 2 (filtergraph description) escapes '\\', "'", '[', ']', ',' and
    ';'. Shell quoting is left to the caller (pass the filter as one argv element).
    """
    level1 = "".join("\\" + ch if ch in "\\':" else ch for ch in value)
    return "".join("\\" + ch if ch in "\\'[],;" else ch for ch in level1)


def build_lut3d_filter(
    lut_path: str | os.PathLike[str],
    *,
    interp: str = DEFAULT_INTERP,
    validate: bool = False,
) -> str:
    """Return an FFmpeg 'lut3d' filter spec for lut_path.

    The path must end with .cube and is escaped for use inside a filtergraph.
    interp must be one of LUT3D_INTERP_MODES. When validate is True the file is
    loaded and validated before the spec is built. The returned string has no
    shell quoting.
    """
    raw = _text_path(lut_path, "lut_path")
    if not raw.lower().endswith(".cube"):
        raise ColorLutError(f"lut_path must end with .cube: {raw!r}")
    if not isinstance(interp, str) or interp not in LUT3D_INTERP_MODES:
        raise ColorLutError(f"interp must be one of {', '.join(LUT3D_INTERP_MODES)}")
    if not isinstance(validate, bool):
        raise ColorLutError("validate must be a bool")
    if validate:
        load_cube_lut(raw)
    return f"lut3d=file={_escape_filter_option(raw)}:interp={interp}"
