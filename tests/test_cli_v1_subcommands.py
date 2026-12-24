"""End-to-end tests for the v1 CLI subcommands: qa, ingest-clip, scaffold, plan, report, rpc.

Also locks the integration fixes: kling provider/control_mode support in the
ShotContract schema and ValidationGate, copied-run dailies resolution in the batch
planner, BatchPlan.to_dict() summaries over JSON-RPC, and deterministic duplicate
receipt handling in run reports. Offline, $0, deterministic.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.adapter.batch_planner import plan_sequence
from animepipe.adapter.json_rpc import handle_rpc_request
from animepipe.contract import ValidationGate
from animepipe.ops.run_report import build_run_report, render_run_report_md

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "synthetic_3shot"
SMOKE = ROOT / "runs" / "v0_smoke_clean"
SHOTS = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
WORKSPACE_PREFIX = "/work" "space/"


def cli(*args: str, cwd: Path = ROOT, stdin: str | None = None) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "animepipe.cli", "--json", *args],
        cwd=str(cwd), capture_output=True, text=True, timeout=600, input=stdin,
    )
    assert proc.stdout.strip(), proc.stderr
    return proc.returncode, json.loads(proc.stdout)


@pytest.fixture
def fixtures_copy(tmp_path: Path) -> Path:
    dest = tmp_path / "fixtures"
    shutil.copytree(FIX, dest)
    return dest


@pytest.fixture
def smoke_copy(tmp_path: Path) -> Path:
    dest = tmp_path / "run"
    shutil.copytree(SMOKE, dest)
    return dest


def _contracts(fixtures: Path) -> list[str]:
    return [str(fixtures / name) for name in SHOTS]


# --------------------------------------------------------------------------- qa
def test_qa_clip_passes(smoke_copy: Path) -> None:
    code, out = cli("qa", "--clip", str(smoke_copy / "dailies" / "dailies_reel.mp4"))
    assert code == 0 and out["command"] == "qa" and out["passed"] is True
    assert out["clip"]["width"] == 1920 and out["clip"]["height"] == 1080
    assert "audio" not in out and "continuity" not in out


def test_qa_audio_with_clip_reports_drift(fixtures_copy: Path, smoke_copy: Path) -> None:
    code, out = cli(
        "qa", "--audio", str(fixtures_copy / "audio" / "shot1_dialogue.wav"),
        "--clip", str(smoke_copy / "runs" / "syn_shot_01_dialogue" / "post" / "syn_shot_01_dialogue_post.mp4"),
    )
    assert out["command"] == "qa"
    assert out["audio"]["sample_rate_hz"] == 48000
    assert out["audio"]["av_duration_drift_s"] is not None
    assert not out["audio"]["audio_path"].startswith("/")
    assert code == (0 if out["passed"] else 1)


def test_qa_sequence_continuity_with_beat_sheet(fixtures_copy: Path) -> None:
    code, out = cli("qa", "--sequence", *_contracts(fixtures_copy), "--beat-sheet", str(fixtures_copy / "beat_sheet.json"))
    assert code == 0 and out["passed"] is True
    assert out["continuity"]["shots_checked"] == 3


def test_qa_requires_an_input_and_valid_frame_pairs(fixtures_copy: Path) -> None:
    code, out = cli("qa")
    assert code == 1 and out["passed"] is False
    code, out = cli("qa", "--frame-pairs", "a.png", "b.png")
    assert code == 1 and out["passed"] is False
    code, out = cli("qa", "--sequence", *_contracts(fixtures_copy), "--frame-pairs", "a.png")
    assert code == 1 and out["passed"] is False


def test_qa_missing_clip_fails_as_json(tmp_path: Path) -> None:
    code, out = cli("qa", "--clip", str(tmp_path / "missing.mp4"))
    assert code == 1 and out["passed"] is False and out["errors"]


# ------------------------------------------------------------------ ingest-clip
def test_ingest_clip_copies_clip_and_writes_portable_receipt(fixtures_copy: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "ingest_run"
    code, out = cli(
        "ingest-clip", "--contract", str(fixtures_copy / "shot_02_bridge.json"),
        "--clip", str(fixtures_copy / "manual_handoff" / "shot2_bridge_raw.mp4"), "--run-dir", str(run_dir),
    )
    assert code == 0 and out["passed"] is True and out["command"] == "ingest-clip"
    assert out["ingested_clip_path"] == "ingest/syn_shot_02_bridge_ingested.mp4"
    assert (run_dir / out["ingested_clip_path"]).is_file()
    receipt = json.loads((run_dir / "ingest_receipt.json").read_text(encoding="utf-8"))
    assert receipt["clip_sha256"] == out["clip_sha256"]
    assert WORKSPACE_PREFIX not in json.dumps(out)


def test_ingest_clip_missing_clip_is_awaiting(fixtures_copy: Path, tmp_path: Path) -> None:
    code, out = cli(
        "ingest-clip", "--contract", str(fixtures_copy / "shot_02_bridge.json"),
        "--clip", str(tmp_path / "nope.mp4"), "--run-dir", str(tmp_path / "r"),
    )
    assert code == 1 and out["passed"] is False and out["status"] == "awaiting_manual_handoff"


def test_ingest_clip_rejects_invalid_contract(fixtures_copy: Path, tmp_path: Path) -> None:
    bad = fixtures_copy / "bad.json"
    bad.write_text(json.dumps({"shot_id": "x"}), encoding="utf-8")
    code, out = cli("ingest-clip", "--contract", str(bad), "--clip", "c.mp4", "--run-dir", str(tmp_path / "r"))
    assert code == 1 and out["validation"]["passed"] is False


# --------------------------------------------------------------------- scaffold
@pytest.mark.parametrize("route", ["PuppetRoute", "BlueprintRoute"])
def test_scaffold_writes_valid_starter_files(route: str, tmp_path: Path) -> None:
    out_dir = tmp_path / "shot"
    code, out = cli("scaffold", "--shot-id", "demo_01", "--route", route, "--output-dir", str(out_dir),
                    "--performance-recipe", "wonder")
    assert code == 0 and out["passed"] is True
    assert out["files"] == {
        "asset_pack": "asset_pack.json", "beat_sheet": "beat_sheet.json", "shot_contract": "shot_contract.json",
    }
    assert out["asset_pack_sheet"] == "asset_pack/sheet.json"
    assert (out_dir / "asset_pack" / "sheet.json").is_file()
    contract = json.loads((out_dir / "shot_contract.json").read_text(encoding="utf-8"))
    assert contract["route"] == route
    beats = json.loads((out_dir / "beat_sheet.json").read_text(encoding="utf-8"))["beats"]
    assert beats[0]["performance_recipe"] == "wonder"
    first = {p.relative_to(out_dir): p.read_bytes() for p in out_dir.rglob("*") if p.is_file()}
    code2, _ = cli("scaffold", "--shot-id", "demo_01", "--route", route, "--output-dir", str(out_dir),
                   "--performance-recipe", "wonder")
    assert code2 == 0
    assert {p.relative_to(out_dir): p.read_bytes() for p in out_dir.rglob("*") if p.is_file()} == first


def test_scaffold_rejects_unknown_recipe_and_route(tmp_path: Path) -> None:
    code, out = cli("scaffold", "--shot-id", "demo_01", "--route", "PuppetRoute", "--output-dir", str(tmp_path / "a"),
                    "--performance-recipe", "not_a_recipe")
    assert code == 1 and out["passed"] is False
    code, out = cli("scaffold", "--shot-id", "demo_01", "--route", "Nope", "--output-dir", str(tmp_path / "b"))
    assert code == 1 and out["passed"] is False


# ------------------------------------------------------------------------- plan
def test_plan_reports_dry_run_cache_hits(fixtures_copy: Path, smoke_copy: Path) -> None:
    code, out = cli("plan", "--contracts", *_contracts(fixtures_copy), "--run-dir", str(smoke_copy))
    assert code == 0 and out["command"] == "plan" and out["passed"] is True
    assert out["dry_run"] is True and out["valid"] is True and out["shot_count"] == 3
    assert out["assemble"]["cache"] == "hit"
    assert out["cache_summary"] == {"hits": 9, "misses": 0}


def test_plan_fresh_run_dir_all_misses_still_valid(fixtures_copy: Path, tmp_path: Path) -> None:
    code, out = cli("plan", "--contracts", *_contracts(fixtures_copy), "--run-dir", str(tmp_path / "fresh"))
    assert code == 0 and out["valid"] is True and out["cache_summary"]["hits"] == 0


def test_plan_invalid_contract_fails(fixtures_copy: Path, tmp_path: Path) -> None:
    bad = fixtures_copy / "shot_01_dialogue.json"
    doc = json.loads(bad.read_text(encoding="utf-8"))
    doc["duration_s"] = -1
    bad.write_text(json.dumps(doc), encoding="utf-8")
    code, out = cli("plan", "--contracts", str(bad), "--run-dir", str(tmp_path))
    assert code == 1 and out["passed"] is False and out["valid"] is False


# ----------------------------------------------------------------------- report
def test_report_json_and_markdown_are_portable(smoke_copy: Path, tmp_path: Path) -> None:
    md = tmp_path / "report.md"
    code, out = cli("report", "--run-dir", str(smoke_copy), "--markdown", str(md))
    assert code == 0 and out["command"] == "report" and out["passed"] is True
    assert out["total_stages"] >= 6
    assert md.is_file() and md.read_text(encoding="utf-8").startswith("#")
    assert not out["markdown_path"].startswith("/")
    text = json.dumps(out) + md.read_text(encoding="utf-8")
    assert WORKSPACE_PREFIX not in text and str(smoke_copy) not in text


def test_report_missing_run_dir_fails(tmp_path: Path) -> None:
    code, out = cli("report", "--run-dir", str(tmp_path / "missing"))
    assert code == 1 and out["passed"] is False


# -------------------------------------------------------------------------- rpc
def test_rpc_request_string_file_and_stdin(tmp_path: Path) -> None:
    req = json.dumps({"jsonrpc": "2.0", "method": "list_recipes", "id": 7})
    code, out = cli("rpc", "--request", req)
    assert code == 0 and out["id"] == 7 and out["result"]["count"] == len(out["result"]["recipes"])
    f = tmp_path / "req.json"
    f.write_text(req, encoding="utf-8")
    assert cli("rpc", "--file", str(f)) == (0, out)
    assert cli("rpc", stdin=req) == (0, out)


def test_rpc_plan_batch_includes_summary_fields(fixtures_copy: Path, smoke_copy: Path) -> None:
    req = json.dumps({"jsonrpc": "2.0", "method": "plan_batch", "id": "p",
                      "params": {"contract_paths": _contracts(fixtures_copy), "run_dir": str(smoke_copy)}})
    code, out = cli("rpc", stdin=req)
    assert code == 0
    for key in ("dry_run", "valid", "shot_count", "cache_summary"):
        assert key in out["result"]
    assert out["result"]["cache_summary"] == {"hits": 9, "misses": 0}


def test_rpc_errors_exit_1_and_parse_error() -> None:
    code, out = cli("rpc", "--request", json.dumps({"jsonrpc": "2.0", "method": "nope", "id": 1}))
    assert code == 1 and out["error"]["code"] == -32601
    code, out = cli("rpc", "--request", "{not json")
    assert code == 1 and out["error"]["code"] == -32700
    code, out = cli("rpc", "--request", json.dumps([{"jsonrpc": "2.0", "method": "doctor", "id": 1}]))
    assert code == 1 and out["error"]["code"] == -32600


def test_rpc_notification_returns_empty_object() -> None:
    code, out = cli("rpc", "--request", json.dumps({"jsonrpc": "2.0", "method": "doctor"}))
    assert code == 0 and out == {}


# ------------------------------------------- edge case 1: kling provider support
def _kling_contract(fixtures: Path, mode: str = "ref_image") -> dict:
    doc = json.loads((fixtures / "shot_02_bridge.json").read_text(encoding="utf-8"))
    doc["blueprint"]["provider"] = "kling"
    doc["blueprint"]["control_mode"] = mode
    return doc


@pytest.mark.parametrize("mode", ["ref_image", "start_end_frame", "video_to_video", "motion_control"])
def test_kling_contract_passes_validation(mode: str, fixtures_copy: Path) -> None:
    doc = _kling_contract(fixtures_copy, mode)
    doc["blueprint"].update(hero_frame="asset_pack/hero_slash_start.png", hero_frames=["asset_pack/hero_slash_end.png"],
                            motion_video="manual_handoff/shot2_bridge_raw.mp4")
    res = ValidationGate().validate_shot_contract(doc).to_dict()
    assert res["passed"] is True, res["errors"]


@pytest.mark.parametrize(
    ("provider", "mode"),
    [("kling", "image_to_video"), ("kling", "pinned_keyframes"),
     ("grok_imagine", "ref_image"), ("grok_imagine", "motion_control")],
)
def test_provider_control_mode_mismatch_is_rejected(provider: str, mode: str, fixtures_copy: Path) -> None:
    doc = _kling_contract(fixtures_copy, mode)
    doc["blueprint"]["provider"] = provider
    assert ValidationGate().validate_shot_contract(doc).to_dict()["passed"] is False


def test_kling_api_live_still_blocked_by_zero_dollar_gate(fixtures_copy: Path) -> None:
    doc = _kling_contract(fixtures_copy)
    doc["blueprint"]["execution_mode"] = "api_live"
    res = ValidationGate().validate_shot_contract(doc).to_dict()
    assert res["passed"] is False and any("budget_gate" in e for e in res["errors"])


def test_grok_resolution_guard_unchanged(fixtures_copy: Path) -> None:
    doc = json.loads((fixtures_copy / "shot_02_bridge.json").read_text(encoding="utf-8"))
    doc["post"]["upscale"] = "none"
    res = ValidationGate().validate_shot_contract(doc).to_dict()
    assert res["passed"] is False and any("resolution_guard" in e for e in res["errors"])
    doc = json.loads((fixtures_copy / "shot_02_bridge.json").read_text(encoding="utf-8"))
    doc["blueprint"]["provider"] = "unknown_provider"
    assert ValidationGate().validate_shot_contract(doc).to_dict()["passed"] is False


def test_kling_check_files_resolves_relative_to_contract_dir(fixtures_copy: Path, tmp_path: Path) -> None:
    doc = _kling_contract(fixtures_copy, "motion_control")
    doc["blueprint"]["motion_video"] = "manual_handoff/shot2_bridge_raw.mp4"
    path = fixtures_copy / "kling.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    code, out = cli("validate", "--contract", str(path), "--check-files", cwd=tmp_path)
    assert code == 0 and out["passed"] is True, out
    doc["blueprint"]["motion_video"] = "manual_handoff/missing.mp4"
    path.write_text(json.dumps(doc), encoding="utf-8")
    code, out = cli("validate", "--contract", str(path), "--check-files", cwd=tmp_path)
    assert code == 1 and any("blueprint.motion_video" in e for e in out["contract"]["errors"])


# ------------------------------- edge case 2: copied run dir with stale absolute paths
def test_plan_copied_run_dir_keeps_assemble_hit(fixtures_copy: Path, smoke_copy: Path, tmp_path: Path) -> None:
    receipt = json.loads((smoke_copy / "dailies" / "dailies.receipt.json").read_text(encoding="utf-8"))
    assert all(Path(p).is_absolute() for p in receipt["output_paths"])
    moved = tmp_path / "elsewhere" / "copied_run"
    moved.parent.mkdir()
    shutil.copytree(smoke_copy, moved)
    plan = plan_sequence(_contracts(fixtures_copy), moved).to_dict()
    assert plan["assemble"]["cache"] == "hit"


def test_plan_copied_run_dir_detects_tampered_copy_even_if_original_intact(
    fixtures_copy: Path, smoke_copy: Path
) -> None:
    # smoke_copy (the "original") stays intact; the recorded absolute paths point at SMOKE or smoke_copy?
    copied = smoke_copy.parent / "copied_again"
    shutil.copytree(smoke_copy, copied)
    reel = copied / "dailies" / "dailies_reel.mp4"
    reel.write_bytes(reel.read_bytes() + b"tamper")
    plan = plan_sequence(_contracts(fixtures_copy), copied).to_dict()
    assert plan["assemble"]["cache"] == "miss"


def test_plan_relative_dailies_outputs_resolve(fixtures_copy: Path, smoke_copy: Path) -> None:
    rp = smoke_copy / "dailies" / "dailies.receipt.json"
    receipt = json.loads(rp.read_text(encoding="utf-8"))
    receipt["output_paths"] = [Path(p).name for p in receipt["output_paths"]]
    rp.write_text(json.dumps(receipt), encoding="utf-8")
    assert plan_sequence(_contracts(fixtures_copy), smoke_copy).assemble_cache == "hit"


# ------------------------------------- edge case 3: JSON-RPC uses BatchPlan.to_dict
def test_rpc_plan_batch_matches_to_dict(fixtures_copy: Path, smoke_copy: Path) -> None:
    paths = _contracts(fixtures_copy)
    resp = handle_rpc_request({"jsonrpc": "2.0", "method": "plan_batch", "id": 1,
                               "params": {"contract_paths": paths, "run_dir": str(smoke_copy)}})
    plan = plan_sequence(paths, str(smoke_copy))
    assert resp["result"] == json.loads(plan.to_json())
    assert resp["result"]["dry_run"] is True and resp["result"]["valid"] is True
    assert resp["result"]["shot_count"] == 3
    assert "cache_hits" in resp["result"]["shots"][0] and "cache_misses" in resp["result"]["shots"][0]


# ----------------------------- edge case 4: deterministic duplicate receipt tie-break
def _receipt(shot: str, stage: str, passed: bool) -> dict:
    return {"shot_id": shot, "stage": stage, "input_hash": "a" * 64, "output_paths": [], "output_hashes": [],
            "stochastic": False, "passed": passed, "errors": [], "cost_usd": 0.0,
            "timestamp_utc": "2026-01-01T00:00:00Z"}


def test_duplicate_receipts_tie_break_is_deterministic_and_portable(tmp_path: Path) -> None:
    root = tmp_path / "run"
    first = root / "a_copies" / "post.receipt.json"
    canonical = root / "runs" / "receipts" / "shot_a" / "post.receipt.json"
    for p, doc in ((first, _receipt("shot_a", "post", False)), (canonical, _receipt("shot_a", "post", True))):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc), encoding="utf-8")
    report = build_run_report(root)
    assert report["total_stages"] == 1
    # Sorted path order: a_copies/... sorts before runs/..., so it wins and the canonical copy is listed.
    assert report["stages"][0]["receipt"] == "a_copies/post.receipt.json"
    assert report["stages"][0]["passed"] is False
    assert report["invalid_receipts"] == ["runs/receipts/shot_a/post.receipt.json"]
    again = build_run_report(root)
    assert json.dumps(again, sort_keys=True) == json.dumps(report, sort_keys=True)
    md = render_run_report_md(report)
    assert WORKSPACE_PREFIX not in json.dumps(report) and WORKSPACE_PREFIX not in md
    assert str(tmp_path) not in json.dumps(report) and str(tmp_path) not in md


# --------------------------------------------------------------------------- #
# review Should-Fix weeds (locked)
# --------------------------------------------------------------------------- #
def _kling_motion_contract(fixtures: Path) -> Path:
    doc = _kling_contract(fixtures, "motion_control")
    doc["blueprint"]["motion_video"] = "manual_handoff/shot2_bridge_raw.mp4"
    doc["blueprint"]["hero_frames"] = ["asset_pack/hero_slash_start.png"]
    path = fixtures / "kling_motion.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_kling_relative_paths_validate_and_plan_parity_from_other_cwd(
    fixtures_copy: Path, tmp_path: Path
) -> None:
    from animepipe import cli as cli_mod
    from animepipe.adapter import batch_planner
    from animepipe.contract import paths as shared_paths

    contract = _kling_motion_contract(fixtures_copy)
    other = tmp_path / "other_cwd"
    other.mkdir()
    code, out = cli("validate", "--contract", str(contract), "--check-files", cwd=other)
    assert code == 0 and out["passed"] is True, out
    code, out = cli("plan", "--contracts", str(contract), "--run-dir", str(tmp_path / "fresh"), cwd=other)
    assert code == 0 and out["valid"] is True, out
    assert out["shots"][0]["errors"] == []
    req = json.dumps({"jsonrpc": "2.0", "method": "plan_batch", "id": 1,
                      "params": {"contract_paths": [str(contract)], "run_dir": str(tmp_path / "fresh")}})
    code, out = cli("rpc", stdin=req, cwd=other)
    assert code == 0 and out["result"]["valid"] is True, out

    # One shared helper module backs both the runner and the planner.
    assert cli_mod.resolve_contract_paths is shared_paths.resolve_contract_paths
    assert batch_planner._resolve_contract_paths is shared_paths.resolve_contract_paths
    assert cli_mod._input_files is batch_planner._input_files is shared_paths.input_files
    assert cli_mod._stage_input_hash is batch_planner._stage_input_hash is shared_paths.stage_input_hash


def test_kling_input_files_feed_portable_cache_hash(fixtures_copy: Path, tmp_path: Path) -> None:
    from animepipe.contract.paths import input_files, portable_contract, resolve_contract_paths, stage_input_hash

    contract_path = _kling_motion_contract(fixtures_copy)
    doc = json.loads(contract_path.read_text(encoding="utf-8"))
    base = contract_path.parent.resolve()
    resolved = resolve_contract_paths(doc, base)
    assert Path(resolved["blueprint"]["motion_video"]).is_absolute()
    files = input_files(resolved)
    assert (base / "manual_handoff" / "shot2_bridge_raw.mp4").resolve() in [f.resolve() for f in files]
    assert (base / "asset_pack" / "hero_slash_start.png").resolve() in [f.resolve() for f in files]

    anchors = [("contract", base)]
    portable = portable_contract(resolved, anchors)
    assert not portable["blueprint"]["motion_video"].startswith("/")
    assert portable["blueprint"]["motion_video"] == "contract:manual_handoff/shot2_bridge_raw.mp4"
    before = stage_input_hash("skinning", resolved, files, anchors)

    # Copying the whole fixture folder elsewhere keeps the same portable hash.
    moved = tmp_path / "moved" / "fixtures"
    shutil.copytree(fixtures_copy, moved)

    # Changing the Kling source video content changes the stage input hash.
    mv = base / "manual_handoff" / "shot2_bridge_raw.mp4"
    mv.write_bytes(mv.read_bytes() + b"x")
    assert stage_input_hash("skinning", resolved, input_files(resolved), anchors) != before

    moved_path = moved / "kling_motion.json"
    moved_resolved = resolve_contract_paths(json.loads(moved_path.read_text(encoding="utf-8")), moved.resolve())
    moved_hash = stage_input_hash("skinning", moved_resolved, input_files(moved_resolved),
                                  [("contract", moved.resolve())])
    mv.write_bytes(mv.read_bytes()[:-1])
    assert moved_hash == before


def test_grok_input_files_unchanged_by_kling_support(fixtures_copy: Path) -> None:
    from animepipe.contract.paths import input_files, resolve_contract_paths

    path = fixtures_copy / "shot_02_bridge.json"
    resolved = resolve_contract_paths(json.loads(path.read_text(encoding="utf-8")), path.parent.resolve())
    names = [f.name for f in input_files(resolved)]
    assert "shot2_bridge_raw.mp4" in names


def test_qa_sequence_rejects_non_contract_json(fixtures_copy: Path) -> None:
    code, out = cli("qa", "--sequence", str(fixtures_copy / "asset_pack" / "sheet.json"))
    assert code == 1 and out["passed"] is False
    assert out["continuity"]["passed"] is False
    assert any("schema:shot_contract" in e for e in out["continuity"]["errors"])


def test_qa_sequence_rejects_json_array_with_json_error(fixtures_copy: Path, tmp_path: Path) -> None:
    arr = tmp_path / "array.json"
    arr.write_text("[1, 2, 3]", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "animepipe.cli", "qa", "--sequence", str(fixtures_copy / "shot_01_dialogue.json"), str(arr)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=600,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    out = json.loads(proc.stdout)
    assert out["passed"] is False and "ShotContract JSON object" in out["errors"][0]


def test_qa_sequence_rejects_invalid_contract(fixtures_copy: Path) -> None:
    bad = fixtures_copy / "shot_03_hold.json"
    doc = json.loads(bad.read_text(encoding="utf-8"))
    doc["duration_s"] = -1
    bad.write_text(json.dumps(doc), encoding="utf-8")
    code, out = cli("qa", "--sequence", str(fixtures_copy / "shot_01_dialogue.json"), str(bad))
    assert code == 1 and out["passed"] is False and out["continuity"]["errors"]


def test_scaffold_relative_output_dir(tmp_path: Path) -> None:
    code, out = cli("scaffold", "--shot-id", "rel_01", "--route", "BlueprintRoute", "--output-dir", "rel_out",
                    cwd=tmp_path)
    assert code == 0 and out["passed"] is True, out
    assert out["files"] == {
        "asset_pack": "asset_pack.json", "beat_sheet": "beat_sheet.json", "shot_contract": "shot_contract.json",
    }
    assert (tmp_path / "rel_out" / "shot_contract.json").is_file()


# ------------------- consensus fix: plan_batch parity + diagnostic path scrubbing
def test_rpc_plan_batch_parity_and_diagnostic_host_path_scrubbing(
    fixtures_copy: Path, smoke_copy: Path, tmp_path: Path
) -> None:
    # (a) structured BatchPlan fields match plan_sequence(...).to_dict() 1:1.
    paths = _contracts(fixtures_copy)
    resp = handle_rpc_request({"jsonrpc": "2.0", "method": "plan_batch", "id": 1,
                               "params": {"contract_paths": paths, "run_dir": str(smoke_copy)}})
    expected = plan_sequence(paths, str(smoke_copy)).to_dict()
    assert resp["result"] == expected
    assert resp["result"]["run_dir"] == expected["run_dir"]

    # (b) host paths inside error strings are still scrubbed to basenames.
    bad = json.loads((fixtures_copy / SHOTS[0]).read_text(encoding="utf-8"))
    bad["asset_pack"] = "/workspace/secret/pack"
    (fixtures_copy / SHOTS[0]).write_text(json.dumps(bad), encoding="utf-8")
    bridge = json.loads((fixtures_copy / SHOTS[1]).read_text(encoding="utf-8"))
    bridge["blueprint"]["image"] = "/home/box/secret/missing_hero.png"
    (fixtures_copy / SHOTS[1]).write_text(json.dumps(bridge), encoding="utf-8")
    resp = handle_rpc_request({"jsonrpc": "2.0", "method": "plan_batch", "id": 2,
                               "params": {"contract_paths": paths, "run_dir": str(smoke_copy)}})
    result = resp["result"]
    assert result["valid"] is False
    shot_errors = " ".join(e for s in result["shots"] for e in s["errors"])
    top_errors = " ".join(result["errors"])
    assert "pack" in shot_errors and "missing_hero.png" in shot_errors
    for marker in ("/workspace", "/home/box", "/tmp/", str(tmp_path)):
        assert marker not in shot_errors and marker not in top_errors, marker
    # Errors still match the planner's own diagnostics once scrubbed the same way.
    from animepipe.adapter import json_rpc
    plan_errors = plan_sequence(paths, str(smoke_copy)).to_dict()
    assert result["errors"] == json_rpc._sanitize_plan_diagnostics(plan_errors, diagnostic=True)["errors"]
