"""post/thumbnail_picker: deterministic hero thumbnail and keyframe selector.

Frames are decoded from a video with ffmpeg (explicit timeout on every call), scored
with pure NumPy/Pillow metrics, and the best-scoring frame is exported as PNG or JPEG
together with a JSON report.

Scoring (each component is normalised to 0..1, weights sum to 1):
  - sharpness: variance of the 3x3 Laplacian of the luma plane, saturated with
    v / (v + SHARPNESS_HALF).
  - contrast: luma standard deviation divided by CONTRAST_FULL_STD, capped at 1.
  - luminance_balance: closeness of mean luma to mid-grey, multiplied by the share of
    pixels that are neither crushed (<= BLACK_LEVEL) nor blown (>= WHITE_LEVEL).
    Black and overexposed frames therefore score near 0.

Candidates are chosen from evenly spaced sample frames; ties are broken by the
lowest frame index (earliest timestamp).
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

__all__ = [
    "ThumbnailCandidate",
    "ThumbnailPickerError",
    "ThumbnailReport",
    "extract_thumbnail_candidates",
    "pick_hero_thumbnail",
    "score_frame_pil",
]

FFMPEG_TIMEOUT_S = 120.0
FFPROBE_TIMEOUT_S = 60.0
DEFAULT_SAMPLE_FRAMES = 48
MAX_COUNT = 1000
JPEG_QUALITY = 95

SHARPNESS_HALF = 100.0
CONTRAST_FULL_STD = 64.0
BLACK_LEVEL = 16.0
WHITE_LEVEL = 239.0
WEIGHT_SHARPNESS = 0.45
WEIGHT_CONTRAST = 0.25
WEIGHT_LUMINANCE = 0.30

_LUMA_WEIGHTS = np.array([0.299, 0.587, 0.114], dtype=np.float64)
_DECIMALS = 6
_IMAGE_SUFFIXES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}
_REPORT_SCHEMA = "thumbnail_report.v1"


class ThumbnailPickerError(ValueError):
    """Raised when the input video or output target is unusable."""


@dataclass(frozen=True)
class ThumbnailCandidate:
    """One scored sample frame."""

    frame_index: int
    timestamp_s: float
    score: float
    sharpness: float
    contrast: float
    luminance_balance: float
    image_file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_index": self.frame_index,
            "timestamp_s": self.timestamp_s,
            "score": self.score,
            "sharpness": self.sharpness,
            "contrast": self.contrast,
            "luminance_balance": self.luminance_balance,
            "image_file": self.image_file,
        }


@dataclass(frozen=True)
class ThumbnailReport:
    """Result of candidate extraction or hero selection."""

    source: str
    fps: float
    frame_count: int
    width: int
    height: int
    candidates: tuple[ThumbnailCandidate, ...]
    hero: ThumbnailCandidate
    image_path: str | None
    report_path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": _REPORT_SCHEMA,
            "source": self.source,
            "fps": self.fps,
            "frame_count": self.frame_count,
            "width": self.width,
            "height": self.height,
            "candidates": [c.to_dict() for c in self.candidates],
            "hero": self.hero.to_dict(),
            "image_file": Path(self.image_path).name if self.image_path else None,
        }


# --------------------------------------------------------------------------- scoring


def _luma(img: Image.Image) -> np.ndarray:
    if not isinstance(img, Image.Image):
        raise ThumbnailPickerError(f"img must be a PIL Image, got {type(img).__name__}")
    rgb = np.asarray(img.convert("RGB"), dtype=np.float64)
    if rgb.size == 0:
        raise ThumbnailPickerError("img must not be empty")
    return rgb @ _LUMA_WEIGHTS


def _laplacian_variance(y: np.ndarray) -> float:
    if y.shape[0] < 3 or y.shape[1] < 3:
        return 0.0
    lap = (
        -4.0 * y[1:-1, 1:-1]
        + y[:-2, 1:-1]
        + y[2:, 1:-1]
        + y[1:-1, :-2]
        + y[1:-1, 2:]
    )
    return float(lap.var())


def _components(img: Image.Image) -> tuple[float, float, float]:
    """Return (sharpness, contrast, luminance_balance), each in 0..1."""
    y = _luma(img)
    lap_var = _laplacian_variance(y)
    sharpness = lap_var / (lap_var + SHARPNESS_HALF)
    contrast = min(float(y.std()) / CONTRAST_FULL_STD, 1.0)
    mean = float(y.mean())
    centre = max(0.0, 1.0 - abs(mean - 127.5) / 127.5)
    usable = float(np.mean((y > BLACK_LEVEL) & (y < WHITE_LEVEL)))
    balance = centre * usable
    return (
        round(sharpness, _DECIMALS),
        round(contrast, _DECIMALS),
        round(balance, _DECIMALS),
    )


def _combine(sharpness: float, contrast: float, balance: float) -> float:
    score = (
        WEIGHT_SHARPNESS * sharpness
        + WEIGHT_CONTRAST * contrast
        + WEIGHT_LUMINANCE * balance
    )
    return round(min(max(score, 0.0), 1.0), _DECIMALS)


def score_frame_pil(img: Image.Image) -> float:
    """Score a frame in 0..1 (higher is a better hero thumbnail)."""
    return _combine(*_components(img))


# --------------------------------------------------------------------------- probing


def _require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise ThumbnailPickerError(f"{name} is not available on PATH")


def _validate_video(video_path: str | Path) -> Path:
    if not isinstance(video_path, (str, Path)) or str(video_path) == "":
        raise ThumbnailPickerError("video_path must be a non-empty path")
    path = Path(video_path)
    if not path.is_file():
        raise ThumbnailPickerError(f"video not found: {path.name}")
    return path


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            pin_ffmpeg_args(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ThumbnailPickerError(f"{cmd[0]} timed out after {timeout} s") from exc


def _parse_rate(value: Any) -> float:
    if not isinstance(value, str) or value in ("", "0/0", "N/A"):
        return 0.0
    try:
        rate = float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return 0.0
    return rate if math.isfinite(rate) and rate > 0 else 0.0


def _probe(path: Path) -> tuple[float, int, int]:
    """Return (fps, width, height) of the first video stream."""
    _require_tool("ffprobe")
    proc = _run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,avg_frame_rate,r_frame_rate",
            "-of", "json", str(path),
        ],
        timeout=FFPROBE_TIMEOUT_S,
    )
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()[-500:]
        raise ThumbnailPickerError(f"ffprobe could not read video {path.name}: {msg}")
    try:
        info = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise ThumbnailPickerError(f"ffprobe returned invalid JSON for {path.name}") from exc
    streams = info.get("streams") if isinstance(info, dict) else None
    if not streams:
        raise ThumbnailPickerError(f"no video stream in {path.name}")
    stream = streams[0]
    fps = _parse_rate(stream.get("avg_frame_rate")) or _parse_rate(stream.get("r_frame_rate"))
    if fps <= 0:
        fps = 1.0
    return fps, int(stream.get("width", 0)), int(stream.get("height", 0))


def _decode_frames(path: Path, work_dir: Path) -> list[Path]:
    _require_tool("ffmpeg")
    pattern = work_dir / "f_%06d.png"
    proc = _run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-noautorotate",
            "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
            "-fps_mode", "passthrough", "-pix_fmt", "rgb24",
            "-bitexact", "-flags:v", "+bitexact", str(pattern),
        ],
        timeout=FFMPEG_TIMEOUT_S,
    )
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()[-500:]
        raise ThumbnailPickerError(f"ffmpeg could not decode {path.name}: {msg}")
    frames = sorted(work_dir.glob("f_*.png"))
    if not frames:
        raise ThumbnailPickerError(f"no decodable frames in {path.name}")
    return frames


def _sample_indices(frame_count: int, samples: int) -> list[int]:
    k = min(samples, frame_count)
    if k == 1:
        return [0]
    return sorted({(i * (frame_count - 1)) // (k - 1) for i in range(k)})


def _validate_count(count: Any) -> int:
    if isinstance(count, bool) or not isinstance(count, int):
        raise ThumbnailPickerError(f"count must be an int, got {count!r}")
    if count < 1 or count > MAX_COUNT:
        raise ThumbnailPickerError(f"count must be between 1 and {MAX_COUNT}, got {count}")
    return count


def _score_samples(
    video: Path, work_dir: Path, samples: int
) -> tuple[list[tuple[ThumbnailCandidate, Path]], float, int, int, int]:
    fps, width, height = _probe(video)
    frames = _decode_frames(video, work_dir)
    scored: list[tuple[ThumbnailCandidate, Path]] = []
    for idx in _sample_indices(len(frames), samples):
        with Image.open(frames[idx]) as im:
            im.load()
            sharpness, contrast, balance = _components(im)
        cand = ThumbnailCandidate(
            frame_index=idx,
            timestamp_s=round(idx / fps, _DECIMALS),
            score=_combine(sharpness, contrast, balance),
            sharpness=sharpness,
            contrast=contrast,
            luminance_balance=balance,
        )
        scored.append((cand, frames[idx]))
    return scored, fps, len(frames), width, height


def _rank(
    items: list[tuple[ThumbnailCandidate, Path]],
) -> list[tuple[ThumbnailCandidate, Path]]:
    return sorted(items, key=lambda it: (-it[0].score, it[0].frame_index))


def _with_file(cand: ThumbnailCandidate, name: str | None) -> ThumbnailCandidate:
    return ThumbnailCandidate(
        frame_index=cand.frame_index,
        timestamp_s=cand.timestamp_s,
        score=cand.score,
        sharpness=cand.sharpness,
        contrast=cand.contrast,
        luminance_balance=cand.luminance_balance,
        image_file=name,
    )


def _write_json(path: Path, data: dict[str, Any]) -> None:
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    path.write_text(text, encoding="utf-8")


def _save_image(source: Path, dst: Path) -> None:
    fmt = _IMAGE_SUFFIXES[dst.suffix.lower()]
    with Image.open(source) as im:
        rgb = im.convert("RGB")
        if fmt == "JPEG":
            rgb.save(dst, format="JPEG", quality=JPEG_QUALITY, subsampling=0, optimize=False)
        else:
            rgb.save(dst, format="PNG", optimize=False, compress_level=6)


# --------------------------------------------------------------------------- public API


def extract_thumbnail_candidates(
    video_path: str | Path, out_dir: str | Path, count: int = 5
) -> ThumbnailReport:
    """Save the top ``count`` scored sample frames as PNG files in ``out_dir``.

    Writes ``candidate_XX_frame_YYYYYY.png`` files (rank order) and
    ``thumbnail_candidates.json``. ``candidates`` and ``hero`` are in rank order
    (best first); fewer than ``count`` are returned when the video is shorter.
    """
    count = _validate_count(count)
    video = _validate_video(video_path)
    if not isinstance(out_dir, (str, Path)) or str(out_dir) == "":
        raise ThumbnailPickerError("out_dir must be a non-empty path")
    out = Path(out_dir)
    if out.exists() and not out.is_dir():
        raise ThumbnailPickerError(f"out_dir is not a directory: {out.name}")

    with tempfile.TemporaryDirectory(prefix="thumb_frames_") as tmp:
        scored, fps, n, width, height = _score_samples(
            video, Path(tmp), max(DEFAULT_SAMPLE_FRAMES, count)
        )
        ranked = _rank(scored)[:count]
        out.mkdir(parents=True, exist_ok=True)
        candidates: list[ThumbnailCandidate] = []
        for rank, (cand, frame_path) in enumerate(ranked, start=1):
            name = f"candidate_{rank:02d}_frame_{cand.frame_index:06d}.png"
            _save_image(frame_path, out / name)
            candidates.append(_with_file(cand, name))

    report_path = out / "thumbnail_candidates.json"
    hero_file = candidates[0].image_file
    report = ThumbnailReport(
        source=video.name,
        fps=round(fps, _DECIMALS),
        frame_count=n,
        width=width,
        height=height,
        candidates=tuple(candidates),
        hero=candidates[0],
        image_path=str(out / hero_file) if hero_file else None,
        report_path=str(report_path),
    )
    _write_json(report_path, report.to_dict())
    return report


def pick_hero_thumbnail(video_path: str | Path, out_path: str | Path) -> ThumbnailReport:
    """Export the best-scoring sample frame to ``out_path`` (.png, .jpg or .jpeg).

    A JSON report is written next to it as ``<stem>.thumbnail.json``. ``candidates``
    lists every scored sample frame in rank order (best first).
    """
    video = _validate_video(video_path)
    if not isinstance(out_path, (str, Path)) or str(out_path) == "":
        raise ThumbnailPickerError("out_path must be a non-empty path")
    out = Path(out_path)
    if out.suffix.lower() not in _IMAGE_SUFFIXES:
        raise ThumbnailPickerError(
            f"out_path must end in .png, .jpg or .jpeg, got {out.name!r}"
        )
    if out.exists() and out.is_dir():
        raise ThumbnailPickerError(f"out_path is a directory: {out.name}")
    if out.resolve() == video.resolve():
        raise ThumbnailPickerError("out_path must not overwrite the input video")

    with tempfile.TemporaryDirectory(prefix="thumb_frames_") as tmp:
        scored, fps, n, width, height = _score_samples(video, Path(tmp), DEFAULT_SAMPLE_FRAMES)
        ranked = _rank(scored)
        out.parent.mkdir(parents=True, exist_ok=True)
        _save_image(ranked[0][1], out)
        candidates = tuple(
            _with_file(c, out.name if i == 0 else None) for i, (c, _) in enumerate(ranked)
        )

    report_path = out.with_name(out.stem + ".thumbnail.json")
    report = ThumbnailReport(
        source=video.name,
        fps=round(fps, _DECIMALS),
        frame_count=n,
        width=width,
        height=height,
        candidates=candidates,
        hero=candidates[0],
        image_path=str(out),
        report_path=str(report_path),
    )
    _write_json(report_path, report.to_dict())
    return report
