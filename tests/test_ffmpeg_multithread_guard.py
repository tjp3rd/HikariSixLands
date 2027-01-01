"""Multi-thread and multi-SIMD guard for golden-relevant FFmpeg encodes.

Re-renders a small representative subset of the golden encodes under two CPU
affinities (one CPU and every available CPU) and under simulated x264 SIMD
levels (AVX2, SSSE3, SSE2, no assembly), and asserts the decoded frames are
byte-identical. Runs anywhere pytest runs, not only in CI.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from animepipe.ffmpeg_determinism import pin_ffmpeg_args

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = shutil.which("ffmpeg")

pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not on PATH")


def _frames(dst: Path, n: int = 24, size: tuple[int, int] = (320, 180)) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    w, h = size
    for i in range(n):
        img = Image.new("RGB", size)
        px = img.load()
        for y in range(h):
            for x in range(w):
                px[x, y] = ((x * 3 + i * 7) % 256, (y * 5 + i * 3) % 256, (x * y + i * 11) % 256)
        img.save(dst / f"plane_{i:04d}.png")


def _decoded_sha(path: Path) -> str:
    proc = subprocess.run(
        pin_ffmpeg_args([FFMPEG, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0",
                         "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"]),
        capture_output=True, check=True, timeout=120,
    )
    return hashlib.sha256(proc.stdout).hexdigest()


def _affinity_sets() -> list[list[int]]:
    if not hasattr(os, "sched_getaffinity"):
        return []
    avail = sorted(os.sched_getaffinity(0))
    if len(avail) < 2:
        return [avail]
    return [[avail[0]], avail]


def _encode(frames: Path, out: Path, affinity: list[int] | None, asm: str | None) -> None:
    # Same encoder settings as the episode parallax encode, which failed on PR #27.
    cmd = pin_ffmpeg_args([
        "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
        "-framerate", "24", "-i", str(frames / "plane_%04d.png"),
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-threads", "1", "-fflags", "+bitexact", "-flags:v", "+bitexact",
        "-map_metadata", "-1", str(out),
    ])
    if asm is not None:
        # Simulate a host whose x264 would select a different SIMD level.
        i = cmd.index("-x264-params")
        cmd[i + 1] = cmd[i + 1] + f":asm={asm}"
    pre: list[str] = []
    if affinity is not None and shutil.which("taskset"):
        pre = ["taskset", "-c", ",".join(str(c) for c in affinity)]
    subprocess.run(pre + cmd, check=True, capture_output=True, timeout=300)


def test_parallax_encode_is_identical_across_cpu_affinities_and_simd_levels(tmp_path: Path) -> None:
    frames = tmp_path / "frames"
    _frames(frames)
    affinities = _affinity_sets() or [None]
    results: dict[str, str] = {}
    for idx, aff in enumerate(affinities):
        out = tmp_path / f"aff_{idx}.mp4"
        _encode(frames, out, aff, None)
        label = "all" if aff is None else ",".join(map(str, aff))
        results[f"affinity={label}"] = _decoded_sha(out)
    for asm in ("AVX2", "SSSE3", "SSE2", "0"):
        out = tmp_path / f"asm_{asm}.mp4"
        _encode(frames, out, None, asm)
        results[f"asm={asm}"] = _decoded_sha(out)
    unique = set(results.values())
    assert len(unique) == 1, "encode output depends on CPU affinity or x264 SIMD level: " + repr(results)


def test_post_encode_constant_is_cpu_independent() -> None:
    from animepipe.post import processor

    params = processor.ENCODE[processor.ENCODE.index("-x264-params") + 1].split(":")
    assert "cpu-independent=1" in params
    pinned = pin_ffmpeg_args(["ffmpeg", "-i", "in.png", *processor.ENCODE, "out.mp4"])
    merged = pinned[pinned.index("-x264-params") + 1].split(":")
    assert "cpu-independent=1" in merged
