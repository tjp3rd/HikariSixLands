"""Human-friendly Demo Kiosk surfaces for the 30Tics Fan Agent Lean MVP.

Pure standard library. Produces the plain-English quickstart and the 60-second
subtitled how-to (script + SRT) for people, and a *strict* SRT validator that
returns every problem as an error (never a warning that still exits 0, unlike
the warn-only subtitle QA pitfall). Everything is local-only, draft-only and
free of secrets; nothing here posts, publishes or spends anything.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from fan_agent_mvp.config import LOCALHOST_HOSTS, ConfigError, validate_durable_path

__all__ = [
    "DEFAULT_KIOSK_URL",
    "HOWTO_SCRIPT_NAME",
    "HOWTO_SRT_NAME",
    "MAX_CPS",
    "MAX_LINES_PER_CUE",
    "MAX_LINE_LEN",
    "MAX_TOTAL_SECONDS",
    "QUICKSTART_NAME",
    "HumanSurfaceError",
    "SrtCue",
    "build_60s_howto_script_and_srt",
    "build_human_quickstart_md",
    "export_human_surfaces",
    "validate_srt_strict",
]

DEFAULT_KIOSK_URL = "http://127.0.0.1:3847"
MAX_LINE_LEN = 42
MAX_CPS = 17.0
MAX_LINES_PER_CUE = 2
MAX_TOTAL_SECONDS = 60.0

QUICKSTART_NAME = "QUICKSTART.md"
HOWTO_SCRIPT_NAME = "HOWTO_60S_SCRIPT.md"
HOWTO_SRT_NAME = "howto_60s.srt"

_BOM = "\ufeff"
_TIMESTAMP = r"(\d{2}):(\d{2}):(\d{2}),(\d{3})"
_TIMING_RE = re.compile(rf"^{_TIMESTAMP} --> {_TIMESTAMP}$")
_INDEX_RE = re.compile(r"^\d+$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class HumanSurfaceError(ValueError):
    """Raised when a human-surface input or generated artifact is invalid."""


@dataclass(frozen=True)
class SrtCue:
    """One subtitle cue: index, start/end in seconds and its text lines."""

    index: int
    start: float
    end: float
    lines: tuple[str, ...]

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def char_count(self) -> int:
        """Readable characters (line breaks excluded)."""
        return sum(len(line) for line in self.lines)

    @property
    def cps(self) -> float:
        return self.char_count / self.duration if self.duration > 0 else float("inf")


# --- kiosk URL --------------------------------------------------------------


def _validate_kiosk_url(kiosk_url: str) -> str:
    if not isinstance(kiosk_url, str):
        raise HumanSurfaceError(
            f"kiosk_url must be a string, got {type(kiosk_url).__name__}"
        )
    url = kiosk_url.strip()
    if not url or _CONTROL_RE.search(url) or any(ch.isspace() for ch in url):
        raise HumanSurfaceError(f"kiosk_url is empty or malformed: {kiosk_url!r}")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise HumanSurfaceError(f"kiosk_url is malformed: {kiosk_url!r}") from exc
    if parts.scheme != "http":
        raise HumanSurfaceError(f"kiosk_url must use http on localhost: {kiosk_url!r}")
    if parts.username is not None or parts.password is not None:
        raise HumanSurfaceError("kiosk_url must not embed credentials")
    host = (parts.hostname or "").lower()
    if host not in LOCALHOST_HOSTS:
        raise HumanSurfaceError(
            f"kiosk_url host {host!r} refused: the Demo Kiosk is localhost-only"
        )
    if port is not None and not (1024 <= port <= 65535):
        raise HumanSurfaceError(f"kiosk_url port {port} out of range 1024..65535")
    if parts.query or parts.fragment:
        raise HumanSurfaceError("kiosk_url must not carry a query or fragment")
    return url.rstrip("/")


# --- quickstart -------------------------------------------------------------


def build_human_quickstart_md(*, kiosk_url: str = DEFAULT_KIOSK_URL) -> str:
    """Return the plain-English human quickstart for the Demo Kiosk."""
    url = _validate_kiosk_url(kiosk_url)
    return f"""# 30Tics Fan Agent Lean MVP: Quickstart for People

Welcome! This page shows you what the local Demo Kiosk does and how to run it
in one command. Everything runs on your own computer. Nothing is posted,
uploaded or paid for automatically.

## What it does

- **animepipe** is the headless animation pipeline. It turns raw animation
  output into short preview clips and GIFs you can review.
- **Fan Agent Lean MVP** watches a local inbox folder, asks animepipe to make
  a preview clip and GIF for each new drop, records a SHA-256 fingerprint for
  every file, and prepares **draft** social posts.
- Every draft waits for review. The pipeline is **draft-only**: it never
  posts for you.

## Run it in one command

Process everything waiting in the inbox once:

~~~bash
fan-agent-mvp process-once --workspace ./fan-agent-data
~~~

Open the local Demo Kiosk in your browser:

~~~bash
fan-agent-mvp kiosk-serve
~~~

Then visit [{url}]({url}). The kiosk only listens on your own computer.

## The 4-gate safety flow

Every draft passes four checks, in order, before a person can publish it:

1. **Lore Gate (Elowen -> Tashika):** Elowen checks the visuals and caption
   against the story rules, then Tashika verifies that check.
2. **Rights Gate (Mamori):** Mamori confirms every asset (voices, music,
   visuals, fonts, sound effects) is cleared. If anything is missing, the
   drop stays pending and is held back.
3. **Platform and AI-disclosure check:** captions, links, subtitles and the
   AI-use label are checked for the platform they are meant for.
4. **Owner approval (LEO):** LEO gives the final yes or no. Only LEO
   publishes, by hand.

If any gate is missing or says no, the draft is held. It never slips through.

## Links

- [X](https://x.com/)
- [YouTube](https://www.youtube.com/)
- [Discord](https://discord.com/)

These open each platform's home page. Official 30Tics channel links are added
here only after LEO approves them.
""".replace("~~~", "\x60\x60\x60")


# --- 60-second how-to -------------------------------------------------------

# (start, end, on-screen action, subtitle lines)
_HOWTO_CUES: tuple[tuple[float, float, str, tuple[str, ...]], ...] = (
    (0.5, 4.5, "Title card: Demo Kiosk", ("Meet the 30Tics Demo Kiosk.",)),
    (
        4.7,
        9.2,
        "BEFORE: raw clip lands in the local inbox",
        ("Before: a raw clip lands", "in the local inbox."),
    ),
    (
        9.4,
        14.4,
        "Run the one-command headless step",
        ("Run one command:", "fan-agent-mvp process-once"),
    ),
    (
        14.6,
        19.6,
        "AFTER: side-by-side preview clip and looping GIF",
        ("After: a short preview clip", "and a looping GIF."),
    ),
    (
        19.8,
        24.3,
        "Show SHA-256 fingerprints next to each file",
        ("Each file gets a SHA-256", "fingerprint for tracking."),
    ),
    (
        24.5,
        29.0,
        "Start the kiosk and open it in the browser",
        ("Open the local kiosk:", "fan-agent-mvp kiosk-serve"),
    ),
    (
        29.2,
        34.7,
        "Draft card with four gate checkboxes",
        ("Every draft waits as a draft.", "It is never posted for you."),
    ),
    (
        34.9,
        39.9,
        "Gate 1 ticks: Elowen then Tashika",
        ("Gate 1, Lore:", "Elowen checks, Tashika verifies."),
    ),
    (
        39.9,
        44.9,
        "Gate 2 ticks: Mamori rights check",
        ("Gate 2, Rights:", "Mamori confirms every asset."),
    ),
    (
        44.9,
        49.9,
        "Gate 3 ticks: platform and AI-disclosure",
        ("Gate 3: platform and", "AI-disclosure checks."),
    ),
    (
        50.1,
        54.6,
        "Gate 4 ticks: LEO final approval",
        ("Gate 4: LEO gives", "the final approval."),
    ),
    (
        54.8,
        59.5,
        "End card: local kiosk URL",
        ("Try it locally at", "127.0.0.1:3847"),
    ),
)


def _format_timestamp(seconds: float) -> str:
    millis = round(seconds * 1000)
    hours, rem = divmod(millis, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _render_srt(cues: tuple[tuple[float, float, str, tuple[str, ...]], ...]) -> str:
    blocks = []
    for number, (start, end, _action, lines) in enumerate(cues, start=1):
        timing = f"{_format_timestamp(start)} --> {_format_timestamp(end)}"
        blocks.append("\n".join([str(number), timing, *lines]))
    return "\n\n".join(blocks) + "\n"


def _render_script(cues: tuple[tuple[float, float, str, tuple[str, ...]], ...]) -> str:
    rows = [
        "# 60-Second How-To: 30Tics Demo Kiosk (subtitled)",
        "",
        "A tight, subtitled walkthrough for people. It shows a real before/after",
        "clip and GIF, the one-command headless run, and the 4-gate safety checks.",
        "Subtitles live in \x60howto_60s.srt\x60 and pass strict subtitle QA with zero errors.",
        "",
        "| # | Time | On screen | Subtitle |",
        "|---|------|-----------|----------|",
    ]
    for number, (start, end, action, lines) in enumerate(cues, start=1):
        span = f"{start:.1f}s - {end:.1f}s"
        rows.append(f"| {number} | {span} | {action} | {' / '.join(lines)} |")
    rows += [
        "",
        "## Voice-over",
        "",
    ]
    for number, (start, _end, _action, lines) in enumerate(cues, start=1):
        rows.append(f"{number}. ({start:.1f}s) {' '.join(lines)}")
    rows += [
        "",
        "## Notes",
        "",
        "- Total length: under 60 seconds.",
        "- Runs locally only; the kiosk listens on your own computer.",
        "- Drafts only: nothing is posted without all four gates and LEO's approval.",
        "- Placeholder for the recorded video: render this shot list once real",
        "  before/after output is ready for review.",
        "",
    ]
    return "\n".join(rows)


def build_60s_howto_script_and_srt() -> tuple[str, str]:
    """Return (script_md, srt_text) for the 60-second subtitled how-to."""
    srt = _render_srt(_HOWTO_CUES)
    errors = validate_srt_strict(srt)
    if errors:
        raise HumanSurfaceError("built-in how-to SRT failed strict QA: " + "; ".join(errors))
    return _render_script(_HOWTO_CUES), srt


# --- strict SRT validation --------------------------------------------------


def _timestamp_seconds(h: str, m: str, s: str, ms: str) -> float | None:
    minutes, secs = int(m), int(s)
    if minutes > 59 or secs > 59:
        return None
    return int(h) * 3600 + minutes * 60 + secs + int(ms) / 1000


def _split_blocks(text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in text.split("\n"):
        if line.strip() == "":
            if current:
                blocks.append(current)
                current = []
        else:
            current.append(line)
    if current:
        blocks.append(current)
    return blocks


def validate_srt_strict(
    srt_text: str,
    *,
    max_line_len: int = MAX_LINE_LEN,
    max_cps: float = MAX_CPS,
    max_lines: int = MAX_LINES_PER_CUE,
) -> list[str]:
    """Validate SRT text strictly; return a list of errors (empty = clean).

    Checks: no BOM, UTF-8 encodable, no control characters, well-formed
    blocks with sequential indices, valid HH:MM:SS,mmm --> HH:MM:SS,mmm
    timings, positive durations, non-overlapping ascending cues, line length,
    lines per cue, characters per second, and a total end time <= 60.0 s.
    """
    if not isinstance(srt_text, str):
        raise HumanSurfaceError(f"srt_text must be a string, got {type(srt_text).__name__}")
    for name, value in (("max_line_len", max_line_len), ("max_lines", max_lines)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise HumanSurfaceError(f"{name} must be a positive integer")
    if isinstance(max_cps, bool) or not isinstance(max_cps, int | float) or max_cps <= 0:
        raise HumanSurfaceError("max_cps must be a positive number")

    errors: list[str] = []
    if _BOM in srt_text:
        errors.append("SRT contains a byte-order mark (BOM); save as UTF-8 without BOM")
    text = srt_text.replace(_BOM, "").replace("\r\n", "\n").replace("\r", "\n")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        errors.append("SRT is not valid UTF-8 text (unpaired surrogate found)")
    if _CONTROL_RE.search(text):
        errors.append("SRT contains control characters")

    blocks = _split_blocks(text)
    if not blocks:
        errors.append("SRT is empty: no subtitle cues found")
        return errors

    previous_end: float | None = None
    previous_start: float | None = None
    for position, block in enumerate(blocks, start=1):
        label = f"cue {position}"
        body = block
        if _INDEX_RE.match(block[0].strip()):
            index = int(block[0].strip())
            if index != position:
                errors.append(f"{label}: index {index} out of sequence (expected {position})")
            body = block[1:]
        else:
            errors.append(f"{label}: missing numeric index line")
        if not body:
            errors.append(f"{label}: missing timing line")
            continue
        match = _TIMING_RE.match(body[0].strip())
        if not match:
            errors.append(
                f"{label}: invalid timing line {body[0].strip()!r} "
                "(expected HH:MM:SS,mmm --> HH:MM:SS,mmm)"
            )
            continue
        g = match.groups()
        start = _timestamp_seconds(*g[:4])
        end = _timestamp_seconds(*g[4:])
        if start is None or end is None:
            errors.append(f"{label}: timestamp minutes/seconds must be below 60")
            continue

        lines = [line.rstrip() for line in body[1:]]
        if not lines or all(not line.strip() for line in lines):
            errors.append(f"{label}: cue has no subtitle text")
        if len(lines) > max_lines:
            errors.append(f"{label}: {len(lines)} lines exceeds max {max_lines}")
        for line_no, line in enumerate(lines, start=1):
            if len(line) > max_line_len:
                errors.append(
                    f"{label} line {line_no}: {len(line)} chars exceeds max {max_line_len}"
                )

        if end <= start:
            errors.append(f"{label}: end time must be after start time")
        else:
            chars = sum(len(line) for line in lines)
            cps = chars / (end - start)
            if cps > max_cps + 1e-9:
                errors.append(f"{label}: {cps:.2f} CPS exceeds max {max_cps}")

        if previous_start is not None and start < previous_start:
            errors.append(f"{label}: start time goes backwards")
        if previous_end is not None and start < previous_end - 1e-9:
            errors.append(f"{label}: overlaps previous cue")
        previous_start = start
        previous_end = max(end, previous_end if previous_end is not None else end)
        if end > MAX_TOTAL_SECONDS + 1e-9:
            errors.append(f"{label}: ends at {end:.3f}s, past the {MAX_TOTAL_SECONDS:.1f}s limit")

    return errors


# --- export -----------------------------------------------------------------


def _atomic_write_text(target: Path, text: str) -> None:
    tmp = target.with_name(f"{target.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except OSError:
        if tmp.exists():
            tmp.unlink()
        raise


def export_human_surfaces(
    output_dir: Path, *, kiosk_url: str = DEFAULT_KIOSK_URL
) -> dict[str, Path]:
    """Write QUICKSTART.md, HOWTO_60S_SCRIPT.md and howto_60s.srt to output_dir."""
    directory = validate_durable_path(output_dir)
    quickstart = build_human_quickstart_md(kiosk_url=kiosk_url)
    script, srt = build_60s_howto_script_and_srt()
    srt_errors = validate_srt_strict(srt)
    if srt_errors:
        raise HumanSurfaceError("refusing to write SRT with errors: " + "; ".join(srt_errors))

    payloads = {
        QUICKSTART_NAME: quickstart,
        HOWTO_SCRIPT_NAME: script,
        HOWTO_SRT_NAME: srt,
    }
    targets = {name: validate_durable_path(directory / name) for name in payloads}
    for name, target in targets.items():
        if target.exists() and not target.is_file():
            raise ConfigError(f"cannot write {name}: {str(target)!r} is not a regular file")
    directory.mkdir(parents=True, exist_ok=True)
    for name, target in targets.items():
        _atomic_write_text(target, payloads[name])
    return targets
