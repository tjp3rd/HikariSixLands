"""post/teaser_cutdown: deterministic 15 s / 30 s / 60 s teaser and trailer cutdown builder.

plan_cutdown_segments(shots, target_s) picks and trims segments from an ordered
shot list so the segments add up to exactly ``target_s`` seconds on a fixed
frame grid (24 fps by default). Planning works in whole frames, so it is free of
floating-point drift and gives the same result on every run.

Shot entries are dicts in timeline order:
  - shot_id (str, required): unique identifier.
  - path or source_path (str, required): media file for the shot.
  - duration_s (number, required, > 0): usable shot length in seconds.
  - priority (number, optional, default 0): higher means more important for a teaser.
  - source_in_s (number, optional, default 0): offset in the media file where the
    usable shot begins.

Selection rules (deterministic):
  1. If every shot together is shorter than the target, planning fails.
  2. If every shot together fits the target exactly (to the frame), every shot is
     kept whole.
  3. Otherwise a spread of shots is chosen: the shot count aims for a preferred
     segment length per target (2.5 s for 15 s, 3 s for 30 s, 4 s for 60 s), no
     segment is planned shorter than 0.5 s, and the chosen shots are spaced evenly
     across the timeline so the teaser samples the start, middle and end. A single
     chosen shot is the highest-priority shot (ties go to the earliest).
  4. If the chosen shots do not hold enough footage, more shots are added, highest
     priority first and then earliest first, until they do.
  5. The target frames are shared out as evenly as possible, capped by each shot's
     length, and any leftover frames go to shots that still have spare footage, in
     timeline order. Each segment is taken from the start of its shot.

build_teaser_cutdown(spec, output_path) renders the planned segments with one
FFmpeg call: each segment is trimmed, conformed to one frame rate, size and pixel
format, and joined with the concat filter. Audio is kept when every source has an
audio stream (resampled to 48 kHz stereo); otherwise the output is video only.
When spec.fade_to_black is true, the last spec.fade_s seconds fade to black (and
the audio fades out) inside the target length. FFmpeg runs with bitexact flags
and a single encoding thread, and the output is probed afterwards to confirm its
length matches the target within one frame.

The module is offline: it imports no network client. Every subprocess call passes
an explicit timeout, and no streaming pipe loop is used.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "CUTDOWN_FPS",
    "MIN_SEGMENT_S",
    "PREFERRED_SEGMENT_S",
    "TARGET_DURATIONS_S",
    "CutdownError",
    "CutdownResult",
    "CutdownSegment",
    "CutdownSpec",
    "build_teaser_cutdown",
    "plan_cutdown_segments",
]

TARGET_DURATIONS_S: tuple[float, ...] = (15.0, 30.0, 60.0)
CUTDOWN_FPS = 24
MIN_SEGMENT_S = 0.5
PREFERRED_SEGMENT_S: dict[float, float] = {15.0: 2.5, 30.0: 3.0, 60.0: 4.0}

DEFAULT_TIMEOUT_S = 600.0
DEFAULT_PROBE_TIMEOUT_S = 60.0
AUDIO_SAMPLE_RATE_HZ = 48000

_EPS_FRAMES = 1e-6
_DET_GLOBAL = ["-nostdin", "-hide_banner", "-v", "error", "-bitexact"]
_DET_OUT = [
    "-fflags", "+bitexact",
    "-flags:v", "+bitexact",
    "-flags:a", "+bitexact",
]


class CutdownError(ValueError):
    """Raised when a cutdown cannot be planned or rendered."""


# --------------------------------------------------------------------------- validation


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _as_float(value: object) -> float:
    return float(cast(float, value))


def _validated_target(target_s: object) -> float:
    if not _is_number(target_s):
        raise CutdownError(f"target_s: expected a number, got {target_s!r}")
    target = _as_float(target_s)
    if target not in TARGET_DURATIONS_S:
        allowed = ", ".join(f"{t:g}" for t in TARGET_DURATIONS_S)
        raise CutdownError(f"target_s: must be one of {allowed} seconds, got {target_s!r}")
    return target


def _check_fps(fps: object) -> int:
    if isinstance(fps, bool) or not isinstance(fps, int) or not 1 <= fps <= 240:
        raise CutdownError(f"fps: expected an integer in [1, 240], got {fps!r}")
    return fps


def _check_timeout(value: object, name: str) -> float:
    if not _is_number(value) or _as_float(value) <= 0.0:
        raise CutdownError(f"{name}: expected a positive number of seconds, got {value!r}")
    return _as_float(value)


def _check_dimension(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 2 or value % 2:
        raise CutdownError(f"{name}: expected an even integer >= 2, got {value!r}")
    return value


def _path_arg(value: object, name: str) -> str:
    if isinstance(value, str):
        text = value
    elif isinstance(value, os.PathLike):
        raw = os.fspath(value)
        if not isinstance(raw, str):
            raise CutdownError(f"{name}: expected a text path")
        text = raw
    else:
        raise CutdownError(f"{name}: expected a path, got {type(value).__name__}")
    if not text:
        raise CutdownError(f"{name}: must not be empty")
    return text


@dataclass(frozen=True)
class _Shot:
    shot_id: str
    source_path: str
    source_in_s: float
    frames: int
    priority: float
    index: int


def _parse_shots(shots: object, fps: int) -> list[_Shot]:
    if isinstance(shots, (str, bytes)) or not isinstance(shots, Sequence):
        raise CutdownError("shots: expected a sequence of shot dicts")
    if len(shots) == 0:
        raise CutdownError("shots: must contain at least one shot")
    parsed: list[_Shot] = []
    seen: set[str] = set()
    for index, entry in enumerate(shots):
        label = f"shots[{index}]"
        if not isinstance(entry, Mapping):
            raise CutdownError(f"{label}: expected a dict, got {type(entry).__name__}")
        shot_id = entry.get("shot_id")
        if not isinstance(shot_id, str) or not shot_id.strip():
            raise CutdownError(f"{label}.shot_id: expected a non-empty string")
        if shot_id in seen:
            raise CutdownError(f"{label}.shot_id: duplicate shot_id {shot_id!r}")
        seen.add(shot_id)
        if "source_path" in entry:
            path = _path_arg(entry["source_path"], f"{label}.source_path")
        elif "path" in entry:
            path = _path_arg(entry["path"], f"{label}.path")
        else:
            raise CutdownError(f"{label}: missing 'path' (or 'source_path')")
        duration = entry.get("duration_s")
        if not _is_number(duration) or _as_float(duration) <= 0.0:
            raise CutdownError(f"{label}.duration_s: expected a positive number, got {duration!r}")
        priority = entry.get("priority", 0.0)
        if not _is_number(priority):
            raise CutdownError(f"{label}.priority: expected a number, got {priority!r}")
        source_in = entry.get("source_in_s", 0.0)
        if not _is_number(source_in) or _as_float(source_in) < 0.0:
            raise CutdownError(f"{label}.source_in_s: expected a number >= 0, got {source_in!r}")
        frames = int(math.floor(_as_float(duration) * fps + _EPS_FRAMES))
        if frames < 1:
            raise CutdownError(f"{label}.duration_s: shorter than one frame at {fps} fps")
        parsed.append(
            _Shot(
                shot_id=shot_id,
                source_path=path,
                source_in_s=_as_float(source_in),
                frames=frames,
                priority=_as_float(priority),
                index=index,
            )
        )
    return parsed


# --------------------------------------------------------------------------- data types


@dataclass(frozen=True)
class CutdownSegment:
    """One trimmed piece of one shot, placed on the cutdown timeline."""

    shot_id: str
    source_path: str
    source_in_s: float
    source_out_s: float
    duration_s: float
    timeline_start_s: float
    frame_count: int
    source_index: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "source_path": self.source_path,
            "source_in_s": self.source_in_s,
            "source_out_s": self.source_out_s,
            "duration_s": self.duration_s,
            "timeline_start_s": self.timeline_start_s,
            "frame_count": self.frame_count,
            "source_index": self.source_index,
        }


@dataclass(frozen=True)
class CutdownSpec:
    """Inputs and options for one teaser cutdown."""

    shots: tuple[Mapping[str, Any], ...]
    target_s: float
    fade_to_black: bool = False
    fade_s: float = 1.0
    fps: int = CUTDOWN_FPS
    width: int | None = None
    height: int | None = None
    include_audio: bool = True

    def __post_init__(self) -> None:
        raw_shots: object = self.shots
        if isinstance(raw_shots, (str, bytes)) or not isinstance(raw_shots, Sequence):
            raise CutdownError("shots: expected a sequence of shot dicts")
        copied = tuple(dict(s) if isinstance(s, Mapping) else s for s in raw_shots)
        object.__setattr__(self, "shots", copied)
        target = _validated_target(self.target_s)
        object.__setattr__(self, "target_s", target)
        if not isinstance(self.fade_to_black, bool):
            raise CutdownError(f"fade_to_black: expected a boolean, got {self.fade_to_black!r}")
        if not _is_number(self.fade_s) or self.fade_s <= 0.0:
            raise CutdownError(f"fade_s: expected a positive number, got {self.fade_s!r}")
        if self.fade_to_black and self.fade_s > target:
            raise CutdownError("fade_s: must not be longer than target_s")
        _check_fps(self.fps)
        _check_dimension(self.width, "width")
        _check_dimension(self.height, "height")
        if (self.width is None) != (self.height is None):
            raise CutdownError("width and height must be set together")
        if not isinstance(self.include_audio, bool):
            raise CutdownError(f"include_audio: expected a boolean, got {self.include_audio!r}")


@dataclass(frozen=True)
class CutdownResult:
    """Outcome of a rendered teaser cutdown."""

    output_path: str
    target_s: float
    duration_s: float
    fps: int
    width: int
    height: int
    has_audio: bool
    fade_to_black: bool
    segments: tuple[CutdownSegment, ...]
    ffmpeg_cmd: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": self.output_path,
            "target_s": self.target_s,
            "duration_s": self.duration_s,
            "fps": self.fps,
            "width": self.width,
            "height": self.height,
            "has_audio": self.has_audio,
            "fade_to_black": self.fade_to_black,
            "segments": [s.to_dict() for s in self.segments],
            "ffmpeg_cmd": list(self.ffmpeg_cmd),
        }


# --------------------------------------------------------------------------- planning


def _spaced_indices(n: int, k: int) -> list[int]:
    if k >= n:
        return list(range(n))
    chosen: list[int] = []
    used: set[int] = set()
    for i in range(k):
        idx = int(round(i * (n - 1) / (k - 1)))
        if idx in used:
            for dist in range(1, n):
                near = [c for c in (idx - dist, idx + dist) if 0 <= c < n and c not in used]
                if near:
                    idx = near[0]
                    break
        used.add(idx)
        chosen.append(idx)
    return sorted(chosen)


def _allocate(selected: list[_Shot], target_frames: int) -> list[int]:
    k = len(selected)
    base, extra = divmod(target_frames, k)
    alloc = [min(base + (1 if i < extra else 0), s.frames) for i, s in enumerate(selected)]
    deficit = target_frames - sum(alloc)
    while deficit > 0:
        progressed = False
        for i, s in enumerate(selected):
            spare = s.frames - alloc[i]
            if spare > 0:
                take = min(spare, deficit)
                alloc[i] += take
                deficit -= take
                progressed = True
                if deficit == 0:
                    break
        if not progressed:
            raise CutdownError("selected shots do not hold enough footage for the target")
    return alloc


def plan_cutdown_segments(
    shots: Sequence[Mapping[str, Any]],
    target_s: float,
    *,
    fps: int = CUTDOWN_FPS,
) -> tuple[CutdownSegment, ...]:
    """Select and trim shot segments so they add up to exactly ``target_s`` seconds."""
    target = _validated_target(target_s)
    rate = _check_fps(fps)
    parsed = _parse_shots(shots, rate)
    target_frames = int(round(target * rate))
    total = sum(s.frames for s in parsed)
    if total < target_frames:
        raise CutdownError(
            f"insufficient footage: shots hold {total} frames, target needs {target_frames} at {rate} fps"
        )

    if total == target_frames:
        selected = list(parsed)
    else:
        n = len(parsed)
        preferred_frames = PREFERRED_SEGMENT_S[target] * rate
        min_frames = max(1, int(round(MIN_SEGMENT_S * rate)))
        k = max(1, int(round(target_frames / preferred_frames)))
        k = min(k, n, max(1, target_frames // min_frames))
        if k == 1:
            best = min(parsed, key=lambda s: (-s.priority, s.index))
            chosen = {best.index}
        else:
            chosen = set(_spaced_indices(n, k))
        if sum(parsed[i].frames for i in chosen) < target_frames:
            rest = sorted(
                (s for s in parsed if s.index not in chosen), key=lambda s: (-s.priority, s.index)
            )
            for s in rest:
                if sum(parsed[i].frames for i in chosen) >= target_frames:
                    break
                chosen.add(s.index)
        selected = [parsed[i] for i in sorted(chosen)]

    alloc = _allocate(selected, target_frames)
    segments: list[CutdownSegment] = []
    cursor = 0
    for shot, frames in zip(selected, alloc, strict=True):
        start = shot.source_in_s
        segments.append(
            CutdownSegment(
                shot_id=shot.shot_id,
                source_path=shot.source_path,
                source_in_s=start,
                source_out_s=start + frames / rate,
                duration_s=frames / rate,
                timeline_start_s=cursor / rate,
                frame_count=frames,
                source_index=shot.index,
            )
        )
        cursor += frames
    return tuple(segments)


# --------------------------------------------------------------------------- ffmpeg


def _require_tool(tool: str) -> None:
    if shutil.which(tool) is None:
        raise CutdownError(f"{tool} is not available on PATH")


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
        raise CutdownError(f"command timed out after {timeout_s:g}s: {cmd[0]}") from exc
    except OSError as exc:
        raise CutdownError(f"could not start {cmd[0]}: {exc}") from exc
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()[-2000:]
        raise CutdownError(f"command failed ({proc.returncode}): {cmd[0]}\n{msg}")
    return proc


def _probe(path: str, timeout_s: float) -> dict[str, Any]:
    proc = _run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        timeout_s,
    )
    try:
        info = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise CutdownError(f"ffprobe returned invalid JSON for {Path(path).name}") from exc
    if not isinstance(info, dict):
        raise CutdownError(f"ffprobe returned unexpected data for {Path(path).name}")
    return info


def _fmt(value: float) -> str:
    return f"{value:.6f}"


def _even(value: int) -> int:
    return max(2, value - (value % 2))


def build_cutdown_args(
    segments: Sequence[CutdownSegment],
    spec: CutdownSpec,
    output_path: str,
    *,
    width: int,
    height: int,
    with_audio: bool,
    overwrite: bool = True,
) -> list[str]:
    """Return the FFmpeg argument list that renders ``segments`` (not executed)."""
    fps = spec.fps
    cmd: list[str] = ["ffmpeg", *_DET_GLOBAL, "-y" if overwrite else "-n"]
    for seg in segments:
        cmd += ["-i", seg.source_path]
    chains: list[str] = []
    for i, seg in enumerate(segments):
        chains.append(
            f"[{i}:v:0]trim=start={_fmt(seg.source_in_s)}:end={_fmt(seg.source_out_s)},"
            f"setpts=PTS-STARTPTS,fps={fps},trim=end_frame={seg.frame_count},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]"
        )
        if with_audio:
            chains.append(
                f"[{i}:a:0]atrim=start={_fmt(seg.source_in_s)}:end={_fmt(seg.source_out_s)},"
                f"asetpts=PTS-STARTPTS,aresample={AUDIO_SAMPLE_RATE_HZ},"
                f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad=whole_dur={_fmt(seg.duration_s)},atrim=duration={_fmt(seg.duration_s)},"
                f"asetpts=PTS-STARTPTS[a{i}]"
            )
    joined = "".join(f"[v{i}][a{i}]" if with_audio else f"[v{i}]" for i in range(len(segments)))
    tail = "[vc][ac]" if with_audio else "[vc]"
    chains.append(f"{joined}concat=n={len(segments)}:v=1:a={1 if with_audio else 0}{tail}")
    if spec.fade_to_black:
        start = spec.target_s - spec.fade_s
        chains.append(f"[vc]fade=t=out:st={_fmt(start)}:d={_fmt(spec.fade_s)}[vout]")
        if with_audio:
            chains.append(f"[ac]afade=t=out:st={_fmt(start)}:d={_fmt(spec.fade_s)}[aout]")
    else:
        chains.append("[vc]null[vout]")
        if with_audio:
            chains.append("[ac]anull[aout]")
    cmd += ["-filter_complex", ";".join(chains), "-map", "[vout]"]
    if with_audio:
        cmd += ["-map", "[aout]"]
    cmd += [
        "-fps_mode", "cfr",
        "-r", str(fps),
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-threads", "1",
        "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
    ]
    if with_audio:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_SAMPLE_RATE_HZ), "-ac", "2"]
    else:
        cmd += ["-an"]
    cmd += ["-map_metadata", "-1", "-movflags", "+faststart", *_DET_OUT, "-f", "mp4", output_path]
    return cmd


def _stream(info: Mapping[str, Any], kind: str) -> dict[str, Any] | None:
    streams = info.get("streams", []) or []
    if not isinstance(streams, list):
        return None
    for stream in streams:
        if isinstance(stream, dict) and stream.get("codec_type") == kind:
            return stream
    return None


def build_teaser_cutdown(
    spec: CutdownSpec,
    output_path: str | os.PathLike[str],
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    overwrite: bool = True,
) -> CutdownResult:
    """Plan and render a teaser cutdown to ``output_path`` (an .mp4 file)."""
    if not isinstance(spec, CutdownSpec):
        raise CutdownError(f"spec: expected a CutdownSpec, got {type(spec).__name__}")
    timeout = _check_timeout(timeout_s, "timeout_s")
    probe_timeout = _check_timeout(probe_timeout_s, "probe_timeout_s")
    if not isinstance(overwrite, bool):
        raise CutdownError(f"overwrite must be a bool, got {overwrite!r}")
    dst_arg = _path_arg(output_path, "output_path")
    dst = Path(dst_arg)
    if dst.suffix.lower() != ".mp4":
        raise CutdownError("output_path: must end in .mp4")

    segments = plan_cutdown_segments(spec.shots, spec.target_s, fps=spec.fps)
    sources: list[str] = []
    for seg in segments:
        if seg.source_path not in sources:
            sources.append(seg.source_path)
    for src in sources:
        if not Path(src).is_file():
            raise CutdownError(f"source file not found: {Path(src).name}")
        if Path(src).resolve() == dst.resolve():
            raise CutdownError("output_path must differ from every source file")
    if dst.exists() and not overwrite:
        raise CutdownError(f"output already exists and overwrite is false: {dst.name}")
    if not dst.parent.is_dir():
        raise CutdownError(f"output directory not found: {dst.parent.name or '.'}")
    _require_tool("ffmpeg")
    _require_tool("ffprobe")

    probes = {src: _probe(src, probe_timeout) for src in sources}
    for src, info in probes.items():
        if _stream(info, "video") is None:
            raise CutdownError(f"source has no video stream: {Path(src).name}")
    with_audio = spec.include_audio and all(
        _stream(info, "audio") is not None for info in probes.values()
    )

    if spec.width is not None and spec.height is not None:
        width, height = spec.width, spec.height
    else:
        first = _stream(probes[segments[0].source_path], "video") or {}
        try:
            width = _even(int(first["width"]))
            height = _even(int(first["height"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise CutdownError("could not read the frame size of the first source") from exc

    cmd = build_cutdown_args(
        segments, spec, dst_arg, width=width, height=height, with_audio=with_audio, overwrite=overwrite
    )
    _run(cmd, timeout)
    if not dst.is_file():
        raise CutdownError(f"ffmpeg produced no output: {dst.name}")

    out_info = _probe(dst_arg, probe_timeout)
    video = _stream(out_info, "video")
    if video is None:
        raise CutdownError("rendered output has no video stream")
    fmt = out_info.get("format", {})
    fmt_duration = fmt.get("duration") if isinstance(fmt, dict) else None
    try:
        duration = float(video.get("duration") or fmt_duration)
    except (TypeError, ValueError) as exc:
        raise CutdownError("could not read the rendered output duration") from exc
    if abs(duration - spec.target_s) > 1.0 / spec.fps + 1e-3:
        dst.unlink(missing_ok=True)
        raise CutdownError(
            f"rendered duration {duration:.3f}s does not match target {spec.target_s:g}s within one frame"
        )
    return CutdownResult(
        output_path=dst_arg,
        target_s=spec.target_s,
        duration_s=duration,
        fps=spec.fps,
        width=int(video.get("width", width)),
        height=int(video.get("height", height)),
        has_audio=_stream(out_info, "audio") is not None,
        fade_to_black=spec.fade_to_black,
        segments=segments,
        ffmpeg_cmd=tuple(cmd),
    )
