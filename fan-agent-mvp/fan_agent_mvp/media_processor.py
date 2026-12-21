"""Deterministic local media processing for the 30Tics Fan Agent Lean MVP.

Wraps the box ffmpeg / ffprobe binaries (list args, never shell=True)
plus Pillow. Every export fails closed: blocked voice audio is refused, silent
exports are asserted to carry zero audio streams, outputs are scanned for
C2PA / JUMBF provenance atoms, and output paths must be durable.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps

from fan_agent_mvp.config import ConfigError, validate_durable_path
from fan_agent_mvp.schemas import AudioMode, MediaArtifact

__all__ = [
    "C2PA_MARKERS",
    "MediaError",
    "assert_zero_audio",
    "cut_hook_clip",
    "cut_preview_gif",
    "export_small_preview_sheet",
    "export_thumbnail",
    "probe_media",
    "scan_c2pa_atoms",
]

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
PROBE_TIMEOUT_SEC = 30
FFMPEG_TIMEOUT_SEC = 300

MIN_CLIP_DURATION_SEC = 1.0
MAX_CLIP_DURATION_SEC = 15.0

C2PA_MARKERS: tuple[bytes, ...] = (b"c2pa", b"jumb", b"c2ma", b"c2cl")
_SCAN_CHUNK_BYTES = 1 << 20
_SCAN_OVERLAP_BYTES = 16

THUMBNAIL_QUALITIES: tuple[int, ...] = (92, 85, 75, 65)
SMALL_THUMB_SIZES: tuple[tuple[int, int], ...] = ((168, 94), (120, 68))
_SHEET_PADDING = 12
_SHEET_LABEL_BAND = 18
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})

_BLOCKED_VOICE_MSG = "Blocked voice audio cannot be exported for social"

# Color tags written as output options are not always propagated into the
# bitstream VUI, so the filter also stamps them explicitly.
_BT709_FILTER = "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709"
_BT709_OUTPUT_ARGS = (
    "-colorspace", "bt709",
    "-color_primaries", "bt709",
    "-color_trc", "bt709",
)  # fmt: skip

_ARTIFACT_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


class MediaError(RuntimeError):
    """Raised when media probing, processing or a media safety guard fails."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess[bytes]:
    try:
        proc = subprocess.run(
            args, capture_output=True, timeout=timeout, check=False, shell=False
        )
    except FileNotFoundError as exc:
        raise MediaError(f"{args[0]} binary not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"{args[0]} timed out after {timeout}s") from exc
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-5:]
        raise MediaError(f"{args[0]} failed (exit {proc.returncode}): {' | '.join(tail)}")
    return proc


def _require_source_file(source: Path) -> Path:
    try:
        src = validate_durable_path(Path(source))
    except ConfigError as exc:
        raise MediaError(f"unsafe source media path: {exc}") from exc
    if not src.is_file():
        raise MediaError(f"source media not found: {str(src)!r}")
    return src


def _prepare_output(source: Path, output_path: Path) -> Path:
    out = validate_durable_path(Path(output_path))
    if out.is_dir():
        raise MediaError(f"output path is a directory: {str(out)!r}")
    if Path(source).exists() and out.exists() and os.path.samefile(source, out):
        raise MediaError("output path must differ from the source path")
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MediaError(f"{name} must be a number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise MediaError(f"{name} must be finite")
    return number


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise MediaError(f"{name} must be a positive integer")
    return value


def _fmt_seconds(value: float) -> str:
    return f"{value:.6f}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_SCAN_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_id(kind: str, sha256: str, output_path: Path) -> str:
    stem = _ARTIFACT_ID_RE.sub("-", output_path.stem).strip("-") or "artifact"
    return f"{kind}-{stem}-{sha256[:12]}"


def _to_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------------------
# Probing and guards
# ---------------------------------------------------------------------------


def probe_media(path: Path) -> dict[str, Any]:
    """Probe a media file with ffprobe and return a structured summary."""
    target = _require_source_file(path)
    proc = _run(
        [FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(target)],
        PROBE_TIMEOUT_SEC,
    )
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise MediaError(f"ffprobe returned invalid JSON for {str(target)!r}") from exc
    if not isinstance(data, dict):
        raise MediaError(f"ffprobe returned unexpected data for {str(target)!r}")

    streams = [s for s in data.get("streams", []) if isinstance(s, dict)]
    videos = [
        s
        for s in streams
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    first = videos[0] if videos else {}
    fmt = data.get("format") if isinstance(data.get("format"), dict) else {}

    duration = _to_float(fmt.get("duration"))
    if duration is None:
        duration = _to_float(first.get("duration"))
    width = first.get("width")
    height = first.get("height")
    return {
        "width": int(width) if isinstance(width, int) else 0,
        "height": int(height) if isinstance(height, int) else 0,
        "duration_sec": float(duration) if duration is not None else 0.0,
        "video_streams": len(videos),
        "audio_streams": len(audios),
        "codec_name": first.get("codec_name"),
        "pix_fmt": first.get("pix_fmt"),
        "color_space": first.get("color_space"),
    }


def scan_c2pa_atoms(path: Path) -> bool:
    """Return True if any C2PA / JUMBF box marker appears in the file bytes."""
    target = Path(path)
    if not target.is_file():
        raise MediaError(f"media file not found: {str(target)!r}")
    tail = b""
    try:
        with open(target, "rb") as fh:
            while True:
                chunk = fh.read(_SCAN_CHUNK_BYTES)
                if not chunk:
                    return False
                window = tail + chunk
                if any(marker in window for marker in C2PA_MARKERS):
                    return True
                tail = window[-_SCAN_OVERLAP_BYTES:]
    except OSError as exc:
        raise MediaError(f"cannot read {str(target)!r}: {exc.strerror}") from exc


def assert_zero_audio(path: Path) -> None:
    """Fail closed unless the media carries exactly zero audio streams."""
    info = probe_media(path)
    if info["audio_streams"] != 0:
        raise MediaError(
            f"audio leak: {str(path)!r} has {info['audio_streams']} audio stream(s); "
            "silent export required"
        )


def _assert_no_c2pa(path: Path) -> None:
    if scan_c2pa_atoms(path):
        raise MediaError(f"C2PA/JUMBF provenance atom detected in {str(path)!r}")


def _build_artifact(
    *,
    source: Path,
    output: Path,
    kind: str,
    audio_mode: AudioMode,
    duration_override: float | None = None,
) -> MediaArtifact:
    info = probe_media(output)
    sha = sha256_file(output)
    duration = info["duration_sec"] if duration_override is None else duration_override
    width, height = info["width"], info["height"]
    if kind in {"thumbnail", "preview"} or width < 1 or height < 1:
        with Image.open(output) as img:
            width, height = img.size
    return MediaArtifact(
        artifact_id=_artifact_id(kind, sha, output),
        source_path=str(source),
        output_path=str(output),
        kind=kind,
        sha256=sha,
        size_bytes=output.stat().st_size,
        audio_mode=audio_mode,
        audio_streams=info["audio_streams"],
        has_c2pa=scan_c2pa_atoms(output),
        width=width,
        height=height,
        duration_sec=round(float(duration), 6),
    )


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------


def cut_hook_clip(
    source: Path,
    output_path: Path,
    *,
    start_sec: float = 0.0,
    duration_sec: float = 6.0,
    audio_mode: AudioMode = AudioMode.SILENT,
) -> MediaArtifact:
    """Cut a social hook clip (1-15 s) with metadata stripped and BT.709/yuv420p."""
    try:
        mode = AudioMode(audio_mode)
    except ValueError as exc:
        raise MediaError(f"unknown audio_mode {audio_mode!r}") from exc
    if mode == AudioMode.BLOCKED_VOICE:
        raise MediaError(_BLOCKED_VOICE_MSG)

    duration = _finite_number(duration_sec, "duration_sec")
    if not (MIN_CLIP_DURATION_SEC <= duration <= MAX_CLIP_DURATION_SEC):
        raise MediaError(
            f"duration_sec must be within [{MIN_CLIP_DURATION_SEC}, {MAX_CLIP_DURATION_SEC}]"
        )
    start = _finite_number(start_sec, "start_sec")
    if start < 0:
        raise MediaError("start_sec must be >= 0")

    src = _require_source_file(source)
    out = _prepare_output(src, output_path)
    src_info = probe_media(src)
    if src_info["video_streams"] < 1:
        raise MediaError(f"source has no video stream: {str(src)!r}")
    if mode == AudioMode.CLEARED_MUSIC and src_info["audio_streams"] < 1:
        raise MediaError("cleared_music export requires an audio stream in the source")

    args = [
        FFMPEG, "-nostdin", "-hide_banner", "-v", "error", "-y",
        "-ss", _fmt_seconds(start), "-i", str(src), "-t", _fmt_seconds(duration),
        "-map", "0:v:0",
    ]  # fmt: skip
    if mode == AudioMode.SILENT:
        args += ["-an"]
    else:
        args += [
            "-map", "0:a:0",
            "-af", "loudnorm=I=-14:TP=-1:LRA=11",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        ]  # fmt: skip
    args += [
        "-vf", _BT709_FILTER,
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p",
        *_BT709_OUTPUT_ARGS,
        "-fps_mode", "cfr",
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-movflags", "+faststart",
        str(out),
    ]  # fmt: skip
    _run(args, FFMPEG_TIMEOUT_SEC)

    if not out.is_file():
        raise MediaError(f"ffmpeg produced no output at {str(out)!r}")
    if mode == AudioMode.SILENT:
        assert_zero_audio(out)
    _assert_no_c2pa(out)
    return _build_artifact(source=src, output=out, kind="clip", audio_mode=mode)


def cut_preview_gif(
    source: Path,
    output_path: Path,
    *,
    start_sec: float = 0.0,
    duration_sec: float = 4.0,
    width: int = 480,
    fps: int = 12,
) -> MediaArtifact:
    """Render a palette-optimized, silent preview GIF (palettegen + paletteuse)."""
    duration = _finite_number(duration_sec, "duration_sec")
    if duration <= 0:
        raise MediaError("duration_sec must be > 0")
    start = _finite_number(start_sec, "start_sec")
    if start < 0:
        raise MediaError("start_sec must be >= 0")
    gif_width = _positive_int(width, "width")
    gif_fps = _positive_int(fps, "fps")

    src = _require_source_file(source)
    out = _prepare_output(src, output_path)
    if probe_media(src)["video_streams"] < 1:
        raise MediaError(f"source has no video stream: {str(src)!r}")

    graph = (
        f"[0:v:0]fps={gif_fps},scale={gif_width}:-2:flags=lanczos,split[a][b];"
        "[a]palettegen=stats_mode=diff[p];"
        "[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle[v]"
    )
    _run(
        [
            FFMPEG,
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-y",
            "-ss",
            _fmt_seconds(start),
            "-i",
            str(src),
            "-t",
            _fmt_seconds(duration),
            "-filter_complex",
            graph,
            "-map",
            "[v]",
            "-an",
            "-loop",
            "0",
            "-map_metadata",
            "-1",
            str(out),
        ],  # fmt: skip
        FFMPEG_TIMEOUT_SEC,
    )
    if not out.is_file():
        raise MediaError(f"ffmpeg produced no output at {str(out)!r}")
    assert_zero_audio(out)
    _assert_no_c2pa(out)
    return _build_artifact(source=src, output=out, kind="gif", audio_mode=AudioMode.SILENT)


def _load_frame(source: Path, timestamp_sec: float) -> Image.Image:
    if source.suffix.lower() in _IMAGE_SUFFIXES:
        try:
            with Image.open(source) as img:
                img.load()
                return ImageOps.exif_transpose(img).convert("RGB")
        except OSError as exc:
            raise MediaError(f"cannot open image {str(source)!r}: {exc}") from exc
    proc = _run(
        [
            FFMPEG,
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-ss",
            _fmt_seconds(timestamp_sec),
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "pipe:1",
        ],  # fmt: skip
        FFMPEG_TIMEOUT_SEC,
    )
    if not proc.stdout:
        raise MediaError(f"no frame decoded from {str(source)!r} at {timestamp_sec}s")
    with Image.open(io.BytesIO(proc.stdout)) as img:
        img.load()
        return img.convert("RGB")


def _letterbox(img: Image.Image, width: int, height: int) -> Image.Image:
    fitted = ImageOps.contain(img, (width, height), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (width, height), (0, 0, 0))
    canvas.paste(fitted, ((width - fitted.width) // 2, (height - fitted.height) // 2))
    return canvas


def export_thumbnail(
    source: Path,
    output_path: Path,
    *,
    timestamp_sec: float = 0.5,
    width: int = 1280,
    height: int = 720,
    max_bytes: int = 2_097_152,
) -> MediaArtifact:
    """Export a letterboxed JPEG thumbnail guaranteed to be < max_bytes."""
    ts = _finite_number(timestamp_sec, "timestamp_sec")
    if ts < 0:
        raise MediaError("timestamp_sec must be >= 0")
    thumb_w = _positive_int(width, "width")
    thumb_h = _positive_int(height, "height")
    limit = _positive_int(max_bytes, "max_bytes")

    src = _require_source_file(source)
    out = _prepare_output(src, output_path)
    frame = _letterbox(_load_frame(src, ts), thumb_w, thumb_h)

    size = 0
    for quality in THUMBNAIL_QUALITIES:
        frame.save(out, format="JPEG", quality=quality, optimize=True, progressive=False)
        size = out.stat().st_size
        if size < limit:
            break
    else:
        out.unlink(missing_ok=True)
        raise MediaError(
            f"thumbnail cannot be compressed below {limit} bytes (got {size} at quality "
            f"{THUMBNAIL_QUALITIES[-1]})"
        )
    _assert_no_c2pa(out)
    return _build_artifact(
        source=src,
        output=out,
        kind="thumbnail",
        audio_mode=AudioMode.SILENT,
        duration_override=0.0,
    )


def _center_crop_ratio(img: Image.Image, ratio_w: int, ratio_h: int) -> Image.Image:
    w, h = img.size
    if w * ratio_h >= h * ratio_w:  # wider than target -> crop sides
        crop_h = h
        crop_w = max(1, (h * ratio_w) // ratio_h)
    else:
        crop_w = w
        crop_h = max(1, (w * ratio_h) // ratio_w)
    left = (w - crop_w) // 2
    top = (h - crop_h) // 2
    return img.crop((left, top, left + crop_w, top + crop_h))


def export_small_preview_sheet(thumbnail_path: Path, output_path: Path) -> Path:
    """Build a deterministic sheet: 168x94 + 120x68 mobile thumbs + 4:5 center crop."""
    thumb_src = Path(thumbnail_path)
    if not thumb_src.is_file():
        raise MediaError(f"thumbnail not found: {str(thumb_src)!r}")
    out = _prepare_output(thumb_src, output_path)
    try:
        with Image.open(thumb_src) as img:
            img.load()
            base = img.convert("RGB")
    except OSError as exc:
        raise MediaError(f"cannot open thumbnail {str(thumb_src)!r}: {exc}") from exc

    panels: list[tuple[str, Image.Image]] = []
    for sw, sh in SMALL_THUMB_SIZES:
        panels.append((f"{sw}x{sh}", _letterbox(base, sw, sh)))
    crop = _center_crop_ratio(base, 4, 5)
    crop_display_h = 240
    crop_display_w = max(1, round(crop.width * crop_display_h / crop.height))
    panels.append(("4x5 crop", crop.resize((crop_display_w, crop_display_h), Image.LANCZOS)))

    content_h = max(p.height for _, p in panels)
    sheet_w = _SHEET_PADDING + sum(p.width + _SHEET_PADDING for _, p in panels)
    sheet_h = _SHEET_PADDING + content_h + _SHEET_LABEL_BAND + _SHEET_PADDING
    sheet = Image.new("RGB", (sheet_w, sheet_h), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    x = _SHEET_PADDING
    for label, panel in panels:
        y = _SHEET_PADDING + (content_h - panel.height) // 2
        sheet.paste(panel, (x, y))
        draw.text((x, _SHEET_PADDING + content_h + 3), label, fill=(230, 230, 230))
        x += panel.width + _SHEET_PADDING
    sheet.save(out, format="PNG", optimize=False, compress_level=9)
    return out
