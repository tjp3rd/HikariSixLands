"""Capture baseline dialogue, assembly and export outputs for regression checks.

Tests always compare against the committed golden file; they never update it.
To capture a separate snapshot for inspection, run from the repository root:

    /path/to/venv/bin/python -B tests/mvm_golden/capture.py --output /tmp/capture.json

The output file must not already exist.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "synthetic_3shot"
GOLDEN = HERE / "baseline.json"
SHOT_FILES = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
SHOT_IDS = ("syn_shot_01_dialogue", "syn_shot_02_bridge", "syn_shot_03_hold")
SILENT_ID = "syn_shot_01_silent"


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


def mode_for(rel: str) -> str:
    """Normalization is limited to artifacts known to vary between workspaces."""
    if rel == "assembled/dailies.receipt.json":
        return "dailies_receipt"
    if rel.startswith("runs/receipts/") and rel.endswith(".receipt.json"):
        return "receipt_without_timestamp"
    if rel in ("assembled/sequence.json", "episode_stages.json"):
        return "json_portable_workspace"
    if rel == "assembled/dailies_normalized/concat_list.txt":
        return "text_portable_workspace"
    return "raw"


def artifact(ws: Path, rel: str) -> dict[str, str]:
    path = ws / rel
    data = path.read_bytes()
    mode = mode_for(rel)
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
        if mode == "dailies_receipt":
            paths = doc["output_paths"]
            hashes = doc["output_hashes"]
            for i, (out_path, out_hash) in enumerate(zip(paths, hashes, strict=True)):
                out = Path(out_path)
                if digest(out.read_bytes()) != out_hash:
                    raise AssertionError(f"{rel}: output hash does not match {out_path}")
                out_rel = out.resolve().relative_to(ws).as_posix()
                if out_rel == "assembled/sequence.json":
                    # This file embeds absolute workspace paths, so its raw hash varies too.
                    hashes[i] = artifact(ws, out_rel)["sha256"]
        doc = _replace_ws(doc, ws)
        normalized = canonical(doc)
    return {"mode": mode, "sha256": digest(normalized)}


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

    groups: dict[str, dict[str, dict[str, str]]] = {}

    def record(group: str, rels: list[str]) -> None:
        if not rels:
            raise AssertionError(f"no artifacts for {group}")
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

    for name, shot_id in zip(SHOT_FILES, SHOT_IDS, strict=True):
        run(f"synthetic_3shot/{name}", shot_id)

    dialogue = read_json(src / SHOT_FILES[0])
    silent = copy.deepcopy(dialogue)
    silent.pop("audio")
    silent["shot_id"] = SILENT_ID
    write_json(src / "shot_01_silent.json", silent)
    run("synthetic_3shot/shot_01_silent.json", SILENT_ID)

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
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error(f"refusing to overwrite existing file: {args.output}")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="mvm-golden-") as tmp:
        result = capture(Path(tmp))
    with args.output.open("xb") as fh:
        fh.write(canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
