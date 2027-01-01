"""Self-contained $0 synthetic 2-scene mini-episode demo generator (v1.5).

`generate_demo_episode` builds a complete, deterministic mini-episode from
nothing but code: synthetic AssetPack PNG plates and sprites (NumPy + PIL), one
BeatSheet, two or more PuppetRoute ShotContracts, synthetic HeroFrame PNGs, a
synthetic tone WAV stem (stdlib `wave`), an SRT subtitle file, per-shot
PuppetRoute renders and PostRecipe passes (local FFmpeg, lossless and bitexact),
and a ValidationGate summary report. Every contract document is validated by
ValidationGate (with file checks), every render and post receipt must pass, and a
deterministic `demo_manifest.json` records the SHA-256 digest and size of every
artifact.

Generic placeholder names only (`hero_01`, `scene_01`, `scene_02`). Zero external
assets, zero network, zero paid providers (`allow_paid=True` is rejected). All
paths written into JSON documents and the manifest are relative POSIX paths.
Serialized output never contains wall-clock timestamps or host paths, so repeated
runs with the same seed produce byte-identical files.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

import numpy as np
from PIL import Image

from animepipe.contract.asset_pack import compile_sheet
from animepipe.contract.scaffold import build_shot_contract
from animepipe.contract.validation_gate import ValidationGate
from animepipe.post.processor import apply_post_recipe
from animepipe.post.subtitles import DialogueCue, render_srt
from animepipe.puppet_2d.renderer import render_puppet_shot
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

DEMO_MANIFEST_FORMAT = "animepipe.demo_episode_manifest"
DEMO_MANIFEST_VERSION = 1
DEMO_MANIFEST_FILENAME = "demo_manifest.json"
SCENE_COUNT = 2
SCENE_IDS: tuple[str, ...] = ("scene_01", "scene_02")
SHOTS_PER_SCENE = 2
CHARACTER_ID = "hero_01"
SAMPLE_RATE_HZ = 48000
TONE_HZ = 220.0
TONE_AMPLITUDE = 0.2
DEFAULT_EPISODE_ID = "demo_ep01"

MIN_DIMENSION = 16
MAX_DIMENSION = 1920
MIN_FPS = 1
MAX_FPS = 60
MIN_FRAMES_PER_SHOT = 1
MAX_FRAMES_PER_SHOT = 240
MAX_SEED = 2**32 - 1

FFMPEG_TIMEOUT_S = 120

_EPISODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

_SCENE_LINES: tuple[tuple[str, str], ...] = (
    ("The gate is quiet tonight.", "Then we keep watch a little longer."),
    ("Look, the clouds are breaking.", "A little light is enough to go on."),
)


class DemoEpisodeError(ValueError):
    """Invalid demo request (bad argument, paid request, or symlink refusal)."""


@dataclass(frozen=True)
class DemoEpisodeResult:
    """Outcome of one demo generation. `output_dir` is a portable label (the
    output directory's own name), never an absolute host path."""

    episode_id: str
    output_dir: str
    scene_count: int
    shot_count: int
    artifacts: Mapping[str, str]
    manifest_path: str
    validation_passed: bool
    allow_paid: bool
    sha256_manifest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "output_dir": self.output_dir,
            "scene_count": self.scene_count,
            "shot_count": self.shot_count,
            "artifacts": dict(self.artifacts),
            "manifest_path": self.manifest_path,
            "validation_passed": self.validation_passed,
            "allow_paid": self.allow_paid,
            "sha256_manifest": self.sha256_manifest,
        }


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _json_text(doc: Any) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_json_text(doc), encoding="utf-8")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_int_range(value: Any, name: str, low: int, high: int) -> int:
    if not _is_int(value):
        raise DemoEpisodeError(f"{name} must be an integer, got {type(value).__name__}")
    if not low <= value <= high:
        raise DemoEpisodeError(f"{name} must be between {low} and {high}, got {value}")
    return value


def _check_dimension(value: Any, name: str) -> int:
    checked = _check_int_range(value, name, MIN_DIMENSION, MAX_DIMENSION)
    if checked % 2:
        raise DemoEpisodeError(f"{name} must be even for yuv420p encoding, got {checked}")
    return checked


def _check_output_dir(output_dir: Any) -> Path:
    if not isinstance(output_dir, (str, os.PathLike)):
        raise DemoEpisodeError("output_dir must be a path")
    raw = Path(output_dir)
    if ".." in raw.parts:
        raise DemoEpisodeError("output_dir must not contain '..' components")
    target = raw if raw.is_absolute() else Path.cwd() / raw
    current = target
    while True:
        if current.is_symlink():
            raise DemoEpisodeError(f"refusing symlinked output_dir or ancestor: {current.name!r}")
        if current.parent == current:
            break
        current = current.parent
    if target.exists() and not target.is_dir():
        raise DemoEpisodeError(f"output_dir exists and is not a directory: {target.name!r}")
    return target


def _run_ffmpeg(args: list[str]) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise DemoEpisodeError("ffmpeg not found on PATH")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args]
    proc = subprocess.run(pin_ffmpeg_args(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT_S)
    if proc.returncode != 0:
        raise DemoEpisodeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace')[-1000:]}")
    return proc.stdout


def _save_png(array: np.ndarray, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "RGBA" if array.shape[2] == 4 else "RGB"
    Image.fromarray(np.ascontiguousarray(array, dtype=np.uint8), mode=mode).save(
        path, format="PNG", optimize=False, compress_level=6
    )


# --------------------------------------------------------------------------- #
# Synthetic assets
# --------------------------------------------------------------------------- #
def _backdrop(width: int, height: int, scene_index: int, rng: np.random.Generator) -> np.ndarray:
    """Gritty dark-fantasy backdrop: dark vertical gradient, a dim horizon glow, grain."""
    ys = np.linspace(0.0, 1.0, height, dtype=np.float64)[:, None]
    base_top = np.array([14.0, 16.0, 24.0]) if scene_index == 0 else np.array([18.0, 14.0, 20.0])
    base_bottom = np.array([46.0, 40.0, 34.0])
    img = base_top[None, None, :] * (1.0 - ys[..., None]) + base_bottom[None, None, :] * ys[..., None]
    img = np.repeat(img, width, axis=1)
    xs = np.linspace(-1.0, 1.0, width, dtype=np.float64)[None, :]
    glow = np.exp(-((xs * 1.6) ** 2) - (((ys - 0.62) * 3.0) ** 2))
    img += glow[..., None] * np.array([38.0, 30.0, 18.0])[None, None, :]
    img += rng.normal(0.0, 3.0, size=(height, width, 1))
    return np.clip(np.rint(img), 0, 255).astype(np.uint8)


def _sprite(width: int, height: int, rng: np.random.Generator) -> np.ndarray:
    """A small generic hooded figure sprite with transparency (RGBA)."""
    sw = max(8, width // 5)
    sh = max(12, int(height * 0.7))
    arr = np.zeros((sh, sw, 4), dtype=np.uint8)
    yy, xx = np.mgrid[0:sh, 0:sw]
    cx = (sw - 1) / 2.0
    head_cy = sh * 0.18
    head_r = min(sw, sh) * 0.16
    head = ((xx - cx) ** 2 + (yy - head_cy) ** 2) <= head_r**2
    body_top = sh * 0.30
    half = (sw * 0.18) + (yy - body_top) / max(1.0, sh - body_top) * (sw * 0.28)
    body = (yy >= body_top) & (np.abs(xx - cx) <= half)
    mask = head | body
    shade = 52 + rng.integers(0, 8, size=(sh, sw))
    arr[..., 0] = np.where(mask, shade + 10, 0)
    arr[..., 1] = np.where(mask, shade + 4, 0)
    arr[..., 2] = np.where(mask, shade, 0)
    arr[..., 3] = np.where(mask, 255, 0)
    return arr.astype(np.uint8)


def _write_tone_wav(path: Path, duration_s: float) -> None:
    n = int(round(duration_s * SAMPLE_RATE_HZ))
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE_HZ
    envelope = np.minimum(1.0, np.minimum(t, duration_s - t) / 0.05) if duration_s > 0.1 else np.ones(n)
    samples = TONE_AMPLITUDE * envelope * np.sin(2.0 * math.pi * TONE_HZ * t)
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE_HZ)
        handle.writeframes(pcm.tobytes())


def _extract_hero_frame(video: Path, out_png: Path) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(["-i", str(video), "-frames:v", "1", "-map_metadata", "-1", str(out_png)])


def _extract_last_hero_frame(video: Path, out_png: Path) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        ["-i", str(video), "-vf", "reverse", "-frames:v", "1", "-map_metadata", "-1", str(out_png)]
    )


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def generate_demo_episode(
    output_dir: str | os.PathLike[str],
    *,
    episode_id: str = DEFAULT_EPISODE_ID,
    width: int = 320,
    height: int = 180,
    fps: int = 12,
    frames_per_shot: int = 6,
    seed: int = 42,
    allow_paid: bool = False,
) -> DemoEpisodeResult:
    """Generate a deterministic $0 synthetic 2-scene mini-episode under `output_dir`.

    Raises DemoEpisodeError for `allow_paid=True`, a symlinked `output_dir` (or
    symlinked ancestor), invalid identifiers, or invalid dimensions / fps /
    frames_per_shot / seed.
    """
    if allow_paid is not False:
        raise DemoEpisodeError("demo episode generation is $0 only: allow_paid must be False")
    if not isinstance(episode_id, str) or not _EPISODE_ID_RE.match(episode_id):
        raise DemoEpisodeError("episode_id must match ^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    width = _check_dimension(width, "width")
    height = _check_dimension(height, "height")
    fps = _check_int_range(fps, "fps", MIN_FPS, MAX_FPS)
    frames_per_shot = _check_int_range(frames_per_shot, "frames_per_shot", MIN_FRAMES_PER_SHOT, MAX_FRAMES_PER_SHOT)
    seed = _check_int_range(seed, "seed", 0, MAX_SEED)
    root = _check_output_dir(output_dir)
    root.mkdir(parents=True, exist_ok=True)

    rng = np.random.default_rng(seed)
    duration_s = round(frames_per_shot / fps, 6)
    artifacts: dict[str, str] = {}
    gate = ValidationGate()
    validation: dict[str, Any] = {"checks": [], "passed": True}

    def record(name: str, rel: str) -> None:
        artifacts[name] = rel

    def check(label: str, passed: bool, errors: list[str]) -> None:
        validation["checks"].append({"check": label, "passed": bool(passed), "errors": list(errors)})
        if not passed:
            validation["passed"] = False

    # 1. Synthetic AssetPack: one backdrop per scene plus the generic hero sprite.
    pack_dir = root / "asset_pack"
    for scene_index, scene_id in enumerate(SCENE_IDS):
        _save_png(_backdrop(width, height, scene_index, rng), pack_dir / "angles" / f"{scene_id}_backdrop.png")
    _save_png(_sprite(width, height, rng), pack_dir / "angles" / f"{CHARACTER_ID}_sprite.png")
    for category in ("expressions", "props", "deltas"):
        (pack_dir / category).mkdir(parents=True, exist_ok=True)
    compile_sheet(pack_dir, pack_id=f"{episode_id}_pack", write=True)
    for png in sorted((pack_dir / "angles").iterdir(), key=lambda p: p.name):
        record(f"asset_{png.stem}", f"asset_pack/angles/{png.name}")
    record("asset_pack_sheet", "asset_pack/sheet.json")

    # 2. Audio stem (one tone stem shared by every shot).
    _write_tone_wav(root / "audio" / "stem_tone.wav", duration_s)
    record("audio_stem", "audio/stem_tone.wav")

    # 3. BeatSheet + ShotContracts (paths relative to root).
    beats: list[dict[str, Any]] = []
    shots: list[dict[str, Any]] = []
    shot_ids: list[str] = []
    for scene_index, scene_id in enumerate(SCENE_IDS):
        for local_index in range(SHOTS_PER_SCENE):
            shot_no = scene_index * SHOTS_PER_SCENE + local_index + 1
            shot_id = f"{scene_id}_shot_{local_index + 1:02d}"
            shot_ids.append(shot_id)
            contract = build_shot_contract(shot_id, "PuppetRoute")
            contract.update(
                {
                    "duration_s": duration_s,
                    "fps": fps,
                    "resolution": {"width": width, "height": height},
                    "cadence": "on_1s",
                    "screen_direction": "neutral",
                    "asset_pack": "asset_pack",
                    "seed": seed + shot_no,
                }
            )
            mode = "dialogue" if local_index == 1 else "harmony_hold"
            contract["puppet"] = {
                "mode": mode,
                "background_path": f"asset_pack/angles/{scene_id}_backdrop.png",
                "foreground_path": f"asset_pack/angles/{CHARACTER_ID}_sprite.png",
            }
            contract["audio"] = {
                "path": "audio/stem_tone.wav",
                "sample_rate_hz": SAMPLE_RATE_HZ,
                "channels": 1,
                "license_ref": "synthetic-generated",
                "is_voice": False,
            }
            contract["post"] = {**contract["post"], "grade": "elden_dark_fantasy"}
            rel = f"shots/{shot_id}/shot_contract.json"
            _write_json(root / rel, contract)
            record(f"shot_contract_{shot_id}", rel)
            shots.append(contract)
            beats.append(
                {
                    "beat_id": f"beat_{shot_no:02d}",
                    "shot_id": shot_id,
                    "label": f"{scene_id} {'establishing hold' if local_index == 0 else 'dialogue exchange'}",
                }
            )
    beat_sheet = {"beat_sheet_id": f"{episode_id}_beats", "beats": beats}
    _write_json(root / "beat_sheet.json", beat_sheet)
    record("beat_sheet", "beat_sheet.json")

    # 4. ValidationGate over every contract document (with file checks).
    for contract in shots:
        res = gate.validate_shot_contract(contract, check_files=False)
        check(f"shot_contract:{contract['shot_id']}", res.passed, list(res.errors))
        file_errors = ValidationGate._check_contract_files(_absolutize(contract, root))
        check(f"shot_contract_files:{contract['shot_id']}", not file_errors, file_errors)
    beat_res = gate.validate_beat_sheet(beat_sheet, shots)
    check("beat_sheet", beat_res.passed, list(beat_res.errors))

    # 5. Render (PuppetRoute) + PostRecipe per shot, then HeroFrames.
    stage_rows: list[dict[str, Any]] = []
    for contract in shots:
        shot_id = contract["shot_id"]
        runtime = _absolutize(contract, root)
        render_dir = root / "render" / shot_id
        receipt = render_puppet_shot(runtime, render_dir, base_dir=root)
        check(f"render:{shot_id}", bool(receipt.get("passed")), list(receipt.get("errors", [])))
        rendered = render_dir / f"{shot_id}_puppet.mp4"
        record(f"render_{shot_id}", f"render/{shot_id}/{shot_id}_puppet.mp4")
        post_dir = root / "post" / shot_id
        post_receipt = apply_post_recipe(rendered, runtime, post_dir)
        check(f"post:{shot_id}", bool(post_receipt.get("passed")), list(post_receipt.get("errors", [])))
        posted = post_dir / f"{shot_id}_post.mp4"
        record(f"post_{shot_id}", f"post/{shot_id}/{shot_id}_post.mp4")
        audit = post_dir / f"{shot_id}_post_audit.json"
        if audit.is_file():
            record(f"post_audit_{shot_id}", f"post/{shot_id}/{shot_id}_post_audit.json")
        start_png = root / "hero_frames" / f"{shot_id}_hero_start.png"
        end_png = root / "hero_frames" / f"{shot_id}_hero_end.png"
        _extract_hero_frame(posted, start_png)
        _extract_last_hero_frame(posted, end_png)
        record(f"hero_frame_start_{shot_id}", f"hero_frames/{shot_id}_hero_start.png")
        record(f"hero_frame_end_{shot_id}", f"hero_frames/{shot_id}_hero_end.png")
        stage_rows.append(
            {
                "shot_id": shot_id,
                "render_passed": bool(receipt.get("passed")),
                "post_passed": bool(post_receipt.get("passed")),
                "render_sha256": _sha256_file(rendered) if rendered.is_file() else None,
                "post_sha256": _sha256_file(posted) if posted.is_file() else None,
            }
        )

    # 6. Subtitles: one cue per shot, laid out on the episode timeline.
    cues: list[DialogueCue] = []
    for index, shot_id in enumerate(shot_ids):
        scene_index, local_index = divmod(index, SHOTS_PER_SCENE)
        start = index * duration_s
        cues.append(
            DialogueCue(
                index=index + 1,
                start_sec=start + duration_s * 0.1,
                end_sec=start + duration_s * 0.9,
                text=_SCENE_LINES[scene_index][local_index],
                speaker=CHARACTER_ID,
            )
        )
    srt_rel = f"subtitles/{episode_id}.srt"
    (root / "subtitles").mkdir(parents=True, exist_ok=True)
    (root / srt_rel).write_text(render_srt(cues), encoding="utf-8")
    record("subtitles_srt", srt_rel)

    # 7. PostRecipe summary + ValidationGate report.
    post_summary = {
        "episode_id": episode_id,
        "post_recipe": shots[0]["post"],
        "shots": stage_rows,
        "allow_paid": False,
        "cost_usd": 0.0,
    }
    _write_json(root / "reports" / "post_recipe_summary.json", post_summary)
    record("post_recipe_summary", "reports/post_recipe_summary.json")
    validation["episode_id"] = episode_id
    validation["allow_paid"] = False
    _write_json(root / "reports" / "validation_gate_report.json", validation)
    record("validation_gate_report", "reports/validation_gate_report.json")

    # 8. Deterministic manifest with SHA-256 digests of every artifact.
    entries = []
    for name in sorted(artifacts):
        rel = artifacts[name]
        path = root / rel
        entries.append({"name": name, "path": rel, "sha256": _sha256_file(path), "size_bytes": path.stat().st_size})
    manifest = {
        "format": DEMO_MANIFEST_FORMAT,
        "version": DEMO_MANIFEST_VERSION,
        "episode_id": episode_id,
        "scene_count": SCENE_COUNT,
        "scene_ids": list(SCENE_IDS),
        "shot_count": len(shot_ids),
        "shot_ids": shot_ids,
        "character_ids": [CHARACTER_ID],
        "settings": {
            "width": width,
            "height": height,
            "fps": fps,
            "frames_per_shot": frames_per_shot,
            "seed": seed,
        },
        "allow_paid": False,
        "cost_usd": 0.0,
        "validation_passed": bool(validation["passed"]),
        "artifacts": entries,
    }
    manifest_text = _json_text(manifest)
    (root / DEMO_MANIFEST_FILENAME).write_text(manifest_text, encoding="utf-8")

    return DemoEpisodeResult(
        episode_id=episode_id,
        output_dir=root.name,
        scene_count=SCENE_COUNT,
        shot_count=len(shot_ids),
        artifacts=MappingProxyType(dict(sorted(artifacts.items()))),
        manifest_path=DEMO_MANIFEST_FILENAME,
        validation_passed=bool(validation["passed"]),
        allow_paid=False,
        sha256_manifest=hashlib.sha256(manifest_text.encode("utf-8")).hexdigest(),
    )


def _absolutize(contract: dict[str, Any], root: Path) -> dict[str, Any]:
    """Runtime copy of a contract with relative paths anchored at `root`."""
    runtime = json.loads(json.dumps(contract))
    runtime["asset_pack"] = str(root / contract["asset_pack"])
    puppet = runtime.get("puppet")
    if isinstance(puppet, dict):
        for key in ("background_path", "foreground_path"):
            if isinstance(puppet.get(key), str):
                puppet[key] = str(root / puppet[key])
    audio = runtime.get("audio")
    if isinstance(audio, dict) and isinstance(audio.get("path"), str):
        audio["path"] = str(root / audio["path"])
    return runtime


__all__ = [
    "CHARACTER_ID",
    "DEFAULT_EPISODE_ID",
    "DEMO_MANIFEST_FILENAME",
    "DEMO_MANIFEST_FORMAT",
    "DEMO_MANIFEST_VERSION",
    "SCENE_COUNT",
    "SCENE_IDS",
    "SHOTS_PER_SCENE",
    "DemoEpisodeError",
    "DemoEpisodeResult",
    "generate_demo_episode",
]
