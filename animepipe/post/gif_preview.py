"""post/gif_preview: deterministic palette-optimized GIF and animated WebP previews.

render_gif_preview(spec, output_path) and render_webp_preview(spec, output_path)
turn a source video into a small looping preview for dailies, review pages and
social drafts. Both share one PreviewSpec and return one PreviewResult.

Pipeline (one FFmpeg call per preview):
  - optional trim from spec.start_s for spec.duration_s seconds;
  - resample to spec.fps;
  - scale with lanczos. If width and height are both unset, the source size is
    kept; if only one is set, the other follows the aspect ratio (rounded to an
    even number).
  - GIF: a two-pass palette in the same filter graph (palettegen with
    stats_mode=diff, then paletteuse). The default dither is ordered Bayer,
    which is deterministic; "none" is also allowed.
  - WebP: libwebp_anim, lossy at spec.quality.

Determinism: FFmpeg runs with bitexact flags, a single encoding thread and no
metadata, so the same source and spec give byte-identical previews. The result
carries the SHA-256 of the written file so callers can check that.

Output is written to a temporary file beside the destination and moved into
place only after the result is verified (atomic write). Reported paths are the
paths the caller passed in, never resolved absolute paths.

Everything is offline, local and free: no network client is imported and
spec.allow_paid must stay False. Every subprocess call passes an explicit
timeout, and the FFmpeg and ffprobe processes are also guarded by a daemon
threading.Timer deadline watchdog that kills them and is cancelled in a finally
block.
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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from PIL import Image, UnidentifiedImageError
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "DITHER_MODES",
    "GIF_SUFFIX",
    "WEBP_SUFFIX",
    "PreviewError",
    "PreviewResult",
    "PreviewSpec",
    "build_preview_args",
    "render_gif_preview",
    "render_webp_preview",
]

GIF_SUFFIX = ".gif"
WEBP_SUFFIX = ".webp"
DITHER_MODES: tuple[str, ...] = ("bayer", "none")

DEFAULT_FPS = 12.0
DEFAULT_MAX_COLORS = 256
DEFAULT_BAYER_SCALE = 3
DEFAULT_QUALITY = 75
DEFAULT_LOOP = 0
DEFAULT_TIMEOUT_S = 600.0
DEFAULT_PROBE_TIMEOUT_S = 60.0

MIN_FPS = 1.0
MAX_FPS = 60.0
MAX_DIMENSION = 8192
_EPS = 1e-9

_DET_GLOBAL = ["-nostdin", "-hide_banner", "-v", "error", "-bitexact"]
_DET_OUT = ["-fflags", "+bitexact", "-flags:v", "+bitexact"]


class PreviewError(ValueError):
    """Raised when a preview cannot be planned, rendered or verified."""


# --------------------------------------------------------------------------- validation


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _as_float(value: object) -> float:
    return float(cast(float, value))


def _check_timeout(value: object, name: str) -> float:
    if not _is_number(value) or _as_float(value) <= 0.0:
        raise PreviewError(f"{name}: expected a positive number of seconds, got {value!r}")
    return _as_float(value)


def _check_dimension(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 2 <= value <= MAX_DIMENSION:
        raise PreviewError(f"{name}: expected an integer in [2, {MAX_DIMENSION}], got {value!r}")
    if value % 2:
        raise PreviewError(f"{name}: must be even, got {value!r}")
    return value


def _path_arg(value: object, name: str) -> str:
    if isinstance(value, str):
        text = value
    elif isinstance(value, os.PathLike):
        raw = os.fspath(value)
        if not isinstance(raw, str):
            raise PreviewError(f"{name}: expected a text path")
        text = raw
    else:
        raise PreviewError(f"{name}: expected a path, got {type(value).__name__}")
    if not text:
        raise PreviewError(f"{name}: must not be empty")
    return text


def _fmt(value: float) -> str:
    return f"{value:.6f}"


# --------------------------------------------------------------------------- data types


@dataclass(frozen=True)
class PreviewSpec:
    """Source and options for one GIF or animated WebP preview."""

    source_path: str
    start_s: float = 0.0
    duration_s: float | None = None
    fps: float = DEFAULT_FPS
    width: int | None = None
    height: int | None = None
    max_colors: int = DEFAULT_MAX_COLORS
    dither: str = "bayer"
    bayer_scale: int = DEFAULT_BAYER_SCALE
    quality: int = DEFAULT_QUALITY
    loop: int = DEFAULT_LOOP
    allow_paid: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_path", _path_arg(self.source_path, "source_path"))
        if not _is_number(self.start_s) or self.start_s < 0.0:
            raise PreviewError(f"start_s: expected a number >= 0, got {self.start_s!r}")
        object.__setattr__(self, "start_s", _as_float(self.start_s))
        if self.duration_s is not None:
            if not _is_number(self.duration_s) or self.duration_s <= 0.0:
                raise PreviewError(f"duration_s: expected a positive number or None, got {self.duration_s!r}")
            object.__setattr__(self, "duration_s", _as_float(self.duration_s))
        if not _is_number(self.fps) or not MIN_FPS <= _as_float(self.fps) <= MAX_FPS:
            raise PreviewError(f"fps: expected a number in [{MIN_FPS:g}, {MAX_FPS:g}], got {self.fps!r}")
        object.__setattr__(self, "fps", _as_float(self.fps))
        _check_dimension(self.width, "width")
        _check_dimension(self.height, "height")
        if isinstance(self.max_colors, bool) or not isinstance(self.max_colors, int):
            raise PreviewError(f"max_colors: expected an integer, got {self.max_colors!r}")
        if not 2 <= self.max_colors <= 256:
            raise PreviewError(f"max_colors: expected an integer in [2, 256], got {self.max_colors!r}")
        if self.dither not in DITHER_MODES:
            allowed = ", ".join(DITHER_MODES)
            raise PreviewError(f"dither: must be one of {allowed}, got {self.dither!r}")
        if isinstance(self.bayer_scale, bool) or not isinstance(self.bayer_scale, int):
            raise PreviewError(f"bayer_scale: expected an integer, got {self.bayer_scale!r}")
        if not 0 <= self.bayer_scale <= 5:
            raise PreviewError(f"bayer_scale: expected an integer in [0, 5], got {self.bayer_scale!r}")
        if isinstance(self.quality, bool) or not isinstance(self.quality, int):
            raise PreviewError(f"quality: expected an integer, got {self.quality!r}")
        if not 0 <= self.quality <= 100:
            raise PreviewError(f"quality: expected an integer in [0, 100], got {self.quality!r}")
        if isinstance(self.loop, bool) or not isinstance(self.loop, int):
            raise PreviewError(f"loop: expected an integer, got {self.loop!r}")
        if not -1 <= self.loop <= 65535:
            raise PreviewError(f"loop: expected an integer in [-1, 65535] (0 = forever), got {self.loop!r}")
        if not isinstance(self.allow_paid, bool):
            raise PreviewError(f"allow_paid: expected a boolean, got {self.allow_paid!r}")
        if self.allow_paid:
            raise PreviewError("allow_paid: previews are local and free only; allow_paid must be False")


@dataclass(frozen=True)
class PreviewResult:
    """Outcome of one rendered preview."""

    output_path: str
    format: str
    source_path: str
    width: int
    height: int
    frame_count: int
    fps: float
    duration_s: float
    loop: int
    size_bytes: int
    sha256: str
    ffmpeg_cmd: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": self.output_path,
            "format": self.format,
            "source_path": self.source_path,
            "width": self.width,
            "height": self.height,
            "frame_count": self.frame_count,
            "fps": self.fps,
            "duration_s": self.duration_s,
            "loop": self.loop,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "ffmpeg_cmd": list(self.ffmpeg_cmd),
        }


# --------------------------------------------------------------------------- subprocess helpers


class _DeadlineWatchdog:
    """Daemon timer that kills the given processes once `timeout_s` has passed."""

    def __init__(self, procs: list[subprocess.Popen[bytes]], timeout_s: float) -> None:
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


def _require_tool(tool: str) -> None:
    if shutil.which(tool) is None:
        raise PreviewError(f"{tool} is not available on PATH")


def _run(cmd: list[str], timeout_s: float) -> tuple[int, bytes, bytes]:
    """Run `cmd` with an explicit timeout plus a daemon deadline watchdog."""
    timeout = _check_timeout(timeout_s, "timeout_s")
    try:
        proc = subprocess.Popen(
            pin_ffmpeg_args(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise PreviewError(f"could not start {cmd[0]}: {exc}") from exc
    watchdog = _DeadlineWatchdog([proc], timeout).start()
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.communicate(timeout=timeout)
            raise PreviewError(f"command timed out after {timeout:g}s: {cmd[0]}") from exc
    finally:
        watchdog.cancel()
    if watchdog.expired:
        raise PreviewError(f"command timed out after {timeout:g}s: {cmd[0]}")
    return proc.returncode, out, err


def _run_checked(cmd: list[str], timeout_s: float) -> bytes:
    code, out, err = _run(cmd, timeout_s)
    if code != 0:
        msg = err.decode("utf-8", "replace").strip()[-2000:]
        raise PreviewError(f"command failed ({code}): {cmd[0]}\n{msg}")
    return out


def _probe_source(path: str, timeout_s: float) -> dict[str, Any]:
    out = _run_checked(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        timeout_s,
    )
    try:
        info = json.loads(out.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise PreviewError(f"ffprobe returned invalid JSON for {Path(path).name}") from exc
    if not isinstance(info, dict):
        raise PreviewError(f"ffprobe returned unexpected data for {Path(path).name}")
    return info


def _video_stream(info: dict[str, Any]) -> dict[str, Any] | None:
    streams = info.get("streams", []) or []
    if isinstance(streams, list):
        for stream in streams:
            if isinstance(stream, dict) and stream.get("codec_type") == "video":
                return stream
    return None


def _source_duration_s(info: dict[str, Any], video: dict[str, Any]) -> float | None:
    fmt = info.get("format", {})
    candidates = [video.get("duration"), fmt.get("duration") if isinstance(fmt, dict) else None]
    for value in candidates:
        try:
            number = float(cast(Any, value))
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number > 0.0:
            return number
    return None


# --------------------------------------------------------------------------- planning


def _scale_filter(spec: PreviewSpec) -> str:
    if spec.width is None and spec.height is None:
        return "scale=trunc(iw/2)*2:trunc(ih/2)*2:flags=lanczos"
    if spec.height is None:
        return f"scale={spec.width}:-2:flags=lanczos"
    if spec.width is None:
        return f"scale=-2:{spec.height}:flags=lanczos"
    return f"scale={spec.width}:{spec.height}:flags=lanczos"


def _base_chain(spec: PreviewSpec) -> str:
    parts = ["[0:v:0]"]
    if spec.start_s > 0.0 or spec.duration_s is not None:
        trim = f"trim=start={_fmt(spec.start_s)}"
        if spec.duration_s is not None:
            trim += f":end={_fmt(spec.start_s + spec.duration_s)}"
        parts.append(trim + ",")
        parts.append("setpts=PTS-STARTPTS,")
    parts.append(f"fps={spec.fps:g},{_scale_filter(spec)},setsar=1")
    return "".join(parts)


def build_preview_args(
    spec: PreviewSpec,
    output_path: str | os.PathLike[str],
    fmt: str,
) -> list[str]:
    """Return the FFmpeg argument list for one preview (not executed).

    `fmt` is "gif" or "webp"; `output_path` is where FFmpeg writes (the
    temporary file during a real render).
    """
    if not isinstance(spec, PreviewSpec):
        raise PreviewError(f"spec: expected a PreviewSpec, got {type(spec).__name__}")
    if fmt not in ("gif", "webp"):
        raise PreviewError(f"fmt: must be 'gif' or 'webp', got {fmt!r}")
    dst = _path_arg(output_path, "output_path")
    cmd: list[str] = ["ffmpeg", *_DET_GLOBAL, "-y", "-i", spec.source_path]
    base = _base_chain(spec)
    if fmt == "gif":
        graph = (
            f"{base},split[gp_a][gp_b];"
            f"[gp_a]palettegen=max_colors={spec.max_colors}:stats_mode=diff[gp_p];"
            f"[gp_b][gp_p]paletteuse=dither={spec.dither}"
        )
        if spec.dither == "bayer":
            graph += f":bayer_scale={spec.bayer_scale}"
        graph += "[gp_o]"
        cmd += ["-filter_complex", graph, "-map", "[gp_o]", "-an", "-loop", str(spec.loop)]
        cmd += ["-threads", "1", "-map_metadata", "-1", *_DET_OUT, "-f", "gif", dst]
    else:
        cmd += ["-filter_complex", f"{base},format=yuv420p[wp_o]", "-map", "[wp_o]", "-an"]
        cmd += [
            "-c:v", "libwebp_anim",
            "-lossless", "0",
            "-quality", str(spec.quality),
            "-compression_level", "6",
            "-loop", str(spec.loop),
            "-threads", "1",
            "-map_metadata", "-1",
            *_DET_OUT,
            "-f", "webp",
            dst,
        ]
    return cmd


# --------------------------------------------------------------------------- rendering


def _inspect_output(path: Path) -> tuple[int, int, int, int]:
    try:
        with Image.open(path) as image:
            width, height = image.size
            frames = int(getattr(image, "n_frames", 1))
            loop = int(image.info.get("loop", -1))
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise PreviewError(f"could not read rendered preview: {path.name}") from exc
    return int(width), int(height), frames, loop


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _render_preview(
    spec: PreviewSpec,
    output_path: str | os.PathLike[str],
    fmt: str,
    *,
    timeout_s: float,
    probe_timeout_s: float,
    overwrite: bool,
) -> PreviewResult:
    if not isinstance(spec, PreviewSpec):
        raise PreviewError(f"spec: expected a PreviewSpec, got {type(spec).__name__}")
    timeout = _check_timeout(timeout_s, "timeout_s")
    probe_timeout = _check_timeout(probe_timeout_s, "probe_timeout_s")
    if not isinstance(overwrite, bool):
        raise PreviewError(f"overwrite must be a bool, got {overwrite!r}")
    suffix = GIF_SUFFIX if fmt == "gif" else WEBP_SUFFIX
    dst_arg = _path_arg(output_path, "output_path")
    dst = Path(dst_arg)
    if dst.suffix.lower() != suffix:
        raise PreviewError(f"output_path: must end in {suffix}")
    src = Path(spec.source_path)
    if not src.is_file():
        raise PreviewError(f"source file not found: {src.name}")
    if src.resolve() == dst.resolve():
        raise PreviewError("output_path must differ from source_path")
    if dst.exists() and not overwrite:
        raise PreviewError(f"output already exists and overwrite is false: {dst.name}")
    if not dst.parent.is_dir():
        raise PreviewError(f"output directory not found: {dst.parent.name or '.'}")
    _require_tool("ffmpeg")
    _require_tool("ffprobe")

    info = _probe_source(spec.source_path, probe_timeout)
    video = _video_stream(info)
    if video is None:
        raise PreviewError(f"source has no video stream: {src.name}")
    source_duration = _source_duration_s(info, video)
    if source_duration is not None and spec.start_s >= source_duration - _EPS:
        raise PreviewError(
            f"start_s {spec.start_s:g} is at or past the source duration {source_duration:.3f}s"
        )

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.stem}.", suffix=suffix, dir=str(dst.parent))
    os.close(fd)
    os.chmod(tmp_name, 0o644)
    tmp_dst = Path(tmp_name)
    try:
        cmd = build_preview_args(spec, tmp_dst, fmt)
        _run_checked(cmd, timeout)
        if not tmp_dst.is_file() or tmp_dst.stat().st_size == 0:
            raise PreviewError(f"ffmpeg produced no output: {dst.name}")
        width, height, frames, loop = _inspect_output(tmp_dst)
        if frames < 1 or width < 1 or height < 1:
            raise PreviewError(f"rendered preview is empty: {dst.name}")
        if spec.width is not None and width != spec.width:
            raise PreviewError(f"rendered width {width} does not match requested {spec.width}")
        if spec.height is not None and height != spec.height:
            raise PreviewError(f"rendered height {height} does not match requested {spec.height}")
        size_bytes = tmp_dst.stat().st_size
        digest = _sha256(tmp_dst)
        os.replace(tmp_dst, dst)
    finally:
        if tmp_dst.exists():
            tmp_dst.unlink()

    reported_cmd = tuple(dst_arg if part == str(tmp_dst) else part for part in cmd)
    return PreviewResult(
        output_path=dst_arg,
        format=fmt,
        source_path=spec.source_path,
        width=width,
        height=height,
        frame_count=frames,
        fps=spec.fps,
        duration_s=frames / spec.fps,
        loop=loop,
        size_bytes=size_bytes,
        sha256=digest,
        ffmpeg_cmd=reported_cmd,
    )


def render_gif_preview(
    spec: PreviewSpec,
    output_path: str | os.PathLike[str],
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    overwrite: bool = True,
) -> PreviewResult:
    """Render a palette-optimized looping GIF preview to `output_path` (.gif)."""
    return _render_preview(
        spec,
        output_path,
        "gif",
        timeout_s=timeout_s,
        probe_timeout_s=probe_timeout_s,
        overwrite=overwrite,
    )


def render_webp_preview(
    spec: PreviewSpec,
    output_path: str | os.PathLike[str],
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    overwrite: bool = True,
) -> PreviewResult:
    """Render a looping animated WebP preview to `output_path` (.webp)."""
    return _render_preview(
        spec,
        output_path,
        "webp",
        timeout_s=timeout_s,
        probe_timeout_s=probe_timeout_s,
        overwrite=overwrite,
    )
