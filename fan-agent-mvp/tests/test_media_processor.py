"""Unit tests for fan_agent_mvp.media_processor (Slice 4)."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from fan_agent_mvp import media_processor as mp
from fan_agent_mvp.config import ConfigError
from fan_agent_mvp.media_processor import (
    MediaError,
    assert_zero_audio,
    cut_hook_clip,
    cut_preview_gif,
    export_small_preview_sheet,
    export_thumbnail,
    probe_media,
    scan_c2pa_atoms,
)
from fan_agent_mvp.schemas import AudioMode, MediaArtifact

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe required",
)


def _ffmpeg(*args: str) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", *args],
        check=True,
        capture_output=True,
        timeout=120,
    )


def _ffprobe_json(path: Path, *extra: str) -> dict:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-of", "json", *extra, str(path)],
        check=True,
        capture_output=True,
        timeout=30,
    )
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def media_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("media-fixtures")


@pytest.fixture(scope="module")
def silent_video(media_dir: Path) -> Path:
    path = media_dir / "silent.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=8",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
    )  # fmt: skip
    return path


@pytest.fixture(scope="module")
def audio_video(media_dir: Path) -> Path:
    path = media_dir / "with_audio.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=8",
        "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=44100:duration=8",
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        "-metadata", "title=fixture-title",
        str(path),
    )  # fmt: skip
    return path


@pytest.fixture
def work(tmp_path: Path) -> Path:
    d = tmp_path / "fan-agent-exports"
    d.mkdir()
    return d


def _box_order(path: Path) -> list[bytes]:
    data = path.read_bytes()
    found = [(data.find(tag), tag) for tag in (b"moov", b"mdat")]
    return [tag for pos, tag in sorted(found) if pos >= 0]


# --- error type & probing ---------------------------------------------------


def test_media_error_is_runtime_error() -> None:
    assert issubclass(MediaError, RuntimeError)


def test_probe_silent_video(silent_video: Path) -> None:
    info = probe_media(silent_video)
    assert set(info) >= {
        "width", "height", "duration_sec", "video_streams",
        "audio_streams", "codec_name", "pix_fmt", "color_space",
    }  # fmt: skip
    assert (info["width"], info["height"]) == (640, 360)
    assert info["video_streams"] == 1
    assert info["audio_streams"] == 0
    assert info["codec_name"] == "h264"
    assert info["pix_fmt"] == "yuv420p"
    assert 7.5 <= info["duration_sec"] <= 8.5


def test_probe_audio_video_counts_audio(audio_video: Path) -> None:
    assert probe_media(audio_video)["audio_streams"] == 1


def test_probe_missing_file_raises(work: Path) -> None:
    with pytest.raises(MediaError):
        probe_media(work / "missing.mp4")


def test_probe_uses_list_args_no_shell(monkeypatch: pytest.MonkeyPatch, silent_video: Path) -> None:
    seen: dict = {}
    real = subprocess.run

    def spy(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return real(args, **kwargs)

    monkeypatch.setattr(mp.subprocess, "run", spy)
    probe_media(silent_video)
    assert isinstance(seen["args"], list)
    assert seen["args"][:7] == [
        "ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json",
    ]  # fmt: skip
    assert seen["kwargs"].get("shell", False) is False
    assert seen["kwargs"]["timeout"] == 30


def test_probe_corrupt_file_raises(work: Path) -> None:
    bad = work / "bad.mp4"
    bad.write_bytes(b"not a video at all")
    with pytest.raises(MediaError):
        probe_media(bad)


# --- C2PA scanning ----------------------------------------------------------


def test_scan_clean_video_false(silent_video: Path) -> None:
    assert scan_c2pa_atoms(silent_video) is False


@pytest.mark.parametrize("marker", [b"c2pa", b"jumb", b"c2ma", b"c2cl"])
def test_scan_detects_injected_marker(work: Path, silent_video: Path, marker: bytes) -> None:
    injected = work / f"inj-{marker.decode()}.mp4"
    injected.write_bytes(silent_video.read_bytes() + b"\x00\x00\x00\x20" + marker + b"xxxx")
    assert scan_c2pa_atoms(injected) is True


@pytest.mark.parametrize("split", [1, 2, 3])
def test_scan_detects_marker_across_chunk_boundary(
    work: Path, monkeypatch: pytest.MonkeyPatch, split: int
) -> None:
    monkeypatch.setattr(mp, "_SCAN_CHUNK_BYTES", 64)
    marker = b"jumb"
    data = b"A" * (64 - split) + marker + b"B" * 100
    path = work / "boundary.bin"
    path.write_bytes(data)
    assert scan_c2pa_atoms(path) is True


def test_scan_missing_file_raises(work: Path) -> None:
    with pytest.raises(MediaError):
        scan_c2pa_atoms(work / "nope.bin")


# --- assert_zero_audio ------------------------------------------------------


def test_assert_zero_audio_passes_for_silent(silent_video: Path) -> None:
    assert assert_zero_audio(silent_video) is None


def test_assert_zero_audio_fails_for_audio(audio_video: Path) -> None:
    with pytest.raises(MediaError, match="audio"):
        assert_zero_audio(audio_video)


# --- cut_hook_clip ----------------------------------------------------------


def test_silent_clip_strips_audio_from_audio_source(audio_video: Path, work: Path) -> None:
    out = work / "hook_silent.mp4"
    art = cut_hook_clip(audio_video, out, start_sec=1.0, duration_sec=3.0)
    assert isinstance(art, MediaArtifact)
    assert art.kind == "clip"
    assert art.audio_mode == AudioMode.SILENT
    assert art.audio_streams == 0
    assert art.has_c2pa is False
    assert out.is_file()
    assert_zero_audio(out)
    assert probe_media(out)["audio_streams"] == 0
    assert 2.5 <= art.duration_sec <= 3.5
    assert art.sha256 == hashlib.sha256(out.read_bytes()).hexdigest()
    assert art.size_bytes == out.stat().st_size
    assert (art.width, art.height) == (640, 360)


def test_silent_clip_default_mode_and_duration(silent_video: Path, work: Path) -> None:
    art = cut_hook_clip(silent_video, work / "default.mp4")
    assert art.audio_mode == AudioMode.SILENT
    assert 5.5 <= art.duration_sec <= 6.5


def test_clip_encoding_contract(audio_video: Path, work: Path) -> None:
    out = work / "contract.mp4"
    cut_hook_clip(audio_video, out, duration_sec=2.0)
    stream = _ffprobe_json(out, "-show_streams", "-show_format")
    video = next(s for s in stream["streams"] if s["codec_type"] == "video")
    assert video["pix_fmt"] == "yuv420p"
    assert video["color_space"] == "bt709"
    assert video.get("color_primaries") == "bt709"
    assert video.get("color_transfer") == "bt709"
    assert video["r_frame_rate"] == video["avg_frame_rate"]
    tags = stream["format"].get("tags", {})
    assert "title" not in tags
    assert _box_order(out) == [b"moov", b"mdat"]  # +faststart


def test_blocked_voice_hard_fails_without_output(audio_video: Path, work: Path) -> None:
    out = work / "blocked.mp4"
    with pytest.raises(MediaError, match="^Blocked voice audio cannot be exported for social$"):
        cut_hook_clip(audio_video, out, audio_mode=AudioMode.BLOCKED_VOICE)
    assert not out.exists()


def test_blocked_voice_string_value_hard_fails(audio_video: Path, work: Path) -> None:
    with pytest.raises(MediaError, match="Blocked voice"):
        cut_hook_clip(audio_video, work / "b2.mp4", audio_mode="blocked_voice")


def test_unknown_audio_mode_rejected(audio_video: Path, work: Path) -> None:
    with pytest.raises(MediaError, match="audio_mode"):
        cut_hook_clip(audio_video, work / "u.mp4", audio_mode="loud")


@pytest.mark.parametrize("duration", [0.5, 0.99, 15.01, 60.0])
def test_clip_duration_bounds(silent_video: Path, work: Path, duration: float) -> None:
    with pytest.raises(MediaError, match="duration_sec"):
        cut_hook_clip(silent_video, work / "dur.mp4", duration_sec=duration)


@pytest.mark.parametrize("duration", [1.0, 15.0])
def test_clip_duration_bounds_inclusive(silent_video: Path, work: Path, duration: float) -> None:
    art = cut_hook_clip(silent_video, work / f"dur-{duration}.mp4", duration_sec=duration)
    assert art.kind == "clip"


def test_clip_negative_start_rejected(silent_video: Path, work: Path) -> None:
    with pytest.raises(MediaError, match="start_sec"):
        cut_hook_clip(silent_video, work / "neg.mp4", start_sec=-1.0)


def test_clip_rejects_disposable_output_dir(silent_video: Path, work: Path) -> None:
    with pytest.raises(ConfigError):
        cut_hook_clip(silent_video, work / "out" / "clip.mp4")


def test_clip_rejects_missing_source(work: Path) -> None:
    with pytest.raises(MediaError, match="not found"):
        cut_hook_clip(work / "missing.mp4", work / "x.mp4")


def _measure_loudness(path: Path) -> float:
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-map", "0:a:0",
         "-af", "ebur128=peak=true", "-f", "null", "-"],
        check=True, capture_output=True, timeout=60,
    )  # fmt: skip
    text = proc.stderr.decode()
    summary = text[text.rfind("Summary:") :]
    for line in summary.splitlines():
        if line.strip().startswith("I:"):
            return float(line.split()[1])
    raise AssertionError("no integrated loudness in ebur128 output")


def test_cleared_music_normalizes_audio(audio_video: Path, work: Path) -> None:
    out = work / "music.mp4"
    art = cut_hook_clip(audio_video, out, duration_sec=6.0, audio_mode=AudioMode.CLEARED_MUSIC)
    assert art.audio_mode == AudioMode.CLEARED_MUSIC
    assert art.audio_streams == 1
    streams = _ffprobe_json(out, "-show_streams")["streams"]
    audio = next(s for s in streams if s["codec_type"] == "audio")
    assert audio["codec_name"] == "aac"
    assert audio["sample_rate"] == "48000"
    loudness = _measure_loudness(out)
    assert -16.0 <= loudness <= -12.0, loudness
    with pytest.raises(MediaError):
        assert_zero_audio(out)


def test_cleared_music_on_silent_source_fails(silent_video: Path, work: Path) -> None:
    with pytest.raises(MediaError, match="audio stream"):
        cut_hook_clip(silent_video, work / "m2.mp4", audio_mode=AudioMode.CLEARED_MUSIC)


# --- GIF --------------------------------------------------------------------


def test_preview_gif_renders_silent(audio_video: Path, work: Path) -> None:
    out = work / "preview.gif"
    art = cut_preview_gif(audio_video, out)
    assert art.kind == "gif"
    assert art.audio_mode == AudioMode.SILENT
    assert art.audio_streams == 0
    assert art.width == 480
    assert art.has_c2pa is False
    with Image.open(out) as img:
        assert img.format == "GIF"
        assert img.size[0] == 480
        assert getattr(img, "n_frames", 1) >= 40  # ~4 s at 12 fps
    assert_zero_audio(out)


def test_preview_gif_custom_size(silent_video: Path, work: Path) -> None:
    art = cut_preview_gif(silent_video, work / "small.gif", duration_sec=2.0, width=240, fps=10)
    assert art.width == 240


def test_preview_gif_rejects_bad_args(silent_video: Path, work: Path) -> None:
    with pytest.raises(MediaError):
        cut_preview_gif(silent_video, work / "g.gif", duration_sec=0)
    with pytest.raises(MediaError):
        cut_preview_gif(silent_video, work / "g.gif", width=0)


# --- thumbnails -------------------------------------------------------------


def test_thumbnail_from_video_1280x720_under_2mb(silent_video: Path, work: Path) -> None:
    out = work / "thumb.jpg"
    art = export_thumbnail(silent_video, out)
    assert art.kind == "thumbnail"
    assert (art.width, art.height) == (1280, 720)
    assert art.size_bytes < 2_097_152
    assert art.audio_streams == 0
    assert art.has_c2pa is False
    with Image.open(out) as img:
        assert img.format == "JPEG"
        assert img.size == (1280, 720)


def test_thumbnail_from_image_letterboxes(work: Path) -> None:
    src = work / "portrait.png"
    Image.new("RGB", (400, 900), (200, 30, 30)).save(src)
    out = work / "portrait_thumb.jpg"
    art = export_thumbnail(src, out)
    assert (art.width, art.height) == (1280, 720)
    with Image.open(out) as img:
        rgb = img.convert("RGB")
        assert rgb.getpixel((5, 360))[0] < 20  # left bar is black
        r, g, _ = rgb.getpixel((640, 360))
        assert r > 150 and g < 80  # centre keeps the source colour


def test_thumbnail_quality_steps_down_to_fit(silent_video: Path, work: Path) -> None:
    full = export_thumbnail(silent_video, work / "full.jpg")
    limit = full.size_bytes  # forces at least one quality step down
    smaller = export_thumbnail(silent_video, work / "smaller.jpg", max_bytes=limit)
    assert smaller.size_bytes < limit


def test_thumbnail_impossible_limit_fails_closed(silent_video: Path, work: Path) -> None:
    out = work / "tiny.jpg"
    with pytest.raises(MediaError, match="compressed"):
        export_thumbnail(silent_video, out, max_bytes=500)
    assert not out.exists()


def test_thumbnail_rejects_c2pa_in_output(
    silent_video: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mp, "scan_c2pa_atoms", lambda p: True)
    with pytest.raises(MediaError, match="C2PA"):
        export_thumbnail(silent_video, work / "c.jpg")


def test_clip_rejects_c2pa_in_output(
    silent_video: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mp, "scan_c2pa_atoms", lambda p: True)
    with pytest.raises(MediaError, match="C2PA"):
        cut_hook_clip(silent_video, work / "c.mp4", duration_sec=1.0)


# --- small preview sheet ----------------------------------------------------


def test_small_preview_sheet_layout_and_determinism(silent_video: Path, work: Path) -> None:
    thumb = work / "thumb.jpg"
    export_thumbnail(silent_video, thumb)
    a = export_small_preview_sheet(thumb, work / "sheet_a.png")
    b = export_small_preview_sheet(thumb, work / "sheet_b.png")
    assert isinstance(a, Path) and a.is_file()
    assert a.read_bytes() == b.read_bytes()
    with Image.open(a) as sheet:
        assert sheet.format == "PNG"
        # padding 12 + 168 + 12 + 120 + 12 + 192 (4:5 of 240 tall) + 12
        assert sheet.size == (12 + 168 + 12 + 120 + 12 + 192 + 12, 12 + 240 + 18 + 12)


def test_small_preview_sheet_missing_thumbnail(work: Path) -> None:
    with pytest.raises(MediaError):
        export_small_preview_sheet(work / "nope.jpg", work / "sheet.png")


def test_require_source_file_refuses_symlink_file_and_parent(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real_img = real_dir / "frame.png"
    Image.new("RGB", (64, 64), color=(10, 20, 30)).save(real_img, format="PNG")

    sym_file = tmp_path / "link.png"
    sym_file.symlink_to(real_img)
    with pytest.raises(MediaError, match="unsafe source media path"):
        probe_media(sym_file)

    sym_dir = tmp_path / "symdir"
    sym_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(MediaError, match="unsafe source media path"):
        probe_media(sym_dir / "frame.png")
