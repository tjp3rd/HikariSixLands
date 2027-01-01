"""post/end_card: deterministic 16:9 / 9:16 outro end-card and CTA bumper generator.

Pure Pillow draws one end-card frame; FFmpeg encodes a held (or faded) sequence of
that frame into an H.264 MP4 bumper.

- render_end_card_frame(spec) returns the fully visible ("hold") frame as a PIL
  RGB image. Text, CTA pill, divider and optional logo are laid out inside the
  generic safe area for the aspect ratio: broadcast 16:9 keeps a 5% inset on
  every edge; vertical 9:16 keeps the generic vertical-short safe area (below
  the top bar, above the bottom caption band, left of the right action rail).
  Long lines shrink their font until they fit, never below MIN_FONT_PX.
- render_end_card_video(spec, out_path) renders every output frame (with optional
  fade-in / fade-out to the background colour) and streams raw RGB frames into
  FFmpeg over stdin. The encoder call has an explicit non-None timeout and is
  guarded by a daemon threading.Timer deadline watchdog that is cancelled in a
  finally block. Output goes to a temporary file beside out_path and is moved
  into place only on success.

Everything is offline, local and free (allow_paid must stay False); no network
client is imported. Result paths are reported as portable, relative file names.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "EndCardError",
    "EndCardResult",
    "EndCardSpec",
    "render_end_card_frame",
    "render_end_card_video",
]

ASPECT_RATIOS: tuple[str, ...] = ("16:9", "9:16")
DEFAULT_SIZES: dict[str, tuple[int, int]] = {"16:9": (1920, 1080), "9:16": (1080, 1920)}
SAFE_ZONE_NAMES: dict[str, str] = {"16:9": "broadcast_16_9", "9:16": "vertical_short"}
# (left, top, right, bottom) usable-area insets as fractions of width / height.
SAFE_INSETS: dict[str, tuple[float, float, float, float]] = {
    "16:9": (0.05, 0.05, 0.05, 0.05),
    "9:16": (0.04, 0.10, 0.15, 0.20),
}

MIN_DIMENSION = 64
MAX_DIMENSION = 7680
MIN_FONT_PX = 8
MAX_TEXT_CHARS = 500
MAX_FRAMES = 36_000
DEFAULT_TIMEOUT_S = 300.0

_ASPECT_TOLERANCE = 0.01
_REPORT_SCHEMA = "end_card_result.v1"
_TITLE_FRAC = 0.085
_SUBTITLE_FRAC = 0.048
_CTA_FRAC = 0.042
_LINE_SPACING = 1.25
_LOGO_MAX_HEIGHT_FRAC = 0.22
_MAX_STDERR_CHARS = 500
_FONT_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
)


class EndCardError(ValueError):
    """Raised when an end-card spec, input file, or encode is unusable."""


# --------------------------------------------------------------------------- validation


def _finite(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EndCardError(f"{label} must be a number, got {type(value).__name__}")
    out = float(value)
    if not math.isfinite(out):
        raise EndCardError(f"{label} must be finite")
    return out


def _colour(value: Any, label: str) -> tuple[int, int, int]:
    if (
        not isinstance(value, (tuple, list))
        or len(value) != 3
        or any(isinstance(c, bool) or not isinstance(c, int) or not 0 <= c <= 255 for c in value)
    ):
        raise EndCardError(f"{label} must be an (r, g, b) tuple of ints in 0..255")
    return (int(value[0]), int(value[1]), int(value[2]))


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise EndCardError(f"{label} must be a string")
    if len(value) > MAX_TEXT_CHARS:
        raise EndCardError(f"{label} must be at most {MAX_TEXT_CHARS} characters")
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _optional_path(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, Path)) or str(value) == "":
        raise EndCardError(f"{label} must be a non-empty path or None")
    path = Path(value)
    if not path.is_file():
        raise EndCardError(f"{label} not found: {path.name}")
    return str(path)


@dataclass(frozen=True)
class EndCardSpec:
    """Description of one end card / CTA bumper.

    width and height default to 1920x1080 (16:9) or 1080x1920 (9:16); custom
    sizes must keep the aspect ratio within 1%. Colours are (r, g, b) ints.
    """

    aspect_ratio: str = "16:9"
    width: int | None = None
    height: int | None = None
    title: str = ""
    subtitle: str = ""
    cta_text: str = ""
    duration_s: float = 5.0
    fps: float = 24.0
    fade_in_s: float = 0.0
    fade_out_s: float = 0.0
    background_color: tuple[int, int, int] = (18, 16, 20)
    title_color: tuple[int, int, int] = (232, 224, 208)
    subtitle_color: tuple[int, int, int] = (176, 168, 156)
    accent_color: tuple[int, int, int] = (196, 150, 84)
    cta_text_color: tuple[int, int, int] = (18, 16, 20)
    background_image: str | Path | None = None
    logo_image: str | Path | None = None
    font_path: str | Path | None = None
    allow_paid: bool = False

    def __post_init__(self) -> None:
        if self.allow_paid is not False:
            raise EndCardError("allow_paid must be False: end cards are rendered locally at $0")
        if self.aspect_ratio not in ASPECT_RATIOS:
            raise EndCardError(f"aspect_ratio must be one of {ASPECT_RATIOS}")
        default_w, default_h = DEFAULT_SIZES[self.aspect_ratio]
        width = default_w if self.width is None else self.width
        height = default_h if self.height is None else self.height
        for value, label in ((width, "width"), (height, "height")):
            if isinstance(value, bool) or not isinstance(value, int):
                raise EndCardError(f"{label} must be an int")
            if not MIN_DIMENSION <= value <= MAX_DIMENSION:
                raise EndCardError(
                    f"{label} must be between {MIN_DIMENSION} and {MAX_DIMENSION}"
                )
            if value % 2:
                raise EndCardError(f"{label} must be even for yuv420p encoding")
        target = 16 / 9 if self.aspect_ratio == "16:9" else 9 / 16
        if abs((width / height) / target - 1.0) > _ASPECT_TOLERANCE:
            raise EndCardError(
                f"width x height {width}x{height} does not match aspect_ratio "
                f"{self.aspect_ratio}"
            )
        object.__setattr__(self, "width", width)
        object.__setattr__(self, "height", height)
        for label in ("title", "subtitle", "cta_text"):
            object.__setattr__(self, label, _text(getattr(self, label), label))
        duration = _finite(self.duration_s, "duration_s")
        fps = _finite(self.fps, "fps")
        if duration <= 0:
            raise EndCardError("duration_s must be > 0")
        if not 1.0 <= fps <= 120.0:
            raise EndCardError("fps must be between 1 and 120")
        if round(duration * fps) < 1:
            raise EndCardError("duration_s * fps must yield at least one frame")
        if round(duration * fps) > MAX_FRAMES:
            raise EndCardError(f"duration_s * fps must yield at most {MAX_FRAMES} frames")
        fade_in = _finite(self.fade_in_s, "fade_in_s")
        fade_out = _finite(self.fade_out_s, "fade_out_s")
        if fade_in < 0 or fade_out < 0:
            raise EndCardError("fade_in_s and fade_out_s must be >= 0")
        if fade_in + fade_out > duration + 1e-9:
            raise EndCardError("fade_in_s + fade_out_s must not exceed duration_s")
        object.__setattr__(self, "duration_s", duration)
        object.__setattr__(self, "fps", fps)
        object.__setattr__(self, "fade_in_s", fade_in)
        object.__setattr__(self, "fade_out_s", fade_out)
        for label in (
            "background_color",
            "title_color",
            "subtitle_color",
            "accent_color",
            "cta_text_color",
        ):
            object.__setattr__(self, label, _colour(getattr(self, label), label))
        for label in ("background_image", "logo_image", "font_path"):
            object.__setattr__(self, label, _optional_path(getattr(self, label), label))

    @property
    def size(self) -> tuple[int, int]:
        return (int(self.width or 0), int(self.height or 0))

    @property
    def frame_count(self) -> int:
        return max(1, round(self.duration_s * self.fps))

    def safe_box(self) -> tuple[int, int, int, int]:
        """Return the usable content box (x0, y0, x1, y1) in pixels, x1/y1 exclusive."""
        width, height = self.size
        left, top, right, bottom = SAFE_INSETS[self.aspect_ratio]
        return (
            math.ceil(width * left),
            math.ceil(height * top),
            width - math.ceil(width * right),
            height - math.ceil(height * bottom),
        )


@dataclass(frozen=True)
class EndCardResult:
    """Outcome of render_end_card_video; paths are portable file names."""

    output_file: str
    aspect_ratio: str
    width: int
    height: int
    fps: float
    duration_s: float
    frame_count: int
    safe_box: tuple[int, int, int, int]
    sha256: str
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": _REPORT_SCHEMA,
            "output_file": self.output_file,
            "aspect_ratio": self.aspect_ratio,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "duration_s": self.duration_s,
            "frame_count": self.frame_count,
            "safe_box": list(self.safe_box),
            "safe_zone": SAFE_ZONE_NAMES[self.aspect_ratio],
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"


def _require_spec(spec: Any) -> EndCardSpec:
    if not isinstance(spec, EndCardSpec):
        raise EndCardError(f"spec must be an EndCardSpec, got {type(spec).__name__}")
    return spec


# --------------------------------------------------------------------------- drawing


def _load_font(font_path: str | None, size: int) -> Any:
    size = max(1, int(size))
    if font_path is not None:
        try:
            return ImageFont.truetype(font_path, size)
        except OSError as exc:
            raise EndCardError(f"could not load font_path: {Path(font_path).name}") from exc
    for candidate in _FONT_CANDIDATES:
        if os.path.isfile(candidate):
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default(size=size)


def _break_word(word: str, font: Any, max_width: float) -> list[str]:
    """Split a single word that is wider than max_width into character chunks."""
    chunks: list[str] = []
    current = ""
    for ch in word:
        if current and font.getlength(current + ch) > max_width:
            chunks.append(current)
            current = ch
        else:
            current += ch
    if current:
        chunks.append(current)
    return chunks


def _wrap(text: str, font: Any, max_width: float) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words: list[str] = []
        for word in paragraph.split():
            if font.getlength(word) > max_width:
                words.extend(_break_word(word, font, max_width))
            else:
                words.append(word)
        if not words:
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


def _fit_text(
    text: str, font_path: str | None, start_px: int, max_width: float
) -> tuple[Any, list[str], int]:
    size = max(MIN_FONT_PX, int(start_px))
    while True:
        font = _load_font(font_path, size)
        lines = _wrap(text, font, max_width)
        widest = max((font.getlength(line) for line in lines), default=0.0)
        if widest <= max_width or size <= MIN_FONT_PX:
            return font, lines, size
        size -= 1


def _line_height(size: int) -> int:
    return max(1, math.ceil(size * _LINE_SPACING))


def _open_image(path: str, label: str) -> Image.Image:
    try:
        with Image.open(path) as img:
            img.load()
            return img.copy()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise EndCardError(f"could not read {label}: {Path(path).name}") from exc


def _cover(img: Image.Image, width: int, height: int) -> Image.Image:
    src = img.convert("RGB")
    scale = max(width / src.width, height / src.height)
    new_w = max(width, math.ceil(src.width * scale))
    new_h = max(height, math.ceil(src.height * scale))
    resized = src.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = (new_w - width) // 2
    top = (new_h - height) // 2
    return resized.crop((left, top, left + width, top + height))


@dataclass
class _Block:
    kind: str
    height: int
    gap_before: int
    payload: Any = None


def _layout_at_scale(
    spec: EndCardSpec, scale: float
) -> tuple[list[_Block], tuple[int, int, int, int]]:
    x0, y0, x1, y1 = spec.safe_box()
    box_w = x1 - x0
    box_h = y1 - y0
    _, height = spec.size
    blocks: list[_Block] = []
    if spec.logo_image is not None:
        logo = _open_image(spec.logo_image, "logo_image").convert("RGBA")
        max_h = max(1, int(box_h * _LOGO_MAX_HEIGHT_FRAC * scale))
        if logo.width and logo.height:
            factor = min(box_w / logo.width, max_h / logo.height, 1.0)
        else:
            factor = 1.0
        lw = max(1, int(logo.width * factor))
        lh = max(1, int(logo.height * factor))
        logo = logo.resize((lw, lh), Image.Resampling.LANCZOS)
        blocks.append(_Block("logo", lh, 0, logo))
    if spec.title.strip():
        font, lines, size = _fit_text(
            spec.title, spec.font_path, height * _TITLE_FRAC * scale, box_w
        )
        blocks.append(
            _Block(
                "text",
                _line_height(size) * len(lines),
                int(height * 0.03 * scale),
                (font, lines, size, spec.title_color),
            )
        )
    has_rule = bool(spec.title.strip()) and bool(spec.subtitle.strip() or spec.cta_text.strip())
    if has_rule:
        blocks.append(_Block("rule", max(2, height // 270), int(height * 0.025 * scale)))
    if spec.subtitle.strip():
        font, lines, size = _fit_text(
            spec.subtitle, spec.font_path, height * _SUBTITLE_FRAC * scale, box_w
        )
        blocks.append(
            _Block(
                "text",
                _line_height(size) * len(lines),
                int(height * 0.025 * scale),
                (font, lines, size, spec.subtitle_color),
            )
        )
    if spec.cta_text.strip():
        pad_x = int(height * 0.035 * scale)
        pad_y = int(height * 0.018 * scale)
        font, lines, size = _fit_text(
            spec.cta_text, spec.font_path, height * _CTA_FRAC * scale, max(1, box_w - 2 * pad_x)
        )
        line_h = _line_height(size)
        text_w = max((font.getlength(line) for line in lines), default=0.0)
        pill_w = min(box_w, int(math.ceil(text_w)) + 2 * pad_x)
        pill_h = line_h * len(lines) + 2 * pad_y
        blocks.append(
            _Block(
                "cta",
                pill_h,
                int(height * 0.04 * scale),
                (font, lines, size, pill_w, pad_y, line_h),
            )
        )
    return blocks, (x0, y0, x1, y1)


def _layout(spec: EndCardSpec) -> tuple[list[_Block], tuple[int, int, int, int]]:
    """Lay out blocks, shrinking uniformly until the stack fits the safe box height."""
    scale = 1.0
    blocks, box = _layout_at_scale(spec, scale)
    box_h = box[3] - box[1]
    while _stack_height(blocks) > box_h and scale > 0.1:
        scale *= 0.9
        blocks, box = _layout_at_scale(spec, scale)
    return blocks, box


def _stack_height(blocks: Sequence[_Block]) -> int:
    total = 0
    for i, block in enumerate(blocks):
        total += block.height + (block.gap_before if i else 0)
    return total


def render_end_card_frame(spec: EndCardSpec) -> Image.Image:
    """Render the fully visible end-card frame as a PIL RGB image."""
    spec = _require_spec(spec)
    width, height = spec.size
    if spec.background_image is not None:
        canvas = _cover(_open_image(spec.background_image, "background_image"), width, height)
        shade = Image.new("RGB", (width, height), spec.background_color)
        canvas = Image.blend(canvas, shade, 0.45)
    else:
        canvas = Image.new("RGB", (width, height), spec.background_color)
    draw = ImageDraw.Draw(canvas)
    blocks, (x0, y0, x1, y1) = _layout(spec)
    centre_x = (x0 + x1) / 2
    total = _stack_height(blocks)
    y = y0 + max(0, ((y1 - y0) - total) // 2)
    for i, block in enumerate(blocks):
        if i:
            y += block.gap_before
        if block.kind == "logo":
            logo = block.payload
            canvas.paste(logo, (int(round(centre_x - logo.width / 2)), y), logo)
        elif block.kind == "text":
            font, lines, size, colour = block.payload
            line_h = _line_height(size)
            for n, line in enumerate(lines):
                draw.text((centre_x, y + n * line_h), line, font=font, fill=colour, anchor="ma")
        elif block.kind == "rule":
            rule_w = (x1 - x0) * 0.25
            mid = y + block.height / 2
            draw.line(
                [(centre_x - rule_w / 2, mid), (centre_x + rule_w / 2, mid)],
                fill=spec.accent_color,
                width=block.height,
            )
        elif block.kind == "cta":
            font, lines, size, pill_w, pad_y, line_h = block.payload
            left = centre_x - pill_w / 2
            draw.rounded_rectangle(
                [left, y, left + pill_w - 1, y + block.height - 1],
                radius=block.height / 2 if len(lines) == 1 else block.height / 4,
                fill=spec.accent_color,
            )
            for n, line in enumerate(lines):
                draw.text(
                    (centre_x, y + pad_y + n * line_h),
                    line,
                    font=font,
                    fill=spec.cta_text_color,
                    anchor="ma",
                )
        y += block.height
    return canvas


# --------------------------------------------------------------------------- video


class _DeadlineWatchdog:
    """Kill child processes if the guarded work exceeds timeout_s."""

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


def _check_timeout(timeout_s: Any) -> float:
    if timeout_s is None:
        raise EndCardError("timeout_s must be an explicit non-None number of seconds")
    value = _finite(timeout_s, "timeout_s")
    if value <= 0:
        raise EndCardError("timeout_s must be > 0")
    return value


def _fade_factor(spec: EndCardSpec, index: int) -> float:
    t = index / spec.fps
    factor = 1.0
    if spec.fade_in_s > 0 and t < spec.fade_in_s:
        factor = min(factor, t / spec.fade_in_s)
    if spec.fade_out_s > 0:
        remaining = spec.duration_s - t
        if remaining < spec.fade_out_s:
            factor = min(factor, max(0.0, remaining) / spec.fade_out_s)
    return min(max(factor, 0.0), 1.0)


def _atomic_target(out_path: str | Path) -> Path:
    if not isinstance(out_path, (str, Path)) or str(out_path) == "":
        raise EndCardError("out_path must be a non-empty path")
    path = Path(out_path)
    if path.suffix.lower() != ".mp4":
        raise EndCardError("out_path must end with .mp4")
    if path.exists() and path.is_dir():
        raise EndCardError(f"out_path is a directory: {path.name}")
    parent = path.parent
    if not parent.is_dir():
        raise EndCardError(f"output directory does not exist: {parent.name or '.'}")
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render_end_card_video(
    spec: EndCardSpec,
    out_path: str | Path,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> EndCardResult:
    """Encode the end-card bumper to an H.264 MP4 at out_path (atomic replace)."""
    spec = _require_spec(spec)
    timeout = _check_timeout(timeout_s)
    dst = _atomic_target(out_path)
    if shutil.which("ffmpeg") is None:
        raise EndCardError("ffmpeg is not installed or not on PATH")
    width, height = spec.size
    hold = render_end_card_frame(spec)
    base = (
        _cover(_open_image(spec.background_image, "background_image"), width, height)
        if spec.background_image is not None
        else Image.new("RGB", (width, height), spec.background_color)
    )
    if spec.background_image is not None:
        base = Image.blend(base, Image.new("RGB", (width, height), spec.background_color), 0.45)
    frame_count = spec.frame_count
    hold_bytes = hold.tobytes()
    fps_text = f"{spec.fps:g}"

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.stem}.", suffix=".part.mp4", dir=dst.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", fps_text,
        "-i", "pipe:0",
        "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-threads", "1", "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
        "-map_metadata", "-1", "-fflags", "+bitexact",
        "-flags:v", "+bitexact", "-movflags", "+faststart",
        "-f", "mp4", str(tmp),
    ]
    try:
        with tempfile.TemporaryFile() as err_file:
            proc = subprocess.Popen(
                pin_ffmpeg_args(cmd), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err_file
            )
            watchdog = _DeadlineWatchdog([proc], timeout).start()
            broken = False
            try:
                assert proc.stdin is not None
                try:
                    for index in range(frame_count):
                        factor = _fade_factor(spec, index)
                        if factor >= 1.0:
                            proc.stdin.write(hold_bytes)
                        else:
                            proc.stdin.write(Image.blend(base, hold, factor).tobytes())
                    proc.stdin.close()
                except (BrokenPipeError, OSError):
                    broken = True
                try:
                    returncode = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired as exc:
                    proc.kill()
                    proc.wait(timeout=timeout)
                    raise EndCardError(f"ffmpeg timed out after {timeout:g} s") from exc
            finally:
                watchdog.cancel()
                if proc.stdin is not None and not proc.stdin.closed:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=timeout)
            if watchdog.expired:
                raise EndCardError(f"ffmpeg timed out after {timeout:g} s (watchdog)")
            if returncode != 0 or broken:
                err_file.seek(0)
                detail = err_file.read().decode("utf-8", errors="replace").strip()
                raise EndCardError(
                    f"ffmpeg end-card encode failed (exit {returncode}): "
                    f"{detail[-_MAX_STDERR_CHARS:]}"
                )
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise EndCardError("ffmpeg produced no output")
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink()
    return EndCardResult(
        output_file=dst.name,
        aspect_ratio=spec.aspect_ratio,
        width=width,
        height=height,
        fps=spec.fps,
        duration_s=spec.duration_s,
        frame_count=frame_count,
        safe_box=spec.safe_box(),
        sha256=_sha256(dst),
        size_bytes=dst.stat().st_size,
    )
