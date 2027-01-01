"""Regenerate the 100% synthetic, non-canon synthetic_3shot fixture media.

All images are procedural geometric shapes (a placeholder mannequin built from
rectangles/ellipses). Audio is a generated tone envelope. No lore content.
Run from the project root:  venv/bin/python tests/fixtures/make_synthetic_3shot.py
"""
from __future__ import annotations

import math
import sys
import subprocess
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def pin_ffmpeg_args(args: list[str]) -> list[str]:
    """Route fixture FFmpeg calls through animepipe's determinism pins.

    Imported lazily so this standalone script needs no module-level import
    after the sys.path change (tests/test_no_suppressions.py forbids noqa).
    """
    root = str(Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    from animepipe.ffmpeg_determinism import pin_ffmpeg_args as _pin

    return _pin(args)


ROOT = Path(__file__).resolve().parent / "synthetic_3shot"
PACK = ROOT / "asset_pack"


def background() -> None:
    w, h = 960, 540
    img = Image.new("RGB", (w, h), (22, 26, 38))
    d = ImageDraw.Draw(img)
    for i in range(0, w, 60):
        shade = 34 + (i // 60) % 4 * 6
        d.rectangle([i, 0, i + 40, h - 90], fill=(shade, shade + 4, shade + 14))
    for x in (120, 420, 760):
        d.rectangle([x, 140, x + 70, h - 90], fill=(58, 56, 62))
        d.polygon([(x, 140), (x + 35, 100), (x + 70, 150)], fill=(50, 48, 54))
    d.rectangle([0, h - 90, w, h], fill=(44, 40, 36))
    img.save(PACK / "bg_dark_ruins.png")


def mannequin(path: Path, facing: str = "front", blade: bool = False, arm_angle: str = "down") -> None:
    img = Image.new("RGBA", (240, 520), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    armor = (150, 150, 160, 255)
    dark = (70, 70, 80, 255)
    d.ellipse([80, 20, 160, 110], fill=armor, outline=dark, width=4)
    if facing == "front":
        d.rectangle([92, 58, 148, 70], fill=(20, 20, 24, 255))
    else:
        d.rectangle([130, 58, 156, 70], fill=(20, 20, 24, 255))
    d.rectangle([70, 115, 170, 320], fill=armor, outline=dark, width=4)
    d.rectangle([78, 320, 116, 510], fill=dark)
    d.rectangle([124, 320, 162, 510], fill=dark)
    if arm_angle == "down":
        d.rectangle([36, 120, 68, 300], fill=armor)
        d.rectangle([172, 120, 204, 300], fill=armor)
    else:
        d.rectangle([36, 120, 68, 300], fill=armor)
        d.polygon([(172, 130), (230, 40), (240, 60), (200, 150)], fill=armor)
    if blade:
        if arm_angle == "down":
            d.rectangle([196, 120, 206, 300], fill=(220, 220, 230, 255))
        else:
            d.polygon([(228, 50), (238, 20), (246, 26), (236, 58)], fill=(220, 220, 230, 255))
    img.save(path)


def expression() -> None:
    img = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([10, 10, 150, 150], fill=(150, 150, 160, 255), outline=(70, 70, 80, 255), width=4)
    d.rectangle([30, 70, 130, 86], fill=(20, 20, 24, 255))
    img.save(PACK / "char_expr_neutral.png")


def blade_prop() -> None:
    img = Image.new("RGBA", (60, 300), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.polygon([(30, 0), (44, 30), (44, 230), (16, 230), (16, 30)], fill=(220, 220, 230, 255))
    d.rectangle([4, 230, 56, 246], fill=(120, 90, 40, 255))
    d.rectangle([24, 246, 36, 296], fill=(80, 50, 30, 255))
    img.save(PACK / "char_prop_blade.png")


def hero(path: Path, end: bool) -> None:
    img = Image.open(PACK / "bg_dark_ruins.png").convert("RGBA").resize((1280, 720))
    man = Image.open(PACK / ("hero_tmp_end.png" if end else "hero_tmp_start.png")).convert("RGBA")
    img.alpha_composite(man, (520 if not end else 560, 190))
    img.convert("RGB").save(path)


def dialogue_wav(path: Path, seconds: float = 2.0, rate: int = 48000) -> None:
    n = int(seconds * rate)
    t = np.arange(n) / rate
    env = np.zeros(n)
    env[int(0.2 * rate):int(0.8 * rate)] = 1.0
    env[int(0.8 * rate):int(1.1 * rate)] = 0.35
    env[int(1.1 * rate):int(1.7 * rate)] = 0.8
    samples = (env * 0.6 * np.sin(2 * math.pi * 180 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())


def bridge_clip(path: Path) -> None:
    """1.5 s 1280x720 24fps synthetic clip WITH an audio track (simulated AI clip audio)."""
    start = Image.open(PACK / "hero_slash_start.png").convert("RGB")
    end = Image.open(PACK / "hero_slash_end.png").convert("RGB")
    tmp = ROOT / "manual_handoff" / "_frames"
    tmp.mkdir(parents=True, exist_ok=True)
    n = 36
    a = np.asarray(start, dtype=np.float32)
    b = np.asarray(end, dtype=np.float32)
    for i in range(n):
        t = i / (n - 1)
        Image.fromarray((a * (1 - t) + b * t).astype(np.uint8)).save(tmp / f"f_{i:06d}.png")
    subprocess.run(pin_ffmpeg_args([
        "ffmpeg", "-y", "-v", "error", "-framerate", "24", "-i", str(tmp / "f_%06d.png"),
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=1.5",
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "12",
        "-threads", "1", "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
        "-fflags", "+bitexact", "-flags:v", "+bitexact",
        "-c:a", "aac", "-shortest", "-map_metadata", "-1", str(path)]), check=True)
    for f in tmp.iterdir():
        f.unlink()
    tmp.rmdir()


def main() -> None:
    PACK.mkdir(parents=True, exist_ok=True)
    (ROOT / "audio").mkdir(parents=True, exist_ok=True)
    (ROOT / "manual_handoff").mkdir(parents=True, exist_ok=True)
    background()
    mannequin(PACK / "char_angle_front.png", "front")
    expression()
    blade_prop()
    mannequin(PACK / "hero_tmp_start.png", "side", blade=True, arm_angle="down")
    mannequin(PACK / "hero_tmp_end.png", "side", blade=True, arm_angle="up")
    hero(PACK / "hero_slash_start.png", end=False)
    hero(PACK / "hero_slash_end.png", end=True)
    (PACK / "hero_tmp_start.png").unlink()
    (PACK / "hero_tmp_end.png").unlink()
    dialogue_wav(ROOT / "audio" / "shot1_dialogue.wav")
    bridge_clip(ROOT / "manual_handoff" / "shot2_bridge_raw.mp4")


if __name__ == "__main__":
    main()
