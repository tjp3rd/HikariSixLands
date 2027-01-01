"""Full $0 offline synthetic episode end-to-end chain over the v1.2 Python APIs.

Chain per episode workspace (synthetic, non-canon 3-shot pack media):
SequenceContract (load + validate) -> scene_splitter (multi-beat split + write) ->
rig_compiler (one rig track per emitted shot) -> parallax (multi-plane frames + PNG
sequence -> deterministic FFmpeg mezzanine) -> mastering ("dailies_proxy_720p") ->
qa_gate (evaluate_clip_gate) -> cost_ledger -> dailies_index -> hygiene
(audit_repo_hygiene on the generated episode workspace).

The chain runs twice in separate temp workspaces. Every emitted artifact is compared
byte-for-byte (SHA-256) across the two runs, JSON/Markdown/HTML artifacts must not
contain absolute host paths, and $0 enforcement (budget.allow_paid false, ledger
total $0.00) is checked throughout.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from animepipe.contract.scene_splitter import split_scene_to_shots, write_scene_split
from animepipe.contract.sequence import SequenceContract
from animepipe.contract.validation_gate import ValidationGate
from animepipe.ops.cost_ledger import build_cost_ledger
from animepipe.ops.dailies_index import build_dailies_index
from animepipe.ops.hygiene import audit_repo_hygiene
from animepipe.performance.rig_compiler import compile_performance_to_rig
from animepipe.post.mastering import run_mastering, validate_mastering_output
from animepipe.puppet_2d.camera_curves import CameraCurve
from animepipe.puppet_2d.parallax import (
    PLANE_ROLES,
    ParallaxScene,
    make_plane_layer,
    render_parallax_sequence,
)
from animepipe.qa.gate import evaluate_clip_gate
from animepipe.ffmpeg_determinism import pin_ffmpeg_args

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "synthetic_3shot"
HOST_PREFIX = "/work" "space/"
FPS = 24
PLANE_W, PLANE_H = 320, 180
MASTER_PROFILE = "dailies_proxy_720p"
FIXED_TIMESTAMP = "2026-01-01T00:00:00Z"
SHOT_FILES = {
    "syn_shot_01_dialogue": "shot_01_dialogue.json",
    "syn_shot_02_bridge": "shot_02_bridge.json",
    "syn_shot_03_hold": "shot_03_hold.json",
}
RECIPES = ("hope", "resolve", "wonder", "relief")
PLANE_IMAGES = {
    "background": "asset_pack/bg_dark_ruins.png",
    "midground": "asset_pack/char_angle_front.png",
    "rig": "asset_pack/char_expr_neutral.png",
    "foreground": "asset_pack/char_prop_blade.png",
}


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sequence_doc() -> dict[str, Any]:
    return {
        "sequence_id": "syn_episode",
        "fps": FPS,
        "resolution": {"width": 1920, "height": 1080},
        "shots": [
            {"shot_id": sid, "contract_path": fname, "scene_id": "scene_a"}
            for sid, fname in SHOT_FILES.items()
        ],
    }


def _beat_sheet_doc() -> dict[str, Any]:
    """Synthetic beat sheet: the bridge shot carries two beats so the splitter divides it."""
    return {
        "beat_sheet_id": "synthetic_episode_v1_2",
        "beats": [
            {"beat_id": "beat_01", "shot_id": "syn_shot_01_dialogue", "performance_recipe": "hope"},
            {"beat_id": "beat_02", "shot_id": "syn_shot_02_bridge", "performance_recipe": "resolve"},
            {"beat_id": "beat_02b", "shot_id": "syn_shot_02_bridge", "performance_recipe": "wonder"},
            {"beat_id": "beat_03", "shot_id": "syn_shot_03_hold", "performance_recipe": "relief"},
        ],
    }


def _encode_frames(frames_dir: Path, prefix: str, output: Path) -> None:
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
        "-framerate", str(FPS), "-i", str(frames_dir / f"{prefix}_%04d.png"),
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-threads", "1", "-x264-params", "threads=1:sliced-threads=0:cpu-independent=1",
        "-fflags", "+bitexact", "-flags:v", "+bitexact",
        "-map_metadata", "-1", str(output),
    ]
    proc = subprocess.run(pin_ffmpeg_args(cmd), capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr
    assert output.is_file()


def _receipt(shot_id: str, stage: str, input_hash: str, output: Path, runs_dir: Path) -> dict[str, Any]:
    return {
        "shot_id": shot_id,
        "stage": stage,
        "input_hash": input_hash,
        "output_paths": [output.relative_to(runs_dir).as_posix()],
        "output_hashes": [_sha256(output)],
        "passed": True,
        "cost_usd": 0.0,
        "stochastic": False,
        "timestamp_utc": FIXED_TIMESTAMP,
    }


def run_episode(ws: Path) -> dict[str, Any]:
    """Execute the whole episode chain inside ws and return every stage's JSON output."""
    src = ws / "source"
    shutil.copytree(FIX, src)
    out: dict[str, Any] = {}

    # 1. SequenceContract
    seq_path = src / "sequence_contract.json"
    _write_json(seq_path, _sequence_doc())
    beat_path = src / "beat_sheet.json"
    _write_json(beat_path, _beat_sheet_doc())
    seq = SequenceContract.load(seq_path)
    seq_result = seq.validate(check_files=True)
    assert seq_result.passed, seq_result.errors
    assert len(seq.resolved_contract_paths()) == 3
    out["sequence"] = seq_result.to_dict()
    (ws / "sequence_canonical.json").write_text(seq.canonical_json(), encoding="utf-8")

    # 2. scene_splitter
    split = split_scene_to_shots(beat_path, seq)
    split_dir = ws / "split"
    written = write_scene_split(split, split_dir)
    assert [p.stem for p in written] == split.shot_ids
    out["split"] = split.to_dict()
    gate = ValidationGate()
    for path in written:
        res = gate.validate_shot_contract(_read_json(path), check_files=False)
        assert res.passed, (path.name, res.errors)

    beats_by_id = {b["beat_id"]: b for b in _beat_sheet_doc()["beats"]}
    runs_dir = ws / "runs"
    receipts_dir = runs_dir / "receipts"
    out["rig"] = {}
    out["mastering"] = {}
    out["qa"] = {}

    for meta, contract_path in zip(split.shots, written, strict=True):
        shot_id = meta.shot_id
        contract = _read_json(contract_path)
        assert contract["budget"]["allow_paid"] is False
        frames = int(round(float(contract["duration_s"]) * FPS))

        # 3. rig_compiler
        beat = beats_by_id.get(meta.beat_id or "", {})
        recipe = beat.get("performance_recipe", RECIPES[0])
        track = compile_performance_to_rig(
            {"shot_contract": contract, "beat_sheet": {"beats": [{"performance_recipe": recipe}]}},
            fps=FPS,
            seed=int(contract.get("seed", 0)),
        )
        assert track.shot_id == shot_id
        assert track.total_frames == frames == len(track.keyframes)
        rig_path = ws / "rigs" / f"{shot_id}.rig.json"
        _write_json(rig_path, track.to_dict())
        out["rig"][shot_id] = track.to_dict()

        # 4. parallax (planes from the synthetic AssetPack, camera driven per shot)
        layers = []
        for role in PLANE_ROLES:
            with Image.open(src / PLANE_IMAGES[role]) as img:
                layers.append(make_plane_layer(role, img.convert("RGBA")))
        scene = ParallaxScene(
            width=PLANE_W,
            height=PLANE_H,
            layers=layers,
            camera=CameraCurve("pan", easing="linear", zoom=1.2, pan_x=1.0),
            background=(0, 0, 0, 255),
        )
        frames_dir = runs_dir / shot_id / "parallax"
        rendered = render_parallax_sequence(scene, track.total_frames, frames_dir, prefix="plane")
        assert len(rendered) == frames
        assert all(f.size == (PLANE_W, PLANE_H) for f in rendered)
        mezzanine = runs_dir / shot_id / f"{shot_id}_parallax.mp4"
        _encode_frames(frames_dir, "plane", mezzanine)

        # 5. mastering
        master = runs_dir / shot_id / f"{shot_id}_master_720p.mp4"
        report = run_mastering(mezzanine, master, MASTER_PROFILE)
        assert report.profile == MASTER_PROFILE
        assert report.validation is not None and report.validation.passed
        assert validate_mastering_output(master, MASTER_PROFILE).passed
        out["mastering"][shot_id] = report.validation.to_dict()

        # 6. qa_gate
        qa = evaluate_clip_gate(master, base_dir=ws)
        _write_json(ws / "qa" / f"{shot_id}.qa.json", qa.to_dict())
        out["qa"][shot_id] = qa.to_dict()

        # Stage receipts consumed by cost_ledger and dailies_index.
        shot_receipts = receipts_dir / shot_id
        _write_json(
            shot_receipts / "parallax.receipt.json",
            _receipt(shot_id, "parallax", _sha256(rig_path), mezzanine, runs_dir),
        )
        _write_json(
            shot_receipts / "mastering.receipt.json",
            _receipt(shot_id, "mastering", _sha256(mezzanine), master, runs_dir),
        )

    # 7. cost_ledger
    ledger = build_cost_ledger(runs_dir, allow_paid=False, budget_cap_usd=0.0)
    (ws / "cost_ledger.json").write_text(ledger.to_json(), encoding="utf-8")
    (ws / "cost_ledger.md").write_text(ledger.to_markdown(), encoding="utf-8")
    out["cost_ledger"] = ledger.to_dict()

    # 8. dailies_index
    dailies = build_dailies_index(runs_dir, ws / "dailies", title="Synthetic episode dailies")
    out["dailies"] = dailies.to_dict()

    # 9. hygiene (generated episode workspace only)
    hygiene = audit_repo_hygiene(ws)
    # The report records the root directory name, which differs between temp workspaces;
    # store it under a fixed label so the artifact is comparable byte-for-byte.
    hygiene_doc = {**hygiene.to_dict(), "root": "episode"}
    _write_json(ws / "hygiene.json", hygiene_doc)
    out["hygiene"] = hygiene_doc
    return out


@pytest.fixture(scope="module")
def episodes(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[Path, dict[str, Any]]]:
    results = []
    for name in ("episode_a", "episode_b"):
        ws = tmp_path_factory.mktemp(name)
        results.append((ws, run_episode(ws)))
    return results


def test_split_emits_deterministic_episode_shots(episodes: list[tuple[Path, dict[str, Any]]]) -> None:
    _, out = episodes[0]
    assert out["split"]["shot_ids"] == [
        "syn_shot_01_dialogue",
        "syn_shot_02_bridge__b01",
        "syn_shot_02_bridge__b02",
        "syn_shot_03_hold",
    ]
    assert out["split"]["sequence_id"] == "syn_episode"


def test_cost_ledger_is_zero_dollar(episodes: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in episodes:
        ledger = out["cost_ledger"]
        assert ledger["allow_paid"] is False
        assert ledger["passed_budget_gate"] is True, ledger["violations"]
        assert ledger["total_actual_usd"] == 0.0 and ledger["total_estimated_usd"] == 0.0
        assert ledger["entry_count"] == 2 * len(out["split"]["shot_ids"])
        for path in ws.rglob("*.receipt.json"):
            assert _read_json(path)["cost_usd"] == 0.0


def test_dailies_index_lists_every_shot(episodes: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in episodes:
        dailies = out["dailies"]
        assert len(dailies["shots"]) == len(out["split"]["shot_ids"])
        listed = sorted(s["shot_id"] for s in dailies["shots"])
        assert listed == sorted(out["split"]["shot_ids"])
        assert (ws / "dailies" / "dailies.md").is_file()
        assert (ws / "dailies" / "dailies.html").is_file()


def test_qa_gate_reports_are_well_formed(episodes: list[tuple[Path, dict[str, Any]]]) -> None:
    for _, out in episodes:
        assert sorted(out["qa"]) == sorted(out["split"]["shot_ids"])
        for report in out["qa"].values():
            assert report["status"] in ("PASS", "WARN", "FAIL")
            assert report["passed"] is (report["status"] != "FAIL")
            assert report["check_count"] >= 1


def test_hygiene_passes_on_episode_workspace(episodes: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in episodes:
        report = audit_repo_hygiene(ws)
        assert report.passed, report.to_dict()["findings"]
        assert report.files_scanned > 0
        assert out["hygiene"]["passed"] is True


def test_repeat_runs_are_byte_identical(episodes: list[tuple[Path, dict[str, Any]]]) -> None:
    (ws_a, _), (ws_b, _) = episodes

    def digests(ws: Path) -> dict[str, str]:
        return {p.relative_to(ws).as_posix(): _sha256(p) for p in sorted(ws.rglob("*")) if p.is_file()}

    a, b = digests(ws_a), digests(ws_b)
    assert a
    assert any(k.endswith("_master_720p.mp4") for k in a)
    assert any(k.endswith(".png") for k in a)
    assert a == b


def test_repeat_runs_have_identical_stage_json(episodes: list[tuple[Path, dict[str, Any]]]) -> None:
    (ws_a, out_a), (ws_b, out_b) = episodes

    def norm(value: Any, ws: Path) -> Any:
        text = json.dumps(value, sort_keys=True, default=str)
        return text.replace(str(ws.resolve()), "<ws>").replace(ws.resolve().as_posix(), "<ws>")

    assert norm(out_a, ws_a) == norm(out_b, ws_b)


def test_no_host_absolute_paths_in_text_artifacts(episodes: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in episodes:
        artifacts = [p for p in ws.rglob("*") if p.is_file() and p.suffix in (".json", ".md", ".html", ".txt")]
        assert artifacts
        for path in artifacts:
            assert HOST_PREFIX not in path.read_text(encoding="utf-8"), path
        assert HOST_PREFIX not in json.dumps(out, default=str).replace(str(ws), "")
