"""Tests for the 16:9 / 9:16 end-card and CTA bumper generator (animepipe.post.end_card).

All media is synthetic and written under tmp_path. Everything is offline: network
access is blocked for every test.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import socket
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.ops.hygiene import RETIRED_TERMS
from animepipe.post import end_card as ec
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "animepipe" / "post" / "end_card.py"
TEST_FILE = Path(__file__).resolve()
BG = (18, 16, 20)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access attempted during offline test")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)


def _small(aspect: str = "16:9", **kwargs: object) -> ec.EndCardSpec:
    size = {"width": 640, "height": 360} if aspect == "16:9" else {"width": 360, "height": 640}
    base: dict[str, object] = {
        "aspect_ratio": aspect,
        "title": "The Long Road Home",
        "subtitle": "Episode finale",
        "cta_text": "Subscribe for the next chapter",
        **size,
    }
    base.update(kwargs)
    return ec.EndCardSpec(**base)


def _arr(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB"), dtype=np.int16)


def _content_mask(img: Image.Image, background: tuple[int, int, int] = BG) -> np.ndarray:
    diff = np.abs(_arr(img) - np.array(background, dtype=np.int16)).sum(axis=2)
    return diff > 12


def _decode(path: Path) -> list[np.ndarray]:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, timeout=60, check=True, stdin=subprocess.DEVNULL,
    )
    w, h = (int(v) for v in probe.stdout.decode("utf-8").strip().split(",")[:2])
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "rawvideo",
         "-pix_fmt", "rgb24", "pipe:1"],
        capture_output=True, timeout=120, check=True, stdin=subprocess.DEVNULL,
    ).stdout
    frame_bytes = w * h * 3
    return [
        np.frombuffer(raw[i:i + frame_bytes], dtype=np.uint8).reshape(h, w, 3)
        for i in range(0, len(raw), frame_bytes)
    ]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- spec


def test_exports_listed_in_all() -> None:
    for name in ("EndCardSpec", "EndCardResult", "render_end_card_frame", "render_end_card_video"):
        assert name in ec.__all__
        assert hasattr(ec, name)


def test_default_sizes() -> None:
    assert ec.EndCardSpec(aspect_ratio="16:9").size == (1920, 1080)
    assert ec.EndCardSpec(aspect_ratio="9:16").size == (1080, 1920)
    assert ec.EndCardSpec().aspect_ratio == "16:9"


def test_safe_boxes_match_generic_zones() -> None:
    assert ec.EndCardSpec(aspect_ratio="16:9").safe_box() == (96, 54, 1824, 1026)
    assert ec.EndCardSpec(aspect_ratio="9:16").safe_box() == (44, 192, 918, 1536)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"aspect_ratio": "1:1"},
        {"aspect_ratio": "4:5"},
        {"width": 641, "height": 360},
        {"width": 640, "height": 400},
        {"width": 640, "height": 640},
        {"width": 32, "height": 18},
        {"width": True, "height": 360},
        {"duration_s": 0},
        {"duration_s": -1},
        {"duration_s": float("nan")},
        {"duration_s": float("inf")},
        {"duration_s": "5"},
        {"fps": 0.5},
        {"fps": 240},
        {"duration_s": 0.01, "fps": 24},
        {"fade_in_s": -0.1},
        {"fade_in_s": 3, "fade_out_s": 3, "duration_s": 5},
        {"background_color": (0, 0)},
        {"title_color": (0, 0, 256)},
        {"accent_color": "#ffffff"},
        {"title": 5},
        {"subtitle": "x" * 501},
        {"allow_paid": True},
        {"background_image": "missing-background.png"},
        {"logo_image": ""},
        {"font_path": "missing-font.ttf"},
    ],
)
def test_invalid_specs_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ec.EndCardError):
        ec.EndCardSpec(**kwargs)


def test_custom_size_within_tolerance_accepted() -> None:
    assert ec.EndCardSpec(width=1280, height=720).size == (1280, 720)
    assert ec.EndCardSpec(aspect_ratio="9:16", width=720, height=1280).size == (720, 1280)


def test_functions_reject_non_spec(tmp_path: Path) -> None:
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_frame({"title": "x"})
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_video("nope", tmp_path / "a.mp4")


# ---------------------------------------------------------------- frame


@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
def test_frame_size_mode_and_determinism(aspect: str) -> None:
    spec = _small(aspect)
    a = ec.render_end_card_frame(spec)
    b = ec.render_end_card_frame(spec)
    assert a.mode == "RGB"
    assert a.size == spec.size
    assert a.tobytes() == b.tobytes()
    assert _content_mask(a).any()


@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
def test_content_stays_inside_safe_box(aspect: str) -> None:
    spec = _small(
        aspect,
        title="A Very Long Title That Must Wrap Across Several Lines In The Card",
        subtitle="With a subtitle that is also fairly long and wraps as needed",
        cta_text="Watch the full episode now on your favourite channel",
    )
    mask = _content_mask(ec.render_end_card_frame(spec))
    ys, xs = np.nonzero(mask)
    x0, y0, x1, y1 = spec.safe_box()
    assert xs.min() >= x0 and xs.max() < x1
    assert ys.min() >= y0 and ys.max() < y1


def test_blank_spec_renders_plain_background() -> None:
    img = ec.render_end_card_frame(_small(title="", subtitle="", cta_text=""))
    assert not _content_mask(img).any()


def test_cta_only_and_title_only_render() -> None:
    for kwargs in ({"title": "", "subtitle": ""}, {"subtitle": "", "cta_text": ""},
                   {"title": "", "cta_text": ""}):
        assert _content_mask(ec.render_end_card_frame(_small(**kwargs))).any()


def test_long_unbreakable_word_shrinks_to_fit() -> None:
    spec = _small("9:16", title="W" * 60, subtitle="", cta_text="")
    mask = _content_mask(ec.render_end_card_frame(spec))
    _, xs = np.nonzero(mask)
    x0, _, x1, _ = spec.safe_box()
    assert xs.min() >= x0 and xs.max() < x1


def test_multiline_text_is_supported() -> None:
    one = ec.render_end_card_frame(_small(title="Road Home"))
    two = ec.render_end_card_frame(_small(title="Road\nHome"))
    assert one.tobytes() != two.tobytes()


def test_logo_is_drawn_inside_safe_box(tmp_path: Path) -> None:
    logo = tmp_path / "logo.png"
    Image.new("RGBA", (300, 120), (220, 40, 40, 255)).save(logo)
    spec = _small(logo_image=logo)
    without = ec.render_end_card_frame(_small())
    img = ec.render_end_card_frame(spec)
    assert img.tobytes() != without.tobytes()
    ys, xs = np.nonzero(_content_mask(img))
    x0, y0, x1, y1 = spec.safe_box()
    assert xs.min() >= x0 and xs.max() < x1 and ys.min() >= y0 and ys.max() < y1
    red = (_arr(img)[:, :, 0] > 120) & (_arr(img)[:, :, 1] < 90)
    assert red.any()


def test_background_image_is_covered_and_shaded(tmp_path: Path) -> None:
    bg = tmp_path / "bg.png"
    Image.new("RGB", (200, 500), (200, 200, 200)).save(bg)
    spec = _small(background_image=bg, title="", subtitle="", cta_text="")
    arr = _arr(ec.render_end_card_frame(spec))
    assert arr.shape == (360, 640, 3)
    expected = 0.55 * 200 + 0.45 * np.array(BG)
    assert np.all(np.abs(arr - expected) <= 2)


def test_corrupt_logo_raises(tmp_path: Path) -> None:
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_frame(_small(logo_image=bad))


def test_explicit_font_path(tmp_path: Path) -> None:
    dejavu = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if not dejavu.is_file():
        pytest.skip("DejaVu Sans not installed")
    font = tmp_path / "font.ttf"
    font.write_bytes(dejavu.read_bytes())
    img = ec.render_end_card_frame(_small(font_path=font))
    assert img.size == (640, 360)


# ---------------------------------------------------------------- video


@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
def test_video_dimensions_frames_and_result(tmp_path: Path, aspect: str) -> None:
    spec = _small(aspect, duration_s=1.0, fps=12)
    out = tmp_path / "bumper.mp4"
    result = ec.render_end_card_video(spec, out)
    assert out.is_file()
    frames = _decode(out)
    assert len(frames) == 12 == result.frame_count
    assert frames[0].shape[:2] == (spec.size[1], spec.size[0])
    assert result.output_file == "bumper.mp4"
    assert result.aspect_ratio == aspect
    assert (result.width, result.height) == spec.size
    assert result.sha256 == _sha(out)
    assert result.size_bytes == out.stat().st_size
    assert result.safe_box == spec.safe_box()
    data = json.loads(result.to_json())
    assert data["output_file"] == "bumper.mp4"
    assert "/" not in data["output_file"]
    hold = _arr(ec.render_end_card_frame(spec))
    assert np.abs(frames[5].astype(np.int16) - hold).mean() < 4
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bumper.mp4"]


def test_video_is_deterministic(tmp_path: Path) -> None:
    spec = _small(duration_s=1.0, fps=10, fade_in_s=0.3, fade_out_s=0.3)
    a = ec.render_end_card_video(spec, tmp_path / "a.mp4")
    b = ec.render_end_card_video(spec, tmp_path / "b.mp4")
    assert a.sha256 == b.sha256


def test_fades_darken_start_and_end(tmp_path: Path) -> None:
    spec = _small(duration_s=2.0, fps=10, fade_in_s=0.5, fade_out_s=0.5)
    out = tmp_path / "fade.mp4"
    ec.render_end_card_video(spec, out)
    frames = _decode(out)
    assert len(frames) == 20
    bg = np.array(BG, dtype=np.int16)
    first = np.abs(frames[0].astype(np.int16) - bg).mean()
    middle = np.abs(frames[10].astype(np.int16) - bg).mean()
    last = np.abs(frames[-1].astype(np.int16) - bg).mean()
    early = np.abs(frames[2].astype(np.int16) - bg).mean()
    assert first < 1.0
    assert first < early < middle
    assert last < middle


def test_video_overwrites_existing_atomically(tmp_path: Path) -> None:
    out = tmp_path / "again.mp4"
    out.write_bytes(b"old")
    ec.render_end_card_video(_small(duration_s=0.5, fps=10), out)
    assert out.read_bytes()[4:8] == b"ftyp"
    assert [p.name for p in tmp_path.iterdir()] == ["again.mp4"]


@pytest.mark.parametrize("name", ["out.mov", "out", "out.mkv"])
def test_video_rejects_non_mp4(tmp_path: Path, name: str) -> None:
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_video(_small(), tmp_path / name)


def test_video_rejects_missing_directory_and_directory_target(tmp_path: Path) -> None:
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_video(_small(), tmp_path / "missing" / "a.mp4")
    (tmp_path / "dir.mp4").mkdir()
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_video(_small(), tmp_path / "dir.mp4")
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_video(_small(), "")


@pytest.mark.parametrize("timeout", [None, 0, -1, float("nan"), "30"])
def test_video_requires_explicit_positive_timeout(tmp_path: Path, timeout: object) -> None:
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_video(_small(), tmp_path / "t.mp4", timeout_s=timeout)
    assert list(tmp_path.iterdir()) == []


def test_watchdog_is_daemon_and_cancelled() -> None:
    proc = subprocess.Popen([sys.executable, "-B", "-c", "pass"])
    try:
        dog = ec._DeadlineWatchdog([proc], 30.0)
        assert dog._timer.daemon is True
        dog.start()
        dog.cancel()
        dog._timer.join(timeout=5)
        assert not dog._timer.is_alive()
        assert dog.expired is False
    finally:
        proc.wait(timeout=30)


def test_watchdog_kills_children() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-B", "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL
    )
    dog = ec._DeadlineWatchdog([proc], 0.2).start()
    try:
        assert proc.wait(timeout=30) != 0
        assert dog.expired is True
    finally:
        dog.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)


def test_encode_failure_leaves_no_partial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ec.shutil, "which", lambda name: None)
    with pytest.raises(ec.EndCardError):
        ec.render_end_card_video(_small(), tmp_path / "x.mp4")
    assert list(tmp_path.iterdir()) == []


def test_ffmpeg_error_is_reported_and_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_popen = subprocess.Popen

    def fake_popen(cmd: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
        return real_popen(
            [sys.executable, "-B", "-c", "import sys; sys.stdin.buffer.read(); sys.exit(3)"],
            **kwargs,
        )

    monkeypatch.setattr(ec.subprocess, "Popen", fake_popen)
    with pytest.raises(ec.EndCardError, match="exit 3"):
        ec.render_end_card_video(_small(duration_s=0.5, fps=10), tmp_path / "f.mp4")
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- guardrails


def _sources() -> list[str]:
    return [MODULE.read_text(encoding="utf-8"), TEST_FILE.read_text(encoding="utf-8")]


def test_no_private_names_or_retired_terms() -> None:
    for text in _sources():
        assert not contains_private_term(text)
        low = text.lower()
        for term in RETIRED_TERMS:
            assert term not in low


def test_no_machine_path_literals_or_suppressions() -> None:
    suppression = re.compile("#" + r"\s*(no" + "qa|type:" + r"\s*ign" + "ore|prag" + "ma)")
    for text in _sources():
        assert "/work" + "space/" not in text
        assert "/home/" + "box/" not in text
        assert not suppression.search(text)


def test_no_network_imports() -> None:
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    banned = {"socket", "http", "urllib", "requests", "httpx", "aiohttp", "ftplib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in banned
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned


def test_every_subprocess_call_has_timeout() -> None:
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"run", "wait", "communicate", "check_output"}:
                kws = {kw.arg: kw.value for kw in node.keywords}
                assert "timeout" in kws
                assert not (isinstance(kws["timeout"], ast.Constant) and kws["timeout"].value is None)


def test_text_io_uses_explicit_encoding() -> None:
    for text in _sources():
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in {"read_text", "write_text"}:
                    assert any(kw.arg == "encoding" for kw in node.keywords)
