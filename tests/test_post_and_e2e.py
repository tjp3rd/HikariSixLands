"""PostRecipe CLI + full end-to-end tests on the 100% synthetic, non-canon 3-shot pack.

Drives the stateless JSON CLI exactly as a user or bot would:
doctor -> validate -> run (x3, twice for the DAG cache) -> fallback -> assemble
-> mark-keeper -> gc. All media is procedural geometry; no lore content.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import pytest

from animepipe.cache.dag_cache import validate_receipt

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "synthetic_3shot"
SHOTS = ["shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json"]
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def cli(*args: str, cwd: Path = ROOT) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "animepipe.cli", "--json", *args],
        cwd=str(cwd), capture_output=True, text=True, timeout=600,
    )
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(f"CLI did not emit JSON: rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}") from exc
    return proc.returncode, doc


def ffprobe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, check=True, text=True,
    ).stdout
    return json.loads(out)


def streams(path: Path, kind: str) -> list[dict]:
    return [s for s in ffprobe(path)["streams"] if s.get("codec_type") == kind]


def run_three(runs_dir: Path) -> list[dict]:
    results = []
    for name in SHOTS:
        rc, doc = cli("run", "--contract", str(FIX / name), "--runs-dir", str(runs_dir))
        assert rc == 0, doc
        assert doc["passed"] is True, doc
        results.append(doc)
    return results


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


# --------------------------------------------------------------------------- #
# Fixture sanity (synthetic, schema-shaped inputs)
# --------------------------------------------------------------------------- #
def test_fixture_media_is_valid_and_synthetic():
    with wave.open(str(FIX / "audio" / "shot1_dialogue.wav")) as wf:
        assert wf.getframerate() == 48000
        assert wf.getnchannels() == 1
    raw = FIX / "manual_handoff" / "shot2_bridge_raw.mp4"
    v = streams(raw, "video")[0]
    assert (v["width"], v["height"]) == (1280, 720)
    assert streams(raw, "audio"), "manual_handoff clip must carry audio so strip_ai_audio is exercised"
    assert float(ffprobe(raw)["format"]["duration"]) == pytest.approx(1.5, abs=0.05)
    for png in ["bg_dark_ruins.png", "char_angle_front.png", "char_expr_neutral.png",
                "char_prop_blade.png", "hero_slash_start.png", "hero_slash_end.png"]:
        assert (FIX / "asset_pack" / png).is_file()
    c1 = json.loads((FIX / "shot_01_dialogue.json").read_text())
    assert c1["audio"]["license_ref"] == "synthetic_test"


# --------------------------------------------------------------------------- #
# a. doctor
# --------------------------------------------------------------------------- #
def test_a_doctor_passes():
    rc, doc = cli("doctor")
    assert rc == 0
    assert doc["passed"] is True
    names = {c["name"]: c["status"] for c in doc["checks"]}
    for required in ("python", "jsonschema", "numpy", "PIL", "ffmpeg", "ffprobe", "libx264"):
        assert names[required] == "pass"


def test_python_dash_m_animepipe_matches_cli():
    proc = subprocess.run([sys.executable, "-B", "-m", "animepipe", "doctor"], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["passed"] is True


# --------------------------------------------------------------------------- #
# b. validate
# --------------------------------------------------------------------------- #
def test_b_validate_beat_sheet_and_contracts_with_files():
    rc, doc = cli("validate", "--beat-sheet", str(FIX / "beat_sheet.json"), "--contracts",
                  *[str(FIX / s) for s in SHOTS], "--check-files")
    assert rc == 0, doc
    assert doc["passed"] is True
    assert doc["beat_sheet"]["passed"] is True
    assert [c["passed"] for c in doc["contracts"]] == [True, True, True]
    assert all(c["errors"] == [] for c in doc["contracts"])


def test_b_validate_single_contract_and_axis_violation(tmp_path: Path):
    rc, doc = cli("validate", "--contract", str(FIX / "shot_02_bridge.json"))
    assert rc == 0 and doc["passed"] is True

    pack = tmp_path / "fx"
    shutil.copytree(FIX, pack)
    s3 = json.loads((pack / "shot_03_hold.json").read_text())
    s3["screen_direction"] = "R_to_L"  # flips axis right after L_to_R with a plain cut
    (pack / "shot_03_hold.json").write_text(json.dumps(s3))
    s2 = json.loads((pack / "shot_02_bridge.json").read_text())
    s2["screen_direction"] = "L_to_R"
    (pack / "shot_02_bridge.json").write_text(json.dumps(s2))
    rc, doc = cli("validate", "--beat-sheet", str(pack / "beat_sheet.json"), "--contracts",
                  *[str(pack / s) for s in SHOTS])
    assert rc == 1
    assert doc["passed"] is False
    assert any("axis_180" in e for e in doc["beat_sheet"]["errors"])


def test_b_validate_rejects_paid_api_live_by_default(tmp_path: Path):
    c = json.loads((FIX / "shot_02_bridge.json").read_text())
    c["blueprint"]["execution_mode"] = "api_live"
    p = tmp_path / "paid.json"
    p.write_text(json.dumps(c))
    rc, doc = cli("validate", "--contract", str(p))
    assert rc == 1 and doc["passed"] is False
    assert any("budget_gate" in e for e in doc["contract"]["errors"])


# --------------------------------------------------------------------------- #
# c. run + receipts + DAG cache
# --------------------------------------------------------------------------- #
def test_c_run_three_shots_receipts_and_cache(workspace: Path):
    runs = workspace / "runs"
    first = run_three(runs)
    expected_stage = ["puppet_2d", "skinning", "puppet_2d"]
    for doc, stage in zip(first, expected_stage):
        assert doc["cache_hit"] is False
        stages = {r["stage"]: r for r in doc["receipts"]}
        assert set(stages) == {stage, "post"}
        for r in stages.values():
            stored = runs / "receipts" / doc["shot_id"] / f"{r['stage']}.receipt.json"
            on_disk = json.loads(stored.read_text())
            validate_receipt(on_disk)
            assert on_disk["passed"] is True
            assert SHA256.match(on_disk["input_hash"])
            assert r["cost_usd"] == 0.0
        assert stages[stage]["stochastic"] is (stage == "skinning")
        assert stages["post"]["stochastic"] is False
        final = Path(doc["final_output"])
        v = streams(final, "video")[0]
        assert (v["width"], v["height"]) == (1920, 1080)
        assert json.loads((runs / doc["shot_id"] / "run_status.json").read_text())["status"] == "closed"

    # Shot 1 keeps its licensed dialogue audio; shot 2 had AI audio stripped.
    assert streams(Path(first[0]["final_output"]), "audio")
    assert not streams(Path(first[1]["final_output"]), "audio")
    audit = json.loads((runs / "syn_shot_02_bridge" / "post" / "syn_shot_02_bridge_post_audit.json").read_text())
    assert "a_decode_strip_ai_audio" in audit["stages"]
    assert audit["audit"]["hit_stop"]["hold_frames"] == 2
    assert "impact_flash" in audit["audit"]

    second = run_three(runs)
    for doc in second:
        assert doc["cache_hit"] is True, doc["cache"]
        assert all(doc["cache"].values())
    for a, b in zip(first, second):
        assert Path(a["final_output"]).read_bytes() == Path(b["final_output"]).read_bytes()


def test_c_run_rejects_invalid_contract(workspace: Path, tmp_path: Path):
    c = json.loads((FIX / "shot_01_dialogue.json").read_text())
    c["audio"]["license_ref"] = ""
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(c))
    rc, doc = cli("run", "--contract", str(p), "--runs-dir", str(workspace / "runs"))
    assert rc == 1 and doc["passed"] is False
    assert any("license_ref" in e for e in doc["errors"])


# --------------------------------------------------------------------------- #
# d. fallback ladder
# --------------------------------------------------------------------------- #
def _missing_manual_fixture(tmp_path: Path) -> Path:
    pack = tmp_path / "fx"
    shutil.copytree(FIX, pack)
    c = json.loads((pack / "shot_02_bridge.json").read_text())
    c["blueprint"]["manual_clip_path"] = None
    (pack / "shot_02_bridge.json").write_text(json.dumps(c))
    return pack


def test_d_missing_manual_clip_blocks_without_flag(workspace: Path, tmp_path: Path):
    pack = _missing_manual_fixture(tmp_path)
    rc, doc = cli("run", "--contract", str(pack / "shot_02_bridge.json"), "--runs-dir", str(workspace / "runs"))
    assert rc == 1
    assert doc["passed"] is False
    assert doc["status"] == "awaiting_manual_handoff"
    assert doc["fallback_ladder"] == []
    assert (workspace / "runs" / "syn_shot_02_bridge" / "skinning" / "handoff_spec.json").is_file()


def test_d_fallback_on_missing_manual_logs_audit(workspace: Path, tmp_path: Path):
    pack = _missing_manual_fixture(tmp_path)
    runs = workspace / "runs"
    rc, doc = cli("run", "--contract", str(pack / "shot_02_bridge.json"), "--runs-dir", str(runs),
                  "--fallback-on-missing-manual")
    assert rc == 0, doc
    assert doc["passed"] is True
    assert doc["effective_route"] == "PuppetRoute"
    audit = doc["fallback_audit"]
    assert set(audit) == {"rung", "action", "reason", "trigger_hash"}
    assert audit["rung"] == 3
    assert "manual_handoff clip missing" in audit["reason"]
    assert SHA256.match(audit["trigger_hash"])
    puppet = json.loads((runs / "receipts" / "syn_shot_02_bridge" / "puppet_2d.receipt.json").read_text())
    validate_receipt(puppet)
    assert puppet["fallback_audit"] == audit
    v = streams(Path(doc["final_output"]), "video")[0]
    assert (v["width"], v["height"]) == (1920, 1080)

    rc, again = cli("run", "--contract", str(pack / "shot_02_bridge.json"), "--runs-dir", str(runs),
                    "--fallback-on-missing-manual")
    assert rc == 0 and again["cache_hit"] is True
    assert again["fallback_audit"] == audit


# --------------------------------------------------------------------------- #
# e. assemble
# --------------------------------------------------------------------------- #
def test_e_assemble_three_shot_dailies_reel(workspace: Path):
    runs = workspace / "runs"
    docs = run_three(runs)
    out = workspace / "dailies"
    rc, doc = cli("assemble", "--shots", *[d["final_output"] for d in docs], "--output-dir", str(out))
    assert rc == 0, doc
    assert doc["passed"] is True
    reel = out / "dailies_reel.mp4"
    assert reel.is_file() and (out / "sequence.json").is_file()
    v = streams(reel, "video")[0]
    assert (v["width"], v["height"]) == (1920, 1080)
    assert float(ffprobe(reel)["format"]["duration"]) > 0
    seq = json.loads((out / "sequence.json").read_text())
    assert len(seq["sequence"]) == 3
    validate_receipt(json.loads((out / "dailies.receipt.json").read_text()))


# --------------------------------------------------------------------------- #
# f. mark-keeper
# --------------------------------------------------------------------------- #
def test_f_mark_keeper_pins_shot2_and_emits_handoff(workspace: Path):
    runs = workspace / "runs"
    docs = run_three(runs)
    quote = "yes this one is perfect"
    keepers = workspace / "keepers"
    rc, doc = cli("mark-keeper", "--shot-id", "syn_shot_02_bridge", "--artifact", docs[1]["final_output"],
                  "--quote", quote, "--keepers-dir", str(keepers))
    assert rc == 0 and doc["passed"] is True
    handoff = json.loads((keepers / "syn_shot_02_bridge_keeper_handoff.json").read_text())
    assert handoff["leo_quote"] == quote
    assert handoff["target_gate"] == "Lore Protection Agent -> Lore Verifier"
    assert handoff["shot_id"] == "syn_shot_02_bridge"
    assert SHA256.match(handoff["sha256"])
    assert Path(handoff["output_path"]).is_file()
    assert Path(handoff["output_path"]).parent == keepers


def test_f_mark_keeper_requires_quote(workspace: Path):
    runs = workspace / "runs"
    docs = run_three(runs)
    rc, doc = cli("mark-keeper", "--shot-id", "syn_shot_02_bridge", "--artifact", docs[1]["final_output"],
                  "--quote", "   ", "--keepers-dir", str(workspace / "keepers"))
    assert rc == 1 and doc["passed"] is False


# --------------------------------------------------------------------------- #
# g. gc
# --------------------------------------------------------------------------- #
def test_g_gc_dry_run_default_then_apply(workspace: Path):
    runs = workspace / "runs"
    docs = run_three(runs)
    keepers = workspace / "keepers"
    rc, _ = cli("mark-keeper", "--shot-id", "syn_shot_02_bridge", "--artifact", docs[1]["final_output"],
                "--quote", "use this", "--keepers-dir", str(keepers))
    assert rc == 0
    quarantine = workspace / "quarantine"
    quarantine.mkdir()
    (quarantine / "reproducer.txt").write_text("pinned\n")
    inter = runs / "syn_shot_01_dialogue" / "intermediates"
    inter.mkdir()
    (inter / "scratch.bin").write_bytes(b"x" * 128)
    frames = runs / "syn_shot_03_hold" / "frames"
    frames.mkdir()
    (frames / "f_000000.png").write_bytes(b"y" * 64)
    # An open run's intermediates must survive.
    open_inter = runs / "open_run" / "intermediates"
    open_inter.mkdir(parents=True)
    (open_inter / "keep.bin").write_bytes(b"z")
    (runs / "open_run" / "run_status.json").write_text(json.dumps({"status": "open"}))

    rc, dry = cli("gc", "--workspace", str(workspace))
    assert rc == 0
    assert dry["dry_run"] is True
    assert sorted(Path(p).name for p in dry["would_delete"]) == ["frames", "intermediates"]
    assert inter.is_dir() and frames.is_dir()

    rc, applied = cli("gc", "--workspace", str(workspace), "--apply")
    assert rc == 0
    assert applied["dry_run"] is False
    assert len(applied["deleted"]) == 2
    assert not inter.exists() and not frames.exists()
    assert open_inter.is_dir()
    assert (quarantine / "reproducer.txt").is_file()
    assert (keepers / "syn_shot_02_bridge_keeper_handoff.json").is_file()
    assert len(list(keepers.glob("syn_shot_02_bridge_*"))) == 2
    for d in docs:
        assert Path(d["final_output"]).is_file()


# --------------------------------------------------------------------------- #
# prompt-batch
# --------------------------------------------------------------------------- #
def test_prompt_batch_compiles_manual_handoff_spec(tmp_path: Path):
    out = tmp_path / "handoff"
    rc, doc = cli("prompt-batch", "--contract", str(FIX / "shot_02_bridge.json"), "--output-dir", str(out))
    assert rc == 0 and doc["passed"] is True
    spec = json.loads((out / "handoff_spec.json").read_text())
    assert spec["execution_mode"] == "manual_handoff"
    assert spec["control_mode"] == "pinned_keyframes"
    assert spec["cost_usd"] == 0.0
    assert [i["slot"] for i in spec["images"]] == [f"<IMAGE_{i}>" for i in range(len(spec["images"]))]
    assert spec["image"] == "<IMAGE_0>" and spec["last_frame"] == "<IMAGE_1>"
    rc, again = cli("prompt-batch", "--contract", str(FIX / "shot_02_bridge.json"), "--output-dir", str(tmp_path / "h2"))
    assert (tmp_path / "h2" / "handoff_spec.json").read_text() == (out / "handoff_spec.json").read_text()

    rc, bad = cli("prompt-batch", "--contract", str(FIX / "shot_01_dialogue.json"), "--output-dir", str(tmp_path / "h3"))
    assert rc == 1 and bad["passed"] is False


# --------------------------------------------------------------------------- #
# Review fixes: portable receipts/cache and failed run status
# --------------------------------------------------------------------------- #
def _stored_receipts(runs: Path) -> dict[str, dict]:
    return {
        str(p.relative_to(runs)): json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((runs / "receipts").rglob("*.receipt.json"))
    }


def test_receipts_store_runs_relative_output_paths(workspace: Path):
    runs = workspace / "runs"
    run_three(runs)
    stored = _stored_receipts(runs)
    assert len(stored) == 6
    for name, receipt in stored.items():
        for out in receipt["output_paths"]:
            assert not Path(out).is_absolute(), (name, out)
            assert (runs / out).is_file(), (name, out)


def test_cache_and_receipts_portable_across_workspace_copies(tmp_path: Path):
    # Two identical copies of the whole project inputs at different absolute locations.
    hashes = []
    for label in ("loc_a", "loc_b"):
        proj = tmp_path / label / "project"
        shutil.copytree(FIX, proj / "fixtures")
        runs = proj / "runs"
        for name in SHOTS:
            rc, doc = cli("run", "--contract", str(proj / "fixtures" / name), "--runs-dir", str(runs))
            assert rc == 0, doc
            assert doc["cache_hit"] is False
        hashes.append({k: v["input_hash"] for k, v in _stored_receipts(runs).items()})
        for receipt in _stored_receipts(runs).values():
            assert all(not Path(p).is_absolute() for p in receipt["output_paths"])
    assert hashes[0] == hashes[1], "input hashes must not depend on the absolute workspace location"

    # Move copy A wholesale to a third location: the second pass must hit the DAG cache.
    moved = tmp_path / "loc_c" / "project"
    shutil.move(str(tmp_path / "loc_a" / "project"), str(moved))
    for name in SHOTS:
        rc, doc = cli("run", "--contract", str(moved / "fixtures" / name), "--runs-dir", str(moved / "runs"))
        assert rc == 0, doc
        assert doc["cache_hit"] is True, (name, doc["cache"])
        assert Path(doc["final_output"]).is_file()
        assert Path(doc["final_output"]).is_relative_to(moved)


def test_run_marks_status_failed_on_post_recipe_error(workspace: Path, monkeypatch, capsys):
    from animepipe import cli as cli_mod
    from animepipe.post.processor import PostRecipeError

    runs = workspace / "runs"

    def boom(*_a, **_k):
        raise PostRecipeError("synthetic post failure")

    monkeypatch.setattr(cli_mod, "apply_post_recipe", boom)
    code = cli_mod.main(["run", "--contract", str(FIX / "shot_01_dialogue.json"), "--runs-dir", str(runs)])
    doc = json.loads(capsys.readouterr().out)
    assert code == 1
    assert doc["passed"] is False and doc["status"] == "failed"
    assert doc["errors"] == ["PostRecipeError: synthetic post failure"]
    status = json.loads((runs / "syn_shot_01_dialogue" / "run_status.json").read_text(encoding="utf-8"))
    assert status["status"] == "failed"
    assert status["errors"] == ["PostRecipeError: synthetic post failure"]


def test_run_post_recipe_error_live_cli_marks_failed(workspace: Path, tmp_path: Path):
    # Real PostRecipeError: the manual_handoff clip passes the gate's file checks but is not a video.
    pack = tmp_path / "fx"
    shutil.copytree(FIX, pack)
    (pack / "manual_handoff" / "shot2_bridge_raw.mp4").write_bytes(b"not a video")
    runs = workspace / "runs"
    rc, doc = cli("run", "--contract", str(pack / "shot_02_bridge.json"), "--runs-dir", str(runs))
    assert rc == 1, doc
    assert doc["passed"] is False
    status = json.loads((runs / "syn_shot_02_bridge" / "run_status.json").read_text(encoding="utf-8"))
    assert status["status"] == "failed", (status, doc)


def test_gc_reports_receipts_store_not_as_open_run(workspace: Path):
    runs = workspace / "runs"
    run_three(runs)
    rc, doc = cli("gc", "--workspace", str(workspace))
    assert rc == 0
    assert doc["receipts_store"] == str(runs / "receipts")
    assert str(runs / "receipts") not in doc["skipped_open_runs"]
    rc, applied = cli("gc", "--workspace", str(workspace), "--apply")
    assert rc == 0
    assert len(list((runs / "receipts").rglob("*.receipt.json"))) == 6
