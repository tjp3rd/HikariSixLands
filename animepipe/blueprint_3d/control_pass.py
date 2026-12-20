"""Blender control-pass planning for BlueprintRoute (stdlib only).

Builds a deterministic headless Blender command that renders control passes
(``clay``, ``depth``, ``canny``, ``pose``, ``keyframes``) from a ``.blend`` scene,
probes whether a Blender binary is available, and records a portable receipt of
the produced files. Importing or testing this module never requires Blender.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VALID_PASS_TYPES = ("clay", "depth", "canny", "pose", "keyframes")

STAGE = "control_pass"
SCRIPT_SEPARATOR = "--"
BLEND_SUFFIX = ".blend"
_SHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_RES_RE = re.compile(r"^(\d+)x(\d+)$")
_VERSION_TIMEOUT_S = 10.0
_CHUNK = 1 << 20


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_path(name: str, value: Any) -> str:
    if isinstance(value, Path):
        value = value.as_posix()
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty path string")
    if "\x00" in value:
        raise ValueError(f"{name} must not contain NUL characters")
    return value


def _portable(path: str | Path, base: Path) -> str:
    """Return a portable POSIX path: relative to base when inside it, else unchanged if relative, else file name."""
    p = Path(path)
    base_abs = base if base.is_absolute() else Path.cwd() / base
    p_abs = p if p.is_absolute() else Path.cwd() / p
    try:
        return p_abs.relative_to(base_abs).as_posix()
    except ValueError:
        pass
    if not p.is_absolute():
        return p.as_posix()
    return p.name


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class ControlPassSpec:
    """Validated description of one control-pass render job.

    ``passes`` is normalized to a tuple ordered as in ``VALID_PASS_TYPES``.
    ``resolution`` accepts ``(width, height)`` or ``"WIDTHxHEIGHT"`` and is
    normalized to a ``(width, height)`` tuple of positive ints.
    """

    shot_id: str
    scene_blend_path: str
    output_dir: str
    passes: tuple[str, ...] = VALID_PASS_TYPES
    frame_start: int = 1
    frame_end: int = 1
    resolution: tuple[int, int] = (1920, 1080)
    fps: float = 24.0
    seed: int = 0

    def __post_init__(self) -> None:
        put = object.__setattr__
        if not isinstance(self.shot_id, str) or not _SHOT_ID_RE.match(self.shot_id):
            raise ValueError("shot_id must match ^[A-Za-z0-9][A-Za-z0-9_.-]*$")
        blend = _check_path("scene_blend_path", self.scene_blend_path)
        if Path(blend).suffix.lower() != BLEND_SUFFIX:
            raise ValueError("scene_blend_path must point to a .blend file")
        put(self, "scene_blend_path", Path(blend).as_posix())
        put(self, "output_dir", Path(_check_path("output_dir", self.output_dir)).as_posix())

        passes = self.passes
        if isinstance(passes, str) or not isinstance(passes, Sequence) or not passes:
            raise ValueError("passes must be a non-empty sequence of pass types")
        seen: set[str] = set()
        for p in passes:
            if p not in VALID_PASS_TYPES:
                raise ValueError(f"unknown pass type {p!r}; valid: {', '.join(VALID_PASS_TYPES)}")
            if p in seen:
                raise ValueError(f"duplicate pass type {p!r}")
            seen.add(p)
        put(self, "passes", tuple(p for p in VALID_PASS_TYPES if p in seen))

        if not _is_int(self.frame_start) or self.frame_start < 0:
            raise ValueError("frame_start must be an integer >= 0")
        if not _is_int(self.frame_end) or self.frame_end < self.frame_start:
            raise ValueError("frame_end must be an integer >= frame_start")

        res: Any = self.resolution
        if isinstance(res, str):
            m = _RES_RE.match(res)
            if not m:
                raise ValueError("resolution string must look like 'WIDTHxHEIGHT'")
            res = (int(m.group(1)), int(m.group(2)))
        if (
            isinstance(res, str)
            or not isinstance(res, Sequence)
            or len(res) != 2
            or not all(_is_int(v) and v > 0 for v in res)
        ):
            raise ValueError("resolution must be (width, height) positive integers")
        put(self, "resolution", (int(res[0]), int(res[1])))

        fps = self.fps
        if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not fps > 0 or fps != fps:
            raise ValueError("fps must be a positive number")
        put(self, "fps", float(fps))

        if not _is_int(self.seed) or self.seed < 0:
            raise ValueError("seed must be an integer >= 0")

    @property
    def frame_count(self) -> int:
        return self.frame_end - self.frame_start + 1

    def expected_output_paths(self) -> list[str]:
        """Output-dir-relative paths ``<pass>/<shot_id>_<pass>_<frame:04d>.png`` in pass then frame order."""
        width = max(4, len(str(self.frame_end)))
        return [
            f"{p}/{self.shot_id}_{p}_{frame:0{width}d}.png"
            for p in self.passes
            for frame in range(self.frame_start, self.frame_end + 1)
        ]

    def to_dict(self) -> dict[str, Any]:
        """Deterministic JSON-ready representation with portable paths."""
        out = Path(self.output_dir)
        return {
            "shot_id": self.shot_id,
            "scene_blend_path": _portable(self.scene_blend_path, out.parent),
            "output_dir": out.name or out.as_posix(),
            "passes": list(self.passes),
            "frame_start": self.frame_start,
            "frame_end": self.frame_end,
            "resolution": list(self.resolution),
            "fps": self.fps,
            "seed": self.seed,
        }


def build_blender_command(spec: ControlPassSpec, blender_bin: str = "blender") -> list[str]:
    """Deterministic headless Blender argv for rendering the spec's control passes.

    Blender-native flags come first; job parameters that a driver script reads are
    placed after the ``--`` separator (Blender scripts receive them via ``sys.argv``).
    The command is returned as a list and never executed here.
    """
    if not isinstance(spec, ControlPassSpec):
        raise TypeError("spec must be a ControlPassSpec")
    if not isinstance(blender_bin, str) or not blender_bin.strip():
        raise ValueError("blender_bin must be a non-empty string")
    width, height = spec.resolution
    return [
        blender_bin,
        "--background",
        spec.scene_blend_path,
        "--render-output",
        f"{spec.output_dir}/",
        "--frame-start",
        str(spec.frame_start),
        "--frame-end",
        str(spec.frame_end),
        SCRIPT_SEPARATOR,
        "--animepipe-control-pass",
        "--shot-id",
        spec.shot_id,
        "--passes",
        ",".join(spec.passes),
        "--output-dir",
        spec.output_dir,
        "--resolution",
        f"{width}x{height}",
        "--fps",
        f"{spec.fps:g}",
        "--seed",
        str(spec.seed),
    ]


def check_blender_available(blender_bin: str = "blender") -> dict[str, Any]:
    """Report whether a Blender executable can be found, probing ``--version`` if so.

    Never raises for a missing or failing binary; the result dict is JSON-ready.
    ``executable`` records only the binary's file name, keeping the result portable.
    """
    result: dict[str, Any] = {
        "blender_bin": blender_bin,
        "available": False,
        "executable": None,
        "version": None,
        "error": None,
    }
    if not isinstance(blender_bin, str) or not blender_bin.strip():
        result["error"] = "blender_bin must be a non-empty string"
        return result
    found = shutil.which(blender_bin)
    if found is None:
        result["error"] = "blender executable not found"
        return result
    result["available"] = True
    result["executable"] = Path(found).name
    try:
        proc = subprocess.run(
            [found, "--version"],
            capture_output=True,
            text=True,
            timeout=_VERSION_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if proc.returncode == 0 and lines:
        result["version"] = lines[0]
    else:
        result["error"] = f"--version exited with code {proc.returncode}"
    return result


def _portable_command(spec: ControlPassSpec) -> list[str]:
    """The Blender command with every path argument rewritten to a portable form."""
    portable_spec = dataclasses.replace(
        spec,
        scene_blend_path=spec.to_dict()["scene_blend_path"],
        output_dir=spec.to_dict()["output_dir"],
    )
    return build_blender_command(portable_spec)


def receipt_for_control_pass(
    spec: ControlPassSpec, output_paths: Sequence[str | Path]
) -> dict[str, Any]:
    """Deterministic JSON-ready receipt of a control-pass job's outputs.

    Relative ``output_paths`` are resolved against ``spec.output_dir``. Paths are
    recorded relative to ``spec.output_dir`` when they lie inside it. Existing
    files get a SHA-256 digest; missing files get ``None`` and are listed under
    ``missing_paths``. ``passed`` is true only when at least one output is listed
    and every listed output exists.
    """
    if not isinstance(spec, ControlPassSpec):
        raise TypeError("spec must be a ControlPassSpec")
    if isinstance(output_paths, (str, bytes)) or not isinstance(output_paths, Sequence):
        raise ValueError("output_paths must be a sequence of paths")
    out_dir = Path(spec.output_dir)
    recorded: list[str] = []
    hashes: list[str | None] = []
    missing: list[str] = []
    for raw in output_paths:
        given = Path(_check_path("output_paths item", raw))
        located = given if given.is_absolute() else out_dir / given
        label = _portable(located, out_dir)
        recorded.append(label)
        if located.is_file():
            hashes.append(_sha256(located))
        else:
            hashes.append(None)
            missing.append(label)
    return {
        "shot_id": spec.shot_id,
        "stage": STAGE,
        "spec": spec.to_dict(),
        "command": _portable_command(spec),
        "output_paths": recorded,
        "output_hashes": hashes,
        "missing_paths": missing,
        "expected_output_paths": spec.expected_output_paths(),
        "passed": bool(recorded) and not missing,
        "cost_usd": 0.0,
    }


__all__ = [
    "STAGE",
    "VALID_PASS_TYPES",
    "ControlPassSpec",
    "build_blender_command",
    "check_blender_available",
    "receipt_for_control_pass",
]
