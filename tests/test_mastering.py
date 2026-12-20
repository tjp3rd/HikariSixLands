"""Tests for post/mastering.py (deterministic delivery mastering profiles).

All media is synthetic (FFmpeg testsrc2 + sine) and generated in ``tmp_path``.
Offline and deterministic: no network and no external media.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import animepipe.post.mastering as mastering
from animepipe.post.mastering import (
    PROFILE_NAMES,
    PROFILES,
    MasteringError,
    MasteringProfile,
    MasteringReport,
    MasteringValidation,
    build_mastering_args,
    build_scale_pad_filter,
    get_mastering_profile,
    list_mastering_profiles,
    probe_mastering_output,
    run_mastering,
    validate_cfr,
    validate_mastering_output,
    validate_pixel_format,
    validate_sar,
)

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")

EXPECTED = {
    "youtube_1080p_24": (1920, 1080),
    "youtube_4k_24": (3840, 2160),
    "shorts_vertical_1080x1920": (1080, 1920),
    "dailies_proxy_720p": (1280, 720),
}


def make_clip(
    path: Path,
    *,
    size: str = "640x360",
    fps: int = 24,
    seconds: float = 1.0,
    audio: bool = True,
    pix_fmt: str = "yuv420p",
    sar: str | None = None,
    vfr: bool = False,
) -> Path:
    cmd = [str(FFMPEG), "-nostdin", "-v", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds}",
                "-c:a", "aac", "-shortest"]
    vf = []
    if sar is not None:
        vf.append(f"setsar={sar}")
    if vf:
        cmd += ["-vf", ",".join(vf)]
    if vfr:
        cmd += ["-vf", "select='not(eq(mod(n,3),2))'", "-fps_mode", "vfr"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", pix_fmt, str(path)]
    subprocess.run(cmd, check=True, timeout=120, stdin=subprocess.DEVNULL)
    return path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def good_probe(**over: Any) -> dict[str, Any]:
    video: dict[str, Any] = {
        "codec_type": "video", "codec_name": "h264", "profile": "High",
        "width": 1920, "height": 1080, "pix_fmt": "yuv420p",
        "sample_aspect_ratio": "1:1", "r_frame_rate": "24/1", "avg_frame_rate": "24/1",
    }
    video.update(over)
    return {"streams": [video], "format": {"format_name": "mov,mp4"}}


# --------------------------------------------------------------------------- profiles


def test_profile_names_locked_and_ordered() -> None:
    assert list_mastering_profiles() == tuple(EXPECTED)
    assert PROFILE_NAMES == tuple(EXPECTED)
    assert set(PROFILES) == set(EXPECTED)


@pytest.mark.parametrize("name", list(EXPECTED))
def test_profile_geometry_and_defaults(name: str) -> None:
    p = get_mastering_profile(name)
    assert (p.width, p.height) == EXPECTED[name]
    assert p.fps == 24
    assert p.pix_fmt == "yuv420p"
    assert p.sample_aspect_ratio == "1:1"
    assert p.audio_sample_rate_hz == 48000
    assert p.audio_channels == 2
    assert p.container == "mp4"
    assert get_mastering_profile(p) is p


def test_profiles_are_frozen() -> None:
    p = get_mastering_profile("youtube_1080p_24")
    with pytest.raises(Exception):
        setattr(p, "width", 1)


def test_profile_to_dict_is_json_serialisable() -> None:
    d = get_mastering_profile("dailies_proxy_720p").to_dict()
    assert json.loads(json.dumps(d))["video_profile"] == "main"


@pytest.mark.parametrize("bad", ["youtube_720p", "", "YOUTUBE_1080P_24", 3, None])
def test_unknown_profile_rejected(bad: Any) -> None:
    with pytest.raises(MasteringError):
        get_mastering_profile(bad)


# --------------------------------------------------------------------------- arg builders


@pytest.mark.parametrize("name", list(EXPECTED))
def test_filter_targets_profile_size(name: str) -> None:
    w, h = EXPECTED[name]
    f = build_scale_pad_filter(name)
    assert f.startswith(f"scale={w}:{h}:force_original_aspect_ratio=decrease")
    assert f"pad={w}:{h}:" in f
    assert "setsar=1" in f and "fps=24" in f and "format=yuv420p" in f


def test_args_are_deterministic_and_repeatable(tmp_path: Path) -> None:
    a = build_mastering_args(tmp_path / "in.mp4", tmp_path / "out.mp4", "youtube_1080p_24")
    b = build_mastering_args(tmp_path / "in.mp4", tmp_path / "out.mp4", "youtube_1080p_24")
    assert a == b
    assert a[0] == "ffmpeg" and a[-1] == str(tmp_path / "out.mp4")


def test_args_carry_determinism_and_delivery_flags(tmp_path: Path) -> None:
    a = build_mastering_args(tmp_path / "in.mp4", tmp_path / "out.mp4", "shorts_vertical_1080x1920")
    for flag in ("-nostdin", "-bitexact", "-y", "-fps_mode", "-sn", "-dn"):
        assert flag in a
    assert a[a.index("-map") + 1] == "0:v:0"
    assert "0:a:0?" in a
    assert a[a.index("-pix_fmt") + 1] == "yuv420p"
    assert a[a.index("-r") + 1] == "24"
    assert a[a.index("-threads") + 1] == "1"
    assert a[a.index("-b:a") + 1] == "192k"
    assert a[a.index("-f") + 1] == "mp4"
    assert "+faststart" in a


def test_args_no_overwrite_uses_n(tmp_path: Path) -> None:
    a = build_mastering_args(tmp_path / "in.mp4", tmp_path / "out.mp4", "dailies_proxy_720p",
                             overwrite=False)
    assert "-n" in a and "-y" not in a


def test_args_accept_profile_object(tmp_path: Path) -> None:
    p = get_mastering_profile("youtube_4k_24")
    assert build_mastering_args("in.mp4", "out.mp4", p) == build_mastering_args(
        "in.mp4", "out.mp4", "youtube_4k_24"
    )


def test_args_reject_same_input_and_output(tmp_path: Path) -> None:
    with pytest.raises(MasteringError, match="different"):
        build_mastering_args(tmp_path / "x.mp4", tmp_path / "x.mp4", "youtube_1080p_24")


@pytest.mark.parametrize("bad", ["", "   ", 5, b"bytes"])
def test_args_reject_bad_paths(bad: Any, tmp_path: Path) -> None:
    with pytest.raises(MasteringError):
        build_mastering_args(bad, tmp_path / "out.mp4", "youtube_1080p_24")
    with pytest.raises(MasteringError):
        build_mastering_args(tmp_path / "in.mp4", bad, "youtube_1080p_24")


def test_args_reject_non_bool_overwrite() -> None:
    with pytest.raises(MasteringError):
        build_mastering_args("in.mp4", "out.mp4", "youtube_1080p_24", overwrite=1)


def test_args_do_not_execute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("subprocess must not run")

    monkeypatch.setattr(mastering.subprocess, "run", boom)
    build_mastering_args(tmp_path / "in.mp4", tmp_path / "out.mp4", "youtube_1080p_24")


# --------------------------------------------------------------------------- validators


def test_validators_accept_conforming_stream() -> None:
    probe = good_probe()
    assert validate_pixel_format(probe, "youtube_1080p_24")
    assert validate_cfr(probe, "youtube_1080p_24")
    assert validate_sar(probe, "youtube_1080p_24")
    stream = probe["streams"][0]
    assert validate_pixel_format(stream, "youtube_1080p_24")
    assert validate_cfr(stream, "youtube_1080p_24")
    assert validate_sar(stream, "youtube_1080p_24")


def test_pixel_format_validator_rejects_other_formats() -> None:
    assert not validate_pixel_format(good_probe(pix_fmt="yuv444p"), "youtube_1080p_24")
    assert not validate_pixel_format(good_probe(pix_fmt=None), "youtube_1080p_24")


@pytest.mark.parametrize(
    "r,a",
    [("30/1", "30/1"), ("24/1", "23/1"), ("0/0", "24/1"), ("24/1", "0/0"),
     ("24000/1001", "24000/1001"), (None, "24/1"), ("bad", "24/1")],
)
def test_cfr_validator_rejects_non_24_or_variable(r: Any, a: Any) -> None:
    assert not validate_cfr(good_probe(r_frame_rate=r, avg_frame_rate=a), "youtube_1080p_24")


@pytest.mark.parametrize("sar", ["4:3", "8:9", "0:1", "N/A", None, ""])
def test_sar_validator_rejects_non_square(sar: Any) -> None:
    assert not validate_sar(good_probe(sample_aspect_ratio=sar), "youtube_1080p_24")


def test_sar_validator_accepts_equivalent_forms() -> None:
    assert validate_sar(good_probe(sample_aspect_ratio="1/1"), "youtube_1080p_24")
    assert validate_sar(good_probe(sample_aspect_ratio="2:2"), "youtube_1080p_24")


def test_validators_reject_non_mapping() -> None:
    with pytest.raises(MasteringError):
        validate_cfr(["not", "a", "mapping"], "youtube_1080p_24")


def test_validate_output_passes_conforming_probe() -> None:
    probe = good_probe()
    probe["streams"].append(
        {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2}
    )
    v = validate_mastering_output(probe, "youtube_1080p_24", require_audio=True)
    assert isinstance(v, MasteringValidation)
    assert v.passed and v.issues == ()
    assert all(v.checks.values())
    assert v.facts["has_audio"] is True
    json.dumps(v.to_dict())


def test_validate_output_silent_ok_unless_audio_required() -> None:
    assert validate_mastering_output(good_probe(), "youtube_1080p_24").passed
    v = validate_mastering_output(good_probe(), "youtube_1080p_24", require_audio=True)
    assert not v.passed and "audio stream required but missing" in v.issues


def test_validate_output_reports_each_failure() -> None:
    probe = good_probe(width=1280, height=720, pix_fmt="yuv444p", sample_aspect_ratio="4:3",
                       avg_frame_rate="12/1", codec_name="hevc", profile="Main")
    probe["streams"].append(
        {"codec_type": "audio", "codec_name": "mp3", "sample_rate": "44100", "channels": 1}
    )
    v = validate_mastering_output(probe, "youtube_1080p_24")
    assert not v.passed
    assert v.checks == {
        "resolution": False, "pixel_format": False, "cfr": False, "sar": False,
        "video_codec": False, "video_profile": False, "audio": False,
    }
    assert len(v.issues) == 7


def test_validate_output_wrong_profile_resolution() -> None:
    v = validate_mastering_output(good_probe(), "dailies_proxy_720p")
    assert not v.passed and not v.checks["resolution"]


def test_validate_output_no_video_stream() -> None:
    with pytest.raises(MasteringError, match="no video stream"):
        validate_mastering_output({"streams": []}, "youtube_1080p_24")


def test_probe_missing_file(tmp_path: Path) -> None:
    with pytest.raises(MasteringError, match="not found"):
        probe_mastering_output(tmp_path / "missing.mp4")


# --------------------------------------------------------------------------- execution


@needs_ffmpeg
@pytest.mark.parametrize("name", ["youtube_1080p_24", "shorts_vertical_1080x1920",
                                  "dailies_proxy_720p"])
def test_run_mastering_each_profile_validates(name: str, tmp_path: Path) -> None:
    src = make_clip(tmp_path / "src.mp4", size="640x480")
    out = tmp_path / f"{name}.mp4"
    rep = run_mastering(src, out, name, timeout_s=300)
    assert isinstance(rep, MasteringReport)
    assert rep.profile == name and rep.output_path == str(out)
    assert rep.validation is not None and rep.validation.passed
    assert list(rep.ffmpeg_cmd) == build_mastering_args(src, out, name)
    w, h = EXPECTED[name]
    facts = rep.validation.facts
    assert (facts["width"], facts["height"]) == (w, h)
    assert facts["audio_sample_rate_hz"] == 48000 and facts["audio_channels"] == 2
    json.dumps(rep.to_dict())


@needs_ffmpeg
def test_run_mastering_4k(tmp_path: Path) -> None:
    src = make_clip(tmp_path / "src.mp4", seconds=0.5, audio=False)
    rep = run_mastering(src, tmp_path / "4k.mp4", "youtube_4k_24", timeout_s=600)
    assert rep.validation is not None and rep.validation.passed
    assert rep.validation.facts["has_audio"] is False


@needs_ffmpeg
def test_run_mastering_is_repeat_run_deterministic(tmp_path: Path) -> None:
    src = make_clip(tmp_path / "src.mp4")
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    run_mastering(src, a, "dailies_proxy_720p")
    run_mastering(src, b, "dailies_proxy_720p")
    assert sha256(a) == sha256(b)


@needs_ffmpeg
def test_run_mastering_fixes_pixfmt_sar_and_vfr(tmp_path: Path) -> None:
    src = make_clip(tmp_path / "src.mp4", pix_fmt="yuv444p", sar="4/3", vfr=True, audio=False)
    before = validate_mastering_output(src, "dailies_proxy_720p")
    assert not before.checks["pixel_format"] or not before.checks["sar"]
    rep = run_mastering(src, tmp_path / "fixed.mp4", "dailies_proxy_720p")
    assert rep.validation is not None and rep.validation.passed


@needs_ffmpeg
def test_run_mastering_passes_explicit_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = make_clip(tmp_path / "src.mp4", audio=False)
    seen: list[Any] = []
    real = subprocess.run

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("timeout"))
        return real(*args, **kwargs)

    monkeypatch.setattr(mastering.subprocess, "run", spy)
    run_mastering(src, tmp_path / "o.mp4", "dailies_proxy_720p", timeout_s=123)
    assert seen and all(t is not None for t in seen)
    assert seen[0] == 123.0


def test_run_mastering_timeout_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src.mp4"
    src.write_bytes(b"x")

    def slow(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=kwargs.get("timeout", 0))

    monkeypatch.setattr(mastering.shutil, "which", lambda tool: "/usr/bin/" + tool)
    monkeypatch.setattr(mastering.subprocess, "run", slow)
    with pytest.raises(MasteringError, match="timed out"):
        run_mastering(src, tmp_path / "o.mp4", "dailies_proxy_720p", timeout_s=0.5)


@pytest.mark.parametrize("bad", [0, -1, float("inf"), float("nan"), "5", True, None])
def test_run_mastering_rejects_bad_timeout(bad: Any, tmp_path: Path) -> None:
    with pytest.raises(MasteringError, match="timeout_s"):
        run_mastering(tmp_path / "s.mp4", tmp_path / "o.mp4", "dailies_proxy_720p", timeout_s=bad)


def test_run_mastering_missing_input(tmp_path: Path) -> None:
    with pytest.raises(MasteringError, match="input file not found"):
        run_mastering(tmp_path / "nope.mp4", tmp_path / "o.mp4", "dailies_proxy_720p")


@needs_ffmpeg
def test_run_mastering_no_overwrite_keeps_existing(tmp_path: Path) -> None:
    src = make_clip(tmp_path / "src.mp4", audio=False)
    out = tmp_path / "o.mp4"
    out.write_bytes(b"keep")
    with pytest.raises(MasteringError, match="overwrite is false"):
        run_mastering(src, out, "dailies_proxy_720p", overwrite=False)
    assert out.read_bytes() == b"keep"


@needs_ffmpeg
def test_run_mastering_invalid_input_fails(tmp_path: Path) -> None:
    src = tmp_path / "bad.mp4"
    src.write_bytes(b"not a video")
    with pytest.raises(MasteringError, match="command failed"):
        run_mastering(src, tmp_path / "o.mp4", "dailies_proxy_720p")


def test_run_mastering_missing_output_dir(tmp_path: Path) -> None:
    src = tmp_path / "src.mp4"
    src.write_bytes(b"x")
    with pytest.raises(MasteringError, match="output directory not found"):
        run_mastering(src, tmp_path / "nodir" / "o.mp4", "dailies_proxy_720p")


@needs_ffmpeg
def test_run_mastering_without_validation(tmp_path: Path) -> None:
    src = make_clip(tmp_path / "src.mp4", audio=False)
    rep = run_mastering(src, tmp_path / "o.mp4", "dailies_proxy_720p", validate=False)
    assert rep.validation is None
    assert validate_mastering_output(tmp_path / "o.mp4", "dailies_proxy_720p").passed


# --------------------------------------------------------------------------- hygiene


def test_module_has_no_network_imports_and_explicit_timeouts() -> None:
    root = Path(mastering.__file__)
    tree = ast.parse(root.read_text(encoding="utf-8"))
    banned = {"socket", "urllib", "http", "requests", "httpx", "aiohttp"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names} & banned
        if isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "run" and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "subprocess":
                    assert any(k.arg == "timeout" for k in node.keywords)


def test_public_symbols_exported() -> None:
    for name in mastering.__all__:
        assert hasattr(mastering, name)
    assert MasteringProfile.__name__ in mastering.__all__
