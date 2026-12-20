"""qa/subtitle_qa: deterministic subtitle readability QA auditor (SRT / WebVTT / cues).

Pure standard library, offline, $0. No file I/O and no network access.

audit_subtitles() accepts raw SubRip (SRT) or WebVTT text, or a sequence of cue
dicts / objects / (start, end, text) tuples, and reports readability and timing
problems:

  - cps_too_high          reading speed above max_cps characters per second (warn)
  - line_too_long         a line longer than max_line_length characters (warn)
  - too_many_lines        more than max_lines text lines in one cue (warn)
  - duration_too_short    cue shorter than min_duration_ms (warn)
  - duration_too_long     cue longer than max_duration_ms (warn)
  - gap_too_short         gap to the previous cue smaller than min_gap_ms (warn)
  - cue_overlap           cue starts before the previous timed cue ends (error)
  - empty_cue             cue has no visible text (error)
  - invalid_timestamp     malformed, negative, or end-before/equal-start timing (error)
  - out_of_order          cue starts before the cue listed before it (warn)

Character counts use visible text: markup tags (<i>, <c.red>, <v Name>, ASS
override blocks like {\\an8}) are removed and HTML entities are decoded.
Reading speed counts every visible character except line breaks.

Severity: "error" issues make SubtitleQaReport.passed False; "warn" issues are
counted but do not fail the report. Issues are ordered by cue index and then by
a fixed code order, so identical input always yields identical reports and JSON.
Cue indices are 1-based positions of cues in the input.
"""

from __future__ import annotations

import html
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "SubtitleQaError",
    "SubtitleQaIssue",
    "SubtitleQaReport",
    "audit_subtitles",
]

SEVERITY_ERROR = "error"
SEVERITY_WARN = "warn"

CODE_INVALID_TIMESTAMP = "invalid_timestamp"
CODE_EMPTY_CUE = "empty_cue"
CODE_CUE_OVERLAP = "cue_overlap"
CODE_OUT_OF_ORDER = "out_of_order"
CODE_GAP_TOO_SHORT = "gap_too_short"
CODE_DURATION_TOO_SHORT = "duration_too_short"
CODE_DURATION_TOO_LONG = "duration_too_long"
CODE_TOO_MANY_LINES = "too_many_lines"
CODE_LINE_TOO_LONG = "line_too_long"
CODE_CPS_TOO_HIGH = "cps_too_high"

_CODE_ORDER: tuple[str, ...] = (
    CODE_INVALID_TIMESTAMP,
    CODE_EMPTY_CUE,
    CODE_OUT_OF_ORDER,
    CODE_CUE_OVERLAP,
    CODE_GAP_TOO_SHORT,
    CODE_DURATION_TOO_SHORT,
    CODE_DURATION_TOO_LONG,
    CODE_TOO_MANY_LINES,
    CODE_LINE_TOO_LONG,
    CODE_CPS_TOO_HIGH,
)
_CODE_RANK = {code: rank for rank, code in enumerate(_CODE_ORDER)}

_EPS_MS = 1e-6
_CPS_DECIMALS = 3

_TAG_RE = re.compile(r"</?[A-Za-z][^<>]*>|<\d{1,3}:\d{2}:\d{2}\.\d{3}>")
_ASS_OVERRIDE_RE = re.compile(r"\{\\[^{}]*\}")

# HH:MM:SS,mmm / HH:MM:SS.mmm (SRT), and optional-hour MM:SS.mmm (WebVTT).
_TS_RE = re.compile(
    r"^(?:(\d{1,4}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?$"
)
_ARROW = "-->"


class SubtitleQaError(ValueError):
    """Raised when audit arguments or the input container are unusable."""


@dataclass(frozen=True)
class SubtitleQaIssue:
    """One subtitle QA finding for one cue."""

    cue_index: int
    code: str
    severity: str
    message: str
    actual_value: Any = None
    limit_value: Any = None

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "cue_index": self.cue_index,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "actual_value": self.actual_value,
            "limit_value": self.limit_value,
        }


@dataclass(frozen=True)
class SubtitleQaReport:
    """Result of audit_subtitles. `passed` is False when any error issue exists."""

    passed: bool
    cue_count: int
    error_count: int
    warning_count: int
    max_cps: float
    max_line_length: int
    max_line_count: int
    issues: tuple[SubtitleQaIssue, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary with fixed key order."""
        return {
            "passed": self.passed,
            "cue_count": self.cue_count,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "max_cps": self.max_cps,
            "max_line_length": self.max_line_length,
            "max_line_count": self.max_line_count,
            "issues": [issue.to_dict() for issue in self.issues],
        }

    def to_json(self) -> str:
        """Return the report as deterministic JSON text (fixed key order)."""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"


@dataclass
class _Cue:
    index: int
    start_ms: float | None
    end_ms: float | None
    lines: list[str]
    timing_problem: str | None = None


# --------------------------------------------------------------------------- validation
def _is_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _check_limit_number(value: object, name: str, *, allow_zero: bool) -> float:
    if not _is_number(value):
        raise SubtitleQaError(f"{name} must be a finite number")
    number = float(value)
    if number < 0 or (number == 0 and not allow_zero):
        raise SubtitleQaError(f"{name} must be {'non-negative' if allow_zero else 'positive'}")
    return number


def _check_limit_int(value: object, name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SubtitleQaError(f"{name} must be an integer")
    if value < minimum:
        raise SubtitleQaError(f"{name} must be >= {minimum}")
    return value


# --------------------------------------------------------------------------- text helpers
def _visible_text(text: str) -> str:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _ASS_OVERRIDE_RE.sub("", cleaned)
    cleaned = _TAG_RE.sub("", cleaned)
    return html.unescape(cleaned)


def _text_lines(text: str) -> list[str]:
    visible = _visible_text(text)
    return [line.rstrip() for line in visible.split("\n")]


def _has_visible_text(lines: Sequence[str]) -> bool:
    return any(line.strip() for line in lines)


def _content_lines(lines: Sequence[str]) -> list[str]:
    """Lines counted for layout: drop leading/trailing blank lines only."""
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return list(lines[start:end])


def _parse_timestamp_ms(token: str) -> float | None:
    match = _TS_RE.match(token.strip())
    if not match:
        return None
    hours_s, minutes_s, seconds_s, frac_s = match.groups()
    minutes = int(minutes_s)
    seconds = int(seconds_s)
    if seconds > 59:
        return None
    if hours_s is not None and minutes > 59:
        return None
    hours = int(hours_s) if hours_s is not None else 0
    frac_ms = int(frac_s.ljust(3, "0")) if frac_s else 0
    return float(((hours * 60 + minutes) * 60 + seconds) * 1000 + frac_ms)


def _parse_timing_line(line: str) -> tuple[float | None, float | None, str | None]:
    left, _, right = line.partition(_ARROW)
    right_tokens = right.strip().split()
    if not left.strip() or not right_tokens:
        return None, None, "timing line is incomplete"
    start = _parse_timestamp_ms(left)
    end = _parse_timestamp_ms(right_tokens[0])
    if start is None or end is None:
        return None, None, f"malformed timestamp in {line.strip()!r}"
    return start, end, None


# --------------------------------------------------------------------------- parsers
def _normalize_document(text: str) -> str:
    return text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def _is_webvtt(text: str) -> bool:
    first = text.lstrip().split("\n", 1)[0].strip()
    return first == "WEBVTT" or first.startswith("WEBVTT ") or first.startswith("WEBVTT\t")


def _split_blocks(text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in text.split("\n"):
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _parse_text_cues(text: str) -> list[_Cue]:
    body = _normalize_document(text)
    webvtt = _is_webvtt(body)
    blocks = _split_blocks(body)
    cues: list[_Cue] = []
    for block_no, block in enumerate(blocks):
        head = block[0].strip()
        if webvtt and block_no == 0 and _is_webvtt(head):
            continue
        if webvtt and (
            head == "NOTE"
            or head.startswith("NOTE ")
            or head.startswith("NOTE\t")
            or head == "STYLE"
            or head == "REGION"
        ):
            continue
        time_idx = next((i for i, line in enumerate(block[:2]) if _ARROW in line), None)
        index = len(cues) + 1
        if time_idx is None:
            cues.append(
                _Cue(index, None, None, _text_lines("\n".join(block)), "missing '-->' timing line")
            )
            continue
        start, end, problem = _parse_timing_line(block[time_idx])
        payload = "\n".join(block[time_idx + 1 :])
        cues.append(_Cue(index, start, end, _text_lines(payload), problem))
    return cues


_START_KEYS = (
    ("start_ms", 1.0),
    ("start_sec", 1000.0),
    ("start_s", 1000.0),
    ("start", 1000.0),
)


class _AttrGetter:
    """Adapt attribute access on a cue object to a mapping-style .get call."""

    def __init__(self, obj: object) -> None:
        self._obj = obj

    def __call__(self, key: str, default: object = None) -> object:
        return getattr(self._obj, key, default)


_END_KEYS = (
    ("end_ms", 1.0),
    ("end_sec", 1000.0),
    ("end_s", 1000.0),
    ("end", 1000.0),
)


def _pick_time(get: Any, keys: Sequence[tuple[str, float]]) -> tuple[bool, object, float]:
    for key, scale in keys:
        value = get(key, None)
        if value is not None:
            return True, value, scale
    return False, None, 1000.0


def _time_to_ms(value: object, scale: float) -> tuple[float | None, str | None]:
    if isinstance(value, str):
        parsed = _parse_timestamp_ms(value)
        if parsed is None:
            return None, f"malformed timestamp {value!r}"
        return parsed, None
    if not _is_number(value):
        return None, "timestamp must be a finite number or timestamp string"
    return float(value) * scale, None


def _cue_from_item(item: object, index: int) -> _Cue:
    start: object = None
    end: object = None
    text: object = None
    start_scale = 1000.0
    end_scale = 1000.0
    have_start = have_end = False
    if isinstance(item, Mapping):
        have_start, start, start_scale = _pick_time(item.get, _START_KEYS)
        have_end, end, end_scale = _pick_time(item.get, _END_KEYS)
        text = item.get("text", item.get("lines"))
    elif isinstance(item, (str, bytes)):
        raise SubtitleQaError(f"cue {index}: a cue cannot be a bare string")
    elif isinstance(item, Sequence):
        if len(item) != 3:
            raise SubtitleQaError(f"cue {index}: expected (start, end, text)")
        start, end, text = item
        have_start = start is not None
        have_end = end is not None
    else:
        getter = _AttrGetter(item)
        have_start, start, start_scale = _pick_time(getter, _START_KEYS)
        have_end, end, end_scale = _pick_time(getter, _END_KEYS)
        text = getattr(item, "text", None)
        if text is None:
            text = getattr(item, "lines", None)
    if isinstance(text, Sequence) and not isinstance(text, (str, bytes)):
        if not all(isinstance(part, str) for part in text):
            raise SubtitleQaError(f"cue {index}: 'lines' must be a sequence of strings")
        text = "\n".join(text)
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise SubtitleQaError(f"cue {index}: 'text' must be a string")
    lines = _text_lines(text)
    if not have_start or not have_end:
        return _Cue(index, None, None, lines, "missing start or end time")
    start_ms, start_problem = _time_to_ms(start, start_scale)
    end_ms, end_problem = _time_to_ms(end, end_scale)
    return _Cue(index, start_ms, end_ms, lines, start_problem or end_problem)


def _coerce_cues(source: object) -> list[_Cue]:
    if isinstance(source, str):
        return _parse_text_cues(source)
    if isinstance(source, Mapping):
        if "cues" in source:
            source = source["cues"]
        else:
            source = [source]
    if isinstance(source, (bytes, bytearray)) or not isinstance(source, Iterable):
        raise SubtitleQaError("subtitles must be SRT/WebVTT text or a sequence of cues")
    return [_cue_from_item(item, i) for i, item in enumerate(source, start=1)]


# --------------------------------------------------------------------------- audit
def _round_cps(value: float) -> float:
    return round(value, _CPS_DECIMALS)


def _fmt_ms(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 3)


def audit_subtitles(
    srt_or_vtt_text_or_cues: Any,
    *,
    max_cps: float = 20.0,
    max_line_length: int = 42,
    max_lines: int = 2,
    min_duration_ms: float = 500,
    max_duration_ms: float = 7000,
    min_gap_ms: float = 0,
) -> SubtitleQaReport:
    """Audit subtitles for readability and timing problems.

    `srt_or_vtt_text_or_cues` is SRT or WebVTT text, a sequence of cue mappings
    or objects (keys/attributes: start_ms|start_sec|start_s|start and
    end_ms|end_sec|end_s|end, plus text or lines), (start, end, text) tuples in
    seconds, or a mapping with a "cues" list. Limits must be finite and sane.
    """
    cps_limit = _check_limit_number(max_cps, "max_cps", allow_zero=False)
    line_len_limit = _check_limit_int(max_line_length, "max_line_length", minimum=1)
    lines_limit = _check_limit_int(max_lines, "max_lines", minimum=1)
    min_dur = _check_limit_number(min_duration_ms, "min_duration_ms", allow_zero=True)
    max_dur = _check_limit_number(max_duration_ms, "max_duration_ms", allow_zero=False)
    gap_limit = _check_limit_number(min_gap_ms, "min_gap_ms", allow_zero=True)
    if min_dur > max_dur:
        raise SubtitleQaError("min_duration_ms must not exceed max_duration_ms")

    cues = _coerce_cues(srt_or_vtt_text_or_cues)
    issues: list[SubtitleQaIssue] = []
    observed_max_cps = 0.0
    observed_max_line_length = 0
    observed_max_line_count = 0

    def add(cue: _Cue, code: str, severity: str, message: str, actual: Any, limit: Any) -> None:
        issues.append(SubtitleQaIssue(cue.index, code, severity, message, actual, limit))

    valid_timing: dict[int, tuple[float, float]] = {}
    for cue in cues:
        content = _content_lines(cue.lines)
        if not _has_visible_text(cue.lines):
            add(cue, CODE_EMPTY_CUE, SEVERITY_ERROR, f"cue {cue.index} has no visible text", 0, 1)
        line_count = len(content)
        observed_max_line_count = max(observed_max_line_count, line_count)
        if line_count > lines_limit:
            add(
                cue,
                CODE_TOO_MANY_LINES,
                SEVERITY_WARN,
                f"cue {cue.index} has {line_count} lines (limit {lines_limit})",
                line_count,
                lines_limit,
            )
        for line_no, line in enumerate(content, start=1):
            length = len(line.strip())
            observed_max_line_length = max(observed_max_line_length, length)
            if length > line_len_limit:
                add(
                    cue,
                    CODE_LINE_TOO_LONG,
                    SEVERITY_WARN,
                    f"cue {cue.index} line {line_no} has {length} characters "
                    f"(limit {line_len_limit})",
                    length,
                    line_len_limit,
                )

        problem = cue.timing_problem
        start, end = cue.start_ms, cue.end_ms
        if problem is None and (start is None or end is None):
            problem = "missing start or end time"
        if problem is None and start is not None and end is not None:
            if start < 0 or end < 0:
                problem = "negative timestamp"
            elif end <= start:
                problem = "end time is not after start time"
        if problem is not None or start is None or end is None:
            add(
                cue,
                CODE_INVALID_TIMESTAMP,
                SEVERITY_ERROR,
                f"cue {cue.index}: {problem}",
                None,
                None,
            )
            continue

        valid_timing[cue.index] = (start, end)
        duration = end - start
        if duration < min_dur - _EPS_MS:
            add(
                cue,
                CODE_DURATION_TOO_SHORT,
                SEVERITY_WARN,
                f"cue {cue.index} lasts {_fmt_ms(duration)} ms (minimum {_fmt_ms(min_dur)} ms)",
                _fmt_ms(duration),
                _fmt_ms(min_dur),
            )
        if duration > max_dur + _EPS_MS:
            add(
                cue,
                CODE_DURATION_TOO_LONG,
                SEVERITY_WARN,
                f"cue {cue.index} lasts {_fmt_ms(duration)} ms (maximum {_fmt_ms(max_dur)} ms)",
                _fmt_ms(duration),
                _fmt_ms(max_dur),
            )
        chars = sum(len(line.strip()) for line in content) + max(0, line_count - 1)
        cps = chars / (duration / 1000.0)
        observed_max_cps = max(observed_max_cps, cps)
        if cps > cps_limit + 1e-9:
            add(
                cue,
                CODE_CPS_TOO_HIGH,
                SEVERITY_WARN,
                f"cue {cue.index} reads at {_round_cps(cps)} characters per second "
                f"(limit {_round_cps(cps_limit)})",
                _round_cps(cps),
                _round_cps(cps_limit),
            )

    previous: _Cue | None = None
    for cue in cues:
        if cue.index not in valid_timing:
            continue
        if previous is not None:
            prev_start, prev_end = valid_timing[previous.index]
            start, _end = valid_timing[cue.index]
            if start < prev_start - _EPS_MS:
                add(
                    cue,
                    CODE_OUT_OF_ORDER,
                    SEVERITY_WARN,
                    f"cue {cue.index} starts before cue {previous.index}",
                    _fmt_ms(start),
                    _fmt_ms(prev_start),
                )
            gap = start - prev_end
            if gap < -_EPS_MS:
                add(
                    cue,
                    CODE_CUE_OVERLAP,
                    SEVERITY_ERROR,
                    f"cue {cue.index} overlaps cue {previous.index} by {_fmt_ms(-gap)} ms",
                    _fmt_ms(-gap),
                    0,
                )
            elif gap_limit > 0 and gap < gap_limit - _EPS_MS:
                add(
                    cue,
                    CODE_GAP_TOO_SHORT,
                    SEVERITY_WARN,
                    f"gap between cue {previous.index} and cue {cue.index} is "
                    f"{_fmt_ms(gap)} ms (minimum {_fmt_ms(gap_limit)} ms)",
                    _fmt_ms(gap),
                    _fmt_ms(gap_limit),
                )
        previous = cue

    issues.sort(key=lambda i: (i.cue_index, _CODE_RANK.get(i.code, len(_CODE_ORDER))))
    error_count = sum(1 for i in issues if i.severity == SEVERITY_ERROR)
    warning_count = sum(1 for i in issues if i.severity == SEVERITY_WARN)
    return SubtitleQaReport(
        passed=error_count == 0,
        cue_count=len(cues),
        error_count=error_count,
        warning_count=warning_count,
        max_cps=_round_cps(observed_max_cps),
        max_line_length=observed_max_line_length,
        max_line_count=observed_max_line_count,
        issues=tuple(issues),
    )
