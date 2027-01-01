"""post/caption_burnin: deterministic styled subtitle burn-in inside platform safe areas.

The module turns an SRT subtitle file plus a CaptionStyle into a video with the
captions burned into the picture:

- validate_caption_safe_area(style, width, height) checks that the style keeps
  the caption block inside the platform safe area of a width x height frame.
- build_caption_ass(cues, style, width, height) renders an ASS (v4.00+) script
  whose PlayRes equals the frame size, so style sizes are exact pixels.
- burn_in_captions(src, srt_path, dst, style) probes the source, validates the
  safe area, then burns the captions in with one of two engines:
    * "ass": the FFmpeg libass 'ass' filter, used when 'ffmpeg -filters' lists it;
    * "pil": a pure-Pillow overlay fallback used when libass is absent. Frames
      are decoded to raw RGB over a pipe, each frame gets its active cue drawn
      with Pillow, and the frames are re-encoded over a second pipe. Audio, when
      present, is copied from the source.

Cue inputs accepted by build_caption_ass():
  - a DialogueCue (post/subtitles) or any object with start_sec / end_sec / text;
  - a mapping with "text" and "start_sec" / "end_sec" (or "start_s" / "end_s",
    or "start" / "end");
  - a (start_sec, end_sec, text) sequence.

Everything is offline, local and free: no network client is imported, every
subprocess call passes an explicit timeout, and every streaming pipe loop is
guarded by a daemon threading.Timer deadline watchdog that is cancelled in a
finally block. Output is written to a temporary file beside dst and moved into
place only on success.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "BurnInResult",
    "CaptionStyle",
    "build_caption_ass",
    "burn_in_captions",
    "validate_caption_safe_area",
]

_ZWSP = "\u200b"
_EPS_S = 1e-9
_LINE_SPACING = 1.25
_DEFAULT_TIMEOUT_S = 600.0
_PROBE_TIMEOUT_S = 60.0
_ENGINES = ("auto", "ass", "pil")
_POSITIONS = ("bottom", "top", "middle")

# Safe-area insets as fractions of the frame (left, right, top, bottom).
# "generic" and "broadcast" follow the usual 5% action-safe and 10% title-safe
# borders. Vertical short-form platforms reserve larger bands at the top and
# bottom and at the right edge for their own interface elements.
PLATFORM_SAFE_INSETS: dict[str, tuple[float, float, float, float]] = {
    "generic": (0.05, 0.05, 0.05, 0.05),
    "broadcast": (0.10, 0.10, 0.10, 0.10),
    "vertical": (0.06, 0.15, 0.12, 0.20),
    "square": (0.06, 0.06, 0.06, 0.12),
}

_FONT_DIR = "/usr/share/fonts/truetype/"
_FONT_CANDIDATES: dict[tuple[bool, bool], tuple[str, ...]] = {
    (False, False): (
        _FONT_DIR + "dejavu/DejaVuSans.ttf",
        _FONT_DIR + "liberation/LiberationSans-Regular.ttf",
        _FONT_DIR + "liberation2/LiberationSans-Regular.ttf",
    ),
    (True, False): (
        _FONT_DIR + "dejavu/DejaVuSans-Bold.ttf",
        _FONT_DIR + "liberation/LiberationSans-Bold.ttf",
        _FONT_DIR + "liberation2/LiberationSans-Bold.ttf",
    ),
    (False, True): (
        _FONT_DIR + "dejavu/DejaVuSans-Oblique.ttf",
        _FONT_DIR + "liberation/LiberationSans-Italic.ttf",
        _FONT_DIR + "liberation2/LiberationSans-Italic.ttf",
    ),
    (True, True): (
        _FONT_DIR + "dejavu/DejaVuSans-BoldOblique.ttf",
        _FONT_DIR + "liberation/LiberationSans-BoldItalic.ttf",
        _FONT_DIR + "liberation2/LiberationSans-BoldItalic.ttf",
    ),
}


class CaptionBurnInError(ValueError):
    """Raised for malformed caption input, unsafe styles, or FFmpeg failures."""


# --------------------------------------------------------------------------- validation helpers


def _is_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _check_int(value: object, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise CaptionBurnInError(f"{name} must be an integer >= {minimum}")
    return value


def _check_nonneg(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CaptionBurnInError(f"{name} must be a finite non-negative number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise CaptionBurnInError(f"{name} must be a finite non-negative number")
    return number


def _check_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise CaptionBurnInError(f"{name} must be a boolean")
    return value


def _check_timeout(value: object, name: str = "timeout_s") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CaptionBurnInError(f"{name} must be a positive finite number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise CaptionBurnInError(f"{name} must be a positive finite number")
    return number


def _check_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise CaptionBurnInError(f"{name} must be a string")
    if "\x00" in value or "\n" in value or "\r" in value:
        raise CaptionBurnInError(f"{name} must not contain NUL or line breaks")
    if not value.strip():
        raise CaptionBurnInError(f"{name} must not be empty")
    return value


_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_ASS_COLOR_RE = re.compile(r"^&H([0-9a-fA-F]{6}|[0-9a-fA-F]{8})&?$")


def _parse_color(value: object, name: str) -> tuple[int, int, int, int]:
    """Return (r, g, b, alpha) with alpha 255 = fully opaque.

    Accepts '#RRGGBB', '#RRGGBBAA' (AA = opacity), or ASS '&HAABBGGRR'
    (AA = transparency, 00 = opaque).
    """
    if not isinstance(value, str):
        raise CaptionBurnInError(f"{name} must be a color string")
    text = value.strip()
    match = _HEX_COLOR_RE.match(text)
    if match:
        digits = match.group(1)
        r, g, b = (int(digits[i : i + 2], 16) for i in (0, 2, 4))
        alpha = int(digits[6:8], 16) if len(digits) == 8 else 255
        return r, g, b, alpha
    match = _ASS_COLOR_RE.match(text)
    if match:
        digits = match.group(1)
        if len(digits) == 8:
            transparency = int(digits[0:2], 16)
            b, g, r = (int(digits[i : i + 2], 16) for i in (2, 4, 6))
        else:
            transparency = 0
            b, g, r = (int(digits[i : i + 2], 16) for i in (0, 2, 4))
        return r, g, b, 255 - transparency
    raise CaptionBurnInError(
        f"{name} must be '#RRGGBB', '#RRGGBBAA' or '&HAABBGGRR', got {value!r}"
    )


def _ass_color(rgba: tuple[int, int, int, int]) -> str:
    r, g, b, alpha = rgba
    return f"&H{255 - alpha:02X}{b:02X}{g:02X}{r:02X}"


# --------------------------------------------------------------------------- public data types


@dataclass(frozen=True)
class CaptionStyle:
    """Visual style and safe-area policy for burned-in captions.

    Sizes and margins are pixels of the output frame. ``position`` is one of
    "bottom", "top" or "middle"; ``margin_v`` is the distance from the bottom
    (bottom) or top (top) edge and is ignored for "middle". ``platform`` picks
    the safe-area insets from PLATFORM_SAFE_INSETS. ``font_path`` is an optional
    TrueType/OpenType file used by both engines. Colors are '#RRGGBB',
    '#RRGGBBAA' or ASS '&HAABBGGRR'.
    """

    font_name: str = "DejaVu Sans"
    font_size: int = 48
    primary_color: str = "#FFFFFF"
    outline_color: str = "#000000"
    back_color: str = "#00000080"
    outline: float = 2.0
    shadow: float = 0.0
    bold: bool = False
    italic: bool = False
    position: str = "bottom"
    margin_l: int = 120
    margin_r: int = 120
    margin_v: int = 80
    max_lines: int = 2
    platform: str = "generic"
    box: bool = False
    font_path: str | None = None

    def __post_init__(self) -> None:
        name = _check_text(self.font_name, "font_name").strip()
        if "," in name:
            raise CaptionBurnInError("font_name must not contain commas")
        object.__setattr__(self, "font_name", name)
        _check_int(self.font_size, "font_size", 1)
        for field in ("primary_color", "outline_color", "back_color"):
            _parse_color(getattr(self, field), field)
        object.__setattr__(self, "outline", _check_nonneg(self.outline, "outline"))
        object.__setattr__(self, "shadow", _check_nonneg(self.shadow, "shadow"))
        _check_bool(self.bold, "bold")
        _check_bool(self.italic, "italic")
        _check_bool(self.box, "box")
        if self.position not in _POSITIONS:
            raise CaptionBurnInError(f"position must be one of {_POSITIONS}")
        _check_int(self.margin_l, "margin_l", 0)
        _check_int(self.margin_r, "margin_r", 0)
        _check_int(self.margin_v, "margin_v", 0)
        _check_int(self.max_lines, "max_lines", 1)
        if not isinstance(self.platform, str) or self.platform not in PLATFORM_SAFE_INSETS:
            raise CaptionBurnInError(
                f"platform must be one of {tuple(sorted(PLATFORM_SAFE_INSETS))}"
            )
        if self.font_path is not None:
            if not isinstance(self.font_path, (str, os.PathLike)):
                raise CaptionBurnInError("font_path must be a path or None")
            raw = os.fspath(self.font_path)
            if isinstance(raw, bytes):
                raise CaptionBurnInError("font_path must be a text path")
            object.__setattr__(self, "font_path", _check_text(raw, "font_path"))


@dataclass(frozen=True)
class BurnInResult:
    """Outcome of burn_in_captions()."""

    output_path: str
    engine: str
    width: int
    height: int
    cue_count: int
    fps: float
    has_audio: bool
    ass_path: str | None = None


@dataclass(frozen=True)
class _Cue:
    start: float
    end: float
    text: str


# --------------------------------------------------------------------------- cues


def _normalize_lines(text: str) -> str:
    return text.strip().replace("\r\n", "\n").replace("\r", "\n")


def _cue_from_any(item: object, pos: int) -> _Cue:
    start: object = None
    end: object = None
    text: object = None
    if isinstance(item, Mapping):
        for s_key, e_key in (("start_sec", "end_sec"), ("start_s", "end_s"), ("start", "end")):
            if s_key in item or e_key in item:
                start, end = item.get(s_key), item.get(e_key)
                break
        text = item.get("text")
    elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
        if len(item) != 3:
            raise CaptionBurnInError(f"cue {pos}: expected (start, end, text)")
        start, end, text = item[0], item[1], item[2]
    elif hasattr(item, "text") and (
        (hasattr(item, "start_sec") and hasattr(item, "end_sec"))
        or (hasattr(item, "start") and hasattr(item, "end"))
    ):
        if hasattr(item, "start_sec") and hasattr(item, "end_sec"):
            start, end = getattr(item, "start_sec"), getattr(item, "end_sec")
        else:
            start, end = getattr(item, "start"), getattr(item, "end")
        text = getattr(item, "text")
    else:
        raise CaptionBurnInError(f"cue {pos}: unsupported cue type {type(item).__name__}")
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, (int, float))
        or not isinstance(end, (int, float))
        or not math.isfinite(float(start))
        or not math.isfinite(float(end))
    ):
        raise CaptionBurnInError(f"cue {pos}: start and end must be finite numbers")
    s, e = float(start), float(end)
    if s < 0:
        raise CaptionBurnInError(f"cue {pos}: negative start ({s})")
    if e - s <= _EPS_S:
        raise CaptionBurnInError(f"cue {pos}: end must be greater than start")
    if not isinstance(text, str) or not text.strip():
        raise CaptionBurnInError(f"cue {pos}: 'text' must be a non-empty string")
    return _Cue(s, e, _normalize_lines(text))


def _check_cues(cues: Iterable[object]) -> list[_Cue]:
    if isinstance(cues, (str, bytes, Mapping)) or not isinstance(cues, Iterable):
        raise CaptionBurnInError("cues: expected an iterable of cues")
    return [_cue_from_any(item, pos) for pos, item in enumerate(cues, start=1)]


_SRT_TIME_RE = re.compile(
    r"^\s*(\d+):([0-5]?\d):([0-5]?\d)[,.](\d{1,3})\s*-->\s*"
    r"(\d+):([0-5]?\d):([0-5]?\d)[,.](\d{1,3})"
)
_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>|\{\\[^}]*\}")


def _srt_seconds(h: str, m: str, s: str, frac: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(frac.ljust(3, "0")) / 1000.0


def parse_srt(text: str) -> list[_Cue]:
    """Parse SRT text into cues. Inline HTML-style and ASS override tags are removed."""
    if not isinstance(text, str):
        raise CaptionBurnInError("SRT content must be text")
    body = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    cues: list[_Cue] = []
    for block_no, block in enumerate(re.split(r"\n\s*\n", body), start=1):
        lines = block.split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            continue
        time_idx = next((i for i, line in enumerate(lines[:2]) if "-->" in line), None)
        if time_idx is None:
            raise CaptionBurnInError(f"SRT block {block_no}: missing '-->' timing line")
        match = _SRT_TIME_RE.match(lines[time_idx])
        if not match:
            raise CaptionBurnInError(f"SRT block {block_no}: malformed timing line")
        g = match.groups()
        start = _srt_seconds(g[0], g[1], g[2], g[3])
        end = _srt_seconds(g[4], g[5], g[6], g[7])
        clean = _TAG_RE.sub("", "\n".join(lines[time_idx + 1 :])).strip()
        if not clean:
            continue
        cues.append(_cue_from_any((start, end, clean), len(cues) + 1))
    return cues


# --------------------------------------------------------------------------- safe area


def _safe_box(style: CaptionStyle, width: int, height: int) -> tuple[int, int, int, int]:
    left, right, top, bottom = PLATFORM_SAFE_INSETS[style.platform]
    return (
        math.ceil(left * width - 1e-9),
        math.ceil(top * height - 1e-9),
        width - math.ceil(right * width - 1e-9),
        height - math.ceil(bottom * height - 1e-9),
    )


def _line_height(style: CaptionStyle) -> float:
    return style.font_size * _LINE_SPACING


def _caption_box(
    style: CaptionStyle, width: int, height: int, lines: int
) -> tuple[float, float, float, float]:
    """Bounding box (x0, y0, x1, y1) of a caption block with ``lines`` lines."""
    pad = style.outline + style.shadow + (style.outline if style.box else 0.0)
    block_h = lines * _line_height(style) + 2 * pad
    x0 = style.margin_l - pad
    x1 = width - style.margin_r + pad
    if style.position == "bottom":
        y1 = height - style.margin_v + pad
        y0 = y1 - block_h
    elif style.position == "top":
        y0 = style.margin_v - pad
        y1 = y0 + block_h
    else:
        y0 = (height - block_h) / 2.0
        y1 = y0 + block_h
    return x0, y0, x1, y1


def _check_style(style: object) -> CaptionStyle:
    if not isinstance(style, CaptionStyle):
        raise CaptionBurnInError(f"style must be a CaptionStyle, got {type(style).__name__}")
    return style


def validate_caption_safe_area(style: CaptionStyle, width: int, height: int) -> dict[str, Any]:
    """Check that a full ``max_lines`` caption block stays inside the platform safe area.

    Returns a dict with keys: ok (bool), violations (list of str), platform,
    safe_box ([x0, y0, x1, y1] of the safe area in pixels) and caption_box
    (the worst-case caption block box). Raises CaptionBurnInError for a
    malformed style or non-positive frame size.
    """
    style = _check_style(style)
    w = _check_int(width, "width", 1)
    h = _check_int(height, "height", 1)
    sx0, sy0, sx1, sy1 = _safe_box(style, w, h)
    cx0, cy0, cx1, cy1 = _caption_box(style, w, h, style.max_lines)
    violations: list[str] = []
    if sx1 <= sx0 or sy1 <= sy0:
        violations.append("safe area is empty for this frame size")
    if cx1 <= cx0:
        violations.append("left and right margins leave no room for caption text")
    if cx0 < sx0 - 1e-6:
        violations.append(f"caption left edge {cx0:g} is outside safe left edge {sx0}")
    if cx1 > sx1 + 1e-6:
        violations.append(f"caption right edge {cx1:g} is outside safe right edge {sx1}")
    if cy0 < sy0 - 1e-6:
        violations.append(f"caption top edge {cy0:g} is outside safe top edge {sy0}")
    if cy1 > sy1 + 1e-6:
        violations.append(f"caption bottom edge {cy1:g} is outside safe bottom edge {sy1}")
    return {
        "ok": not violations,
        "violations": violations,
        "platform": style.platform,
        "safe_box": [sx0, sy0, sx1, sy1],
        "caption_box": [round(cx0, 3), round(cy0, 3), round(cx1, 3), round(cy1, 3)],
    }


# --------------------------------------------------------------------------- ASS


def _ass_time(seconds: float) -> str:
    total_cs = int(math.floor(seconds * 100 + 0.5))
    hours, rest = divmod(total_cs, 360000)
    minutes, rest = divmod(rest, 6000)
    secs, cs = divmod(rest, 100)
    return f"{hours:d}:{minutes:02d}:{secs:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    out: list[str] = []
    for ch in _normalize_lines(text):
        if ch == "\\":
            out.append("\\" + _ZWSP)
        elif ch in "{}":
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\N")
        else:
            out.append(ch)
    return "".join(out)


def _alignment(style: CaptionStyle) -> int:
    return {"bottom": 2, "middle": 5, "top": 8}[style.position]


def _fmt_num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def build_caption_ass(cues: Iterable[object], style: CaptionStyle, width: int, height: int) -> str:
    """Render cues as an ASS script styled by ``style`` for a width x height frame.

    Raises CaptionBurnInError when the style violates the platform safe area
    or when a cue is malformed or shorter than one centisecond.
    """
    style = _check_style(style)
    w = _check_int(width, "width", 1)
    h = _check_int(height, "height", 1)
    report = validate_caption_safe_area(style, w, h)
    if not report["ok"]:
        raise CaptionBurnInError(
            "caption style violates safe area: " + "; ".join(report["violations"])
        )
    checked = _check_cues(cues)
    primary = _ass_color(_parse_color(style.primary_color, "primary_color"))
    style_line = ",".join(
        [
            "Default",
            style.font_name,
            str(style.font_size),
            primary,
            primary,
            _ass_color(_parse_color(style.outline_color, "outline_color")),
            _ass_color(_parse_color(style.back_color, "back_color")),
            "-1" if style.bold else "0",
            "-1" if style.italic else "0",
            "0",
            "0",
            "100",
            "100",
            "0",
            "0",
            "3" if style.box else "1",
            _fmt_num(style.outline),
            _fmt_num(style.shadow),
            str(_alignment(style)),
            str(style.margin_l),
            str(style.margin_r),
            str(style.margin_v if style.position != "middle" else 0),
            "1",
        ]
    )
    events: list[str] = []
    for index, cue in enumerate(checked, start=1):
        start_tc, end_tc = _ass_time(cue.start), _ass_time(cue.end)
        if start_tc == end_tc:
            raise CaptionBurnInError(f"cue {index} is shorter than one centisecond")
        events.append(
            f"Dialogue: 0,{start_tc},{end_tc},Default,,0,0,0,,{_escape_ass_text(cue.text)}"
        )
    lines = [
        "[Script Info]",
        "Title: caption_burnin",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        f"PlayResX: {w}",
        f"PlayResY: {h}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: {style_line}",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
    ]
    return "\n".join(lines) + "\n"


def _escape_filter_option(value: str) -> str:
    level1 = "".join("\\" + ch if ch in "\\':" else ch for ch in value)
    return "".join("\\" + ch if ch in "\\'[],;" else ch for ch in level1)


# --------------------------------------------------------------------------- subprocess helpers


class _DeadlineWatchdog:
    """Kill child processes if the guarded work exceeds timeout_s (deadline watchdog)."""

    def __init__(self, procs: Sequence[subprocess.Popen[bytes]], timeout_s: float) -> None:
        self.procs = list(procs)
        self.timeout_s = float(timeout_s)
        self._expired = threading.Event()
        self._timer = threading.Timer(self.timeout_s, self._expire)
        self._timer.daemon = True

    def _expire(self) -> None:
        self._expired.set()
        for proc in self.procs:
            try:
                proc.kill()
            except OSError:
                pass

    def start(self) -> _DeadlineWatchdog:
        self._timer.start()
        return self

    def cancel(self) -> None:
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self._expired.is_set()


def _wait_with_timeout(proc: subprocess.Popen[bytes], timeout_s: float) -> int:
    try:
        return proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout_s)
        raise


def _run(cmd: list[str], timeout_s: float) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            pin_ffmpeg_args(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CaptionBurnInError(f"command timed out after {timeout_s:g}s: {cmd[0]}") from exc
    except OSError as exc:
        raise CaptionBurnInError(f"could not run {cmd[0]}: {exc}") from exc


def _require_tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise CaptionBurnInError(f"{name} is not installed or not on PATH")
    return found


def ffmpeg_has_ass_filter(timeout_s: float = _PROBE_TIMEOUT_S) -> bool:
    """Return True when the installed FFmpeg lists the libass 'ass' filter."""
    timeout = _check_timeout(timeout_s)
    _require_tool("ffmpeg")
    proc = _run(["ffmpeg", "-hide_banner", "-filters"], timeout)
    if proc.returncode != 0:
        raise CaptionBurnInError("ffmpeg -filters failed")
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "ass":
            return True
    return False


def _parse_rate(value: object) -> float:
    if not isinstance(value, str) or "/" not in value:
        return 0.0
    num, _, den = value.partition("/")
    try:
        n, d = float(num), float(den)
    except ValueError:
        return 0.0
    return n / d if d > 0 and n > 0 else 0.0


@dataclass(frozen=True)
class _MediaInfo:
    width: int
    height: int
    fps: float
    has_audio: bool


def _probe(path: Path, timeout_s: float) -> _MediaInfo:
    _require_tool("ffprobe")
    proc = _run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)], timeout_s)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()[-200:]
        raise CaptionBurnInError(f"ffprobe could not read {path.name}: {detail}")
    try:
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise CaptionBurnInError(f"ffprobe returned invalid JSON for {path.name}") from exc
    streams = data.get("streams", []) if isinstance(data, dict) else []
    video = [
        s
        for s in streams
        if isinstance(s, dict)
        and s.get("codec_type") == "video"
        and not (isinstance(s.get("disposition"), dict) and s["disposition"].get("attached_pic"))
    ]
    if not video:
        raise CaptionBurnInError(f"no video stream found in {path.name}")
    stream = video[0]
    try:
        width, height = int(stream.get("width", 0)), int(stream.get("height", 0))
    except (TypeError, ValueError) as exc:
        raise CaptionBurnInError(f"invalid video size in {path.name}") from exc
    rotation = 0
    for side in stream.get("side_data_list", []) or []:
        if isinstance(side, dict) and "rotation" in side:
            try:
                rotation = int(round(float(side["rotation"])))
            except (TypeError, ValueError):
                rotation = 0
    if abs(rotation) % 180 == 90:
        width, height = height, width
    if width < 1 or height < 1:
        raise CaptionBurnInError(f"invalid video size in {path.name}")
    fps = _parse_rate(stream.get("avg_frame_rate")) or _parse_rate(stream.get("r_frame_rate"))
    if fps <= 0:
        raise CaptionBurnInError(f"could not determine frame rate of {path.name}")
    has_audio = any(isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams)
    return _MediaInfo(width, height, fps, has_audio)


# --------------------------------------------------------------------------- paths


def _check_path(value: object, name: str) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise CaptionBurnInError(f"{name} must be a path")
    raw = os.fspath(value)
    if isinstance(raw, bytes):
        raise CaptionBurnInError(f"{name} must be a text path")
    if not raw.strip():
        raise CaptionBurnInError(f"{name} must not be empty")
    if "\x00" in raw:
        raise CaptionBurnInError(f"{name} must not contain NUL")
    return Path(raw)


_CONTAINERS = {".mp4": "mp4", ".m4v": "mp4", ".mov": "mov", ".mkv": "matroska"}


def _container_for(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix and suffix not in _CONTAINERS:
        raise CaptionBurnInError("dst must end in .mp4, .m4v, .mov or .mkv")
    return _CONTAINERS.get(suffix, "mp4")


# --------------------------------------------------------------------------- engines


def _burn_with_ass(
    src: Path,
    ass_path: Path,
    tmp_dst: Path,
    style: CaptionStyle,
    info: _MediaInfo,
    container: str,
    timeout_s: float,
) -> None:
    spec = f"ass=filename={_escape_filter_option(str(ass_path))}"
    if style.font_path is not None:
        spec += f":fontsdir={_escape_filter_option(str(Path(style.font_path).resolve().parent))}"
    cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-y", "-i", str(src), "-map", "0:v:0"]
    if info.has_audio:
        cmd += ["-map", "0:a?", "-c:a", "copy"]
    else:
        cmd += ["-an"]
    cmd += [
        "-vf", spec,
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-threads", "1", "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
        "-map_metadata", "-1",
        "-f", container,
        str(tmp_dst),
    ]
    proc = _run(cmd, timeout_s)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()[-400:]
        raise CaptionBurnInError(f"ffmpeg ass burn-in failed: {detail}")


def _load_font(style: CaptionStyle) -> Any:
    from PIL import ImageFont

    if style.font_path is not None:
        try:
            return ImageFont.truetype(style.font_path, style.font_size)
        except OSError as exc:
            raise CaptionBurnInError(f"could not load font_path: {exc}") from exc
    for candidate in _FONT_CANDIDATES[(style.bold, style.italic)]:
        if os.path.isfile(candidate):
            return ImageFont.truetype(candidate, style.font_size)
    try:
        return ImageFont.load_default(size=style.font_size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_lines(text: str, font: Any, max_width: float) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = words[0]
        for word in words[1:]:
            trial = f"{current} {word}"
            if font.getlength(trial) <= max_width:
                current = trial
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


def _draw_caption(frame: Any, text: str, style: CaptionStyle, font: Any) -> None:
    from PIL import Image, ImageDraw

    width, height = frame.size
    max_width = float(width - style.margin_l - style.margin_r)
    lines = _wrap_lines(text, font, max_width)
    line_h = _line_height(style)
    block_h = len(lines) * line_h
    if style.position == "bottom":
        top = height - style.margin_v - block_h
    elif style.position == "top":
        top = float(style.margin_v)
    else:
        top = (height - block_h) / 2.0
    overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    fill = _parse_color(style.primary_color, "primary_color")
    stroke = _parse_color(style.outline_color, "outline_color")
    back = _parse_color(style.back_color, "back_color")
    stroke_w = int(round(style.outline))
    shadow = int(round(style.shadow))
    boxes = []
    for i, line in enumerate(lines):
        line_w = font.getlength(line) if line else 0.0
        x = style.margin_l + (max_width - line_w) / 2.0
        y = top + i * line_h + (line_h - style.font_size) / 2.0
        boxes.append((x, y, line_w, line))
    if style.box:
        pad = style.outline + 2
        for x, y, line_w, line in boxes:
            if line:
                draw.rectangle(
                    [x - pad, y - pad / 2.0, x + line_w + pad, y + style.font_size + pad],
                    fill=back,
                )
    for x, y, _line_w, line in boxes:
        if not line:
            continue
        if shadow > 0 and not style.box:
            draw.text(
                (x + shadow, y + shadow), line, font=font, fill=back,
                stroke_width=stroke_w, stroke_fill=back,
            )
        draw.text((x, y), line, font=font, fill=fill, stroke_width=stroke_w, stroke_fill=stroke)
    frame.paste(Image.alpha_composite(frame.convert("RGBA"), overlay).convert("RGB"))


def _active_text(cues: Sequence[_Cue], t: float) -> str | None:
    active = [cue.text for cue in cues if cue.start <= t + _EPS_S < cue.end]
    return "\n".join(active) if active else None


def _read_exact(stream: Any, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _burn_with_pil(
    src: Path,
    tmp_dst: Path,
    style: CaptionStyle,
    cues: Sequence[_Cue],
    info: _MediaInfo,
    container: str,
    timeout_s: float,
) -> None:
    from PIL import Image

    font = _load_font(style)
    w, h = info.width, info.height
    frame_bytes = w * h * 3
    decode_cmd = [
        "ffmpeg", "-hide_banner", "-v", "error", "-nostdin",
        "-i", str(src), "-map", "0:v:0", "-an", "-sn", "-dn",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    encode_cmd = [
        "ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", f"{info.fps:.6f}",
        "-i", "-", "-i", str(src), "-map", "0:v:0",
    ]
    if info.has_audio:
        encode_cmd += ["-map", "1:a?", "-c:a", "copy"]
    else:
        encode_cmd += ["-an"]
    encode_cmd += [
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-threads", "1", "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
        "-map_metadata", "-1", "-shortest",
        "-f", container,
        str(tmp_dst),
    ]
    failure: str | None = None
    index = 0
    with tempfile.TemporaryFile() as dec_err, tempfile.TemporaryFile() as enc_err:
        decoder = subprocess.Popen(
            pin_ffmpeg_args(decode_cmd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=dec_err
        )
        try:
            encoder = subprocess.Popen(
                pin_ffmpeg_args(encode_cmd), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=enc_err
            )
        except OSError:
            decoder.kill()
            decoder.wait(timeout=timeout_s)
            raise
        watchdog = _DeadlineWatchdog([decoder, encoder], timeout_s).start()
        try:
            if decoder.stdout is None:
                raise CaptionBurnInError("ffmpeg decoder stdout pipe unavailable")
            if encoder.stdin is None:
                raise CaptionBurnInError("ffmpeg encoder stdin pipe unavailable")
            while True:
                buf = _read_exact(decoder.stdout, frame_bytes)
                if not buf:
                    break
                if len(buf) != frame_bytes:
                    failure = "truncated decoded frame"
                    break
                text = _active_text(cues, index / info.fps)
                if text is not None:
                    frame = Image.frombytes("RGB", (w, h), buf)
                    _draw_caption(frame, text, style, font)
                    buf = frame.tobytes()
                try:
                    encoder.stdin.write(buf)
                except BrokenPipeError:
                    failure = "encoder closed its input early"
                    break
                index += 1
        finally:
            watchdog.cancel()
            if decoder.stdout is not None:
                decoder.stdout.close()
            if encoder.stdin is not None:
                try:
                    encoder.stdin.close()
                except BrokenPipeError:
                    pass
            try:
                dec_rc = _wait_with_timeout(decoder, timeout_s)
                enc_rc = _wait_with_timeout(encoder, timeout_s)
            except subprocess.TimeoutExpired as exc:
                decoder.kill()
                encoder.kill()
                for proc in (decoder, encoder):
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                raise CaptionBurnInError(
                    f"caption burn-in timed out after {timeout_s:g}s"
                ) from exc
        if watchdog.expired:
            raise CaptionBurnInError(f"caption burn-in timed out after {timeout_s:g}s")
        dec_err.seek(0)
        enc_err.seek(0)
        dec_msg = dec_err.read().decode("utf-8", errors="replace").strip()[-300:]
        enc_msg = enc_err.read().decode("utf-8", errors="replace").strip()[-300:]
    if failure is not None:
        raise CaptionBurnInError(
            f"caption burn-in failed: {failure}: {dec_msg} {enc_msg}".strip()
        )
    if dec_rc != 0:
        raise CaptionBurnInError(f"ffmpeg decode failed: {dec_msg}")
    if enc_rc != 0:
        raise CaptionBurnInError(f"ffmpeg encode failed: {enc_msg}")
    if index == 0:
        raise CaptionBurnInError(f"no video frames decoded from {src.name}")


# --------------------------------------------------------------------------- public burn-in


def _select_engine(engine: object, timeout_s: float) -> str:
    if not isinstance(engine, str) or engine not in _ENGINES:
        raise CaptionBurnInError(f"engine must be one of {_ENGINES}")
    _require_tool("ffmpeg")
    has_ass = ffmpeg_has_ass_filter(min(timeout_s, _PROBE_TIMEOUT_S))
    if engine == "ass" and not has_ass:
        raise CaptionBurnInError("engine 'ass' requested but FFmpeg has no libass 'ass' filter")
    if engine == "auto":
        return "ass" if has_ass else "pil"
    return engine


def burn_in_captions(
    src: str | os.PathLike[str],
    srt_path: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    style: CaptionStyle,
    *,
    engine: str = "auto",
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    keep_ass: bool = False,
) -> BurnInResult:
    """Burn the SRT captions at srt_path into src with style and write dst.

    The style is validated against the platform safe area for the source frame
    size; a violation raises CaptionBurnInError before any encoding. engine is
    "auto" (libass when available, otherwise Pillow), "ass" or "pil". When
    keep_ass is true and the ass engine runs, the generated ASS file is kept
    beside dst as dst + ".ass" and reported in BurnInResult.ass_path.
    """
    style = _check_style(style)
    timeout = _check_timeout(timeout_s)
    _check_bool(keep_ass, "keep_ass")
    src_path = _check_path(src, "src")
    srt = _check_path(srt_path, "srt_path")
    dst_path = _check_path(dst, "dst")
    if not src_path.is_file():
        raise CaptionBurnInError(f"src does not exist: {src_path.name}")
    if not srt.is_file():
        raise CaptionBurnInError(f"srt_path does not exist: {srt.name}")
    if dst_path.is_dir():
        raise CaptionBurnInError(f"dst is a directory: {dst_path.name}")
    if dst_path.resolve() == src_path.resolve():
        raise CaptionBurnInError("dst must not be the same file as src")
    if not dst_path.parent.is_dir():
        raise CaptionBurnInError(f"dst directory does not exist: {dst_path.parent.name}")
    container = _container_for(dst_path)
    cues = parse_srt(srt.read_text(encoding="utf-8-sig"))
    info = _probe(src_path, min(timeout, _PROBE_TIMEOUT_S))
    report = validate_caption_safe_area(style, info.width, info.height)
    if not report["ok"]:
        raise CaptionBurnInError(
            "caption style violates safe area: " + "; ".join(report["violations"])
        )
    chosen = _select_engine(engine, timeout)
    ass_text = build_caption_ass(cues, style, info.width, info.height)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dst_path.stem}.", suffix=dst_path.suffix or ".mp4", dir=str(dst_path.parent)
    )
    os.close(fd)
    os.chmod(tmp_name, 0o644)
    tmp_dst = Path(tmp_name)
    ass_kept: str | None = None
    try:
        if chosen == "ass":
            with tempfile.TemporaryDirectory(prefix="caption_burnin_") as work:
                ass_path = Path(work) / "captions.ass"
                ass_path.write_text(ass_text, encoding="utf-8", newline="\n")
                _burn_with_ass(src_path, ass_path, tmp_dst, style, info, container, timeout)
                if keep_ass:
                    kept = dst_path.with_name(dst_path.name + ".ass")
                    kept.write_text(ass_text, encoding="utf-8", newline="\n")
                    ass_kept = str(kept)
        else:
            _burn_with_pil(src_path, tmp_dst, style, cues, info, container, timeout)
        if not tmp_dst.is_file() or tmp_dst.stat().st_size == 0:
            raise CaptionBurnInError("caption burn-in produced no output")
        os.replace(tmp_dst, dst_path)
    finally:
        if tmp_dst.exists():
            tmp_dst.unlink()
    return BurnInResult(
        output_path=str(dst_path),
        engine=chosen,
        width=info.width,
        height=info.height,
        cue_count=len(cues),
        fps=info.fps,
        has_audio=info.has_audio,
        ass_path=ass_kept,
    )
