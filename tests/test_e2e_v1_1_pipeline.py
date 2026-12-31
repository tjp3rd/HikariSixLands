"""Full $0 offline end-to-end chain over the verified v1 CLI and Python APIs.

Chain per workspace (synthetic, non-canon 3-shot pack media):
scaffold -> validate (ValidationGate) -> run [puppet_2d render -> fallback_ladder ->
post (PostRecipe)] -> qa -> mark-keeper (Keeper promotion) -> plan (BatchPlan) ->
report (run_report) -> rpc (json_rpc).

The chain runs twice in separate temp workspaces. Repeated-run metrics and JSON are
asserted deterministic, emitted JSON/Markdown artifacts must not contain absolute
"/workspace/" paths, and $0 enforcement (budget.allow_paid false) is checked
throughout. Only existing v1 modules are used.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from animepipe.adapter.batch_planner import plan_sequence
from animepipe.adapter.json_rpc import handle_rpc_request
from animepipe.contract import ValidationGate
from animepipe.ops.run_report import build_run_report, render_run_report_md

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "synthetic_3shot"
WORKSPACE_PREFIX = "/work" "space/"
SHA256 = re.compile(r"^[0-9a-f]{64}$")

# (scaffold shot dir name, route, synthetic contract file, drop manual clip -> fallback ladder)
SHOTS = (
    ("syn_shot_01_dialogue", "PuppetRoute", "shot_01_dialogue.json", False),
    ("syn_shot_02_bridge", "BlueprintRoute", "shot_02_bridge.json", True),
    ("syn_shot_03_hold", "PuppetRoute", "shot_03_hold.json", False),
)
KEEPER_QUOTE = "yes this one is perfect"  # synthetic test quote, not a real selection

# Keys whose values depend on wall-clock time.
VOLATILE_KEYS = frozenset({
    "timestamp_utc", "duration_s", "total_duration_s", "stage_durations",
})


def cli(*args: str, cwd: Path = ROOT, stdin: str | None = None) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "animepipe.cli", "--json", *args],
        cwd=str(cwd), capture_output=True, text=True, timeout=900, input=stdin,
    )
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"CLI did not emit JSON: rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}"
        ) from exc
    return proc.returncode, doc


def _write_json(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def normalize(value: Any, ws: Path) -> Any:
    """Drop volatile timing fields and make every path relative to the workspace.

    The CLI emits absolute paths and portable paths relative to the directory from
    which it was invoked (normally the checkout root). Both name the same file.
    """
    prefixes = {str(ws), ws.resolve().as_posix()}
    for base in {ROOT.resolve(), Path.cwd().resolve()}:
        try:
            relative = Path(os.path.relpath(ws.resolve(), base)).as_posix()
        except ValueError:
            continue
        if relative != ".":
            prefixes.add(relative)
    ordered = sorted(prefixes, key=lambda v: (-len(v), v))
    pattern = re.compile(
        r"(?<![\w./-])(?:"
        + "|".join(re.escape(prefix) for prefix in ordered)
        + r")(?=$|[/\s'\"<>|,;:)\]}])"
    )

    def visit(item: Any) -> Any:
        if isinstance(item, dict):
            return {k: visit(v) for k, v in sorted(item.items()) if k not in VOLATILE_KEYS}
        if isinstance(item, list):
            return [visit(v) for v in item]
        if isinstance(item, str):
            return pattern.sub("<ws>", item)
        return item

    return visit(value)


def _text_artifacts(ws: Path) -> list[Path]:
    return sorted(p for p in ws.rglob("*") if p.is_file() and p.suffix in (".json", ".md", ".txt"))


def run_chain(ws: Path) -> dict[str, Any]:
    """Execute the whole chain inside the workspace and return every stage's JSON output."""
    shots_root = ws / "shots"
    runs_dir = ws / "runs"
    logs_dir = ws / "logs"
    keepers_dir = ws / "keepers"
    logs_dir.mkdir(parents=True)
    out: dict[str, Any] = {"scaffold": {}, "validate": {}, "run": {}, "rerun": {}}
    contracts: list[Path] = []

    # 1. scaffold (+ install the synthetic AssetPack media, audio and contract content)
    for shot_id, route, fixture, drop_manual in SHOTS:
        shot_dir = shots_root / shot_id
        code, doc = cli("scaffold", "--shot-id", shot_id, "--route", route, "--output-dir", str(shot_dir))
        assert code == 0 and doc["passed"] is True, doc
        assert doc["route"] == route
        out["scaffold"][shot_id] = doc

        for png in sorted((FIX / "asset_pack").glob("*.png")):
            shutil.copy2(png, shot_dir / "asset_pack" / png.name)
        shutil.copy2(FIX / "asset_pack" / "sheet.json", shot_dir / "asset_pack" / "sheet.json")
        shutil.copytree(FIX / "audio", shot_dir / "audio")
        contract = _read_json(FIX / fixture)
        if drop_manual:
            contract["blueprint"]["manual_clip_path"] = None
        contract_path = shot_dir / "shot_contract.json"
        _write_json(contract_path, contract)
        contracts.append(contract_path)

    beat_sheet = shots_root / "beat_sheet.json"
    _write_json(beat_sheet, _read_json(FIX / "beat_sheet.json"))

    # 2. validate (ValidationGate) via CLI and via the Python API
    code, doc = cli("validate", "--beat-sheet", str(beat_sheet), "--contracts",
                    *[str(c) for c in contracts], "--check-files")
    assert code == 0 and doc["passed"] is True, doc
    out["validate"]["sequence"] = doc
    gate = ValidationGate()
    for contract_path in contracts:
        code, doc = cli("validate", "--contract", str(contract_path), "--check-files")
        assert code == 0 and doc["passed"] is True, doc
        out["validate"][contract_path.parent.name] = doc
        api = gate.validate_shot_contract(_read_json(contract_path), check_files=False).to_dict()
        assert api["passed"] is True, api
        budget = _read_json(contract_path)["budget"]
        assert budget["allow_paid"] is False and budget["max_cost_usd"] == 0

    # $0 enforcement: an api_live BlueprintRoute request is rejected while allow_paid is false.
    paid = _read_json(contracts[1])
    paid["blueprint"]["execution_mode"] = "api_live"
    paid_path = ws / "paid_attempt.json"
    _write_json(paid_path, paid)
    code, doc = cli("validate", "--contract", str(paid_path))
    assert code == 1 and doc["passed"] is False
    assert any("budget_gate" in e for e in doc["contract"]["errors"]), doc
    out["validate"]["paid_attempt_rejected"] = True

    # 3-5. run: puppet_2d render / fallback_ladder / post (PostRecipe)
    finals: list[Path] = []
    for (shot_id, route, _fixture, drop_manual), contract_path in zip(SHOTS, contracts):
        extra = ["--fallback-on-missing-manual"] if drop_manual else []
        code, doc = cli("run", "--contract", str(contract_path), "--runs-dir", str(runs_dir), *extra)
        assert code == 0 and doc["passed"] is True, doc
        assert doc["cost_usd"] == 0.0
        assert all(r["cost_usd"] == 0.0 for r in doc["receipts"])
        if drop_manual:
            # The missing manual_handoff Skinning attempt is recorded as a failed receipt
            # before the Fallback Ladder escalates to PuppetRoute.
            assert doc["receipts"][0]["passed"] is False
            assert all(r["passed"] for r in doc["receipts"][1:])
        else:
            assert all(r["passed"] for r in doc["receipts"])
        if drop_manual:
            assert doc["effective_route"] == "PuppetRoute"
            assert doc["fallback_ladder"], doc
            assert doc["fallback_audit"]["rung"] >= 1
            assert [r["stage"] for r in doc["receipts"]] == ["skinning", "puppet_2d", "post"]
        else:
            assert doc["effective_route"] == route
            assert doc["fallback_ladder"] == []
            assert [r["stage"] for r in doc["receipts"]] == ["puppet_2d", "post"]
        final = Path(doc["final_output"])
        assert final.is_file()
        finals.append(final)
        _write_json(logs_dir / f"run_{shot_id}.json", doc)
        out["run"][shot_id] = doc

    # DAG cache: re-running every shot hits the cache and keeps identical output hashes.
    for (shot_id, _route, _fixture, drop_manual), contract_path in zip(SHOTS, contracts):
        extra = ["--fallback-on-missing-manual"] if drop_manual else []
        code, doc = cli("run", "--contract", str(contract_path), "--runs-dir", str(runs_dir), *extra)
        assert code == 0 and doc["passed"] is True and doc["cache_hit"] is True, doc
        before = [r["output_hashes"] for r in out["run"][shot_id]["receipts"]]
        assert [r["output_hashes"] for r in doc["receipts"]] == before
        out["rerun"][shot_id] = doc

    # 6. qa
    code, doc = cli("qa", "--clip", str(finals[0]), "--audio",
                    str(contracts[0].parent / "audio" / "shot1_dialogue.wav"))
    assert doc["command"] == "qa" and "clip" in doc and "audio" in doc, doc
    assert code == (0 if doc["passed"] else 1)
    out["qa_clip"] = doc
    code, doc = cli("qa", "--clip", str(finals[2]))
    assert code == 0 and doc["passed"] is True, doc
    out["qa_hold"] = doc
    code, doc = cli("qa", "--sequence", *[str(c) for c in contracts], "--beat-sheet", str(beat_sheet))
    assert code == 0 and doc["passed"] is True, doc
    assert doc["continuity"]["shots_checked"] == 3
    out["qa_sequence"] = doc

    # 7. keeper (Keeper promotion of the fallback shot's finished clip)
    code, doc = cli("mark-keeper", "--shot-id", "syn_shot_02_bridge", "--artifact", str(finals[1]),
                    "--quote", KEEPER_QUOTE, "--keepers-dir", str(keepers_dir))
    assert code == 0 and doc["passed"] is True, doc
    handoff = _read_json(keepers_dir / "syn_shot_02_bridge_keeper_handoff.json")
    assert handoff["leo_quote"] == KEEPER_QUOTE and SHA256.match(handoff["sha256"])
    assert handoff["sha256"] == out["run"]["syn_shot_02_bridge"]["receipts"][-1]["output_hashes"][0]
    out["keeper"] = doc

    # 8. plan (BatchPlan), CLI and Python API agree
    code, doc = cli("plan", "--contracts", *[str(c) for c in contracts], "--run-dir", str(runs_dir))
    assert code == 0 and doc["passed"] is True and doc["dry_run"] is True, doc
    assert doc["shot_count"] == 3
    assert all(s["allow_paid"] is False for s in doc["shots"])
    api_plan = plan_sequence([str(c) for c in contracts], str(runs_dir)).to_dict()
    assert {k: v for k, v in doc.items() if k not in ("command", "passed")} == api_plan
    out["plan"] = doc

    # 9. report (run_report)
    md = ws / "report.md"
    code, doc = cli("report", "--run-dir", str(ws), "--markdown", str(md))
    assert code == 0 and doc["passed"] is True, doc
    assert doc["total_spend_usd"] == 0.0
    assert doc["total_stages"] >= 7
    assert doc["fallback_triggers"], doc
    assert md.is_file()
    api_report = build_run_report(ws)
    assert {k: v for k, v in doc.items() if k not in ("command", "passed", "markdown_path")} == api_report
    assert md.read_text(encoding="utf-8") == render_run_report_md(api_report)
    out["report"] = doc

    # 10. rpc (json_rpc)
    req = {"jsonrpc": "2.0", "method": "plan_batch", "id": "plan",
           "params": {"contract_paths": [str(c) for c in contracts], "run_dir": str(runs_dir)}}
    code, doc = cli("rpc", stdin=json.dumps(req))
    assert code == 0 and doc["result"] == api_plan, doc
    assert doc == handle_rpc_request(req)
    out["rpc_plan"] = doc
    req = {"jsonrpc": "2.0", "method": "validate_contract", "id": "validate",
           "params": {"contract": _read_json(contracts[0])}}
    code, doc = cli("rpc", "--request", json.dumps(req))
    assert code == 0 and doc["result"]["passed"] is True, doc
    out["rpc_validate"] = doc
    code, doc = cli("rpc", "--request", json.dumps({"jsonrpc": "2.0", "method": "list_recipes", "id": 3}))
    assert code == 0 and doc["result"]["count"] == len(doc["result"]["recipes"])
    out["rpc_recipes"] = doc
    return out


@pytest.fixture(scope="module")
def chains(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[Path, dict[str, Any]]]:
    results = []
    for name in ("chain_a", "chain_b"):
        ws = tmp_path_factory.mktemp(name) / "ws"
        ws.mkdir()
        results.append((ws, run_chain(ws)))
    return results


def test_chain_completes_every_stage(chains: list[tuple[Path, dict[str, Any]]]) -> None:
    for _ws, out in chains:
        assert set(out) == {
            "scaffold", "validate", "run", "rerun", "qa_clip", "qa_hold", "qa_sequence",
            "keeper", "plan", "report", "rpc_plan", "rpc_validate", "rpc_recipes",
        }
        assert len(out["scaffold"]) == 3 and len(out["run"]) == 3


def test_repeated_runs_are_deterministic(chains: list[tuple[Path, dict[str, Any]]]) -> None:
    (ws_a, out_a), (ws_b, out_b) = chains
    assert normalize(out_a, ws_a) == normalize(out_b, ws_b)


def test_repeated_runs_render_identical_media(chains: list[tuple[Path, dict[str, Any]]]) -> None:
    (ws_a, _), (ws_b, _) = chains

    def media(ws: Path) -> dict[str, bytes]:
        return {p.relative_to(ws).as_posix(): p.read_bytes()
                for p in sorted((ws / "runs").rglob("*.mp4"))}

    a, b = media(ws_a), media(ws_b)
    assert a and a.keys() == b.keys()
    assert a == b


def test_no_workspace_absolute_paths_in_artifacts(chains: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in chains:
        artifacts = _text_artifacts(ws)
        assert artifacts
        for path in artifacts:
            text = path.read_text(encoding="utf-8")
            assert WORKSPACE_PREFIX not in text, path
        # Receipts written by the pipeline stay runs-relative.
        for path in (ws / "runs" / "receipts").rglob("*.receipt.json"):
            for out_path in _read_json(path)["output_paths"]:
                assert not Path(out_path).is_absolute(), (path, out_path)
        assert WORKSPACE_PREFIX not in json.dumps(normalize(out, ws))


def test_zero_dollar_enforced_throughout(chains: list[tuple[Path, dict[str, Any]]]) -> None:
    for ws, out in chains:
        assert out["validate"]["paid_attempt_rejected"] is True
        for path in ws.rglob("shot_contract.json"):
            assert _read_json(path)["budget"]["allow_paid"] is False, path
        for path in (ws / "runs" / "receipts").rglob("*.receipt.json"):
            assert _read_json(path)["cost_usd"] == 0.0, path
        for doc in list(out["run"].values()) + list(out["rerun"].values()):
            assert doc["cost_usd"] == 0.0
        assert all(s["allow_paid"] is False for s in out["plan"]["shots"])
        assert all(s["allow_paid"] is False for s in out["rpc_plan"]["result"]["shots"])
        assert out["report"]["total_spend_usd"] == 0.0


@pytest.mark.parametrize("checkout", ["checkout", "nested/deeper/checkout"])
def test_determinism_comparison_normalizes_paths_independent_of_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout: str
) -> None:
    root = tmp_path / checkout
    root.mkdir(parents=True)
    monkeypatch.chdir(root)
    normalized = []
    for chain in ("chain_a", "chain_b"):
        ws = tmp_path / "temporary" / chain / "ws"
        ws.mkdir(parents=True)
        relative = Path(os.path.relpath(ws, root)).as_posix()
        output = {
            "plan": {
                "run_dir": relative + "/runs",
                "shots": [{"contract_path": relative + "/shots/shot.json"}],
            },
            "qa_clip": {"audio": {"audio_path": relative + "/audio.wav"}},
            "absolute": str(ws / "runs"),
            "message": f"read '{relative}/runs' and ({ws}/runs)",
            "timestamp_utc": chain,
        }
        normalized.append(normalize(output, ws))
        # A different workspace that merely shares a prefix must remain distinct.
        sibling = normalize(
            [relative + "-other/runs", str(ws) + "-other/runs", "../outside/file"], ws
        )
        assert sibling == [relative + "-other/runs", str(ws) + "-other/runs", "../outside/file"]
    assert normalized[0] == normalized[1] == {
        "plan": {
            "run_dir": "<ws>/runs",
            "shots": [{"contract_path": "<ws>/shots/shot.json"}],
        },
        "qa_clip": {"audio": {"audio_path": "<ws>/audio.wav"}},
        "absolute": "<ws>/runs",
        "message": "read '<ws>/runs' and (<ws>/runs)",
    }
