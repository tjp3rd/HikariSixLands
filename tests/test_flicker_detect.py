"""Tests for animepipe.qa.flicker_detect (temporal luma/chroma flicker detector)."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.qa import flicker_detect as fd
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "animepipe" / "qa" / "flicker_detect.py"
TEST_PATH = Path(__file__).resolve()
H, W = 12, 16

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not available",
)


def solid(value: float, color: tuple[float, float, float] | None = None) -> np.ndarray:
    frame = np.zeros((H, W, 3), dtype=np.uint8)
    if color is None:
        frame[:] = int(round(value))
    else:
        frame[:] = [int(round(c)) for c in color]
    return frame


def gray_seq(values: list[float]) -> list[np.ndarray]:
    return [solid(v) for v in values]


def alternating(n: int, low: float = 80.0, high: float = 120.0) -> list[float]:
    return [low if i % 2 == 0 else high for i in range(n)]


# --------------------------------------------------------------------------- exports


def test_exports_are_declared() -> None:
    assert fd.__all__ == [
        "FlickerMetrics",
        "FlickerReport",
        "measure_frame_flicker",
        "audit_video_flicker",
    ]
    for name in fd.__all__:
        assert hasattr(fd, name)


# --------------------------------------------------------------------------- frames


def test_static_sequence_has_no_flicker() -> None:
    m = fd.measure_frame_flicker(gray_seq([100.0] * 10))
    assert m.frame_count == 10
    assert m.reversal_slots == 8
    assert m.luma_flicker_count == 0
    assert m.chroma_flicker_count == 0
    assert m.flicker_score == 0.0
    assert m.mean_abs_luma_delta == 0.0
    assert m.luma_flicker_frames == ()


def test_steady_fade_is_not_flicker() -> None:
    m = fd.measure_frame_flicker(gray_seq([20.0 + 10.0 * i for i in range(12)]))
    assert m.luma_flicker_count == 0
    assert m.luma_isolated_reversals == 0
    assert m.max_abs_luma_delta == pytest.approx(10.0)


def test_alternating_luma_is_flicker() -> None:
    m = fd.measure_frame_flicker(gray_seq(alternating(10)))
    assert m.reversal_slots == 8
    assert m.luma_flicker_count == 8
    assert m.luma_flicker_ratio == pytest.approx(1.0)
    assert m.luma_flicker_frames == tuple(range(1, 9))
    assert m.luma_flicker_amplitude == pytest.approx(40.0)
    assert m.chroma_flicker_count == 0
    assert m.flicker_score == pytest.approx(100.0)


def test_single_flash_is_isolated_reversal_not_flicker() -> None:
    values = [100.0] * 5 + [180.0] + [100.0] * 5
    m = fd.measure_frame_flicker(gray_seq(values))
    assert m.luma_flicker_count == 0
    assert m.luma_isolated_reversals == 1
    m1 = fd.measure_frame_flicker(gray_seq(values), min_consecutive_reversals=1)
    assert m1.luma_flicker_count == 1
    assert m1.luma_isolated_reversals == 0


def test_hard_cut_is_not_flicker() -> None:
    m = fd.measure_frame_flicker(gray_seq([40.0] * 6 + [200.0] * 6))
    assert m.luma_flicker_count == 0
    assert m.luma_isolated_reversals == 0
    assert m.max_abs_luma_delta == pytest.approx(160.0)


def test_alternating_chroma_is_chroma_flicker() -> None:
    frames = []
    for i in range(10):
        if i % 2 == 0:
            frames.append(solid(0, (200, 60, 60)))
        else:
            frames.append(solid(0, (60, 60, 200)))
    m = fd.measure_frame_flicker(frames)
    assert m.chroma_flicker_count == 8
    assert m.chroma_flicker_ratio == pytest.approx(1.0)
    assert m.chroma_flicker_amplitude > 0.0


def test_small_noise_below_threshold_is_ignored() -> None:
    m = fd.measure_frame_flicker(gray_seq(alternating(10, 100.0, 101.0)))
    assert m.luma_flicker_count == 0
    m2 = fd.measure_frame_flicker(gray_seq(alternating(10, 100.0, 101.0)), luma_threshold=0.5)
    assert m2.luma_flicker_count == 8


def test_short_sequences_have_zero_slots() -> None:
    for n in (1, 2):
        m = fd.measure_frame_flicker(gray_seq([50.0] * n))
        assert m.reversal_slots == 0
        assert m.luma_flicker_ratio == 0.0


def test_accepts_grayscale_float_pil_and_paths(tmp_path: Path) -> None:
    gray = [np.full((H, W), int(v), dtype=np.uint8) for v in alternating(6)]
    m_gray = fd.measure_frame_flicker(gray)
    floats = [g.astype(np.float32) / 255.0 for g in gray]
    m_float = fd.measure_frame_flicker(floats)
    pil = [Image.fromarray(g, mode="L") for g in gray]
    m_pil = fd.measure_frame_flicker(pil)
    paths = []
    for i, g in enumerate(gray):
        p = tmp_path / f"f{i:03d}.png"
        Image.fromarray(g, mode="L").save(p)
        paths.append(str(p))
    m_paths = fd.measure_frame_flicker(paths)
    for m in (m_gray, m_float, m_pil, m_paths):
        assert m.luma_flicker_count == 4
        assert m.mean_luma == pytest.approx(m_gray.mean_luma)


def test_rgba_frames_are_accepted() -> None:
    frames = [np.dstack([f, np.full((H, W), 255, dtype=np.uint8)]) for f in gray_seq(alternating(6))]
    assert fd.measure_frame_flicker(frames).luma_flicker_count == 4


def test_metrics_to_dict_is_deterministic_json() -> None:
    frames = gray_seq(alternating(8))
    a = fd.measure_frame_flicker(frames).to_dict()
    b = fd.measure_frame_flicker(frames).to_dict()
    assert json.dumps(a) == json.dumps(b)
    assert list(a)[0] == "frame_count"
    assert isinstance(a["luma_flicker_frames"], list)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"fps": 0},
        {"fps": -1.0},
        {"fps": float("nan")},
        {"fps": True},
        {"luma_threshold": 0.0},
        {"chroma_threshold": -1.0},
        {"min_consecutive_reversals": 0},
        {"min_consecutive_reversals": 1.5},
    ],
)
def test_invalid_parameters_raise(kwargs: dict) -> None:
    with pytest.raises(fd.FlickerDetectError):
        fd.measure_frame_flicker(gray_seq([100.0] * 4), **kwargs)


def test_invalid_frames_raise(tmp_path: Path) -> None:
    with pytest.raises(fd.FlickerDetectError):
        fd.measure_frame_flicker([])
    with pytest.raises(fd.FlickerDetectError):
        fd.measure_frame_flicker("clip.mp4")
    with pytest.raises(fd.FlickerDetectError):
        fd.measure_frame_flicker([solid(10), np.zeros((H + 1, W, 3), dtype=np.uint8)])
    with pytest.raises(fd.FlickerDetectError):
        fd.measure_frame_flicker([np.zeros((H, W, 2), dtype=np.uint8)])
    with pytest.raises(fd.FlickerDetectError):
        fd.measure_frame_flicker([tmp_path / "missing.png"])
    bad = tmp_path / "bad.png"
    bad.write_text("not an image", encoding="utf-8")
    with pytest.raises(fd.FlickerDetectError):
        fd.measure_frame_flicker([bad])


# --------------------------------------------------------------------------- video


def write_frames(folder: Path, frames: list[np.ndarray]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(frames):
        Image.fromarray(f).save(folder / f"f{i:03d}.png")


def encode(folder: Path, out: Path, fps: int = 24) -> None:
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y", "-framerate", str(fps),
            "-i", str(folder / "f%03d.png"), "-c:v", "ffv1", "-pix_fmt", "bgr0", str(out),
        ],
        check=True,
        timeout=120,
    )


@needs_ffmpeg
def test_audit_video_detects_luma_flicker(tmp_path: Path) -> None:
    write_frames(tmp_path / "src", gray_seq(alternating(12)))
    video = tmp_path / "flicker.mkv"
    encode(tmp_path / "src", video)
    report = fd.audit_video_flicker(video)
    assert report.passed is False
    assert fd.FLAG_LUMA_FLICKER in report.flags
    assert report.severity == fd.SEVERITY_HIGH
    assert report.metrics.frame_count == 12
    assert report.metrics.fps == pytest.approx(24.0)
    assert (report.width, report.height) == (W, H)
    assert report.source == "flicker.mkv"
    data = json.loads(report.to_json())
    assert data["passed"] is False
    assert str(tmp_path) not in report.to_json()


@needs_ffmpeg
def test_audit_video_static_passes(tmp_path: Path) -> None:
    write_frames(tmp_path / "src", gray_seq([90.0] * 12))
    video = tmp_path / "static.mkv"
    encode(tmp_path / "src", video)
    report = fd.audit_video_flicker(video)
    assert report.passed is True
    assert report.flags == ()
    assert report.severity == fd.SEVERITY_NONE
    assert report.warnings == ()


@needs_ffmpeg
def test_audit_video_relative_path_and_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_frames(tmp_path / "src", gray_seq(alternating(12)))
    encode(tmp_path / "src", tmp_path / "rel.mkv")
    monkeypatch.chdir(tmp_path)
    report = fd.audit_video_flicker(Path("rel.mkv"), max_frames=6, fps=12.0)
    assert report.source == "rel.mkv"
    assert report.metrics.frame_count == 6
    assert report.metrics.fps == pytest.approx(12.0)


@needs_ffmpeg
def test_audit_video_short_clip_flags_insufficient_frames(tmp_path: Path) -> None:
    write_frames(tmp_path / "src", gray_seq([90.0, 95.0]))
    video = tmp_path / "short.mkv"
    encode(tmp_path / "src", video)
    report = fd.audit_video_flicker(video)
    assert fd.FLAG_INSUFFICIENT_FRAMES in report.flags
    assert report.passed is True


@needs_ffmpeg
def test_audit_video_invalid_inputs(tmp_path: Path) -> None:
    with pytest.raises(fd.FlickerDetectError):
        fd.audit_video_flicker(tmp_path / "missing.mkv")
    junk = tmp_path / "junk.mkv"
    junk.write_bytes(b"not a video")
    with pytest.raises(fd.FlickerDetectError):
        fd.audit_video_flicker(junk)
    img = tmp_path / "still.png"
    Image.fromarray(solid(10)).save(img)
    with pytest.raises(fd.FlickerDetectError):
        fd.audit_video_flicker(img)
    write_frames(tmp_path / "src", gray_seq([90.0] * 4))
    video = tmp_path / "ok.mkv"
    encode(tmp_path / "src", video)
    for kwargs in ({"max_flicker_ratio": 1.5}, {"max_flicker_ratio": -0.1}, {"timeout_s": 0},
                   {"max_frames": 0}):
        with pytest.raises(fd.FlickerDetectError):
            fd.audit_video_flicker(video, **kwargs)


def test_portable_source_labels() -> None:
    assert fd._portable_source(Path("clips/a.mp4")) == "clips/a.mp4"
    absolute = Path(Path.cwd().anchor) / "some" / "dir" / "b.mp4"
    assert fd._portable_source(absolute) == "b.mp4"
    assert fd._portable_source(Path("../c.mp4")) == "c.mp4"


# --------------------------------------------------------------------------- guardrails


def test_watchdog_kills_stalled_child() -> None:
    proc = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"])
    watchdog = fd._DeadlineWatchdog(proc, 0.3).start()
    try:
        proc.wait(timeout=10)
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    assert watchdog.expired


def test_watchdog_cancel_leaves_child_alone() -> None:
    proc = subprocess.Popen([sys.executable, "-B", "-c", "pass"])
    watchdog = fd._DeadlineWatchdog(proc, 30).start()
    try:
        assert proc.wait(timeout=10) == 0
    finally:
        watchdog.cancel()
    assert not watchdog.expired


def test_module_uses_timeouts_watchdog_and_no_network() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned = {"socket", "http", "urllib", "requests", "httpx", "aiohttp", "ftplib"}
    found_stdout_none_check = False
    found_cancel_in_finally = False
    reap_calls: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and "TimeoutExpired" in ast.dump(node.type or node):
            for stmt in node.body:
                for inner in ast.walk(stmt):
                    reap_calls.add(id(inner))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in banned
        if isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"run", "wait", "communicate"} and id(node) not in reap_calls:
                timeouts = [k for k in node.keywords if k.arg == "timeout"]
                assert timeouts, ast.dump(node)
                assert not any(
                    isinstance(k.value, ast.Constant) and k.value.value is None for k in timeouts
                )
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Attribute):
            if node.left.attr == "stdout" and any(isinstance(o, ast.Is) for o in node.ops):
                found_stdout_none_check = True
        if isinstance(node, ast.Try):
            for stmt in node.finalbody:
                for inner in ast.walk(stmt):
                    if (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Attribute)
                        and inner.func.attr == "cancel"
                    ):
                        found_cancel_in_finally = True
    assert found_stdout_none_check
    assert found_cancel_in_finally
    assert "threading.Timer" in MODULE_PATH.read_text(encoding="utf-8")


def test_files_respect_text_guardrails() -> None:
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text), path.name
        for token in ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma"):
            assert token not in text, path.name
        for host in ("/" + "workspace/", "/" + "home/" + "box/"):
            assert host not in text, path.name
        for a, b in (("ani", "mpipe"), ("shot", "manifest"), ("sheet", "manifest")):
            assert a + b not in text.lower(), path.name
