"""Tests for animepipe.qa.aspect_audit (letterbox/pillarbox and aspect-ratio auditor)."""

from __future__ import annotations

import ast
import dataclasses
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from animepipe.qa import aspect_audit as aa
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "animepipe" / "qa" / "aspect_audit.py"
TEST_PATH = Path(__file__).resolve()

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not available",
)


def rgb_frame(h: int = 90, w: int = 160, value: int = 120) -> np.ndarray:
    frame = np.full((h, w, 3), value, dtype=np.uint8)
    return frame


def letterboxed(h: int = 90, w: int = 160, top: int = 10, bottom: int = 12) -> np.ndarray:
    frame = rgb_frame(h, w)
    frame[:top] = 0
    if bottom:
        frame[h - bottom :] = 0
    return frame


def pillarboxed(h: int = 90, w: int = 160, left: int = 20, right: int = 20) -> np.ndarray:
    frame = rgb_frame(h, w)
    frame[:, :left] = 0
    if right:
        frame[:, w - right :] = 0
    return frame


def encode_pngs(folder: Path, frames: list[np.ndarray], out: Path) -> None:
    from PIL import Image

    folder.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(frames):
        Image.fromarray(f).save(folder / f"f{i:03d}.png")
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y", "-framerate", "10",
            "-i", str(folder / "f%03d.png"), "-c:v", "ffv1", "-pix_fmt", "bgr0", str(out),
        ],
        check=True,
        timeout=120,
    )


# --------------------------------------------------------------------------- #
# detect_letterbox_bars
# --------------------------------------------------------------------------- #
def test_clean_16x9_frame_has_no_bars() -> None:
    result = aa.detect_letterbox_bars(rgb_frame())
    assert result["top_bar_px"] == 0
    assert result["bottom_bar_px"] == 0
    assert result["left_bar_px"] == 0
    assert result["right_bar_px"] == 0
    assert result["has_letterbox"] is False
    assert result["has_pillarbox"] is False
    assert result["all_black"] is False


def test_letterboxed_frame_detected() -> None:
    result = aa.detect_letterbox_bars(letterboxed(top=10, bottom=12))
    assert result["top_bar_px"] == 10
    assert result["bottom_bar_px"] == 12
    assert result["left_bar_px"] == 0
    assert result["right_bar_px"] == 0
    assert result["has_letterbox"] is True
    assert result["has_pillarbox"] is False


def test_pillarboxed_frame_detected() -> None:
    result = aa.detect_letterbox_bars(pillarboxed(left=20, right=18))
    assert result["left_bar_px"] == 20
    assert result["right_bar_px"] == 18
    assert result["top_bar_px"] == 0
    assert result["bottom_bar_px"] == 0
    assert result["has_pillarbox"] is True
    assert result["has_letterbox"] is False


def test_one_sided_bars_detected() -> None:
    top_only = aa.detect_letterbox_bars(letterboxed(top=8, bottom=0))
    assert top_only["top_bar_px"] == 8 and top_only["bottom_bar_px"] == 0
    assert top_only["has_letterbox"] is True
    right_only = aa.detect_letterbox_bars(pillarboxed(left=0, right=6))
    assert right_only["left_bar_px"] == 0 and right_only["right_bar_px"] == 6
    assert right_only["has_pillarbox"] is True


def test_windowboxed_frame_reports_both() -> None:
    frame = letterboxed(top=10, bottom=10)
    frame[:, :15] = 0
    frame[:, -15:] = 0
    result = aa.detect_letterbox_bars(frame)
    assert (result["top_bar_px"], result["bottom_bar_px"]) == (10, 10)
    assert (result["left_bar_px"], result["right_bar_px"]) == (15, 15)
    assert result["has_letterbox"] is True and result["has_pillarbox"] is True


def test_grayscale_frame_supported() -> None:
    frame = np.full((90, 160), 100, dtype=np.uint8)
    frame[:7] = 0
    frame[-5:] = 0
    result = aa.detect_letterbox_bars(frame)
    assert result["top_bar_px"] == 7 and result["bottom_bar_px"] == 5
    assert result["has_letterbox"] is True


def test_min_bar_px_threshold() -> None:
    thin = aa.detect_letterbox_bars(letterboxed(top=3, bottom=2))
    assert thin["top_bar_px"] == 3 and thin["bottom_bar_px"] == 2
    assert thin["has_letterbox"] is False
    strict = aa.detect_letterbox_bars(letterboxed(top=3, bottom=2), min_bar_px=2)
    assert strict["has_letterbox"] is True


def test_luma_threshold_controls_darkness() -> None:
    frame = rgb_frame()
    frame[:10] = 20
    frame[-10:] = 20
    assert aa.detect_letterbox_bars(frame)["has_letterbox"] is False
    assert aa.detect_letterbox_bars(frame, luma_threshold=24)["top_bar_px"] == 10
    assert aa.detect_letterbox_bars(frame, luma_threshold=24)["has_letterbox"] is True


def test_coloured_bars_use_luma() -> None:
    frame = rgb_frame()
    frame[:6] = (0, 0, 40)  # dark blue, luma about 4.5
    assert aa.detect_letterbox_bars(frame)["top_bar_px"] == 6
    bright = rgb_frame()
    bright[:6] = (0, 0, 200)  # bright blue is not a black bar
    assert aa.detect_letterbox_bars(bright)["top_bar_px"] == 0


def test_row_with_one_bright_pixel_is_not_a_bar() -> None:
    frame = letterboxed(top=10, bottom=10)
    frame[3, 80] = 255
    result = aa.detect_letterbox_bars(frame)
    assert result["top_bar_px"] == 3


def test_all_black_frame_flagged_without_bar_flags() -> None:
    result = aa.detect_letterbox_bars(np.zeros((90, 160, 3), dtype=np.uint8))
    assert result["all_black"] is True
    assert result["has_letterbox"] is False and result["has_pillarbox"] is False
    assert result["top_bar_px"] == 90 and result["left_bar_px"] == 160


def test_detection_is_deterministic() -> None:
    frame = letterboxed()
    assert aa.detect_letterbox_bars(frame) == aa.detect_letterbox_bars(frame.copy())


@pytest.mark.parametrize(
    "bad",
    [
        np.zeros((4, 4, 4), dtype=np.uint8),
        np.zeros((2, 2, 2, 2), dtype=np.uint8),
        np.zeros((0, 5), dtype=np.uint8),
        np.zeros((4, 4), dtype=bool),
        np.array([["a", "b"]]),
        np.full((4, 4), np.nan),
        np.zeros((4, 4), dtype=np.complex64),
    ],
)
def test_invalid_frames_rejected(bad: Any) -> None:
    with pytest.raises(aa.AspectAuditError):
        aa.detect_letterbox_bars(bad)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"luma_threshold": -1},
        {"luma_threshold": 256},
        {"luma_threshold": 1.5},
        {"luma_threshold": True},
        {"min_bar_px": 0},
        {"min_bar_px": 2.0},
    ],
)
def test_invalid_detection_params_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(aa.AspectAuditError):
        aa.detect_letterbox_bars(rgb_frame(), **kwargs)


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def test_report_is_frozen_and_serialisable() -> None:
    report = aa.AspectAuditReport(
        path="clips/a.mkv", width=160, height=90, display_aspect_ratio=16 / 9,
        expected_aspect_ratio=16 / 9, top_bar_px=0, bottom_bar_px=0, left_bar_px=0,
        right_bar_px=0, has_letterbox=False, has_pillarbox=False, passed=True,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        report.passed = False
    data = report.to_dict()
    assert list(data) == [
        "path", "width", "height", "display_aspect_ratio", "expected_aspect_ratio",
        "top_bar_px", "bottom_bar_px", "left_bar_px", "right_bar_px", "has_letterbox",
        "has_pillarbox", "passed", "issues",
    ]
    assert data["issues"] == []
    assert data["display_aspect_ratio"] == pytest.approx(1.777778)
    assert json.loads(json.dumps(data)) == data


def test_exports() -> None:
    assert set(aa.__all__) == {
        "AspectAuditError", "AspectAuditReport", "audit_clip_aspect", "detect_letterbox_bars",
    }
    assert issubclass(aa.AspectAuditError, ValueError)


# --------------------------------------------------------------------------- #
# Portable path labels
# --------------------------------------------------------------------------- #
def test_portable_path_labels() -> None:
    assert aa._portable_path(Path("clips/a.mp4")) == "clips/a.mp4"
    assert aa._portable_path(Path("./clips/./a.mp4")) == "clips/a.mp4"
    absolute = Path(Path.cwd().anchor) / "some" / "dir" / "b.mp4"
    assert aa._portable_path(absolute) == "b.mp4"
    assert aa._portable_path(Path("../c.mp4")) == "c.mp4"
    assert aa._portable_path(Path("x/../../d.mp4")) == "d.mp4"
    assert aa._portable_path(Path("~user/e.mp4")) == "e.mp4"
    for label in (
        aa._portable_path(absolute),
        aa._portable_path(Path("../c.mp4")),
        aa._portable_path(Path("clips/a.mp4")),
    ):
        assert not label.startswith("/")
        assert ".." not in Path(label).parts


# --------------------------------------------------------------------------- #
# Input refusals
# --------------------------------------------------------------------------- #
def test_symlink_input_refused(tmp_path: Path) -> None:
    target = tmp_path / "real.mkv"
    target.write_bytes(b"not really a video")
    link = tmp_path / "link.mkv"
    link.symlink_to(target)
    with pytest.raises(aa.AspectAuditError, match="symlink"):
        aa.audit_clip_aspect(link)


def test_broken_symlink_refused(tmp_path: Path) -> None:
    link = tmp_path / "dangling.mkv"
    link.symlink_to(tmp_path / "missing.mkv")
    with pytest.raises(aa.AspectAuditError, match="symlink"):
        aa.audit_clip_aspect(link)


def test_symlink_checked_before_resolve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "real.mkv"
    target.write_bytes(b"x")
    link = tmp_path / "link.mkv"
    link.symlink_to(target)

    def boom(self: Path, *args: Any, **kwargs: Any) -> Path:
        raise AssertionError("resolve() must not run for symlink inputs")

    monkeypatch.setattr(Path, "resolve", boom)
    with pytest.raises(aa.AspectAuditError, match="symlink"):
        aa.audit_clip_aspect(link)


def test_missing_file_refused(tmp_path: Path) -> None:
    with pytest.raises(aa.AspectAuditError, match="not found") as info:
        aa.audit_clip_aspect(tmp_path / "nope.mkv")
    assert str(tmp_path) not in str(info.value)


def test_directory_refused(tmp_path: Path) -> None:
    with pytest.raises(aa.AspectAuditError, match="not a regular file"):
        aa.audit_clip_aspect(tmp_path)


def test_non_path_input_refused() -> None:
    with pytest.raises(aa.AspectAuditError):
        aa.audit_clip_aspect(123)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout_s": None},
        {"timeout_s": 0},
        {"timeout_s": -1.0},
        {"timeout_s": float("inf")},
        {"timeout_s": "30"},
        {"expected_aspect_ratio": 0},
        {"expected_aspect_ratio": -1.5},
        {"expected_aspect_ratio": float("nan")},
        {"tolerance": -0.01},
        {"min_bar_px": 0},
        {"luma_threshold": 300},
    ],
)
def test_invalid_audit_params_rejected(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")
    with pytest.raises(aa.AspectAuditError):
        aa.audit_clip_aspect(clip, **kwargs)


# --------------------------------------------------------------------------- #
# Real synthetic clips
# --------------------------------------------------------------------------- #
@needs_ffmpeg
def test_real_clean_16x9_clip_passes(tmp_path: Path) -> None:
    clip = tmp_path / "clean.mkv"
    encode_pngs(tmp_path / "src", [rgb_frame()] * 10, clip)
    report = aa.audit_clip_aspect(clip)
    assert report.passed is True, report.issues
    assert (report.width, report.height) == (160, 90)
    assert report.display_aspect_ratio == pytest.approx(16 / 9, abs=1e-5)
    assert report.issues == ()
    assert report.path == "clean.mkv"


@needs_ffmpeg
def test_real_letterboxed_clip_fails(tmp_path: Path) -> None:
    clip = tmp_path / "letter.mkv"
    encode_pngs(tmp_path / "src", [letterboxed(top=10, bottom=12)] * 10, clip)
    report = aa.audit_clip_aspect(clip)
    assert report.passed is False
    assert report.has_letterbox is True and report.has_pillarbox is False
    assert (report.top_bar_px, report.bottom_bar_px) == (10, 12)
    assert any(issue.startswith("letterbox") for issue in report.issues)


@needs_ffmpeg
def test_real_pillarboxed_clip_fails(tmp_path: Path) -> None:
    clip = tmp_path / "pillar.mkv"
    encode_pngs(tmp_path / "src", [pillarboxed(left=20, right=20)] * 10, clip)
    report = aa.audit_clip_aspect(clip)
    assert report.passed is False
    assert report.has_pillarbox is True and report.has_letterbox is False
    assert (report.left_bar_px, report.right_bar_px) == (20, 20)
    assert any(issue.startswith("pillarbox") for issue in report.issues)


@needs_ffmpeg
def test_real_fade_to_black_does_not_fake_bars(tmp_path: Path) -> None:
    black = np.zeros((90, 160, 3), dtype=np.uint8)
    clip = tmp_path / "fade.mkv"
    encode_pngs(tmp_path / "src", [black, rgb_frame(), rgb_frame(), rgb_frame()], clip)
    report = aa.audit_clip_aspect(clip)
    assert report.has_letterbox is False and report.has_pillarbox is False


@needs_ffmpeg
def test_real_aspect_mismatch_fails(tmp_path: Path) -> None:
    clip = tmp_path / "square.mkv"
    encode_pngs(tmp_path / "src", [rgb_frame(100, 100)] * 5, clip)
    report = aa.audit_clip_aspect(clip)
    assert report.passed is False
    assert report.display_aspect_ratio == pytest.approx(1.0)
    assert any(issue.startswith("aspect_ratio_mismatch") for issue in report.issues)
    ok = aa.audit_clip_aspect(clip, expected_aspect_ratio=1.0)
    assert ok.passed is True


@needs_ffmpeg
def test_real_still_image_audited(tmp_path: Path) -> None:
    from PIL import Image

    image = tmp_path / "still.png"
    Image.fromarray(letterboxed(top=9, bottom=9)).save(image)
    report = aa.audit_clip_aspect(image)
    assert report.has_letterbox is True
    assert (report.top_bar_px, report.bottom_bar_px) == (9, 9)


@needs_ffmpeg
def test_real_relative_path_label(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "clips").mkdir()
    clip = tmp_path / "clips" / "rel.mkv"
    encode_pngs(tmp_path / "src", [rgb_frame()] * 3, clip)
    monkeypatch.chdir(tmp_path)
    report = aa.audit_clip_aspect(Path("clips") / "rel.mkv")
    assert report.path == "clips/rel.mkv"
    absolute = aa.audit_clip_aspect(clip)
    assert absolute.path == "rel.mkv"


@needs_ffmpeg
def test_real_non_video_file_errors(tmp_path: Path) -> None:
    junk = tmp_path / "junk.mkv"
    junk.write_text("this is not a video", encoding="utf-8")
    with pytest.raises(aa.AspectAuditError):
        aa.audit_clip_aspect(junk)


@needs_ffmpeg
def test_real_audio_only_file_errors(tmp_path: Path) -> None:
    wav = tmp_path / "tone.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
         "sine=frequency=440:duration=0.5", str(wav)],
        check=True,
        timeout=60,
    )
    with pytest.raises(aa.AspectAuditError, match="no video stream"):
        aa.audit_clip_aspect(wav)


@needs_ffmpeg
def test_real_timeout_is_enforced(tmp_path: Path) -> None:
    clip = tmp_path / "clean.mkv"
    encode_pngs(tmp_path / "src", [rgb_frame()] * 3, clip)
    with pytest.raises(aa.AspectAuditError, match="timed out"):
        aa.audit_clip_aspect(clip, timeout_s=1e-6)


# --------------------------------------------------------------------------- #
# Mocked subprocess timeout / error paths
# --------------------------------------------------------------------------- #
class FakeProc:
    def __init__(self, *, hang: bool = False, drain_hangs: bool = False,
                 returncode: int = 0, out: bytes = b"", err: bytes = b"") -> None:
        self.hang = hang
        self.drain_hangs = drain_hangs
        self.returncode = returncode
        self.out = out
        self.err = err
        self.killed = False
        self.communicate_timeouts: list[Any] = []
        self.stdout = None
        self.stderr = None

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        self.communicate_timeouts.append(timeout)
        if timeout is None:
            raise AssertionError("communicate must use an explicit timeout")
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout)
        if self.killed and self.drain_hangs:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout)
        return self.out, self.err

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode


def patch_popen(monkeypatch: pytest.MonkeyPatch, factory: Any) -> list[FakeProc]:
    created: list[FakeProc] = []

    def fake_popen(cmd: Any, **kwargs: Any) -> FakeProc:
        proc = factory(cmd)
        created.append(proc)
        return proc

    monkeypatch.setattr(aa.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(aa.shutil, "which", lambda name: "/usr/bin/" + name)
    return created


def test_bounded_run_timeout_kills_and_drains(monkeypatch: pytest.MonkeyPatch) -> None:
    created = patch_popen(monkeypatch, lambda cmd: FakeProc(hang=True))
    with pytest.raises(aa.AspectAuditError, match="timed out"):
        aa._run_bounded(["ffprobe"], 0.5, "ffprobe")
    proc = created[0]
    assert proc.killed
    assert proc.communicate_timeouts == [0.5, aa.KILL_GRACE_S]
    assert aa.KILL_GRACE_S == 5.0


def test_bounded_run_drain_timeout_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    created = patch_popen(monkeypatch, lambda cmd: FakeProc(hang=True, drain_hangs=True))
    with pytest.raises(aa.AspectAuditError, match="timed out"):
        aa._run_bounded(["ffmpeg"], 0.5, "ffmpeg")
    assert created[0].killed


def test_bounded_run_start_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(cmd: Any, **kwargs: Any) -> Any:
        raise OSError("no exec")

    monkeypatch.setattr(aa.subprocess, "Popen", fail)
    with pytest.raises(aa.AspectAuditError, match="could not be started"):
        aa._run_bounded(["ffprobe"], 1.0, "ffprobe")


def test_bounded_run_rejects_none_timeout() -> None:
    with pytest.raises(aa.AspectAuditError, match="non-None"):
        aa._run_bounded(["ffprobe"], None, "ffprobe")


def test_audit_probe_timeout_propagates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")
    patch_popen(monkeypatch, lambda cmd: FakeProc(hang=True))
    with pytest.raises(aa.AspectAuditError, match="ffprobe timed out"):
        aa.audit_clip_aspect(clip, timeout_s=0.2)


def test_audit_probe_error_propagates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")
    patch_popen(monkeypatch, lambda cmd: FakeProc(returncode=1, err=b"Invalid data"))
    with pytest.raises(aa.AspectAuditError, match="ffprobe could not read c.mkv"):
        aa.audit_clip_aspect(clip)


def test_audit_invalid_probe_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")
    patch_popen(monkeypatch, lambda cmd: FakeProc(out=b"{not json"))
    with pytest.raises(aa.AspectAuditError, match="invalid metadata"):
        aa.audit_clip_aspect(clip)


def probe_json(width: int = 160, height: int = 90, sar: str | None = "1:1",
               duration: str | None = "1.0") -> bytes:
    stream: dict[str, Any] = {"width": width, "height": height}
    if sar is not None:
        stream["sample_aspect_ratio"] = sar
    if duration is not None:
        stream["duration"] = duration
    return json.dumps({"streams": [stream], "format": {}}).encode("utf-8")


def test_audit_ffmpeg_timeout_propagates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")

    def factory(cmd: Any) -> FakeProc:
        if cmd[0] == "ffprobe":
            return FakeProc(out=probe_json())
        return FakeProc(hang=True)

    patch_popen(monkeypatch, factory)
    with pytest.raises(aa.AspectAuditError, match="ffmpeg timed out"):
        aa.audit_clip_aspect(clip, timeout_s=0.2)


def test_audit_truncated_frame_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")

    def factory(cmd: Any) -> FakeProc:
        if cmd[0] == "ffprobe":
            return FakeProc(out=probe_json())
        return FakeProc(out=b"\x00" * 10)

    patch_popen(monkeypatch, factory)
    with pytest.raises(aa.AspectAuditError, match="no frame decoded"):
        aa.audit_clip_aspect(clip)


def test_mocked_frames_letterbox_and_sample_aspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")
    frame = letterboxed(top=10, bottom=10).tobytes()

    def factory(cmd: Any) -> FakeProc:
        if cmd[0] == "ffprobe":
            return FakeProc(out=probe_json(sar="4:3", duration=None))
        return FakeProc(out=frame)

    created = patch_popen(monkeypatch, factory)
    report = aa.audit_clip_aspect(clip)
    assert report.has_letterbox is True
    assert (report.top_bar_px, report.bottom_bar_px) == (10, 10)
    assert report.display_aspect_ratio == pytest.approx((160 * 4 / 3) / 90, abs=1e-5)
    assert report.passed is False
    assert len(created) == 2  # one probe + one frame when duration is unknown


def test_mocked_minimum_bars_across_samples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")
    outputs = iter([
        np.zeros((90, 160, 3), dtype=np.uint8).tobytes(),
        letterboxed(top=8, bottom=8).tobytes(),
        rgb_frame().tobytes(),
    ])

    def factory(cmd: Any) -> FakeProc:
        if cmd[0] == "ffprobe":
            return FakeProc(out=probe_json())
        return FakeProc(out=next(outputs))

    patch_popen(monkeypatch, factory)
    report = aa.audit_clip_aspect(clip)
    assert report.passed is True
    assert report.top_bar_px == 0


def test_mocked_all_black_clip_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = tmp_path / "c.mkv"
    clip.write_bytes(b"x")
    black = np.zeros((90, 160, 3), dtype=np.uint8).tobytes()

    def factory(cmd: Any) -> FakeProc:
        if cmd[0] == "ffprobe":
            return FakeProc(out=probe_json())
        return FakeProc(out=black)

    patch_popen(monkeypatch, factory)
    report = aa.audit_clip_aspect(clip)
    assert report.passed is False
    assert "all_sampled_frames_black" in report.issues


@pytest.mark.parametrize(
    ("text", "expected"),
    [("16:9", 16 / 9), ("4/3", 4 / 3), ("0:1", None), ("N/A", None), (None, None),
     ("1:0", None), ("x:y", None)],
)
def test_parse_ratio(text: Any, expected: float | None) -> None:
    result = aa._parse_ratio(text)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)


# --------------------------------------------------------------------------- #
# Watchdog and guardrails
# --------------------------------------------------------------------------- #
def test_watchdog_kills_stalled_child() -> None:
    proc = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"])
    watchdog = aa._DeadlineWatchdog(proc, 0.3).start()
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
    watchdog = aa._DeadlineWatchdog(proc, 30).start()
    try:
        assert proc.wait(timeout=10) == 0
    finally:
        watchdog.cancel()
    assert not watchdog.expired
    assert watchdog._timer.daemon is True


def test_module_uses_timeouts_watchdog_and_no_network() -> None:
    source = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    banned = {"socket", "http", "urllib", "requests", "httpx", "aiohttp", "ftplib"}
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
        if isinstance(node, ast.Try):
            for stmt in node.finalbody:
                for inner in ast.walk(stmt):
                    if (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Attribute)
                        and inner.func.attr == "cancel"
                    ):
                        found_cancel_in_finally = True
    assert found_cancel_in_finally
    assert "threading.Timer" in source
    assert ".daemon = True" in source
    assert "communicate(timeout=KILL_GRACE_S)" in source
    assert source.index("is_symlink()") < source.index("def audit_clip_aspect")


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
