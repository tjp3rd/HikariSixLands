"""animepipe doctor: environment and binary check."""

from __future__ import annotations

import importlib
import shutil
import subprocess
import sys
from importlib import metadata
from animepipe.ffmpeg_determinism import pin_ffmpeg_args


def _version(dist: str) -> str | None:
    try:
        return metadata.version(dist)
    except metadata.PackageNotFoundError:
        return None


def _binary_version(name: str) -> str | None:
    exe = shutil.which(name)
    if not exe:
        return None
    try:
        proc = subprocess.run(pin_ffmpeg_args([exe, "-version"]), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=20)
        return proc.stdout.splitlines()[0].strip() if proc.stdout else exe
    except (OSError, subprocess.SubprocessError):
        return None


def run_doctor() -> dict:
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str, required: bool = True) -> None:
        status = "pass" if ok else ("fail" if required else "warn")
        checks.append({"name": name, "status": status, "required": required, "detail": detail})

    py_ok = sys.version_info >= (3, 11)
    add("python", py_ok, f"{sys.version.split()[0]} ({sys.executable}); requires >= 3.11")

    for mod, dist in (("jsonschema", "jsonschema"), ("numpy", "numpy"), ("PIL", "pillow")):
        try:
            importlib.import_module(mod)
            imported = True
        except ImportError:
            imported = False
        add(mod, imported, f"version {_version(dist)}" if imported else "not importable")

    for tool in ("ffmpeg", "ffprobe"):
        ver = _binary_version(tool)
        add(tool, ver is not None, ver or "not found on PATH")

    encoders = ""
    if shutil.which("ffmpeg"):
        try:
            encoders = subprocess.run(pin_ffmpeg_args(["ffmpeg", "-hide_banner", "-encoders"]), stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            encoders = ""
    add("libx264", " libx264 " in encoders, "libx264 encoder listed by ffmpeg -encoders"
        if " libx264 " in encoders else "libx264 encoder not available")

    pix = ""
    if shutil.which("ffmpeg"):
        try:
            pix = subprocess.run(pin_ffmpeg_args(["ffmpeg", "-hide_banner", "-pix_fmts"]), stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            pix = ""
    yuv_ok = any(line.split()[1:2] == ["yuv420p"] for line in pix.splitlines() if line.strip())
    add("yuv420p", yuv_ok, "yuv420p pixel format supported" if yuv_ok else "yuv420p not supported")

    rhubarb = shutil.which("rhubarb")
    add("rhubarb", rhubarb is not None, rhubarb or "rhubarb not found (optional in v0)", required=False)

    return {
        "passed": all(c["status"] != "fail" for c in checks),
        "checks": checks,
        "warnings": [c["name"] for c in checks if c["status"] == "warn"],
    }
