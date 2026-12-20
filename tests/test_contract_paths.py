"""Regression tests: contract-relative PuppetRoute layer paths and path-only portable rewriting.

* Relative ``puppet.*`` layer paths must resolve against the ShotContract directory
  (not the current working directory) for ``validate --check-files`` and ``run``.
* PuppetRoute layer files outside the AssetPack must feed the stage input hash.
* ``_portable_contract`` must rewrite only path-valued keys, never free text such as a
  ``blueprint.prompt`` that starts with ``/``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from animepipe import cli as cli_mod

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "synthetic_3shot"


def cli(*args: str, cwd: Path) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "animepipe.cli", "--json", *args],
        cwd=str(cwd), capture_output=True, text=True, timeout=600,
    )
    return proc.returncode, json.loads(proc.stdout)


def _puppet_project(tmp_path: Path) -> tuple[Path, Path]:
    """Copy the fixture and give shot 03 relative puppet layer paths outside asset_pack."""
    proj = tmp_path / "project"
    shutil.copytree(FIX, proj / "fixtures")
    layers = proj / "fixtures" / "layers"
    layers.mkdir()
    shutil.copy2(FIX / "asset_pack" / "bg_dark_ruins.png", layers / "bg.png")
    shutil.copy2(FIX / "asset_pack" / "char_angle_front.png", layers / "fg.png")
    contract_path = proj / "fixtures" / "shot_03_hold.json"
    doc = json.loads(contract_path.read_text(encoding="utf-8"))
    doc["puppet"]["background_path"] = "layers/bg.png"
    doc["puppet"]["foreground_path"] = {"path": "layers/fg.png"}
    contract_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir()
    return contract_path, other_cwd


def test_resolve_contract_paths_makes_puppet_paths_contract_relative(tmp_path: Path, monkeypatch):
    contract_path, other_cwd = _puppet_project(tmp_path)
    monkeypatch.chdir(other_cwd)
    doc = json.loads(contract_path.read_text(encoding="utf-8"))
    resolved = cli_mod.resolve_contract_paths(doc, contract_path.parent)
    base = contract_path.parent.resolve()
    assert resolved["puppet"]["background_path"] == str(base / "layers" / "bg.png")
    assert resolved["puppet"]["foreground_path"]["path"] == str(base / "layers" / "fg.png")
    files = cli_mod._input_files(resolved)
    assert base / "layers" / "bg.png" in files
    assert base / "layers" / "fg.png" in files


def test_check_files_and_run_from_different_cwd_with_relative_puppet_paths(tmp_path: Path):
    contract_path, other_cwd = _puppet_project(tmp_path)
    runs = tmp_path / "runs"

    rc, doc = cli("validate", "--contract", str(contract_path), "--check-files", cwd=other_cwd)
    assert rc == 0, doc
    assert doc["contract"]["passed"] is True, doc

    rc, first = cli("run", "--contract", str(contract_path), "--runs-dir", str(runs), cwd=other_cwd)
    assert rc == 0, first
    assert first["passed"] is True, first
    assert first["cache"]["puppet_2d"] is False

    rc, second = cli("run", "--contract", str(contract_path), "--runs-dir", str(runs), cwd=other_cwd)
    assert rc == 0, second
    assert second["cache"]["puppet_2d"] is True, second["cache"]

    # Changing an external puppet layer must invalidate the puppet_2d cache entry.
    shutil.copy2(FIX / "asset_pack" / "hero_slash_end.png", contract_path.parent / "layers" / "bg.png")
    rc, third = cli("run", "--contract", str(contract_path), "--runs-dir", str(runs), cwd=other_cwd)
    assert rc == 0, third
    assert third["cache"]["puppet_2d"] is False, third["cache"]


def test_check_files_reports_missing_relative_puppet_path_from_different_cwd(tmp_path: Path):
    contract_path, other_cwd = _puppet_project(tmp_path)
    (contract_path.parent / "layers" / "bg.png").unlink()
    rc, doc = cli("validate", "--contract", str(contract_path), "--check-files", cwd=other_cwd)
    assert rc == 1
    assert any("puppet.background_path" in e for e in doc["contract"]["errors"]), doc


def test_portable_contract_preserves_prompt_starting_with_slash(tmp_path: Path):
    contract_dir = tmp_path / "contract"
    runs_dir = tmp_path / "runs"
    anchors = [("contract", contract_dir), ("runs", runs_dir)]
    prompt = "/imagine a synthetic placeholder on a dark backdrop"
    payload = {
        "asset_pack": str(contract_dir / "asset_pack"),
        "audio": {"path": str(contract_dir / "audio" / "line.wav")},
        "blueprint": {
            "prompt": prompt,
            "image": str(contract_dir / "asset_pack" / "a.png"),
            "reference_images": [str(contract_dir / "asset_pack" / "b.png")],
            "keyframes": [{"timestamp_s": 0.5, "image": str(runs_dir / "k.png")}],
        },
        "puppet": {"background_path": {"path": str(contract_dir / "layers" / "bg.png")}},
        "note": "/not/a/path/key",
    }
    out = cli_mod._portable_contract(payload, anchors)
    assert out["blueprint"]["prompt"] == prompt
    assert out["note"] == "/not/a/path/key"
    assert out["asset_pack"] == "contract:asset_pack"
    assert out["audio"]["path"] == "contract:audio/line.wav"
    assert out["blueprint"]["image"] == "contract:asset_pack/a.png"
    assert out["blueprint"]["reference_images"] == ["contract:asset_pack/b.png"]
    assert out["blueprint"]["keyframes"][0]["image"] == "runs:k.png"
    assert out["puppet"]["background_path"]["path"] == "contract:layers/bg.png"
