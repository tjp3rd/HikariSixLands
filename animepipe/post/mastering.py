"""post/mastering: deterministic delivery mastering profiles (FFmpeg arg builders + ffprobe validators).

Pure standard library, offline ($0) and deterministic. Four locked delivery profiles:

  - ``youtube_1080p_24``: 1920x1080, 24 fps CFR, H.264 High, yuv420p, AAC 384k stereo.
  - ``youtube_4k_24``: 3840x2160, 24 fps CFR, H.264 High, yuv420p, AAC 384k stereo.
  - ``shorts_vertical_1080x1920``: 1080x1920, 24 fps CFR, H.264 High, yuv420p, AAC 192k stereo.
  - ``dailies_proxy_720p``: 1280x720, 24 fps CFR, H.264 Main, yuv420p, AAC 128k stereo.

Every profile letterboxes (scale to fit, pad with black) so the source aspect ratio is
never stretched, forces square pixels (``setsar=1``), constant 24 fps (``fps=24`` plus
``-fps_mode cfr``) and tags BT.709 colour. Every FFmpeg call uses ``-nostdin -bitexact``
and writes with ``-fflags +bitexact``, ``-flags:v +bitexact``, ``-flags:a +bitexact``,
``-map_metadata -1`` and ``-threads 1`` so no encoder tag or timestamp is stored and the
encode is repeatable. Audio is mapped optionally (``0:a:0?``), so silent sources master
cleanly into video-only files.

``build_mastering_args`` only returns the argument list. ``run_mastering`` executes it
with an explicit subprocess timeout, then (by default) validates the output with
ffprobe against the profile: resolution, pixel format, constant frame rate, square
sample aspect ratio, codec, profile and audio layout.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "DEFAULT_FPS",
    "DEFAULT_PROBE_TIMEOUT_S",
    "DEFAULT_TIMEOUT_S",
    "PROFILE_NAMES",
    "PROFILES",
    "MasteringError",
    "MasteringProfile",
    "MasteringReport",
    "MasteringValidation",
    "build_mastering_args",
    "build_scale_pad_filter",
    "get_mastering_profile",
    "list_mastering_profiles",
    "probe_mastering_output",
    "run_mastering",
    "validate_cfr",
    "validate_mastering_output",
    "validate_pixel_format",
    "validate_sar",
]

DEFAULT_FPS = 24
DEFAULT_TIMEOUT_S = 600.0
DEFAULT_PROBE_TIMEOUT_S = 60.0

_DET_GLOBAL = ["-nostdin", "-hide_banner", "-v", "error", "-bitexact"]
_DET_OUT = [
    "-fflags", "+bitexact",
    "-flags:v", "+bitexact",
    "-flags:a", "+bitexact",
    "-map_metadata", "-1",
    "-threads", "1",
]
_FPS_TOLERANCE = 1e-3


class MasteringError(RuntimeError):
    """Raised when a mastering profile, argument, probe or encode is invalid."""


@dataclass(frozen=True)
class MasteringProfile:
    """One locked delivery target."""

    name: str
    width: int
    height: int
    fps: int = DEFAULT_FPS
    pix_fmt: str = "yuv420p"
    sample_aspect_ratio: str = "1:1"
    video_codec: str = "libx264"
    video_profile: str = "high"
    crf: int = 18
    preset: str = "slow"
    audio_codec: str = "aac"
    audio_bitrate: str = "384k"
    audio_sample_rate_hz: int = 48000
    audio_channels: int = 2
    container: str = "mp4"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable copy of the profile."""
        return {
            "name": self.name,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "pix_fmt": self.pix_fmt,
            "sample_aspect_ratio": self.sample_aspect_ratio,
            "video_codec": self.video_codec,
            "video_profile": self.video_profile,
            "crf": self.crf,
            "preset": self.preset,
            "audio_codec": self.audio_codec,
            "audio_bitrate": self.audio_bitrate,
            "audio_sample_rate_hz": self.audio_sample_rate_hz,
            "audio_channels": self.audio_channels,
            "container": self.container,
        }


_PROFILE_LIST = (
    MasteringProfile(name="youtube_1080p_24", width=1920, height=1080),
    MasteringProfile(name="youtube_4k_24", width=3840, height=2160),
    MasteringProfile(
        name="shorts_vertical_1080x1920", width=1080, height=1920, audio_bitrate="192k"
    ),
    MasteringProfile(
        name="dailies_proxy_720p",
        width=1280,
        height=720,
        video_profile="main",
        crf=23,
        preset="veryfast",
        audio_bitrate="128k",
    ),
)

PROFILES: Mapping[str, MasteringProfile] = {p.name: p for p in _PROFILE_LIST}
PROFILE_NAMES: tuple[str, ...] = tuple(p.name for p in _PROFILE_LIST)


@dataclass(frozen=True)
class MasteringValidation:
    """Result of checking a mastered file against its profile."""

    profile: str
    passed: bool
    checks: dict[str, bool] = field(default_factory=dict)
    issues: tuple[str, ...] = ()
    facts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "passed": self.passed,
            "checks": dict(sorted(self.checks.items())),
            "issues": list(self.issues),
            "facts": dict(sorted(self.facts.items())),
        }


@dataclass(frozen=True)
class MasteringReport:
    """Result of ``run_mastering``."""

    profile: str
    output_path: str
    ffmpeg_cmd: tuple[str, ...]
    validation: MasteringValidation | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "output_path": self.output_path,
            "ffmpeg_cmd": list(self.ffmpeg_cmd),
            "validation": None if self.validation is None else self.validation.to_dict(),
        }


# --------------------------------------------------------------------------- profiles


def list_mastering_profiles() -> tuple[str, ...]:
    """Return the locked profile names in a stable order."""
    return PROFILE_NAMES


def get_mastering_profile(profile: str | MasteringProfile) -> MasteringProfile:
    """Resolve a profile name (or pass through a ``MasteringProfile``)."""
    if isinstance(profile, MasteringProfile):
        return profile
    if not isinstance(profile, str):
        raise MasteringError(f"profile must be a name or MasteringProfile, got {profile!r}")
    try:
        return PROFILES[profile]
    except KeyError:
        raise MasteringError(
            f"unknown mastering profile {profile!r}; expected one of {list(PROFILE_NAMES)}"
        ) from None


# --------------------------------------------------------------------------- arg builders


def _path_arg(value: str | os.PathLike[str], label: str) -> str:
    try:
        text = os.fspath(value)
    except TypeError:
        raise MasteringError(f"{label} must be a path, got {value!r}") from None
    if isinstance(text, bytes):
        raise MasteringError(f"{label} must be a text path, got bytes")
    if not text.strip():
        raise MasteringError(f"{label} must not be empty")
    return text


def _check_timeout(timeout_s: float, label: str = "timeout_s") -> float:
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
        raise MasteringError(f"{label} must be a positive finite number, got {timeout_s!r}")
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise MasteringError(f"{label} must be a positive finite number, got {timeout_s!r}")
    return float(timeout_s)


def build_scale_pad_filter(profile: str | MasteringProfile) -> str:
    """Return the letterbox + square-pixel + 24 fps CFR video filter for a profile."""
    p = get_mastering_profile(profile)
    w, h = p.width, p.height
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"setsar=1,fps={p.fps},format={p.pix_fmt}"
    )


def build_mastering_args(
    input_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    profile: str | MasteringProfile,
    *,
    overwrite: bool = True,
) -> list[str]:
    """Return the deterministic FFmpeg argument list that masters ``input_path``.

    The list is not executed. ``overwrite=False`` uses ``-n`` so an existing output is
    never replaced.
    """
    p = get_mastering_profile(profile)
    src = _path_arg(input_path, "input_path")
    dst = _path_arg(output_path, "output_path")
    if Path(src).resolve() == Path(dst).resolve():
        raise MasteringError("input_path and output_path must be different files")
    if not isinstance(overwrite, bool):
        raise MasteringError(f"overwrite must be a bool, got {overwrite!r}")
    return [
        "ffmpeg",
        *_DET_GLOBAL,
        "-y" if overwrite else "-n",
        "-i", src,
        "-map", "0:v:0",
        "-map", "0:a:0?",
        "-sn",
        "-dn",
        "-vf", build_scale_pad_filter(p),
        "-fps_mode", "cfr",
        "-r", str(p.fps),
        "-c:v", p.video_codec,
        "-preset", p.preset,
        "-crf", str(p.crf),
        "-profile:v", p.video_profile,
        "-pix_fmt", p.pix_fmt,
        "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
        "-colorspace", "bt709",
        "-color_primaries", "bt709",
        "-color_trc", "bt709",
        "-c:a", p.audio_codec,
        "-b:a", p.audio_bitrate,
        "-ar", str(p.audio_sample_rate_hz),
        "-ac", str(p.audio_channels),
        "-movflags", "+faststart",
        *_DET_OUT,
        "-f", p.container,
        dst,
    ]


# --------------------------------------------------------------------------- execution


def _require_tool(tool: str) -> None:
    if shutil.which(tool) is None:
        raise MasteringError(f"{tool} is not available on PATH")


def _run(cmd: list[str], timeout_s: float) -> subprocess.CompletedProcess[bytes]:
    try:
        proc = subprocess.run(
            pin_ffmpeg_args(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise MasteringError(f"command timed out after {timeout_s:g}s: {cmd[0]}") from exc
    except OSError as exc:
        raise MasteringError(f"could not start {cmd[0]}: {exc}") from exc
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()[-2000:]
        raise MasteringError(f"command failed ({proc.returncode}): {cmd[0]}\n{msg}")
    return proc


def probe_mastering_output(
    path: str | os.PathLike[str],
    *,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
) -> dict[str, Any]:
    """Return the ffprobe JSON (streams + format) for ``path``."""
    target = _path_arg(path, "path")
    timeout = _check_timeout(timeout_s)
    if not Path(target).is_file():
        raise MasteringError(f"file not found: {Path(target).name}")
    _require_tool("ffprobe")
    proc = _run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", target],
        timeout,
    )
    try:
        info = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise MasteringError(f"ffprobe returned invalid JSON for {Path(target).name}") from exc
    if not isinstance(info, dict):
        raise MasteringError(f"ffprobe returned unexpected data for {Path(target).name}")
    return info


def run_mastering(
    input_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    profile: str | MasteringProfile,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    overwrite: bool = True,
    validate: bool = True,
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
) -> MasteringReport:
    """Master ``input_path`` to ``output_path`` with an explicit subprocess timeout.

    Raises ``MasteringError`` on timeout, encode failure, or (when ``validate`` is true)
    a failed profile validation.
    """
    p = get_mastering_profile(profile)
    timeout = _check_timeout(timeout_s)
    probe_timeout = _check_timeout(probe_timeout_s, "probe_timeout_s")
    cmd = build_mastering_args(input_path, output_path, p, overwrite=overwrite)
    src = Path(os.fspath(input_path))
    dst = Path(os.fspath(output_path))
    if not src.is_file():
        raise MasteringError(f"input file not found: {src.name}")
    if dst.exists() and not overwrite:
        raise MasteringError(f"output already exists and overwrite is false: {dst.name}")
    if not dst.parent.is_dir():
        raise MasteringError(f"output directory not found: {dst.parent.name}")
    _require_tool("ffmpeg")
    _run(cmd, timeout)
    if not dst.is_file():
        raise MasteringError(f"ffmpeg produced no output: {dst.name}")
    validation: MasteringValidation | None = None
    if validate:
        validation = validate_mastering_output(dst, p, timeout_s=probe_timeout)
        if not validation.passed:
            raise MasteringError(
                f"mastered output failed {p.name} validation: " + "; ".join(validation.issues)
            )
    return MasteringReport(
        profile=p.name,
        output_path=os.fspath(output_path),
        ffmpeg_cmd=tuple(cmd),
        validation=validation,
    )


# --------------------------------------------------------------------------- validators


def _video_stream(info: Mapping[str, Any]) -> Mapping[str, Any]:
    streams = info.get("streams")
    if isinstance(streams, list):
        for s in streams:
            if isinstance(s, Mapping) and s.get("codec_type") == "video":
                return s
    raise MasteringError("no video stream found")


def _audio_stream(info: Mapping[str, Any]) -> Mapping[str, Any] | None:
    streams = info.get("streams")
    if isinstance(streams, list):
        for s in streams:
            if isinstance(s, Mapping) and s.get("codec_type") == "audio":
                return s
    return None


def _parse_rate(value: Any) -> Fraction | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value <= 0:
            return None
        return Fraction(value).limit_denominator(100000)
    if not isinstance(value, str):
        return None
    text = value.strip().replace(":", "/")
    try:
        rate = Fraction(text)
    except (ValueError, ZeroDivisionError):
        return None
    return rate if rate > 0 else None


def _stream_of(info_or_stream: Mapping[str, Any]) -> Mapping[str, Any]:
    """Accept either an ffprobe JSON document or a single video stream dict."""
    if not isinstance(info_or_stream, Mapping):
        raise MasteringError(f"expected an ffprobe mapping, got {type(info_or_stream).__name__}")
    if "streams" in info_or_stream:
        return _video_stream(info_or_stream)
    return info_or_stream


def validate_pixel_format(
    info_or_stream: Mapping[str, Any], profile: str | MasteringProfile
) -> bool:
    """True when the video stream pixel format equals the profile pixel format."""
    p = get_mastering_profile(profile)
    return _stream_of(info_or_stream).get("pix_fmt") == p.pix_fmt


def validate_cfr(info_or_stream: Mapping[str, Any], profile: str | MasteringProfile) -> bool:
    """True when r_frame_rate and avg_frame_rate both equal the profile frame rate."""
    p = get_mastering_profile(profile)
    stream = _stream_of(info_or_stream)
    r = _parse_rate(stream.get("r_frame_rate"))
    a = _parse_rate(stream.get("avg_frame_rate"))
    if r is None or a is None:
        return False
    target = Fraction(p.fps)
    tol = Fraction(_FPS_TOLERANCE).limit_denominator(1000000)
    return abs(r - a) <= tol and abs(r - target) <= tol and abs(a - target) <= tol


def validate_sar(info_or_stream: Mapping[str, Any], profile: str | MasteringProfile) -> bool:
    """True when the sample aspect ratio is the profile SAR (square pixels, 1:1)."""
    p = get_mastering_profile(profile)
    stream = _stream_of(info_or_stream)
    got = _parse_rate(stream.get("sample_aspect_ratio"))
    want = _parse_rate(p.sample_aspect_ratio)
    return got is not None and want is not None and got == want


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def validate_mastering_output(
    path_or_probe: str | os.PathLike[str] | Mapping[str, Any],
    profile: str | MasteringProfile,
    *,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    require_audio: bool = False,
) -> MasteringValidation:
    """Check a mastered file (path) or ffprobe JSON against a profile.

    Checks: resolution, pixel format, constant frame rate, square pixels, video codec
    (h264), H.264 profile, and audio layout when audio is present (or required).
    """
    p = get_mastering_profile(profile)
    if isinstance(path_or_probe, Mapping):
        info: Mapping[str, Any] = path_or_probe
    else:
        info = probe_mastering_output(path_or_probe, timeout_s=timeout_s)
    video = _video_stream(info)
    audio = _audio_stream(info)

    width = _int_or_none(video.get("width"))
    height = _int_or_none(video.get("height"))
    expected_codec = "h264" if p.video_codec == "libx264" else p.video_codec
    checks: dict[str, bool] = {
        "resolution": width == p.width and height == p.height,
        "pixel_format": validate_pixel_format(video, p),
        "cfr": validate_cfr(video, p),
        "sar": validate_sar(video, p),
        "video_codec": video.get("codec_name") == expected_codec,
        "video_profile": str(video.get("profile", "")).lower() == p.video_profile,
    }
    issues: list[str] = []
    if not checks["resolution"]:
        issues.append(f"resolution {width}x{height} != {p.width}x{p.height}")
    if not checks["pixel_format"]:
        issues.append(f"pix_fmt {video.get('pix_fmt')!r} != {p.pix_fmt!r}")
    if not checks["cfr"]:
        issues.append(
            f"not {p.fps} fps CFR (r_frame_rate={video.get('r_frame_rate')!r}, "
            f"avg_frame_rate={video.get('avg_frame_rate')!r})"
        )
    if not checks["sar"]:
        issues.append(
            f"sample_aspect_ratio {video.get('sample_aspect_ratio')!r} != {p.sample_aspect_ratio!r}"
        )
    if not checks["video_codec"]:
        issues.append(f"video codec {video.get('codec_name')!r} != {expected_codec!r}")
    if not checks["video_profile"]:
        issues.append(f"video profile {video.get('profile')!r} != {p.video_profile!r}")

    facts: dict[str, Any] = {
        "width": width,
        "height": height,
        "pix_fmt": video.get("pix_fmt"),
        "r_frame_rate": video.get("r_frame_rate"),
        "avg_frame_rate": video.get("avg_frame_rate"),
        "sample_aspect_ratio": video.get("sample_aspect_ratio"),
        "video_codec": video.get("codec_name"),
        "video_profile": video.get("profile"),
        "has_audio": audio is not None,
    }
    if audio is None:
        checks["audio"] = not require_audio
        if require_audio:
            issues.append("audio stream required but missing")
    else:
        rate = _int_or_none(audio.get("sample_rate"))
        channels = _int_or_none(audio.get("channels"))
        checks["audio"] = (
            audio.get("codec_name") == p.audio_codec
            and rate == p.audio_sample_rate_hz
            and channels == p.audio_channels
        )
        facts["audio_codec"] = audio.get("codec_name")
        facts["audio_sample_rate_hz"] = rate
        facts["audio_channels"] = channels
        if not checks["audio"]:
            issues.append(
                f"audio {audio.get('codec_name')!r} {rate} Hz {channels} ch != "
                f"{p.audio_codec!r} {p.audio_sample_rate_hz} Hz {p.audio_channels} ch"
            )
    return MasteringValidation(
        profile=p.name,
        passed=all(checks.values()),
        checks=checks,
        issues=tuple(issues),
        facts=facts,
    )
