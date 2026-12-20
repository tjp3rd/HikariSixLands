"""post/slate_overlay: deterministic FFmpeg dailies slate and safe-area overlay filters.

build_slate_overlay_filter(config) turns a SlateConfig into one FFmpeg video
filtergraph string (a comma-separated chain of drawbox and drawtext filters)
that burns review metadata onto a dailies clip:

- the shot ID (top-left),
- the take number (top-right),
- a running non-drop-frame 24 fps SMPTE timecode HH:MM:SS:FF (bottom-center),
- an action-safe guide box (outer, 90% of the frame by default),
- a title-safe guide box (inner, 80% of the frame by default).

Every element can be switched off. Positions use FFmpeg expressions (w, h, tw,
th, iw, ih), so the overlay adapts to any frame size. When every element is
disabled the builder returns the pass-through filter "null".

Escaping: text, font paths and colors are escaped for both FFmpeg filtergraph
levels, the same way post/subtitles.build_burnin_filter escapes its option
values. Level 1 (filter option value) escapes backslash, single quote and
colon. Level 2 (filtergraph description) escapes backslash, single quote,
'[', ']', comma and semicolon. Every drawtext also sets expansion=none, so
'%' sequences in user text are drawn literally. Shell quoting is left to the
caller: pass the returned string as one argv element. FFmpeg also trims
unescaped leading and trailing spaces from option values, so edge spaces in
drawn text are written as two backslashes plus the space.

The module is offline and deterministic: it builds strings only, never runs
FFmpeg, reads no clock, and imports no network client.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass

__all__ = [
    "ACTION_SAFE_RATIO",
    "SLATE_FPS",
    "TITLE_SAFE_RATIO",
    "SlateConfig",
    "SlateOverlayError",
    "build_safe_area_filters",
    "build_slate_overlay_filter",
    "escape_drawtext_value",
    "format_smpte_24fps",
    "smpte_24fps_to_frames",
]

SLATE_FPS = 24
ACTION_SAFE_RATIO = 0.90
TITLE_SAFE_RATIO = 0.80
PASS_THROUGH_FILTER = "null"

_MAX_TIMECODE_FRAMES = 100 * 3600 * SLATE_FPS - 1
_TIMECODE_RE = re.compile(r"([0-9]{2}):([0-9]{2}):([0-9]{2}):([0-9]{2})")
_LEVEL1_SPECIALS = "\\':"
_LEVEL2_SPECIALS = "\\'[],;"

_CORNERS = ("top_left", "top_right", "bottom_left", "bottom_right", "bottom_center")


class SlateOverlayError(ValueError):
    """Raised when a slate configuration or timecode is invalid."""


# --------------------------------------------------------------------------- validation


def _check_text(value: object, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise SlateOverlayError(f"{name}: expected a string, got {type(value).__name__}")
    if not allow_empty and not value.strip():
        raise SlateOverlayError(f"{name}: must be a non-empty string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise SlateOverlayError(f"{name}: must not contain control characters or line breaks")
    return value


def _check_int(value: object, name: str, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SlateOverlayError(f"{name}: expected an integer, got {value!r}")
    if value < minimum or (maximum is not None and value > maximum):
        bound = f">= {minimum}" if maximum is None else f"in [{minimum}, {maximum}]"
        raise SlateOverlayError(f"{name}: must be {bound}, got {value}")
    return value


def _check_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise SlateOverlayError(f"{name}: expected a boolean, got {value!r}")
    return value


def _check_ratio(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SlateOverlayError(f"{name}: expected a number, got {value!r}")
    ratio = float(value)
    if not math.isfinite(ratio) or not 0.0 < ratio <= 1.0:
        raise SlateOverlayError(f"{name}: must be in (0.0, 1.0], got {value!r}")
    return ratio


def _check_corner(value: object, name: str) -> str:
    if not isinstance(value, str) or value not in _CORNERS:
        raise SlateOverlayError(f"{name}: must be one of {', '.join(_CORNERS)}, got {value!r}")
    return value


def _check_fontfile(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, os.PathLike)):
        raise SlateOverlayError("fontfile: expected a path or None")
    raw = os.fspath(value)
    if isinstance(raw, bytes):
        raise SlateOverlayError("fontfile: must be a text path")
    return _check_text(raw, "fontfile")


# --------------------------------------------------------------------------- timecode


def format_smpte_24fps(frames: int) -> str:
    """Format a non-negative frame count as non-drop-frame 24 fps SMPTE HH:MM:SS:FF.

    Raises SlateOverlayError for non-integers, booleans, negative counts, and
    counts beyond 99:59:59:23.
    """
    count = _check_int(frames, "frames", 0, _MAX_TIMECODE_FRAMES)
    ff = count % SLATE_FPS
    total_s = count // SLATE_FPS
    hh = total_s // 3600
    mm = (total_s // 60) % 60
    ss = total_s % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def smpte_24fps_to_frames(timecode: str) -> int:
    """Parse a non-drop-frame 24 fps SMPTE timecode HH:MM:SS:FF into a frame count."""
    if not isinstance(timecode, str):
        raise SlateOverlayError(f"timecode: expected a string, got {type(timecode).__name__}")
    match = _TIMECODE_RE.fullmatch(timecode)
    if match is None:
        raise SlateOverlayError(f"timecode: must look like HH:MM:SS:FF, got {timecode!r}")
    hh, mm, ss, ff = (int(part) for part in match.groups())
    if mm > 59 or ss > 59:
        raise SlateOverlayError(f"timecode: minutes and seconds must be below 60, got {timecode!r}")
    if ff >= SLATE_FPS:
        raise SlateOverlayError(f"timecode: frames must be below {SLATE_FPS}, got {timecode!r}")
    return ((hh * 60 + mm) * 60 + ss) * SLATE_FPS + ff


# --------------------------------------------------------------------------- escaping


def _protect_edge_spaces(escaped: str) -> str:
    """Backslash-escape leading/trailing spaces, which FFmpeg trims from option values."""
    if not escaped:
        return escaped
    lead = len(escaped) - len(escaped.lstrip(" "))
    trail = len(escaped) - len(escaped.rstrip(" "))
    if lead == len(escaped):
        return "\\\\ " * len(escaped)
    return "\\\\ " * lead + escaped[lead : len(escaped) - trail] + "\\\\ " * trail


def escape_drawtext_value(value: str) -> str:
    """Escape one option value for use inside an FFmpeg filtergraph string.

    Applies level 1 (option value: backslash, quote, colon) and then level 2
    (filtergraph: backslash, quote, brackets, comma, semicolon). The result is
    not shell-quoted.
    """
    if not isinstance(value, str):
        raise SlateOverlayError(f"filter value: expected a string, got {type(value).__name__}")
    level1 = "".join("\\" + ch if ch in _LEVEL1_SPECIALS else ch for ch in value)
    return "".join("\\" + ch if ch in _LEVEL2_SPECIALS else ch for ch in level1)


def _num(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text if text and text != "-0" else "0"


# --------------------------------------------------------------------------- config


@dataclass(frozen=True)
class SlateConfig:
    """Dailies slate and overlay settings for one clip.

    shot_id: shot identifier shown top-left (required, non-empty).
    take: take number >= 1, shown top-right as TAKE NN (zero-padded to 2 digits).
    start_timecode: timecode of the clip's first frame, HH:MM:SS:FF at 24 fps.
    fontfile: optional font file path; None lets FFmpeg pick its default font.
    """

    shot_id: str
    take: int = 1
    start_timecode: str = "00:00:00:00"
    show_shot_id: bool = True
    show_take: bool = True
    show_timecode: bool = True
    show_action_safe: bool = True
    show_title_safe: bool = True
    running_timecode: bool = True
    timecode_prefix: str = "TC "
    shot_position: str = "top_left"
    take_position: str = "top_right"
    timecode_position: str = "bottom_center"
    fontfile: str | os.PathLike[str] | None = None
    font_size: int = 32
    font_color: str = "white"
    text_box: bool = True
    text_box_color: str = "black@0.6"
    text_box_border: int = 8
    margin: int = 36
    action_safe_ratio: float = ACTION_SAFE_RATIO
    title_safe_ratio: float = TITLE_SAFE_RATIO
    action_safe_color: str = "white@0.7"
    title_safe_color: str = "yellow@0.7"
    guide_thickness: int = 2

    def __post_init__(self) -> None:
        _check_text(self.shot_id, "shot_id")
        _check_int(self.take, "take", 1)
        smpte_24fps_to_frames(self.start_timecode)
        for name in (
            "show_shot_id",
            "show_take",
            "show_timecode",
            "show_action_safe",
            "show_title_safe",
            "running_timecode",
            "text_box",
        ):
            _check_bool(getattr(self, name), name)
        _check_text(self.timecode_prefix, "timecode_prefix", allow_empty=True)
        _check_corner(self.shot_position, "shot_position")
        _check_corner(self.take_position, "take_position")
        _check_corner(self.timecode_position, "timecode_position")
        object.__setattr__(self, "fontfile", _check_fontfile(self.fontfile))
        _check_int(self.font_size, "font_size", 1)
        _check_text(self.font_color, "font_color")
        _check_text(self.text_box_color, "text_box_color")
        _check_int(self.text_box_border, "text_box_border", 0)
        _check_int(self.margin, "margin", 0)
        action = _check_ratio(self.action_safe_ratio, "action_safe_ratio")
        title = _check_ratio(self.title_safe_ratio, "title_safe_ratio")
        if title > action:
            raise SlateOverlayError(
                f"title_safe_ratio ({title}) must not exceed action_safe_ratio ({action})"
            )
        _check_text(self.action_safe_color, "action_safe_color")
        _check_text(self.title_safe_color, "title_safe_color")
        _check_int(self.guide_thickness, "guide_thickness", 1)


# --------------------------------------------------------------------------- builders


def _guide_box(ratio: float, color: str, thickness: int) -> str:
    inset = (1.0 - ratio) / 2.0
    return (
        f"drawbox=x=iw*{_num(inset)}:y=ih*{_num(inset)}"
        f":w=iw*{_num(ratio)}:h=ih*{_num(ratio)}"
        f":color={escape_drawtext_value(color)}:t={thickness}"
    )


def build_safe_area_filters(
    *,
    action_safe: bool = True,
    title_safe: bool = True,
    action_safe_ratio: float = ACTION_SAFE_RATIO,
    title_safe_ratio: float = TITLE_SAFE_RATIO,
    action_safe_color: str = "white@0.7",
    title_safe_color: str = "yellow@0.7",
    thickness: int = 2,
) -> tuple[str, ...]:
    """Return drawbox filters for the action-safe (outer) and title-safe (inner) guides."""
    _check_bool(action_safe, "action_safe")
    _check_bool(title_safe, "title_safe")
    action = _check_ratio(action_safe_ratio, "action_safe_ratio")
    title = _check_ratio(title_safe_ratio, "title_safe_ratio")
    if title > action:
        raise SlateOverlayError(
            f"title_safe_ratio ({title}) must not exceed action_safe_ratio ({action})"
        )
    _check_text(action_safe_color, "action_safe_color")
    _check_text(title_safe_color, "title_safe_color")
    _check_int(thickness, "thickness", 1)
    out: list[str] = []
    if action_safe:
        out.append(_guide_box(action, action_safe_color, thickness))
    if title_safe:
        out.append(_guide_box(title, title_safe_color, thickness))
    return tuple(out)


def _position(corner: str, margin: int) -> str:
    left = str(margin)
    right = f"w-tw-{margin}"
    top = str(margin)
    bottom = f"h-th-{margin}"
    if corner == "top_left":
        return f"x={left}:y={top}"
    if corner == "top_right":
        return f"x={right}:y={top}"
    if corner == "bottom_left":
        return f"x={left}:y={bottom}"
    if corner == "bottom_right":
        return f"x={right}:y={bottom}"
    return f"x=(w-tw)/2:y={bottom}"


def _drawtext(config: SlateConfig, corner: str, text: str | None, timecode: str | None) -> str:
    parts = ["drawtext"]
    if config.fontfile is not None:
        parts.append(f"fontfile={escape_drawtext_value(str(config.fontfile))}")
    parts.append("expansion=none")
    if timecode is not None:
        # timecode must precede text: otherwise FFmpeg drops a trailing space in text.
        parts.append(f"timecode={escape_drawtext_value(timecode)}")
        parts.append(f"rate={SLATE_FPS}")
    if text is not None:
        parts.append(f"text={_protect_edge_spaces(escape_drawtext_value(text))}")
    parts.append(_position(corner, config.margin))
    parts.append(f"fontsize={config.font_size}")
    parts.append(f"fontcolor={escape_drawtext_value(config.font_color)}")
    if config.text_box:
        parts.append("box=1")
        parts.append(f"boxcolor={escape_drawtext_value(config.text_box_color)}")
        parts.append(f"boxborderw={config.text_box_border}")
    return parts[0] + "=" + ":".join(parts[1:])


def build_slate_overlay_filter(config: SlateConfig) -> str:
    """Return the FFmpeg filtergraph string that draws the dailies slate for config.

    Order: action-safe box, title-safe box, shot ID, take, timecode. Returns
    "null" when every element is disabled. A mapping with SlateConfig field
    names is also accepted.
    """
    if isinstance(config, dict):
        try:
            config = SlateConfig(**config)
        except TypeError as exc:
            raise SlateOverlayError(f"config: {exc}") from exc
    if not isinstance(config, SlateConfig):
        raise SlateOverlayError(f"config: expected a SlateConfig, got {type(config).__name__}")

    filters: list[str] = list(
        build_safe_area_filters(
            action_safe=config.show_action_safe,
            title_safe=config.show_title_safe,
            action_safe_ratio=config.action_safe_ratio,
            title_safe_ratio=config.title_safe_ratio,
            action_safe_color=config.action_safe_color,
            title_safe_color=config.title_safe_color,
            thickness=config.guide_thickness,
        )
    )
    if config.show_shot_id:
        filters.append(_drawtext(config, config.shot_position, f"SHOT {config.shot_id}", None))
    if config.show_take:
        filters.append(_drawtext(config, config.take_position, f"TAKE {config.take:02d}", None))
    if config.show_timecode:
        prefix: str | None = config.timecode_prefix if config.timecode_prefix else None
        if config.running_timecode:
            filters.append(_drawtext(config, config.timecode_position, prefix, config.start_timecode))
        else:
            static = f"{config.timecode_prefix}{format_smpte_24fps(smpte_24fps_to_frames(config.start_timecode))}"
            filters.append(_drawtext(config, config.timecode_position, static, None))
    if not filters:
        return PASS_THROUGH_FILTER
    return ",".join(filters)

