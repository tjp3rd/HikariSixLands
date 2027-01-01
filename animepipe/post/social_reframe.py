"""post/social_reframe: deterministic FFmpeg multi-aspect reframer for social delivery.

compute_crop_rect(src_w, src_h, preset, focus_x=0.5, focus_y=0.5) returns the
largest crop rectangle of the target aspect ratio that fits inside a
src_w x src_h frame, as CropRect(x, y, width, height). All four values are even
(yuv420p needs even luma dimensions and even chroma-aligned offsets). The crop
is placed so the normalized focus point (focus_x, focus_y) lands at its center,
then shifted back inside the frame; focus values are clamped to [0.0, 1.0].

reframe_clip(src, dst, config) probes the source size with ffprobe, computes the
crop, and runs FFmpeg to crop, scale with Lanczos to the preset output size
(optionally never upscaling), force square pixels, and encode H.264 yuv420p
("-pix_fmt yuv420p") with "-movflags +faststart". Audio, if present, is copied
unchanged. Every FFmpeg and ffprobe call has an explicit, non-None timeout; a
timed-out or failed encode removes a partial destination file.

Output sizes (PRESET_SPECS): 16:9 -> 1920x1080, 9:16 -> 1080x1920,
1:1 -> 1080x1080, 4:5 -> 1080x1350.

The module is offline and deterministic: fixed encoder settings, bitexact
flags, one thread, stripped metadata, no clock reads, no network imports.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import Enum
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Any
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "DEFAULT_PROBE_TIMEOUT_S",
    "DEFAULT_TIMEOUT_S",
    "PRESET_SPECS",
    "AspectPreset",
    "CropRect",
    "PresetSpec",
    "ReframeConfig",
    "ReframeError",
    "ReframeResult",
    "build_reframe_args",
    "build_reframe_filter",
    "compute_crop_rect",
    "probe_video_size",
    "reframe_clip",
]

DEFAULT_TIMEOUT_S = 600.0
DEFAULT_PROBE_TIMEOUT_S = 60.0

_DET_GLOBAL = ("-nostdin", "-hide_banner", "-v", "error", "-bitexact")
_DET_OUT = (
    "-fflags", "+bitexact",
    "-flags:v", "+bitexact",
    "-flags:a", "+bitexact",
    "-map_metadata", "-1",
    "-threads", "1",
)


class ReframeError(RuntimeError):
    """Raised when a reframe preset, configuration, probe or encode is invalid."""


class AspectPreset(str, Enum):
    """Supported output aspect ratios."""

    LANDSCAPE_16_9 = "16:9"
    VERTICAL_9_16 = "9:16"
    SQUARE_1_1 = "1:1"
    PORTRAIT_4_5 = "4:5"


@dataclass(frozen=True)
class PresetSpec:
    """One locked output target: aspect ratio and default output size."""

    preset: AspectPreset
    ratio_w: int
    ratio_h: int
    out_width: int
    out_height: int

    @property
    def ratio(self) -> Fraction:
        return Fraction(self.ratio_w, self.ratio_h)

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset": self.preset.value,
            "ratio_w": self.ratio_w,
            "ratio_h": self.ratio_h,
            "out_width": self.out_width,
            "out_height": self.out_height,
        }


PRESET_SPECS: Mapping[AspectPreset, PresetSpec] = MappingProxyType({
    AspectPreset.LANDSCAPE_16_9: PresetSpec(AspectPreset.LANDSCAPE_16_9, 16, 9, 1920, 1080),
    AspectPreset.VERTICAL_9_16: PresetSpec(AspectPreset.VERTICAL_9_16, 9, 16, 1080, 1920),
    AspectPreset.SQUARE_1_1: PresetSpec(AspectPreset.SQUARE_1_1, 1, 1, 1080, 1080),
    AspectPreset.PORTRAIT_4_5: PresetSpec(AspectPreset.PORTRAIT_4_5, 4, 5, 1080, 1350),
})


@dataclass(frozen=True)
class CropRect:
    """Even-pixel crop rectangle in source coordinates."""

    x: int
    y: int
    width: int
    height: int

    def to_ffmpeg(self) -> str:
        return f"crop={self.width}:{self.height}:{self.x}:{self.y}"

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass(frozen=True)
class ReframeConfig:
    """Reframe request: target preset, focus point, encoder and timeout settings.

    out_width and out_height override the preset output size (both or neither,
    both even). allow_upscale=False caps the output at the crop size.
    """

    preset: AspectPreset | str = AspectPreset.VERTICAL_9_16
    focus_x: float = 0.5
    focus_y: float = 0.5
    out_width: int | None = None
    out_height: int | None = None
    allow_upscale: bool = True
    crf: int = 18
    encoder_preset: str = "medium"
    keep_audio: bool = True
    overwrite: bool = True
    timeout_s: float = DEFAULT_TIMEOUT_S
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset": _preset_of(self.preset).value,
            "focus_x": self.focus_x,
            "focus_y": self.focus_y,
            "out_width": self.out_width,
            "out_height": self.out_height,
            "allow_upscale": self.allow_upscale,
            "crf": self.crf,
            "encoder_preset": self.encoder_preset,
            "keep_audio": self.keep_audio,
            "overwrite": self.overwrite,
            "timeout_s": self.timeout_s,
            "probe_timeout_s": self.probe_timeout_s,
        }


@dataclass(frozen=True)
class ReframeResult:
    """Outcome of one reframe_clip call."""

    src: str
    dst: str
    preset: str
    src_width: int
    src_height: int
    crop: CropRect
    out_width: int
    out_height: int
    filter_graph: str
    ffmpeg_args: tuple[str, ...]
    sha256: str
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "src": self.src,
            "dst": self.dst,
            "preset": self.preset,
            "src_width": self.src_width,
            "src_height": self.src_height,
            "crop": self.crop.to_dict(),
            "out_width": self.out_width,
            "out_height": self.out_height,
            "filter_graph": self.filter_graph,
            "ffmpeg_args": list(self.ffmpeg_args),
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }


# --------------------------------------------------------------------------- validation


def _preset_of(preset: object) -> AspectPreset:
    if isinstance(preset, AspectPreset):
        return preset
    if isinstance(preset, str):
        try:
            return AspectPreset(preset.strip())
        except ValueError:
            pass
    allowed = ", ".join(p.value for p in AspectPreset)
    raise ReframeError(f"preset: expected one of {allowed}, got {preset!r}")


def get_preset_spec(preset: AspectPreset | str) -> PresetSpec:
    """Return the locked PresetSpec for a preset enum or its string value."""
    return PRESET_SPECS[_preset_of(preset)]


def _check_int(value: object, name: str, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReframeError(f"{name}: expected an integer, got {value!r}")
    if value < minimum or (maximum is not None and value > maximum):
        bound = f">= {minimum}" if maximum is None else f"in [{minimum}, {maximum}]"
        raise ReframeError(f"{name}: must be {bound}, got {value}")
    return value


def _check_even(value: object, name: str, minimum: int = 2) -> int:
    n = _check_int(value, name, minimum)
    if n % 2:
        raise ReframeError(f"{name}: must be even, got {n}")
    return n


def _check_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise ReframeError(f"{name}: expected a boolean, got {value!r}")
    return value


def _check_timeout(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReframeError(f"{name}: must be a positive finite number, got {value!r}")
    f = float(value)
    if not math.isfinite(f) or f <= 0:
        raise ReframeError(f"{name}: must be a positive finite number, got {value!r}")
    return f


def _clamp_focus(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReframeError(f"{name}: expected a number, got {value!r}")
    f = float(value)
    if not math.isfinite(f):
        raise ReframeError(f"{name}: must be finite, got {value!r}")
    return min(1.0, max(0.0, f))


def _path_arg(value: object, name: str) -> str:
    if not isinstance(value, (str, os.PathLike)):
        raise ReframeError(f"{name}: must be a path, got {value!r}")
    text = os.fspath(value)
    if isinstance(text, bytes):
        raise ReframeError(f"{name}: must be a text path, got bytes")
    if not text.strip():
        raise ReframeError(f"{name}: must not be empty")
    return text


def _check_config(config: object) -> ReframeConfig:
    if isinstance(config, Mapping):
        try:
            config = ReframeConfig(**dict(config))
        except TypeError as exc:
            raise ReframeError(f"config: {exc}") from exc
    if not isinstance(config, ReframeConfig):
        raise ReframeError(f"config: expected a ReframeConfig, got {type(config).__name__}")
    preset = _preset_of(config.preset)
    if (config.out_width is None) != (config.out_height is None):
        raise ReframeError("config: out_width and out_height must be set together")
    if config.out_width is not None:
        _check_even(config.out_width, "config.out_width")
        _check_even(config.out_height, "config.out_height")
    _check_int(config.crf, "config.crf", 0, 51)
    if not isinstance(config.encoder_preset, str) or not config.encoder_preset.strip():
        raise ReframeError(f"config.encoder_preset: expected a non-empty string, got {config.encoder_preset!r}")
    if not config.encoder_preset.replace("_", "").isalnum():
        raise ReframeError(f"config.encoder_preset: invalid value {config.encoder_preset!r}")
    for flag in ("allow_upscale", "keep_audio", "overwrite"):
        _check_bool(getattr(config, flag), f"config.{flag}")
    return replace(
        config,
        preset=preset,
        focus_x=_clamp_focus(config.focus_x, "config.focus_x"),
        focus_y=_clamp_focus(config.focus_y, "config.focus_y"),
        timeout_s=_check_timeout(config.timeout_s, "config.timeout_s"),
        probe_timeout_s=_check_timeout(config.probe_timeout_s, "config.probe_timeout_s"),
    )


# --------------------------------------------------------------------------- crop math


def _even_floor(value: int) -> int:
    return value - (value % 2)


def _round_half_up(value: float) -> int:
    return math.floor(value + 0.5)


def _place(focus: float, src: int, size: int) -> int:
    """Even offset that centers size on focus * src, clamped inside [0, src - size]."""
    desired = _round_half_up(focus * src - size / 2.0)
    limit = max(0, src - size)
    offset = min(limit, max(0, desired))
    offset = _even_floor(offset)
    if offset + size > src:
        offset = _even_floor(max(0, src - size))
    return offset


def compute_crop_rect(
    src_w: int,
    src_h: int,
    preset: AspectPreset | str,
    focus_x: float = 0.5,
    focus_y: float = 0.5,
) -> CropRect:
    """Return the largest even-pixel crop of the preset aspect inside src_w x src_h.

    focus_x and focus_y are normalized source coordinates clamped to [0.0, 1.0];
    the crop is centered on that point and shifted to stay inside the frame.
    """
    w = _check_int(src_w, "src_w", 2)
    h = _check_int(src_h, "src_h", 2)
    spec = get_preset_spec(preset)
    fx = _clamp_focus(focus_x, "focus_x")
    fy = _clamp_focus(focus_y, "focus_y")
    ew = _even_floor(w)
    eh = _even_floor(h)
    if ew * spec.ratio_h >= eh * spec.ratio_w:
        crop_h = eh
        crop_w = _even_floor(eh * spec.ratio_w // spec.ratio_h)
    else:
        crop_w = ew
        crop_h = _even_floor(ew * spec.ratio_h // spec.ratio_w)
    if crop_w < 2 or crop_h < 2:
        raise ReframeError(f"source {w}x{h} is too small to crop to {spec.preset.value}")
    return CropRect(
        x=_place(fx, w, crop_w),
        y=_place(fy, h, crop_h),
        width=crop_w,
        height=crop_h,
    )


def _output_size(cfg: ReframeConfig, crop: CropRect) -> tuple[int, int]:
    spec = get_preset_spec(cfg.preset)
    if cfg.out_width is not None and cfg.out_height is not None:
        out_w, out_h = cfg.out_width, cfg.out_height
        if out_w * spec.ratio_h != out_h * spec.ratio_w:
            raise ReframeError(
                f"config: output {out_w}x{out_h} does not match preset {spec.preset.value}"
            )
    else:
        out_w, out_h = spec.out_width, spec.out_height
    if not cfg.allow_upscale and (crop.width < out_w or crop.height < out_h):
        # Largest exact-ratio multiple (k * ratio_w, k * ratio_h) with even sides
        # that fits inside both the crop and the requested output size.
        k = min(crop.width // spec.ratio_w, crop.height // spec.ratio_h,
                out_w // spec.ratio_w, out_h // spec.ratio_h)
        while k >= 1 and ((k * spec.ratio_w) % 2 or (k * spec.ratio_h) % 2):
            k -= 1
        if k < 1:
            raise ReframeError(f"crop {crop.width}x{crop.height} is too small to reframe without upscaling")
        out_w, out_h = k * spec.ratio_w, k * spec.ratio_h
    return out_w, out_h


def build_reframe_filter(crop: CropRect, out_width: int, out_height: int) -> str:
    """Return the crop, Lanczos scale, square-pixel, yuv420p filter chain."""
    if not isinstance(crop, CropRect):
        raise ReframeError(f"crop: expected a CropRect, got {type(crop).__name__}")
    ow = _check_even(out_width, "out_width")
    oh = _check_even(out_height, "out_height")
    return f"{crop.to_ffmpeg()},scale={ow}:{oh}:flags=lanczos,setsar=1,format=yuv420p"


# --------------------------------------------------------------------------- execution


def _require_tool(tool: str) -> None:
    if shutil.which(tool) is None:
        raise ReframeError(f"{tool} is not available on PATH")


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
        raise ReframeError(f"command timed out after {timeout_s:g}s: {cmd[0]}") from exc
    except OSError as exc:
        raise ReframeError(f"could not start {cmd[0]}: {exc}") from exc


def _fail(proc: subprocess.CompletedProcess[bytes], tool: str) -> ReframeError:
    msg = proc.stderr.decode("utf-8", "replace").strip()[-2000:]
    return ReframeError(f"{tool} failed ({proc.returncode}): {msg}")


def probe_video_size(
    path: str | os.PathLike[str],
    *,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
) -> tuple[int, int]:
    """Return (width, height) of the first video stream, as displayed after rotation."""
    target = _path_arg(path, "path")
    timeout = _check_timeout(timeout_s, "timeout_s")
    if not Path(target).is_file():
        raise ReframeError(f"file not found: {Path(target).name}")
    _require_tool("ffprobe")
    proc = _run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height:stream_side_data=rotation",
            "-of", "json", target,
        ],
        timeout,
    )
    if proc.returncode != 0:
        raise _fail(proc, "ffprobe")
    try:
        info = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise ReframeError(f"ffprobe returned invalid JSON for {Path(target).name}") from exc
    streams = info.get("streams") if isinstance(info, dict) else None
    if not isinstance(streams, list) or not streams or not isinstance(streams[0], dict):
        raise ReframeError(f"no video stream found in {Path(target).name}")
    stream = streams[0]
    width, height = stream.get("width"), stream.get("height")
    if isinstance(width, bool) or isinstance(height, bool) or not isinstance(width, int) or not isinstance(height, int):
        raise ReframeError(f"ffprobe returned no frame size for {Path(target).name}")
    for side in stream.get("side_data_list") or []:
        rotation = side.get("rotation") if isinstance(side, dict) else None
        if isinstance(rotation, (int, float)) and abs(int(rotation)) % 180 == 90:
            width, height = height, width
            break
    return width, height


def build_reframe_args(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    config: ReframeConfig | Mapping[str, Any],
    crop: CropRect,
    out_width: int,
    out_height: int,
) -> list[str]:
    """Return the deterministic FFmpeg argument list for one reframe (not executed)."""
    cfg = _check_config(config)
    source = _path_arg(src, "src")
    dest = _path_arg(dst, "dst")
    args = [
        "ffmpeg",
        *_DET_GLOBAL,
        "-y" if cfg.overwrite else "-n",
        "-i", source,
        "-map", "0:v:0",
    ]
    if cfg.keep_audio:
        args += ["-map", "0:a:0?"]
    args += [
        "-sn",
        "-dn",
        "-vf", build_reframe_filter(crop, out_width, out_height),
        "-c:v", "libx264",
        "-preset", cfg.encoder_preset,
        "-crf", str(cfg.crf),
        "-pix_fmt", "yuv420p",
        "-threads", "1",
        "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
    ]
    if cfg.keep_audio:
        args += ["-c:a", "copy"]
    else:
        args += ["-an"]
    args += [
        "-movflags", "+faststart",
        *_DET_OUT,
        "-f", "mp4",
        dest,
    ]
    return args


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _remove_partial(dest: Path, existed_before: bool) -> None:
    if not existed_before and dest.exists():
        try:
            dest.unlink()
        except OSError:
            pass


def reframe_clip(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    config: ReframeConfig | Mapping[str, Any],
) -> ReframeResult:
    """Reframe src to dst for the configured aspect preset and return a ReframeResult.

    config may be a ReframeConfig or a mapping of ReframeConfig field names.
    Raises ReframeError on invalid input, timeout, or FFmpeg/ffprobe failure.
    """
    cfg = _check_config(config)
    source = _path_arg(src, "src")
    dest = _path_arg(dst, "dst")
    src_path = Path(source)
    dst_path = Path(dest)
    if not src_path.is_file():
        raise ReframeError(f"source file not found: {src_path.name}")
    if src_path.resolve() == dst_path.resolve():
        raise ReframeError("src and dst must be different files")
    if not dst_path.parent.is_dir():
        raise ReframeError(f"destination directory not found: {dst_path.parent.name}")
    existed = dst_path.exists()
    if existed and not cfg.overwrite:
        raise ReframeError(f"destination exists and overwrite is disabled: {dst_path.name}")
    if existed and not dst_path.is_file():
        raise ReframeError(f"destination is not a file: {dst_path.name}")

    src_w, src_h = probe_video_size(source, timeout_s=cfg.probe_timeout_s)
    crop = compute_crop_rect(src_w, src_h, cfg.preset, cfg.focus_x, cfg.focus_y)
    out_w, out_h = _output_size(cfg, crop)
    args = build_reframe_args(source, dest, cfg, crop, out_w, out_h)
    _require_tool("ffmpeg")
    try:
        proc = _run(args, cfg.timeout_s)
    except ReframeError:
        _remove_partial(dst_path, existed)
        raise
    if proc.returncode != 0 or not dst_path.is_file():
        _remove_partial(dst_path, existed)
        if proc.returncode != 0:
            raise _fail(proc, "ffmpeg")
        raise ReframeError(f"ffmpeg produced no output: {dst_path.name}")
    return ReframeResult(
        src=source,
        dst=dest,
        preset=_preset_of(cfg.preset).value,
        src_width=src_w,
        src_height=src_h,
        crop=crop,
        out_width=out_w,
        out_height=out_h,
        filter_graph=build_reframe_filter(crop, out_w, out_h),
        ffmpeg_args=tuple(args),
        sha256=_sha256(dst_path),
        size_bytes=dst_path.stat().st_size,
    )
