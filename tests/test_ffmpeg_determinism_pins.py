"""Lock the central FFmpeg determinism pins and fail on launches that bypass them."""

from __future__ import annotations

import ast
from pathlib import Path

from animepipe.ffmpeg_determinism import merge_x264_params, pin_ffmpeg_args

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "animepipe"

# Test fixtures and golden helpers that launch FFmpeg and feed golden outputs.
EXTRA_SCANNED = (
    ROOT / "tests" / "fixtures" / "make_synthetic_3shot.py",
    ROOT / "tests" / "mvm_golden" / "capture.py",
    ROOT / "tests" / "test_e2e_v1_2_episode.py",
    ROOT / "tests" / "test_mvm_golden_regression.py",
)

_SPAWN = {"run", "Popen", "check_output", "check_call"}


def test_pin_adds_thread_and_cpu_independent_pins() -> None:
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-framerate", "24", "-i", "a.png",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "out.mp4",
    ]
    out = pin_ffmpeg_args(cmd)
    assert out[out.index("-filter_threads") + 1] == "1"
    assert out[out.index("-filter_complex_threads") + 1] == "1"
    assert out[out.index("-threads") + 1] == "1"
    params = out[out.index("-x264-params") + 1].split(":")
    assert "threads=1" in params
    assert "sliced-threads=0" in params
    assert "cpu-independent=1" in params
    assert out[-1] == "out.mp4"
    assert pin_ffmpeg_args(out) == out


def test_pin_overrides_conflicting_thread_and_asm_settings() -> None:
    cmd = [
        "ffmpeg", "-filter_threads", "8", "-i", "a.png", "-c:v", "libx264",
        "-threads", "0", "-x264-params", "threads=0:asm=AVX2:keyint=48", "out.mp4",
    ]
    out = pin_ffmpeg_args(cmd)
    assert out.count("-filter_threads") == 1
    assert out[out.index("-filter_threads") + 1] == "1"
    assert out[out.index("-threads") + 1] == "1"
    params = out[out.index("-x264-params") + 1].split(":")
    assert "threads=1" in params and "threads=0" not in params
    assert not any(p.startswith("asm=") for p in params)
    assert "cpu-independent=1" in params
    assert "keyint=48" in params


def test_pin_leaves_ffprobe_and_info_commands_unchanged() -> None:
    probe = ["ffprobe", "-v", "error", "in.mp4"]
    assert pin_ffmpeg_args(probe) == probe
    for info in (["ffmpeg", "-version"], ["ffmpeg", "-hide_banner", "-encoders"], ["ffmpeg", "-hide_banner", "-pix_fmts"]):
        assert pin_ffmpeg_args(info) == info
    other = ["python", "-B", "-c", "pass"]
    assert pin_ffmpeg_args(other) == other


def test_decode_commands_get_filter_thread_pins_only() -> None:
    cmd = ["ffmpeg", "-v", "error", "-i", "in.mp4", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    out = pin_ffmpeg_args(cmd)
    assert "-filter_threads" in out and "-filter_complex_threads" in out
    assert "-x264-params" not in out
    assert pin_ffmpeg_args(out) == out


def test_merge_keeps_unrelated_x264_params() -> None:
    assert merge_x264_params("keyint=48:threads=4") == "keyint=48:threads=1:sliced-threads=0:cpu-independent=1"


def _allowed_unpinned(path: Path, call: ast.Call) -> bool:
    """True for launches that cannot be an FFmpeg encode or decode."""
    program = _literal_program(call)
    if program is not None and program not in {'ffmpeg', 'ffmpeg.exe'}:
        return True
    src = ast.unparse(call.args[0]) if call.args else ''
    rel = path.relative_to(ROOT).as_posix()
    if src in {"[exe, '-version']", "[name, '-version']", "[found, '--version']"}:
        return True
    if rel == 'animepipe/_mvm_subprocess.py' and '_resolve_taskkill' in src:
        return True
    if src.startswith('[sys.executable'):
        return True
    return False


def _spawn_calls(path: Path) -> list[tuple[int, ast.Call]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _SPAWN
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
        ):
            found.append((node.lineno, node))
    return found


def _is_pinned(call: ast.Call) -> bool:
    if not call.args:
        return False
    arg = call.args[0]
    return isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "pin_ffmpeg_args"


def _literal_program(call: ast.Call) -> str | None:
    if not call.args or not isinstance(call.args[0], (ast.List, ast.Tuple)) or not call.args[0].elts:
        return None
    first = call.args[0].elts[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return Path(first.value).name
    return None


def test_every_ffmpeg_launch_goes_through_pin_helper() -> None:
    """Fail if animepipe or a golden fixture launches a process without pin_ffmpeg_args.

    Allowed exceptions: ffprobe-only literal commands, and launches whose literal
    program is neither ffmpeg nor ffprobe (python, bash, taskkill, version checks).
    A non-literal command must be wrapped, because the program is only known at runtime;
    pin_ffmpeg_args returns non-ffmpeg commands unchanged.
    """
    files = sorted(PKG.rglob("*.py")) + list(EXTRA_SCANNED)
    problems: list[str] = []
    scanned = 0
    for path in files:
        if path.name == "ffmpeg_determinism.py":
            continue
        for lineno, call in _spawn_calls(path):
            scanned += 1
            if _is_pinned(call):
                continue
            if _allowed_unpinned(path, call):
                continue
            problems.append(f"{path.relative_to(ROOT)}:{lineno}: subprocess launch bypasses pin_ffmpeg_args")
    assert scanned > 20
    assert not problems, "\n".join(problems)
