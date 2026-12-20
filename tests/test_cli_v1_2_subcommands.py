"""End-to-end tests for animepipe v1.2 CLI subcommands, Runway registration, and package aliases."""

from __future__ import annotations

import copy
import json
import math
import shutil
import subprocess
import wave
from pathlib import Path

import jsonschema
import numpy as np
import pytest
from PIL import Image

from animepipe.adapter import plan_sequence, plan_sequence_contract
from animepipe.cache.dag_cache import build_receipt, hash_bytes, write_receipt
from animepipe.cli import main
from animepipe.contract.validation_gate import load_schema
from animepipe.post import format_smpte_24fps, format_timecode
from animepipe.qa import ContinuityReport, ScreenDirectionReport
from animepipe.skinning import (
    PROVIDER_CONTROL_MODES,
    RUNWAY_CONTROL_MODES,
    RunwayProvider,
    get_provider_capabilities,
    list_skin_providers,
    resolve_prompt_provider,
    resolve_provider,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "synthetic_3shot"
WORKSPACE_PREFIX = "/work" "space/"


def _run_cli(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, dict]:
    code = main(argv)
    out = capsys.readouterr().out
    assert out.strip(), f"empty stdout for {argv}"
    return code, json.loads(out)


def _write_json(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _make_png(path: Path, color: tuple[int, int, int] = (40, 80, 120)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path)
    return path


def _make_clip(path: Path, width: int = 320, height: int = 180, duration: float = 1.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"color=c=0x334455:s={width}x{height}:d={duration}:r=24",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
        ],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
    )
    return path


def _make_wav(path: Path, duration_s: float = 1.0, sample_rate: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_s * sample_rate))
    t = np.arange(n, dtype=np.float64) / sample_rate
    # Burst of 440 Hz tone in the middle so speech activity is non-empty
    env = np.where((t >= 0.2) & (t <= 0.7), 0.5, 0.0)
    samples = (env * np.sin(2.0 * math.pi * 440.0 * t) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return path


def _base_blueprint_contract() -> dict:
    doc = json.loads((FIXTURES / "shot_02_bridge.json").read_text(encoding="utf-8"))
    doc.pop("audio", None)
    doc["asset_pack"] = str(FIXTURES / "asset_pack")
    return copy.deepcopy(doc)


def _runway_1080p_contract(hero: Path, *, shot_id: str = "runway_s01") -> dict:
    doc = _base_blueprint_contract()
    doc["shot_id"] = shot_id
    doc["duration_s"] = 2.0
    doc["resolution"] = {"width": 1920, "height": 1080}
    doc["blueprint"] = {
        "provider": "runway",
        "execution_mode": "manual_handoff",
        "control_mode": "image_to_video",
        "prompt": "clean-room geometric motion test",
        "image": str(hero),
    }
    doc["post"]["upscale"] = "none"
    doc["budget"] = {"allow_paid": False, "max_cost_usd": 0.0, "estimated_cost_usd": 0.0}
    return doc


def _make_sequence_fixture(tmp_path: Path) -> tuple[Path, Path]:
    fx = tmp_path / "fx"
    shutil.copytree(FIXTURES, fx)
    seq_path = fx / "sequence.json"
    _write_json(
        seq_path,
        {
            "sequence_id": "seq_v1_2_test",
            "fps": 24,
            "resolution": {"width": 1920, "height": 1080},
            "shots": [
                {"shot_id": "syn_shot_01_dialogue", "contract_path": "shot_01_dialogue.json"},
                {"shot_id": "syn_shot_02_bridge", "contract_path": "shot_02_bridge.json"},
                {"shot_id": "syn_shot_03_hold", "contract_path": "shot_03_hold.json"},
            ],
        },
    )
    return fx, seq_path


# --------------------------------------------------------------------------- Package aliases
def test_package_export_aliases_are_distinct() -> None:
    assert plan_sequence is not plan_sequence_contract
    assert ContinuityReport is not ScreenDirectionReport
    assert resolve_provider is not resolve_prompt_provider
    assert format_smpte_24fps(24) == "00:00:01:00"
    assert format_timecode(24, fps=24) == "00:00:01:00"


# --------------------------------------------------------------------------- Runway end-to-end & schema
def test_runway_registered_builtin_and_capabilities() -> None:
    assert "runway" in list_skin_providers()
    caps = get_provider_capabilities("runway")
    assert caps.supports_api_live is False
    assert caps.default_free_tier is True
    assert caps.supported_control_modes == RUNWAY_CONTROL_MODES
    assert PROVIDER_CONTROL_MODES["runway"] == RUNWAY_CONTROL_MODES


@pytest.mark.parametrize("mode", ["text_to_video", "image_to_video", "first_last_frame", "reference_guided"])
def test_shot_contract_schema_accepts_runway_valid_modes(tmp_path: Path, mode: str) -> None:
    hero = _make_png(tmp_path / "hero.png")
    doc = _runway_1080p_contract(hero)
    doc["blueprint"]["control_mode"] = mode
    validator = jsonschema.Draft202012Validator(load_schema("shot_contract"))
    errs = list(validator.iter_errors(doc))
    assert errs == [], [e.message for e in errs]


@pytest.mark.parametrize("bad_mode", ["pinned_keyframes", "motion_control", "ref_image", "start_end_frame"])
def test_shot_contract_schema_rejects_runway_cross_provider_modes(tmp_path: Path, bad_mode: str) -> None:
    hero = _make_png(tmp_path / "hero.png")
    doc = _runway_1080p_contract(hero)
    doc["blueprint"]["control_mode"] = bad_mode
    validator = jsonschema.Draft202012Validator(load_schema("shot_contract"))
    errs = list(validator.iter_errors(doc))
    assert errs, f"expected Draft 2020-12 schema rejection for runway + {bad_mode!r}"


def test_runway_1080p_contract_validate_prompt_batch_execute_and_batch_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    hero = _make_png(tmp_path / "hero.png")
    contract_path = _write_json(tmp_path / "runway_shot.json", _runway_1080p_contract(hero))

    # 1. CLI validate
    code, val = _run_cli(capsys, ["validate", "--contract", "runway_shot.json", "--check-files"])
    assert code == 0 and val["passed"] is True

    # 2. CLI prompt-batch with relative --output-dir
    code, pb = _run_cli(capsys, ["prompt-batch", "--contract", "runway_shot.json", "--output-dir", "pb_out"])
    assert code == 0 and pb["passed"] is True and pb["provider"] == "runway"
    assert pb["cost_usd"] == 0.0
    assert WORKSPACE_PREFIX not in pb["handoff_spec_path"]
    assert (tmp_path / "pb_out" / "prompt.txt").is_file()
    assert (tmp_path / "pb_out" / "handoff_manifest.json").is_file()

    # 3. Direct RunwayProvider.execute() on the 1080p contract (no blueprint.resolution)
    doc = json.loads(contract_path.read_text(encoding="utf-8"))
    res = RunwayProvider().execute(doc, tmp_path / "exec_out")
    assert res["status"] == "awaiting_manual_handoff"
    assert res["resolution"] is None
    assert res["cost_usd"] == 0.0

    # 4. CLI batch-handoff supports runway
    code, bh = _run_cli(capsys, ["batch-handoff", "--contracts", "runway_shot.json", "--output-dir", "bh_out"])
    assert code == 0 and bh["passed"] is True

    # 5. Path-traversal shot_id containment in ingest_clip
    clip = _make_clip(tmp_path / "returned.mp4", duration=0.5)
    ing_out = tmp_path / "ingest_out"
    ing = RunwayProvider().ingest_clip(clip, ing_out, "../../escape")
    assert ing["passed"] is True
    dest = (ing_out / ing["output_paths"][0]).resolve()
    assert dest.parent == ing_out.resolve()


# --------------------------------------------------------------------------- 8 new v1.2 CLI subcommands
def test_cli_sequence_run_dry_run_and_bad_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _fx, seq_path = _make_sequence_fixture(tmp_path)
    rel_seq = seq_path.relative_to(tmp_path).as_posix()

    code, out = _run_cli(capsys, ["sequence-run", "--sequence", rel_seq, "--run-dir", "seq_runs"])
    assert code == 0 and out["command"] == "sequence-run" and out["passed"] is True
    assert out["dry_run"] is True and out["cost_usd"] == 0.0
    if out.get("checkpoint_path"):
        assert WORKSPACE_PREFIX not in out["checkpoint_path"]

    bad = _write_json(tmp_path / "bad_seq.json", [1, 2, 3])
    code, err = _run_cli(capsys, ["sequence-run", "--sequence", str(bad), "--run-dir", "seq_runs"])
    assert code == 1 and err["passed"] is False and err["errors"]


def test_cli_scene_split_and_bad_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    fx, seq_path = _make_sequence_fixture(tmp_path)
    rel_beat = (fx / "beat_sheet.json").relative_to(tmp_path).as_posix()
    rel_seq = seq_path.relative_to(tmp_path).as_posix()

    code, out = _run_cli(
        capsys,
        ["scene-split", "--beat-sheet", rel_beat, "--sequence", rel_seq, "--output-dir", "split_out"],
    )
    assert code == 0 and out["command"] == "scene-split" and out["passed"] is True
    assert out["shot_count"] == 3 and len(out["files"]) == 3
    assert WORKSPACE_PREFIX not in out["output_dir"]
    for rel_f in out["files"]:
        assert (tmp_path / "split_out" / rel_f).is_file()

    bad = _write_json(tmp_path / "bad_beat.json", ["not", "an", "object"])
    code, err = _run_cli(capsys, ["scene-split", "--beat-sheet", str(bad), "--sequence", rel_seq])
    assert code == 1 and err["passed"] is False and err["errors"]


def test_cli_master_transcode_and_missing_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _make_clip(tmp_path / "src.mp4", width=320, height=180, duration=0.5)

    code, out = _run_cli(
        capsys,
        ["master", "--input", "src.mp4", "--output", "masters/out.mp4", "--profile", "dailies_proxy_720p"],
    )
    assert code == 0 and out["command"] == "master" and out["passed"] is True
    assert out["profile"] == "dailies_proxy_720p"
    assert WORKSPACE_PREFIX not in out["output_path"]
    assert all(WORKSPACE_PREFIX not in tok for tok in out["ffmpeg_cmd"])
    assert (tmp_path / "masters" / "out.mp4").is_file()

    code, err = _run_cli(
        capsys,
        ["master", "--input", "missing.mp4", "--output", "masters/x.mp4", "--profile", "dailies_proxy_720p"],
    )
    assert code == 1 and err["passed"] is False and err["errors"]


def test_cli_dropbox_match_and_bad_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    hero = _make_png(tmp_path / "hero.png")
    _write_json(tmp_path / "runway_s01.json", _runway_1080p_contract(hero, shot_id="runway_s01"))
    _make_clip(tmp_path / "dropbox" / "runway_s01_take1.mp4", duration=2.0)

    code, out = _run_cli(
        capsys,
        [
            "dropbox-match",
            "--dropbox", "dropbox",
            "--contracts", "runway_s01.json",
            "--output", "plans/ingest_plan.json",
        ],
    )
    assert code == 0 and out["command"] == "dropbox-match" and out["passed"] is True
    assert WORKSPACE_PREFIX not in out["output_path"]
    assert (tmp_path / "plans" / "ingest_plan.json").is_file()

    bad = _write_json(tmp_path / "bad_contract.json", [1, 2])
    code, err = _run_cli(capsys, ["dropbox-match", "--dropbox", "dropbox", "--contracts", str(bad)])
    assert code == 1 and err["passed"] is False and err["errors"]


def test_cli_av_sync_and_missing_clip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    frames_dir = tmp_path / "frames"
    for i in range(24):
        # Alternate mouth area brightness during the speech burst (frames 5..17)
        c = (200, 200, 200) if (5 <= i <= 17 and i % 2 == 0) else (40, 40, 40)
        _make_png(frames_dir / f"frame_{i:04d}.png", color=c)
    _make_wav(tmp_path / "voice.wav", duration_s=1.0)

    code, out = _run_cli(
        capsys,
        ["av-sync", "--clip", "frames", "--audio", "voice.wav", "--fps", "24"],
    )
    assert out["command"] == "av-sync" and out["frame_count"] == 24
    assert code in (0, 1)

    code, err = _run_cli(capsys, ["av-sync", "--clip", "does_not_exist"])
    assert code == 1 and err["passed"] is False and err["errors"]


def test_cli_profile_and_missing_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    runs_dir = tmp_path / "runs"
    dummy_out = runs_dir / "s01" / "post" / "s01_post.mp4"
    dummy_out.parent.mkdir(parents=True, exist_ok=True)
    dummy_out.write_bytes(b"dummy-clip-bytes")
    rec = build_receipt(
        shot_id="s01",
        stage="post",
        input_hash=hash_bytes(b"in"),
        output_paths=[dummy_out],
        stochastic=False,
        passed=True,
        cost_usd=0.0,
    )
    write_receipt(runs_dir / "s01" / "post" / "post.receipt.json", rec)

    code, out = _run_cli(
        capsys,
        ["profile", "--run-dir", "runs", "--output-dir", "prof_out", "--top-n", "3"],
    )
    assert code == 0 and out["command"] == "profile" and out["passed"] is True
    assert out["receipt_count"] == 1
    assert all(WORKSPACE_PREFIX not in p for p in out["reports"].values())
    assert (tmp_path / "prof_out" / "profile.json").is_file()
    assert (tmp_path / "prof_out" / "profile.md").is_file()

    code, err = _run_cli(capsys, ["profile", "--run-dir", "no_such_dir"])
    assert code == 1 and err["passed"] is False and err["errors"]


def test_cli_hygiene_clean_and_markdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    clean_dir = tmp_path / "clean_pkg"
    clean_dir.mkdir()
    (clean_dir / "mod.py").write_text('"""Clean module."""\nVALUE = 1\n', encoding="utf-8")

    code, out = _run_cli(
        capsys,
        ["hygiene", "--root", "clean_pkg", "--markdown", "reports/hygiene.md"],
    )
    assert code == 0 and out["command"] == "hygiene" and out["passed"] is True
    assert out["findings"] == []
    assert WORKSPACE_PREFIX not in out["root"]
    assert WORKSPACE_PREFIX not in out["markdown_path"]
    assert (tmp_path / "reports" / "hygiene.md").is_file()

    code, err = _run_cli(capsys, ["hygiene", "--root", "missing_dir"])
    assert code == 1 and err["passed"] is False and err["errors"]


def test_cli_prompt_compile_and_bad_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    hero = _make_png(tmp_path / "hero.png")
    _write_json(tmp_path / "runway_s01.json", _runway_1080p_contract(hero, shot_id="runway_s01"))

    code, out = _run_cli(
        capsys,
        ["prompt-compile", "--contract", "runway_s01.json", "--provider", "grok_imagine"],
    )
    assert code == 0 and out["command"] == "prompt-compile" and out["passed"] is True
    assert out["provider"] == "grok_imagine" and out["lint"]["passed"] is True

    bad = _write_json(tmp_path / "bad_contract.json", ["bad"])
    code, err = _run_cli(capsys, ["prompt-compile", "--contract", str(bad)])
    assert code == 1 and err["passed"] is False and err["errors"]


def test_cli_sequence_run_execute_puppet_sequence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    fx = tmp_path / "fx"
    shutil.copytree(FIXTURES, fx)
    _write_json(
        fx / "sequence_puppet.json",
        {
            "sequence_id": "syn_puppet_seq",
            "fps": 24,
            "resolution": {"width": 1920, "height": 1080},
            "shots": [
                {"shot_id": "syn_shot_01_dialogue", "contract_path": "shot_01_dialogue.json"},
                {"shot_id": "syn_shot_03_hold", "contract_path": "shot_03_hold.json"},
            ],
        },
    )
    code, out = _run_cli(
        capsys, ["sequence-run", "--sequence", "fx/sequence_puppet.json", "--run-dir", "run_exec", "--execute"]
    )
    assert code == 0, out
    assert out["command"] == "sequence-run"
    assert out["dry_run"] is False
    assert out["passed"] is True and out["finished"] is True
    assert out["cost_usd"] == 0.0
    assert set(out["statuses"].values()) == {"completed"}
    assert (tmp_path / "run_exec" / "dailies" / "dailies_reel.mp4").is_file()
    assert (tmp_path / "run_exec" / "syn_shot_01_dialogue" / "post" / "syn_shot_01_dialogue_post.mp4").is_file()
    assert WORKSPACE_PREFIX not in json.dumps(out)


def test_cli_sequence_run_execute_refuses_paid_or_api_live(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    fx = tmp_path / "fx"
    shutil.copytree(FIXTURES, fx)
    doc = json.loads((fx / "shot_01_dialogue.json").read_text(encoding="utf-8"))
    doc["budget"] = {**(doc.get("budget") or {}), "allow_paid": True}
    _write_json(fx / "shot_paid.json", doc)
    _write_json(
        fx / "sequence_paid.json",
        {
            "sequence_id": "syn_paid_seq",
            "fps": 24,
            "resolution": {"width": 1920, "height": 1080},
            "shots": [{"shot_id": doc["shot_id"], "contract_path": "shot_paid.json"}],
        },
    )
    code, out = _run_cli(
        capsys, ["sequence-run", "--sequence", "fx/sequence_paid.json", "--run-dir", "run_paid", "--execute"]
    )
    assert code == 1 and out["passed"] is False
    assert out["dry_run"] is False


def test_cli_prompt_compile_runway_contract_uses_runway(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    hero = _make_png(tmp_path / "hero.png")
    _write_json(tmp_path / "runway_s01.json", _runway_1080p_contract(hero, shot_id="runway_s01"))
    code, out = _run_cli(capsys, ["prompt-compile", "--contract", "runway_s01.json"])
    assert code == 0 and out["command"] == "prompt-compile" and out["passed"] is True
    assert out["provider"] == "runway" and out["lint"]["passed"] is True
