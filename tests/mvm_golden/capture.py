"""Capture baseline dialogue, assembly and export outputs for regression checks.

Tests always compare against the committed golden file; they never update it.
To capture a separate snapshot for inspection, run from the repository root:

    /path/to/venv/bin/python -B tests/mvm_golden/capture.py --output /tmp/capture.json

The output file must not already exist.
"""
from __future__ import annotations

import argparse
import copy
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from types import ModuleType
from typing import Any
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "synthetic_3shot"
GOLDEN = HERE / "baseline.json"
SHOT_FILES = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
SHOT_IDS = ("syn_shot_01_dialogue", "syn_shot_02_bridge", "syn_shot_03_hold")
SILENT_ID = "syn_shot_01_silent"
HEX_SHA256 = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{64}(?![0-9a-fA-F])")


def load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def canonical(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical(value))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def cli(ws: Path, *args: str) -> dict[str, Any]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "animepipe.cli", *args],
        cwd=ws, env=env, capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"animepipe {args[0]} exited {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
        )
    doc = json.loads(proc.stdout)
    if not isinstance(doc, dict) or doc.get("passed") is not True:
        raise AssertionError(f"animepipe {args[0]} did not pass: {doc}")
    if "cost_usd" in doc and doc["cost_usd"] != 0:
        raise AssertionError(f"animepipe {args[0]} reported nonzero cost: {doc['cost_usd']}")
    return doc


def _replace_ws(value: Any, ws: Path) -> Any:
    if isinstance(value, str):
        return value.replace(ws.as_posix(), "<ws>")
    if isinstance(value, list):
        return [_replace_ws(v, ws) for v in value]
    if isinstance(value, dict):
        return {_replace_ws(k, ws): _replace_ws(v, ws) for k, v in value.items()}
    return value


TOOL_NAMES = {"ffmpeg": "FFmpeg", "ffprobe": "FFprobe", "zlib": "zlib", "pillow": "Pillow"}
IMAGE_SUFFIXES = {".png"}
AUDIO_SUFFIXES = {".wav"}
VIDEO_SUFFIXES = {".mp4"}
MEDIA_SUFFIXES = IMAGE_SUFFIXES | AUDIO_SUFFIXES | VIDEO_SUFFIXES
_MEDIA_CACHE: dict[Path, tuple[str, dict[str, Any]]] = {}


def tool_versions() -> dict[str, str]:
    import PIL

    versions: dict[str, str] = {}
    for name in ("ffmpeg", "ffprobe"):
        try:
            proc = subprocess.run(
                [name, "-version"], capture_output=True, text=True, timeout=30, check=True
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise AssertionError(f"cannot read {TOOL_NAMES[name]} version: {exc}") from exc
        first = proc.stdout.splitlines()[0] if proc.stdout else ""
        match = re.match(rf"{name} version (\S+)", first)
        if not match:
            raise AssertionError(f"cannot read {TOOL_NAMES[name]} version from {first!r}")
        versions[name] = match.group(1)
    versions["zlib"] = zlib.ZLIB_RUNTIME_VERSION
    versions["pillow"] = str(PIL.__version__)
    return versions


def assert_tool_versions(expected: Any) -> None:
    """Fail before rendering when the recorded toolchain differs; never skip."""
    if not isinstance(expected, dict) or "ffmpeg" not in expected:
        raise AssertionError("golden baseline has no recorded FFmpeg version; regenerate goldens")
    unknown = set(expected) - set(TOOL_NAMES)
    if unknown:
        raise AssertionError(f"golden baseline records unknown tools: {sorted(unknown)}")
    actual = tool_versions()
    problems = []
    for name, recorded in expected.items():
        if actual.get(name) != recorded:
            if name in ("ffmpeg", "ffprobe"):
                remedy = "regenerate goldens or use the pinned FFmpeg"
            else:
                remedy = f"regenerate goldens or use the recorded {TOOL_NAMES[name]} version"
            problems.append(
                f"golden baseline captured with {TOOL_NAMES[name]} {recorded}, "
                f"this machine has {actual.get(name)}; {remedy}"
            )
    if problems:
        raise AssertionError("\n".join(problems))


def mode_for(rel: str) -> str:
    """Describe how each artifact is converted into a comparable fingerprint."""
    suffix = Path(rel).suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "decoded_image"
    if suffix in AUDIO_SUFFIXES:
        return "decoded_audio"
    if suffix in VIDEO_SUFFIXES:
        return "decoded_video"
    if rel == "assembled/dailies.receipt.json":
        return "dailies_receipt"
    if rel.startswith("runs/receipts/") and rel.endswith(".receipt.json"):
        return "receipt_without_timestamp"
    if rel.startswith("episode/runs/receipts/") and rel.endswith(".receipt.json"):
        return "json_media_references"
    if rel in ("assembled/sequence.json", "episode_stages.json"):
        return "json_portable_workspace"
    if rel == "assembled/dailies_normalized/concat_list.txt":
        return "text_portable_workspace"
    return "raw"


def _run_media(args: list[str], path: Path) -> bytes:
    proc = subprocess.run(pin_ffmpeg_args(args), capture_output=True, timeout=600)
    if proc.returncode != 0:
        raise AssertionError(
            f"{path}: {args[0]} failed with exit {proc.returncode}\n"
            + proc.stderr.decode("utf-8", errors="replace")
        )
    return proc.stdout


def _seconds(value: Any) -> float | None:
    if value in (None, "N/A"):
        return None
    return round(float(value), 6)


def _decode_media(path: Path, raw_sha: str) -> dict[str, Any]:
    cached = _MEDIA_CACHE.get(path)
    if cached is not None and cached[0] == raw_sha:
        return copy.deepcopy(cached[1])
    suffix = path.suffix.lower()
    streams: list[dict[str, Any]] = []
    if suffix in IMAGE_SUFFIXES:
        from PIL import Image

        h = hashlib.sha256()
        with Image.open(path) as im:
            count = getattr(im, "n_frames", 1)
            width, height = im.size
            source_mode = im.mode
            for index in range(count):
                im.seek(index)
                if im.size != (width, height):
                    raise AssertionError(f"{path}: image frame dimensions changed")
                h.update(im.convert("RGBA").tobytes())
        streams.append({
            "type": "image", "width": width, "height": height,
            "source_mode": source_mode, "pixel_format": "RGBA",
            "frame_count": count, "sha256": h.hexdigest(),
        })
        duration = None
    else:
        probe = json.loads(_run_media(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            path,
        ))
        duration = _seconds(probe.get("format", {}).get("duration"))
        for stream in probe["streams"]:
            kind = stream.get("codec_type")
            base = [
                "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                "-map", f"0:{stream['index']}",
            ]
            if kind == "video":
                width, height = int(stream["width"]), int(stream["height"])
                pix_fmt = stream.get("pix_fmt")
                if pix_fmt in ("yuv420p", "yuvj420p"):
                    frame_size = width * height + 2 * ((width + 1) // 2) * ((height + 1) // 2)
                else:
                    pix_fmt = "rgba"
                    frame_size = width * height * 4
                args = base + [
                    "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", pix_fmt, "pipe:1",
                ]
                h = hashlib.sha256()
                size = 0
                with tempfile.TemporaryFile() as errors:
                    proc = subprocess.Popen(pin_ffmpeg_args(args), stdout=subprocess.PIPE, stderr=errors)
                    assert proc.stdout is not None
                    try:
                        while chunk := proc.stdout.read(1 << 20):
                            h.update(chunk)
                            size += len(chunk)
                        code = proc.wait(timeout=600)
                    finally:
                        proc.stdout.close()
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait()
                    if code != 0:
                        errors.seek(0)
                        raise AssertionError(
                            f"{path}: video decoding failed with exit {code}\n"
                            + errors.read().decode("utf-8", errors="replace")
                        )
                if not size or not frame_size or size % frame_size:
                    raise AssertionError(f"{path}: invalid decoded video size {size}")
                streams.append({
                    "type": "video", "codec": stream.get("codec_name"),
                    "width": width, "height": height, "pixel_format": pix_fmt,
                    "frame_rate": stream.get("avg_frame_rate"),
                    "frame_count": size // frame_size,
                    "start_s": _seconds(stream.get("start_time")),
                    "duration_s": _seconds(stream.get("duration")),
                    "sha256": h.hexdigest(),
                })
            elif kind == "audio":
                rate, channels = int(stream["sample_rate"]), int(stream["channels"])
                pcm = _run_media(
                    base + ["-f", "f32le", "-c:a", "pcm_f32le", "pipe:1"], path
                )
                if not channels or len(pcm) % (4 * channels):
                    raise AssertionError(f"{path}: invalid decoded audio size {len(pcm)}")
                samples = len(pcm) // (4 * channels)
                streams.append({
                    "type": "audio", "codec": stream.get("codec_name"),
                    "sample_rate": rate, "channels": channels, "pcm_format": "f32le",
                    "sample_count": samples,
                    "start_s": _seconds(stream.get("start_time")),
                    "duration_s": _seconds(stream.get("duration")),
                    "sha256": digest(pcm),
                })
            else:
                raise AssertionError(f"{path}: unsupported media stream type {kind!r}")
        if not streams:
            raise AssertionError(f"{path}: no media streams")
    media: dict[str, Any] = {"streams": streams}
    if suffix not in IMAGE_SUFFIXES:
        media["duration_s"] = duration
    result = {
        "mode": mode_for(path.name),
        "sha256": digest(canonical(media)),
        **media,
    }
    _MEDIA_CACHE[path] = (raw_sha, result)
    return copy.deepcopy(result)


def _media_references(ws: Path) -> dict[str, str]:
    references: dict[str, str] = {}
    for path in sorted(ws.rglob("*")):
        if path.is_file() and path.suffix.lower() in MEDIA_SUFFIXES:
            resolved = path.resolve()
            raw = digest(path.read_bytes())
            decoded = _decode_media(resolved, raw)["sha256"]
            references[raw] = decoded
    return references


def _normalized_file_hash(ws: Path, path: Path, references: dict[str, str]) -> str:
    raw = digest(path.read_bytes())
    if path.suffix.lower() in MEDIA_SUFFIXES:
        return references[raw]
    resolved = path.resolve()
    if resolved == (ws / "assembled/sequence.json").resolve():
        return artifact(ws, "assembled/sequence.json")["sha256"]
    return raw


def _normalize_composite_input(
    ws: Path, rel: str, doc: dict[str, Any], references: dict[str, str]
) -> None:
    """Verify composite cache keys, then rebuild them from decoded media fingerprints."""
    from animepipe.cache.dag_cache import canonical_json
    from animepipe.contract.paths import (
        input_files, portable_contract, portable_label, resolve_contract_paths,
    )

    if rel == "assembled/dailies.receipt.json":
        sequence = read_json(ws / "assembled/sequence.json")["sequence"]
        paths = [Path(entry["path"]) for entry in sequence]
        paths = [p if p.is_absolute() else ws / p for p in paths]
        original = "".join(digest(p.read_bytes()) for p in paths).encode("ascii")
        if digest(original) != doc.get("input_hash"):
            raise AssertionError(f"{rel}: input hash does not match assembly inputs")
        doc["input_hash"] = digest(
            "".join(_normalized_file_hash(ws, p, references) for p in paths).encode("ascii")
        )
        return

    if not rel.startswith("runs/receipts/"):
        return
    shot_id = Path(rel).parent.name
    stage = doc.get("stage")
    names = {sid: name for sid, name in zip(SHOT_IDS, SHOT_FILES, strict=True)}
    names[SILENT_ID] = "shot_01_silent.json"
    if shot_id not in names or stage not in ("puppet_2d", "skinning", "post"):
        raise AssertionError(f"{rel}: unrecognized stage receipt")
    src = ws / "synthetic_3shot"
    contract = resolve_contract_paths(read_json(src / names[shot_id]), src)
    runs = ws / "runs"
    anchors = [("contract", src), ("runs", runs)]
    if stage == "post":
        renderer = "puppet_2d" if contract["route"] == "PuppetRoute" else "skinning"
        rendered = read_json(runs / "receipts" / shot_id / f"{renderer}.receipt.json")
        videos = [runs / p for p in rendered["output_paths"] if str(p).endswith(".mp4")]
        if len(videos) != 1:
            raise AssertionError(f"{rel}: expected one rendered input video")
        files = [videos[0]]
        audio = contract.get("audio")
        if isinstance(audio, dict) and isinstance(audio.get("path"), str) and Path(audio["path"]).is_file():
            files.append(Path(audio["path"]))
        payload = {
            "shot_id": shot_id, "post": contract["post"],
            "audio": audio, "fps": contract.get("fps", 24),
        }
    else:
        files = input_files(contract)
        payload = contract

    def build(normalized: bool) -> str:
        entries = [
            {
                "path": portable_label(str(p), anchors),
                "sha256": (
                    _normalized_file_hash(ws, p, references)
                    if normalized else digest(p.read_bytes())
                ),
            }
            for p in files
        ]
        blob = {
            "payload": {"stage": stage, "contract": portable_contract(payload, anchors)},
            "files": entries,
        }
        return digest(canonical_json(blob).encode("utf-8"))

    if build(False) != doc.get("input_hash"):
        raise AssertionError(f"{rel}: input hash does not match stage inputs")
    doc["input_hash"] = build(True)


def artifact(ws: Path, rel: str) -> dict[str, Any]:
    path = ws / rel
    data = path.read_bytes()
    mode = mode_for(rel)
    if mode.startswith("decoded_"):
        return _decode_media(path.resolve(), digest(data))
    if mode == "raw":
        normalized = data
    elif mode == "text_portable_workspace":
        normalized = _replace_ws(data.decode("utf-8"), ws).encode("utf-8")
    else:
        doc = read_json(path)
        if mode in ("receipt_without_timestamp", "dailies_receipt"):
            if not isinstance(doc.get("timestamp_utc"), str) or not doc["timestamp_utc"]:
                raise AssertionError(f"{rel}: missing timestamp_utc")
            doc.pop("timestamp_utc")
        references = _media_references(ws)

        def replace(value: Any) -> Any:
            if isinstance(value, str):
                return HEX_SHA256.sub(
                    lambda m: references.get(m.group(0), m.group(0)), value
                )
            if isinstance(value, list):
                return [replace(v) for v in value]
            if isinstance(value, dict):
                return {replace(k): replace(v) for k, v in value.items()}
            return value

        for key in ("output_paths",):
            if key in doc and "output_hashes" in doc:
                base = (
                    ws / "runs" if rel.startswith("runs/receipts/")
                    else ws / "episode/runs" if rel.startswith("episode/runs/receipts/")
                    else ws
                )
                for out_path, out_hash in zip(doc[key], doc["output_hashes"], strict=True):
                    out = Path(out_path)
                    if not out.is_absolute():
                        out = base / out
                    if digest(out.read_bytes()) != out_hash:
                        raise AssertionError(f"{rel}: output hash does not match {out_path}")

        composite = rel.startswith("runs/receipts/") or mode == "dailies_receipt"
        doc = replace(doc) if not composite else _replace_except_composite_input(doc, replace)
        if composite:
            _normalize_composite_input(ws, rel, doc, references)
        if mode == "dailies_receipt":
            for i, out_path in enumerate(doc["output_paths"]):
                out = Path(out_path)
                if not out.is_absolute():
                    out = ws / out
                if out.resolve() == (ws / "assembled/sequence.json").resolve():
                    doc["output_hashes"][i] = artifact(ws, "assembled/sequence.json")["sha256"]
        if rel == "assembled/sequence.json":
            original = read_json(path)
            for entry in original["sequence"]:
                out = Path(entry["path"])
                if not out.is_absolute():
                    out = ws / out
                if digest(out.read_bytes()) != entry["sha256"]:
                    raise AssertionError(f"{rel}: output hash does not match {entry['path']}")
        doc = _replace_ws(doc, ws)
        normalized = canonical(doc)
    return {"mode": mode, "sha256": digest(normalized)}


def _replace_except_composite_input(doc: dict[str, Any], replace: Any) -> dict[str, Any]:
    return {
        key: value if key == "input_hash" else replace(value)
        for key, value in doc.items()
    }


NORMALIZATION = {
    "dailies_receipt": "Canonical JSON after removing timestamp_utc and replacing workspace paths. Every output hash and the composite input hash are first verified against the original files. Media hashes are replaced by decoded-content fingerprints; the hash of assembled/sequence.json is replaced by that file's normalized hash.",
    "decoded_audio": "SHA-256 of decoded little-endian float32 PCM samples per stream and stream metadata (sample rate, channels, sample count and duration), recorded separately.",
    "decoded_image": "SHA-256 of decoded RGBA pixels and image metadata (dimensions, source mode and frame count), recorded separately.",
    "decoded_video": "SHA-256 of decoded video frames (native yuv420p, otherwise RGBA) and decoded PCM audio per stream, with dimensions, frame count, frame rate, audio properties and duration recorded separately. Container encoder metadata is ignored.",
    "json_media_references": "Canonical JSON after verifying every output hash against its file and replacing embedded media hashes by decoded-content fingerprints.",
    "json_portable_workspace": "Canonical JSON with the absolute temporary workspace path replaced by <ws> and embedded media hashes replaced by decoded-content fingerprints.",
    "raw": "SHA-256 of the exact file bytes. Used for text artifacts that do not embed media hashes.",
    "receipt_without_timestamp": "Canonical JSON after removing timestamp_utc, which records wall-clock execution time. Output hashes and composite input hashes are first verified against the original files; fingerprints are then calculated from decoded media content.",
    "text_portable_workspace": "UTF-8 text with the absolute temporary workspace path replaced by <ws>."
}


def _tree(ws: Path, folder: str, exclude: tuple[str, ...] = ()) -> list[str]:
    base = ws / folder
    result = []
    for path in sorted(base.rglob("*")):
        if path.is_file():
            rel = path.relative_to(ws).as_posix()
            if not any(rel.startswith(prefix) for prefix in exclude):
                result.append(rel)
    return result


def _direct_render(ws: Path, src: Path, contract: dict[str, Any], label: str) -> dict[str, str]:
    """Hash uncompressed renderer frames and the mouth shapes drawn into them."""
    from animepipe.puppet_2d import renderer

    drawn: list[str] = []
    original = renderer._draw_mouth

    def record(canvas: Any, fg: Any, fx: Any, fy: Any, shape: str, cfg: Any, sprite: Any) -> None:
        drawn.append(shape)
        original(canvas, fg, fx, fy, shape, cfg, sprite)

    before = copy.deepcopy(contract)
    renderer._draw_mouth = record
    try:
        frames, meta = renderer._render_frames(contract, src)
    finally:
        renderer._draw_mouth = original
    if contract != before:
        raise AssertionError("renderer mutated the input contract")
    frame_hashes = [
        digest(str(frame.shape).encode("ascii") + b"\x00" + frame.tobytes())
        for frame in frames
    ]
    out = ws / "direct" / f"{label}.json"
    write_json(out, {"metadata": meta, "frame_sha256": frame_hashes, "drawn_mouths": drawn})
    return {"mode": "raw", "sha256": digest(out.read_bytes())}


def capture(workspace: Path) -> dict[str, Any]:
    """Run existing production paths in a fresh workspace and hash their outputs."""
    ws = Path(workspace).resolve()
    if ws.exists() and any(ws.iterdir()):
        raise FileExistsError(f"capture workspace must be empty: {ws}")
    ws.mkdir(parents=True, exist_ok=True)
    src = ws / "synthetic_3shot"
    # Copy only committed text inputs; regenerate media so stale checkout media cannot affect hashes.
    input_text = [
        *SHOT_FILES, "beat_sheet.json", "asset_pack/sheet.json",
    ]
    for rel in input_text:
        dest = src / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((FIXTURE / rel).read_bytes())

    generator = load_module("_mvm_golden_make_3shot", ROOT / "tests/fixtures/make_synthetic_3shot.py")
    try:
        generator.ROOT = src
        generator.PACK = src / "asset_pack"
        generator.main()
    finally:
        sys.modules.pop("_mvm_golden_make_3shot", None)

    groups: dict[str, dict[str, dict[str, Any]]] = {}
    _MEDIA_CACHE.clear()

    def record(group: str, rels: list[str]) -> None:
        if not rels:
            raise AssertionError(f"no artifacts for {group}")
        media = [rel for rel in sorted(rels) if mode_for(rel).startswith("decoded_")]
        if media:
            with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
                list(pool.map(lambda rel: artifact(ws, rel), media))
        groups[group] = {rel: artifact(ws, rel) for rel in sorted(rels)}

    record("inputs", _tree(ws, "synthetic_3shot"))

    # Reuse the existing v1.2 episode chain on pristine copies of the three shots.
    episode = load_module("_mvm_golden_episode", ROOT / "tests/test_e2e_v1_2_episode.py")
    try:
        episode.FIX = src
        episode_ws = ws / "episode"
        episode_ws.mkdir()
        stages = episode.run_episode(episode_ws)
    finally:
        sys.modules.pop("_mvm_golden_episode", None)
    write_json(ws / "episode_stages.json", stages)
    record(
        "episode_assembly",
        _tree(ws, "episode", exclude=("episode/source/",)) + ["episode_stages.json"],
    )

    contracts = [f"synthetic_3shot/{name}" for name in SHOT_FILES]
    cli(ws, "validate", "--beat-sheet", "synthetic_3shot/beat_sheet.json",
        "--contracts", *contracts, "--check-files")

    run_summaries: dict[str, Any] = {}

    def run(contract_rel: str, shot_id: str) -> None:
        doc = cli(ws, "run", "--contract", contract_rel, "--runs-dir", "runs")
        if doc.get("cost_usd") != 0:
            raise AssertionError(f"{shot_id}: expected zero cost")
        run_summaries[shot_id] = {
            "passed": doc.get("passed"),
            "effective_route": doc.get("effective_route"),
            "cost_usd": doc.get("cost_usd"),
            "receipt_stages": [r.get("stage") for r in doc.get("receipts", [])],
        }

    dialogue = read_json(src / SHOT_FILES[0])
    silent = copy.deepcopy(dialogue)
    silent.pop("audio")
    silent["shot_id"] = SILENT_ID
    write_json(src / "shot_01_silent.json", silent)

    # The four shots write to separate output directories and are independent.
    jobs = [
        (f"synthetic_3shot/{name}", shot_id)
        for name, shot_id in zip(SHOT_FILES, SHOT_IDS, strict=True)
    ] + [("synthetic_3shot/shot_01_silent.json", SILENT_ID)]
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        futures = [pool.submit(run, contract_rel, shot_id) for contract_rel, shot_id in jobs]
        for future in futures:
            future.result()
    run_summaries_ordered = {shot_id: run_summaries[shot_id] for _, shot_id in jobs}
    run_summaries.clear()
    run_summaries.update(run_summaries_ordered)

    def shot_files(shot_id: str) -> list[str]:
        return _tree(ws, f"runs/{shot_id}") + _tree(ws, f"runs/receipts/{shot_id}")

    record("dialogue_wav_envelope", shot_files(SHOT_IDS[0]))
    record("dialogue_seeded_prng", shot_files(SILENT_ID))
    record("other_shots", shot_files(SHOT_IDS[1]) + shot_files(SHOT_IDS[2]))

    groups["renderer_direct"] = {
        "direct/wav_envelope.json": _direct_render(ws, src, dialogue, "wav_envelope"),
        "direct/seeded_prng.json": _direct_render(ws, src, silent, "seeded_prng"),
    }

    posts = [f"runs/{shot_id}/post/{shot_id}_post.mp4" for shot_id in SHOT_IDS]
    cli(ws, "assemble", "--shots", *posts, "--output-dir", "assembled")
    record("dailies_reel", _tree(ws, "assembled"))

    sequence = read_json(ws / "assembled/sequence.json")
    cuts = [
        {
            "shot_id": entry["meta"]["shot_id"],
            "record_in_s": entry["start_s"],
            "record_out_s": round(entry["start_s"] + entry["duration_s"], 6),
            "media_path": f"runs/{entry['meta']['shot_id']}/post/{entry['meta']['shot_id']}_post.mp4",
        }
        for entry in sequence["sequence"]
    ]
    write_json(ws / "assembled/cuts.json", {"cuts": cuts})
    cli(ws, "edl", "--sequence", "assembled/cuts.json",
        "--output", "assembled/timeline.edl", "--format", "cmx3600")
    cli(ws, "edl", "--sequence", "assembled/cuts.json",
        "--output", "assembled/timeline.otio", "--format", "otio")
    record("timeline_exports", [
        "assembled/cuts.json", "assembled/timeline.edl", "assembled/timeline.otio",
    ])

    write_json(src / "sequence_contract.json", {
        "sequence_id": "syn_episode",
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "shots": [
            {"shot_id": shot_id, "contract_path": name, "scene_id": "scene_a"}
            for shot_id, name in zip(SHOT_IDS, SHOT_FILES, strict=True)
        ],
    })
    plan = cli(ws, "sequence-run", "--sequence", "synthetic_3shot/sequence_contract.json",
               "--run-dir", "sequence")
    write_json(ws / "sequence_plan.json", plan)
    record("sequence_plan", ["sequence_plan.json", *_tree(ws, "sequence")])

    # Every generated pipeline artifact must belong to a recorded group.
    recorded = {rel for group in groups.values() for rel in group}
    all_runs = set(_tree(ws, "runs")) | set(_tree(ws, "assembled"))
    missing = sorted(all_runs - recorded)
    if missing:
        raise AssertionError(f"unrecorded pipeline artifacts: {missing}")

    return {
        "groups": groups,
        "runs": run_summaries,
        "mouth_drivers": {
            label: read_json(ws / f"direct/{label}.json")["metadata"].get("mouth_driver")
            for label in ("wav_envelope", "seeded_prng")
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--full-baseline", action="store_true",
        help="write a complete baseline with tool versions and normalization descriptions",
    )
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error(f"refusing to overwrite existing file: {args.output}")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    tools = tool_versions()
    with tempfile.TemporaryDirectory(prefix="mvm-golden-") as tmp:
        result = capture(Path(tmp))
    if tools != tool_versions():
        raise AssertionError("recording tools changed during capture")
    if args.full_baseline:
        previous = read_json(GOLDEN)
        result = {
            "baseline_commit": previous["baseline_commit"],
            "baseline_tools": tools,
            "normalization": NORMALIZATION,
            "outputs": result,
            "schema_version": 2,
        }
    with args.output.open("xb") as fh:
        fh.write(canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
