"""Offline tests for ops/project_init.py (Wave 7 Slice 1).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import animepipe.ops.project_init as pi
from animepipe.contract.validation_gate import ValidationGate
from animepipe.ops.project_init import (
    PROJECT_CONFIG_FILENAME,
    SAMPLE_SHOT_DIR,
    WORKSPACE_DIRS,
    ProjectInitError,
    ProjectInitResult,
    ProjectInitSpec,
    init_project_workspace,
)
from tests.private_term_hashes import private_term_hit_count

WORKSPACE_TOKEN = "/work" "space/"
HOME_TOKEN = "/home/" "box/"
MODULE_PATH = Path(pi.__file__)

SAMPLE_FILES = (
    f"{SAMPLE_SHOT_DIR}/asset_pack.json",
    f"{SAMPLE_SHOT_DIR}/asset_pack/sheet.json",
    f"{SAMPLE_SHOT_DIR}/beat_sheet.json",
    f"{SAMPLE_SHOT_DIR}/shot_contract.json",
)
BASE_FILES = ("README.md", PROJECT_CONFIG_FILENAME)


def _files(root: Path) -> tuple[str, ...]:
    return tuple(
        sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    )


def _dirs(root: Path) -> tuple[str, ...]:
    return tuple(
        sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir())
    )


def _snapshot(root: Path) -> dict[str, bytes]:
    return {rel: (root / rel).read_bytes() for rel in _files(root)}


def _config(root: Path) -> dict[str, Any]:
    return json.loads((root / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Exports and surface
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    for name in ("ProjectInitSpec", "ProjectInitResult", "init_project_workspace"):
        assert name in pi.__all__
        assert hasattr(pi, name)


def test_module_has_no_network_imports() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned = {"socket", "urllib", "http", "requests", "httpx", "aiohttp", "ftplib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in banned
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned


def test_module_and_tests_have_no_host_paths_or_private_terms() -> None:
    for path in (MODULE_PATH, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert WORKSPACE_TOKEN not in text
        assert HOME_TOKEN not in text
        assert private_term_hit_count(text) == 0


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #
def test_happy_path_creates_tree(tmp_path: Path) -> None:
    root = tmp_path / "my_project"
    result = init_project_workspace(root)
    assert isinstance(result, ProjectInitResult)
    assert result.project_name == "my_project"
    assert result.project_config_path == PROJECT_CONFIG_FILENAME
    for d in WORKSPACE_DIRS:
        assert (root / d).is_dir()
    assert _files(root) == tuple(sorted(BASE_FILES + SAMPLE_FILES))
    assert result.created_files == _files(root)
    assert result.skipped_files == ()
    assert result.overwritten_files == ()
    assert "." in result.created_directories
    assert set(WORKSPACE_DIRS) <= set(result.created_directories)
    assert result.changed is True
    cfg = _config(root)
    assert cfg["allow_paid"] is False
    assert cfg["project_name"] == "my_project"
    assert cfg["fps"] == 24
    assert cfg["resolution"] == {"width": 1920, "height": 1080}
    assert cfg["format"] == pi.PROJECT_CONFIG_FORMAT


def test_written_files_are_deterministic_utf8_lf(tmp_path: Path) -> None:
    root = tmp_path / "p"
    init_project_workspace(root, project_name="Caf\u00e9 Show")
    for rel, data in _snapshot(root).items():
        assert b"\r" not in data, rel
        assert data.endswith(b"\n"), rel
        text = data.decode("utf-8")
        assert WORKSPACE_TOKEN not in text
        assert HOME_TOKEN not in text
        assert str(tmp_path) not in text
        assert private_term_hit_count(text) == 0
    assert _config(root)["project_name"] == "Caf\u00e9 Show"
    raw = (root / PROJECT_CONFIG_FILENAME).read_text(encoding="utf-8")
    assert "Caf\u00e9" in raw


def test_sample_pack_is_schema_valid(tmp_path: Path) -> None:
    root = tmp_path / "p"
    init_project_workspace(root, fps=30, width=1280, height=720, route="BlueprintRoute")
    shot_dir = root / SAMPLE_SHOT_DIR
    contract = json.loads((shot_dir / "shot_contract.json").read_text(encoding="utf-8"))
    beat = json.loads((shot_dir / "beat_sheet.json").read_text(encoding="utf-8"))
    assert contract["fps"] == 30
    assert contract["resolution"] == {"width": 1280, "height": 720}
    assert contract["route"] == "BlueprintRoute"
    assert contract["budget"]["allow_paid"] is False
    gate = ValidationGate()
    assert gate.validate_shot_contract(contract).passed
    assert gate.validate_beat_sheet(beat, [contract]).passed


def test_without_sample_pack(tmp_path: Path) -> None:
    root = tmp_path / "p"
    result = init_project_workspace(root, include_sample_pack=False)
    assert _files(root) == tuple(sorted(BASE_FILES))
    assert not (root / SAMPLE_SHOT_DIR).exists()
    assert (root / "contracts").is_dir()
    assert SAMPLE_SHOT_DIR not in result.created_directories
    assert "Starter shot" not in (root / "README.md").read_text(encoding="utf-8")


def test_existing_empty_or_partial_directory(tmp_path: Path) -> None:
    root = tmp_path / "p"
    (root / "assets").mkdir(parents=True)
    (root / "assets" / "mine.txt").write_text("keep\n", encoding="utf-8")
    result = init_project_workspace(root)
    assert "." not in result.created_directories
    assert "assets" not in result.created_directories
    assert (root / "assets" / "mine.txt").read_text(encoding="utf-8") == "keep\n"


def test_spec_object_and_mapping_inputs(tmp_path: Path) -> None:
    a = tmp_path / "a"
    b = tmp_path / "b"
    c = tmp_path / "c"
    ra = init_project_workspace(ProjectInitSpec(target_dir=a, project_name="Same"))
    rb = init_project_workspace({"target_dir": str(b), "project_name": "Same"})
    rc = init_project_workspace(str(c), project_name="Same")
    assert ra.fingerprint_sha256 == rb.fingerprint_sha256 == rc.fingerprint_sha256
    assert _snapshot(a) == _snapshot(b) == _snapshot(c)


def test_spec_is_frozen_and_serializable(tmp_path: Path) -> None:
    spec = ProjectInitSpec(target_dir=tmp_path / "p")
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.fps = 30
    d = spec.to_dict()
    assert d["allow_paid"] is False
    assert d["target_dir"] == str(tmp_path / "p")


def test_result_to_dict_is_portable(tmp_path: Path) -> None:
    root = tmp_path / "p"
    d = init_project_workspace(root).to_dict()
    text = json.dumps(d)
    assert str(tmp_path) not in text
    assert d["changed"] is True
    assert len(d["fingerprint_sha256"]) == 64


# --------------------------------------------------------------------------- #
# Determinism, idempotency, overwrite
# --------------------------------------------------------------------------- #
def test_reproducible_across_locations(tmp_path: Path) -> None:
    a = tmp_path / "one" / "proj"
    b = tmp_path / "elsewhere" / "proj"
    ra = init_project_workspace(a)
    rb = init_project_workspace(b)
    assert _snapshot(a) == _snapshot(b)
    assert _dirs(a) == _dirs(b)
    assert ra.fingerprint_sha256 == rb.fingerprint_sha256


def test_fingerprint_tracks_settings(tmp_path: Path) -> None:
    a = init_project_workspace(tmp_path / "a")
    b = init_project_workspace(tmp_path / "b", fps=12)
    assert a.fingerprint_sha256 != b.fingerprint_sha256


def test_idempotent_rerun_without_overwrite(tmp_path: Path) -> None:
    root = tmp_path / "p"
    first = init_project_workspace(root)
    before = _snapshot(root)
    second = init_project_workspace(root)
    assert _snapshot(root) == before
    assert second.created_files == ()
    assert second.created_directories == ()
    assert second.overwritten_files == ()
    assert second.skipped_files == first.created_files
    assert second.changed is False
    assert second.fingerprint_sha256 == first.fingerprint_sha256


def test_existing_edits_kept_without_overwrite(tmp_path: Path) -> None:
    root = tmp_path / "p"
    first = init_project_workspace(root)
    (root / "README.md").write_text("my notes\n", encoding="utf-8")
    again = init_project_workspace(root)
    assert (root / "README.md").read_text(encoding="utf-8") == "my notes\n"
    assert "README.md" in again.skipped_files
    assert again.overwritten_files == ()
    assert again.fingerprint_sha256 != first.fingerprint_sha256


def test_overwrite_restores_templates(tmp_path: Path) -> None:
    root = tmp_path / "p"
    first = init_project_workspace(root)
    original = _snapshot(root)
    (root / "README.md").write_text("my notes\n", encoding="utf-8")
    (root / PROJECT_CONFIG_FILENAME).write_text("{}", encoding="utf-8")
    again = init_project_workspace(root, overwrite=True)
    assert again.overwritten_files == ("README.md", PROJECT_CONFIG_FILENAME) or (
        again.overwritten_files == tuple(sorted(("README.md", PROJECT_CONFIG_FILENAME)))
    )
    assert set(again.overwritten_files) == {"README.md", PROJECT_CONFIG_FILENAME}
    assert "README.md" not in again.skipped_files
    assert _snapshot(root) == original
    assert again.fingerprint_sha256 == first.fingerprint_sha256
    third = init_project_workspace(ProjectInitSpec(target_dir=root, overwrite=True))
    assert third.overwritten_files == ()
    assert third.changed is False


def test_rerun_recreates_missing_files(tmp_path: Path) -> None:
    root = tmp_path / "p"
    init_project_workspace(root)
    (root / "docs").rmdir()
    (root / "README.md").unlink()
    again = init_project_workspace(root)
    assert again.created_directories == ("docs",)
    assert again.created_files == ("README.md",)


def test_adding_sample_pack_later(tmp_path: Path) -> None:
    root = tmp_path / "p"
    init_project_workspace(root, include_sample_pack=False)
    again = init_project_workspace(root)
    assert again.created_files == tuple(sorted(SAMPLE_FILES))
    assert set(again.skipped_files) == set(BASE_FILES)


# --------------------------------------------------------------------------- #
# Validation failures
# --------------------------------------------------------------------------- #
BAD_SPEC_KWARGS: list[dict[str, Any]] = [
    {"project_name": ""},
    {"project_name": "-bad"},
    {"project_name": "a/b"},
    {"project_name": "a\\b"},
    {"project_name": "tab\there"},
    {"project_name": "x" * 65},
    {"project_name": 5},
    {"fps": 0},
    {"fps": 121},
    {"fps": 24.0},
    {"fps": True},
    {"width": 3},
    {"width": 0},
    {"width": "1920"},
    {"height": 721},
    {"height": -2},
    {"route": "OtherRoute"},
    {"allow_paid": 0},
    {"include_sample_pack": "yes"},
    {"overwrite": 1},
]


@pytest.mark.parametrize("kwargs", BAD_SPEC_KWARGS)
def test_spec_validation_failures(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ProjectInitError):
        ProjectInitSpec(target_dir=tmp_path / "p", **kwargs)
    assert not (tmp_path / "p").exists()


@pytest.mark.parametrize("kwargs", BAD_SPEC_KWARGS)
def test_function_validation_failures(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ProjectInitError):
        init_project_workspace(tmp_path / "p", **kwargs)
    assert not (tmp_path / "p").exists()


@pytest.mark.parametrize("target", ["", "   ", None, 5])
def test_bad_target_values(target: Any) -> None:
    with pytest.raises(ProjectInitError):
        ProjectInitSpec(target_dir=target)


def test_allow_paid_true_rejected(tmp_path: Path) -> None:
    root = tmp_path / "p"
    with pytest.raises(ProjectInitError, match="allow_paid"):
        ProjectInitSpec(target_dir=root, allow_paid=True)
    with pytest.raises(ProjectInitError, match="allow_paid"):
        init_project_workspace(root, allow_paid=True)
    with pytest.raises(ProjectInitError, match="allow_paid"):
        init_project_workspace({"target_dir": str(root), "allow_paid": True})
    with pytest.raises(ProjectInitError):
        init_project_workspace(ProjectInitSpec(target_dir=root), allow_paid=True)
    assert not root.exists()


def test_bad_spec_inputs(tmp_path: Path) -> None:
    with pytest.raises(ProjectInitError, match="unknown"):
        init_project_workspace({"target_dir": str(tmp_path / "p"), "colour": "red"})
    with pytest.raises(ProjectInitError, match="target_dir"):
        init_project_workspace({"project_name": "x"})
    with pytest.raises(ProjectInitError, match="overrides"):
        init_project_workspace(ProjectInitSpec(target_dir=tmp_path / "p"), fps=12)
    with pytest.raises(ProjectInitError, match="overrides"):
        init_project_workspace({"target_dir": str(tmp_path / "p")}, overwrite=True)
    with pytest.raises(ProjectInitError):
        init_project_workspace(42)
    assert not (tmp_path / "p").exists()


def test_target_is_a_file(tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    target.write_text("x", encoding="utf-8")
    with pytest.raises(ProjectInitError, match="not a directory"):
        init_project_workspace(target)
    assert target.read_text(encoding="utf-8") == "x"


def test_managed_path_type_conflicts(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    (root / "runs").write_text("file", encoding="utf-8")
    with pytest.raises(ProjectInitError, match="not a directory"):
        init_project_workspace(root)
    assert not (root / "README.md").exists()
    (root / "runs").unlink()
    (root / "README.md").mkdir()
    with pytest.raises(ProjectInitError, match="not a regular file"):
        init_project_workspace(root)


# --------------------------------------------------------------------------- #
# Symlink and traversal refusal
# --------------------------------------------------------------------------- #
TRAVERSAL = ["../escape", "a/../../escape", "..", "a/.."]


@pytest.mark.parametrize("target", TRAVERSAL)
def test_traversal_refused(tmp_path: Path, target: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ProjectInitError, match="\\.\\."):
        init_project_workspace(target)
    assert list(tmp_path.iterdir()) == []


def test_nul_in_target_refused() -> None:
    with pytest.raises(ProjectInitError, match="NUL"):
        ProjectInitSpec(target_dir="bad\x00name")


def test_symlink_target_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ProjectInitError, match="symlink"):
        init_project_workspace(link)
    assert list(real.iterdir()) == []


def test_broken_symlink_target_refused(tmp_path: Path) -> None:
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "missing", target_is_directory=True)
    with pytest.raises(ProjectInitError, match="symlink"):
        init_project_workspace(link)
    assert not (tmp_path / "missing").exists()


def test_symlink_ancestor_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "alink"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ProjectInitError, match="symlink"):
        init_project_workspace(link / "proj")
    with pytest.raises(ProjectInitError, match="symlink"):
        init_project_workspace(link / "deep" / "proj")
    assert list(real.iterdir()) == []


def test_symlink_inside_workspace_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "p"
    init_project_workspace(root)
    (root / "contracts" / "sample_shot" / "shot_contract.json").unlink()
    (root / "contracts" / "sample_shot" / "shot_contract.json").symlink_to(
        outside / "shot_contract.json"
    )
    with pytest.raises(ProjectInitError, match="symlink"):
        init_project_workspace(root, overwrite=True)
    assert not (outside / "shot_contract.json").exists()


def test_symlink_directory_inside_workspace_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "p"
    root.mkdir()
    (root / "contracts").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProjectInitError, match="symlink"):
        init_project_workspace(root)
    assert list(outside.iterdir()) == []
    assert not (root / "README.md").exists()


def test_symlink_readme_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    root = tmp_path / "p"
    root.mkdir()
    (root / "README.md").symlink_to(outside)
    with pytest.raises(ProjectInitError, match="symlink"):
        init_project_workspace(root)
    assert not outside.exists()


# --------------------------------------------------------------------------- #
# Import hygiene
# --------------------------------------------------------------------------- #
def test_module_imports_cleanly_in_subprocess() -> None:
    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.ops.project_init as m; print(len(m.__all__))"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(len(pi.__all__))
