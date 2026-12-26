"""Tests for the project-local verify-animepipe skill.

Checks the skill layout, frontmatter, required sections, the four-H2 feature
map contract, and drives the helper end to end (doctor, run-e2e, cleanup) to
prove every stage passes at $0 and the evidence survives scratch teardown.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / ".cursor" / "skills" / "verify-animepipe"
HELPER = SKILL_DIR / "scripts" / "verify_e2e.py"
FEATURES = SKILL_DIR / "features"
FEATURE_FILES = (
    "script-to-contract.md",
    "prompt-compile-and-preroll-lint.md",
    "kling-plugin-payload-dry-run.md",
    "timeline-postrecipe-assembly.md",
)
SKILL_SECTIONS = ("Launch", "Doctor", "Drive", "Evidence", "Cleanup", "Helpers")
FEATURE_H2S = (
    "Sub-features",
    "How to get to it (user POV)",
    "Driving it with verify_e2e.py",
    "Gotchas",
)
STAGES = (
    "doctor",
    "script_to_contract",
    "prompt_compile_and_preroll_lint",
    "plugin_payload_dry_run",
    "stitched_timeline_artifacts",
)


def _h2s(text: str) -> list[str]:
    return [line[3:].strip() for line in text.splitlines() if line.startswith("## ")]


def _frontmatter(text: str) -> dict[str, str]:
    assert text.startswith("---\n"), "SKILL.md must start with YAML frontmatter"
    block = text.split("---\n", 2)[1]
    fields: dict[str, str] = {}
    for line in block.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return fields


def _run_helper(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", str(HELPER), *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )


def test_skill_md_frontmatter_and_sections() -> None:
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    fm = _frontmatter(text)
    assert fm.get("name") == "verify-animepipe"
    description = fm.get("description", "")
    assert "animepipe" in description
    assert "CLI" in description and "MCP" in description
    h2s = _h2s(text)
    positions = [h2s.index(s) for s in SKILL_SECTIONS]
    assert positions == sorted(positions)
    assert "verify_e2e.py" in text
    assert "/tmp/animepipe-verify-" in text


def test_helper_is_executable_and_has_subcommands() -> None:
    assert HELPER.is_file()
    assert os.access(HELPER, os.X_OK)
    proc = _run_helper("--help")
    assert proc.returncode == 0
    for name in ("doctor", "run-e2e", "cleanup"):
        assert name in proc.stdout


def test_features_readme_indexes_every_feature() -> None:
    text = (FEATURES / "README.md").read_text(encoding="utf-8")
    for name in FEATURE_FILES:
        assert f"./{name}" in text
        assert (FEATURES / name).is_file()
    for heading in ("Baseline preconditions", "Driving conventions", "Proof and skip reporting", "Feature entry contract"):
        assert heading in _h2s(text)


@pytest.mark.parametrize("name", FEATURE_FILES)
def test_feature_file_has_exact_four_h2s(name: str) -> None:
    text = (FEATURES / name).read_text(encoding="utf-8")
    assert text.startswith("# ")
    assert tuple(_h2s(text)) == FEATURE_H2S
    driving = text.split("## Driving it with verify_e2e.py", 1)[1]
    assert "Preconditions:" in driving


SUPPRESSION_RE = re.compile(r"#\s*(no" + r"qa|type:\s*ign" + r"ore|prag" + r"ma)")
IGS_RE = re.compile(r"\bigs\b", re.IGNORECASE)


def test_guardrail_regexes_actually_match() -> None:
    for sample in ("x  # no" + "qa", "# type: ign" + "ore", "# prag" + "ma: no cover"):
        assert SUPPRESSION_RE.search(sample), sample
    assert SUPPRESSION_RE.search("clean line") is None
    assert IGS_RE.search("IGS")
    assert IGS_RE.search("igs")
    assert IGS_RE.search("pigs") is None


def test_skill_files_have_no_suppressions_or_retired_terms() -> None:
    retired = ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest")
    files = [p for p in SKILL_DIR.rglob("*") if p.is_file()]
    assert len(files) >= 7
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not SUPPRESSION_RE.search(text), path
        lowered = text.lower()
        for term in retired:
            assert term not in lowered, (path, term)
        assert not IGS_RE.search(text), path


def test_skill_files_have_no_host_paths() -> None:
    markers = ("/" + "workspace/", "/" + "home/box", "/" + "tmp/eng-venv")
    files = [p for p in SKILL_DIR.rglob("*") if p.is_file()]
    assert len(files) >= 7
    hits = [
        f"{path.relative_to(SKILL_DIR).as_posix()}: {marker}"
        for path in files
        for marker in markers
        if marker in path.read_text(encoding="utf-8")
    ]
    assert hits == [], hits


def test_helper_source_has_no_suppressions() -> None:
    assert not SUPPRESSION_RE.search(HELPER.read_text(encoding="utf-8"))


def test_doctor_passes() -> None:
    proc = _run_helper("doctor")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    doc = json.loads(proc.stdout)
    assert doc["passed"] is True
    names = {c["name"]: c for c in doc["checks"]}
    assert names["kling_paid_defaults_unpaid"]["ok"] is True
    assert names["animepipe_importable"]["ok"] is True


def test_invalid_run_id_is_rejected() -> None:
    proc = _run_helper("cleanup", "--run-id", "../escape")
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["passed"] is False


@pytest.mark.parametrize("bad", ["abc\n", "\nabc", "abc\n ", "abc/def", ""])
def test_run_id_with_trailing_newline_or_bad_chars_is_rejected(bad: str) -> None:
    for command in ("cleanup", "run-e2e"):
        proc = _run_helper(command, "--run-id", bad)
        assert proc.returncode == 2, proc.stdout + proc.stderr
        doc = json.loads(proc.stdout)
        assert doc["passed"] is False
        assert "error" in doc
        assert "Traceback" not in proc.stderr


def _json_error(proc: subprocess.CompletedProcess[str]) -> dict:
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    doc = json.loads(proc.stdout)
    assert doc["passed"] is False
    assert isinstance(doc.get("error"), str) and doc["error"]
    return doc


def test_cleanup_refuses_symlinked_run_root(tmp_path: Path) -> None:
    run_id = f"pytest-symroot-{uuid.uuid4().hex[:8]}"
    root = Path("/tmp") / f"animepipe-verify-{run_id}"
    external = tmp_path / "external"
    (external / "ws").mkdir(parents=True)
    (external / "ws" / "keep.txt").write_text("keep", encoding="utf-8")
    (external / "evidence").mkdir()
    root.symlink_to(external, target_is_directory=True)
    try:
        _json_error(_run_helper("cleanup", "--run-id", run_id))
        assert (external / "ws" / "keep.txt").read_text(encoding="utf-8") == "keep"
        assert not (external / "evidence" / "06_cleanup.json").exists()
        _json_error(_run_helper("run-e2e", "--run-id", run_id))
        assert (external / "ws" / "keep.txt").is_file()
        assert sorted(p.name for p in external.iterdir()) == ["evidence", "ws"]
    finally:
        if root.is_symlink():
            root.unlink()


def test_cleanup_refuses_symlinked_evidence(tmp_path: Path) -> None:
    run_id = f"pytest-symev-{uuid.uuid4().hex[:8]}"
    root = Path("/tmp") / f"animepipe-verify-{run_id}"
    target = tmp_path / "evidence-target"
    target.mkdir()
    root.mkdir()
    (root / "ws").mkdir()
    (root / "ws" / "keep.txt").write_text("keep", encoding="utf-8")
    (root / "evidence").symlink_to(target, target_is_directory=True)
    try:
        _json_error(_run_helper("cleanup", "--run-id", run_id))
        assert list(target.iterdir()) == []
        assert (root / "ws" / "keep.txt").is_file()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cleanup_refuses_symlinked_ws(tmp_path: Path) -> None:
    run_id = f"pytest-symws-{uuid.uuid4().hex[:8]}"
    root = Path("/tmp") / f"animepipe-verify-{run_id}"
    target = tmp_path / "ws-target"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    root.mkdir()
    (root / "evidence").mkdir()
    (root / "ws").symlink_to(target, target_is_directory=True)
    try:
        _json_error(_run_helper("cleanup", "--run-id", run_id))
        assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"
        assert sorted(p.name for p in target.iterdir()) == ["keep.txt"]
        assert not (root / "evidence" / "06_cleanup.json").exists()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _load_helper_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("verify_e2e_under_test", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pid_ownership_rejects_sibling_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    module = _load_helper_module()
    ws = tmp_path / "animepipe-verify-sibling" / "ws"
    sibling = tmp_path / "animepipe-verify-sibling" / "ws-other"
    ws.mkdir(parents=True)
    sibling.mkdir()
    state = {"cwd": str(ws), "argv": b"python\x00"}
    monkeypatch.setattr(module.os, "readlink", lambda _path: state["cwd"])
    monkeypatch.setattr(module.Path, "read_bytes", lambda _self: state["argv"])

    state["cwd"] = str(ws)
    assert module._pid_belongs_to_run(1, ws) is True
    state["cwd"] = str(ws / "child")
    assert module._pid_belongs_to_run(1, ws) is True
    state["cwd"] = str(sibling)
    assert module._pid_belongs_to_run(1, ws) is False
    state["cwd"] = "/elsewhere"
    state["argv"] = b"python\x00" + str(sibling).encode() + b"/x\x00"
    assert module._pid_belongs_to_run(1, ws) is False
    state["argv"] = b"python\x00" + str(ws).encode() + b"/audit_launcher.py\x00"
    assert module._pid_belongs_to_run(1, ws) is True


def test_run_id_fullmatch_rejects_trailing_newline() -> None:
    module = _load_helper_module()
    with pytest.raises(module.VerifyError):
        module._run_root("abc\n")
    assert module._run_root("abc") == Path("/tmp/animepipe-verify-abc")


def test_spend_is_derived_from_stage_evidence(tmp_path: Path) -> None:
    module = _load_helper_module()
    (tmp_path / "02_cli_run.json").write_text(
        json.dumps(
            {
                "cost_ledger": {"allow_paid": False, "total_actual_usd": 0.0},
                "runs": [{"cost_usd": 0.0, "budget_allow_paid": False}],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "04_mcp_dryrun.json").write_text(
        json.dumps(
            {
                "status_payload": {"allow_paid": False},
                "dry_run_payload": {
                    "would_dispatch": False,
                    "plan": {"cost_usd": 0.0},
                    "receipt": {"cost_usd": 0.0},
                },
            }
        ),
        encoding="utf-8",
    )
    allow_paid, spend, _sources = module._derive_spend(tmp_path)
    assert allow_paid is False
    assert spend == 0.0

    (tmp_path / "04_mcp_dryrun.json").write_text(
        json.dumps(
            {
                "status_payload": {"allow_paid": True},
                "dry_run_payload": {
                    "would_dispatch": True,
                    "plan": {"cost_usd": 1.25},
                    "receipt": {"cost_usd": 1.25},
                },
            }
        ),
        encoding="utf-8",
    )
    allow_paid, spend, _sources = module._derive_spend(tmp_path)
    assert allow_paid is True
    assert spend == 1.25

    empty = tmp_path / "empty"
    empty.mkdir()
    allow_paid, spend, _sources = module._derive_spend(empty)
    assert allow_paid is None
    assert spend is None


def test_run_e2e_passes_all_stages_and_evidence_survives_cleanup() -> None:
    run_id = f"pytest-{uuid.uuid4().hex[:10]}"
    root = Path("/tmp") / f"animepipe-verify-{run_id}"
    evidence = root / "evidence"
    try:
        proc = _run_helper("run-e2e", "--run-id", run_id)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        summary = json.loads(proc.stdout)
        assert summary["passed"] is True
        assert summary["stages"] == dict.fromkeys(STAGES, True)
        assert summary["allow_paid"] is False
        assert summary["spend_usd"] == 0.0
        sources = summary["spend_sources"]
        assert sources["cli_ledger_allow_paid"] is False
        assert sources["mcp_status_allow_paid"] is False
        assert sources["mcp_would_dispatch"] is False
        assert sources["cli_ledger_total_actual_usd"] == 0.0
        doctor_doc = json.loads((evidence / "01_doctor.json").read_text(encoding="utf-8"))
        assert doctor_doc["repo_root"] == "<repo>"
        assert "/" + "workspace/" not in json.dumps(doctor_doc)
        assert summary["cleanup"]["ws_removed"] is True
        assert summary["cleanup"]["summary_survives"] is True
        assert not (root / "ws").exists()
        assert (evidence / "summary.json").is_file()

        prompt_lint = json.loads((evidence / "03_prompt_lint.json").read_text(encoding="utf-8"))
        assert prompt_lint["preroll_lint"]["fail_count"] == 0
        assert prompt_lint["preroll_lint"]["warn_count"] == 0
        assert prompt_lint["prompt_telemetry"]["camera_cue_count"] > 0
        neg_codes = [f["code"] for f in prompt_lint["negative_stripped_camera"]["report"]["findings"]]
        assert "PREROLL_20_CAMERA_CUE_COVERAGE" in neg_codes
        over_codes = [i["code"] for i in prompt_lint["negative_over_budget"]["report"]["issues"]]
        assert "prompt_too_long" in over_codes

        mcp = json.loads((evidence / "04_mcp_dryrun.json").read_text(encoding="utf-8"))
        assert mcp["status_payload"]["allow_paid"] is False
        assert mcp["dry_run_payload"]["would_dispatch"] is False
        assert mcp["dry_run_payload"]["plan"]["network_called"] is False
        assert mcp["audit_events"] == []
        assert mcp["network_audit_events"] == []
        assert mcp["exit_code"] == 0

        artifacts = json.loads((evidence / "05_artifacts_ffprobe.json").read_text(encoding="utf-8"))
        assert artifacts["otio_summary"]["schema"] == "Timeline.1"
        assert len(artifacts["otio_summary"]["clip_names"]) == 3
        assert artifacts["ffprobe"]["dailies_reel"]["bytes"] > 0
        for name in ("dailies_reel.mp4", "timeline.otio", "sequence.json", "shot1_dialogue.wav"):
            assert (evidence / "artifacts" / name).is_file()

        clean = _run_helper("cleanup", "--run-id", run_id)
        assert clean.returncode == 0, clean.stdout + clean.stderr
        clean_doc = json.loads(clean.stdout)
        assert clean_doc["ws_removed"] is True
        assert clean_doc["summary_survives"] is True
        assert (evidence / "summary.json").is_file()
        assert (evidence / "06_cleanup.json").is_file()

        again = _run_helper("run-e2e", "--run-id", run_id)
        assert again.returncode == 2
    finally:
        shutil.rmtree(root, ignore_errors=True)
