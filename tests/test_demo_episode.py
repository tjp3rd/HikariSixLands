"""Tests for the $0 synthetic 2-scene mini-episode demo generator (adapter.demo_episode)."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import wave
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from animepipe.adapter import demo_episode
from animepipe.adapter.demo_episode import (
    DEMO_MANIFEST_FILENAME,
    DemoEpisodeError,
    DemoEpisodeResult,
    generate_demo_episode,
)
from animepipe.contract.validation_gate import ValidationGate
from tests.private_term_hashes import private_term_hit_count

MODULE_PATH = Path(demo_episode.__file__)
TEST_PATH = Path(__file__)

SMALL: dict[str, Any] = {"width": 64, "height": 36, "fps": 6, "frames_per_shot": 3}


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, DemoEpisodeResult]:
    root = tmp_path_factory.mktemp("demo") / "demo_out"
    return root, generate_demo_episode(root, **SMALL)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): _sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def _manifest(root: Path) -> dict[str, Any]:
    return json.loads((root / DEMO_MANIFEST_FILENAME).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Full generation
# --------------------------------------------------------------------------- #
def test_full_two_scene_generation(demo: tuple[Path, DemoEpisodeResult]) -> None:
    root, result = demo
    assert isinstance(result, DemoEpisodeResult)
    assert result.episode_id == "demo_ep01"
    assert result.output_dir == "demo_out"
    assert result.scene_count == 2
    assert result.shot_count == 4
    assert result.validation_passed is True
    assert result.allow_paid is False
    assert result.manifest_path == DEMO_MANIFEST_FILENAME
    names = set(result.artifacts)
    for required in (
        "beat_sheet",
        "asset_pack_sheet",
        "audio_stem",
        "subtitles_srt",
        "post_recipe_summary",
        "validation_gate_report",
    ):
        assert required in names
    shot_contracts = [n for n in names if n.startswith("shot_contract_")]
    assert len(shot_contracts) >= 2
    assert any("scene_01" in n for n in shot_contracts)
    assert any("scene_02" in n for n in shot_contracts)
    assert len([n for n in names if n.startswith("hero_frame_")]) == 8
    assert len([n for n in names if n.startswith("render_scene_")]) == 4
    assert len([n for n in names if n.startswith("post_scene_")]) == 4
    assert (root / "asset_pack" / "angles" / "hero_01_sprite.png").is_file()


def test_result_is_frozen_and_serializable(demo: tuple[Path, DemoEpisodeResult]) -> None:
    _, result = demo
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(result, "episode_id", "other")
    with pytest.raises(TypeError):
        result.artifacts["x"] = "y"
    doc = result.to_dict()
    assert doc["allow_paid"] is False
    assert doc["artifacts"] == dict(result.artifacts)
    json.dumps(doc)


def test_artifacts_exist_and_match_manifest_digests(demo: tuple[Path, DemoEpisodeResult]) -> None:
    root, result = demo
    manifest = _manifest(root)
    entries = {e["name"]: e for e in manifest["artifacts"]}
    assert set(entries) == set(result.artifacts)
    for name, rel in result.artifacts.items():
        path = root / rel
        assert path.is_file(), rel
        assert not Path(rel).is_absolute()
        assert entries[name]["path"] == rel
        assert entries[name]["sha256"] == _sha(path)
        assert entries[name]["size_bytes"] == path.stat().st_size
    assert result.sha256_manifest == _sha(root / DEMO_MANIFEST_FILENAME)
    assert manifest["allow_paid"] is False
    assert manifest["cost_usd"] == 0.0
    assert manifest["validation_passed"] is True
    assert manifest["scene_ids"] == ["scene_01", "scene_02"]
    on_disk = set(_tree(root))
    assert on_disk == set(result.artifacts.values()) | {DEMO_MANIFEST_FILENAME}


def test_contracts_are_schema_valid(demo: tuple[Path, DemoEpisodeResult]) -> None:
    root, result = demo
    gate = ValidationGate()
    contracts = []
    for name, rel in result.artifacts.items():
        if name.startswith("shot_contract_"):
            doc = json.loads((root / rel).read_text(encoding="utf-8"))
            res = gate.validate_shot_contract(doc)
            assert res.passed, res.errors
            assert doc["budget"]["allow_paid"] is False
            assert doc["resolution"] == {"width": 64, "height": 36}
            contracts.append(doc)
    beats = json.loads((root / "beat_sheet.json").read_text(encoding="utf-8"))
    res = gate.validate_beat_sheet(beats, contracts)
    assert res.passed, res.errors
    assert len(beats["beats"]) == len(contracts) == 4


def test_media_artifacts_have_expected_properties(demo: tuple[Path, DemoEpisodeResult]) -> None:
    root, result = demo
    with wave.open(str(root / result.artifacts["audio_stem"]), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getframerate() == 48000
        assert handle.getsampwidth() == 2
        assert handle.getnframes() == round(3 / 6 * 48000)
    for name, rel in result.artifacts.items():
        if name.startswith(("hero_frame_", "asset_scene_", "asset_hero_")):
            with Image.open(root / rel) as img:
                img.load()
                if name.startswith("hero_frame_"):
                    assert img.size == (64, 36)
    srt = (root / result.artifacts["subtitles_srt"]).read_text(encoding="utf-8")
    assert srt.startswith("1\n00:00:00,")
    assert srt.count(" --> ") == 4
    report = json.loads((root / result.artifacts["validation_gate_report"]).read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert all(c["passed"] for c in report["checks"])
    summary = json.loads((root / result.artifacts["post_recipe_summary"]).read_text(encoding="utf-8"))
    assert summary["allow_paid"] is False
    assert all(s["render_passed"] and s["post_passed"] for s in summary["shots"])


def test_no_host_paths_or_private_terms_in_text_artifacts(demo: tuple[Path, DemoEpisodeResult]) -> None:
    root, _ = demo
    for path in sorted(root.rglob("*")):
        if path.suffix in (".json", ".srt") and path.is_file():
            text = path.read_text(encoding="utf-8")
            assert str(root) not in text
            assert "/tmp" not in text
            assert private_term_hit_count(text) == 0


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #
def test_byte_for_byte_determinism_same_seed(tmp_path: Path) -> None:
    a = tmp_path / "a"
    b = tmp_path / "b"
    ra = generate_demo_episode(a, **SMALL)
    rb = generate_demo_episode(b, **SMALL)
    assert _tree(a) == _tree(b)
    assert ra.sha256_manifest == rb.sha256_manifest
    assert ra.to_dict() | {"output_dir": ""} == rb.to_dict() | {"output_dir": ""}


def test_rerun_into_same_directory_is_idempotent(tmp_path: Path) -> None:
    root = tmp_path / "same"
    first = generate_demo_episode(root, **SMALL)
    before = _tree(root)
    second = generate_demo_episode(root, **SMALL)
    assert _tree(root) == before
    assert first.sha256_manifest == second.sha256_manifest


def test_different_seed_changes_synthetic_assets(tmp_path: Path) -> None:
    a = tmp_path / "s1"
    b = tmp_path / "s2"
    ra = generate_demo_episode(a, seed=1, **SMALL)
    rb = generate_demo_episode(b, seed=2, **SMALL)
    assert _sha(a / ra.artifacts["asset_scene_01_backdrop"]) != _sha(b / rb.artifacts["asset_scene_01_backdrop"])


def test_custom_episode_id(tmp_path: Path) -> None:
    root = tmp_path / "custom"
    result = generate_demo_episode(root, episode_id="demo_ep02", **SMALL)
    assert result.episode_id == "demo_ep02"
    assert result.artifacts["subtitles_srt"] == "subtitles/demo_ep02.srt"
    assert (root / "subtitles" / "demo_ep02.srt").is_file()


# --------------------------------------------------------------------------- #
# Rejections
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("value", [True, 1, "false", None])
def test_allow_paid_rejected(tmp_path: Path, value: Any) -> None:
    root = tmp_path / "paid"
    with pytest.raises(DemoEpisodeError, match="allow_paid"):
        generate_demo_episode(root, allow_paid=value, **SMALL)
    assert not root.exists()


def test_symlinked_output_dir_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(DemoEpisodeError, match="symlink"):
        generate_demo_episode(link, **SMALL)
    assert list(real.iterdir()) == []


def test_dangling_symlink_output_dir_refused(tmp_path: Path) -> None:
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "missing", target_is_directory=True)
    with pytest.raises(DemoEpisodeError, match="symlink"):
        generate_demo_episode(link, **SMALL)


def test_symlinked_ancestor_refused(tmp_path: Path) -> None:
    real = tmp_path / "real_parent"
    real.mkdir()
    link = tmp_path / "parent_link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(DemoEpisodeError, match="symlink"):
        generate_demo_episode(link / "child", **SMALL)
    assert list(real.iterdir()) == []


def test_output_dir_that_is_a_file_refused(tmp_path: Path) -> None:
    target = tmp_path / "afile"
    target.write_text("x", encoding="utf-8")
    with pytest.raises(DemoEpisodeError, match="not a directory"):
        generate_demo_episode(target, **SMALL)


def test_parent_components_refused(tmp_path: Path) -> None:
    with pytest.raises(DemoEpisodeError, match="'\\.\\.'"):
        generate_demo_episode(tmp_path / "x" / ".." / "y", **SMALL)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"width": 63}, "even"),
        ({"height": 35}, "even"),
        ({"width": 0}, "width"),
        ({"height": 8}, "height"),
        ({"width": 4096}, "width"),
        ({"width": 64.0}, "integer"),
        ({"height": True}, "integer"),
        ({"width": "64"}, "integer"),
        ({"fps": 0}, "fps"),
        ({"fps": 61}, "fps"),
        ({"fps": 12.5}, "integer"),
        ({"frames_per_shot": 0}, "frames_per_shot"),
        ({"frames_per_shot": 241}, "frames_per_shot"),
        ({"seed": -1}, "seed"),
        ({"seed": 1.5}, "integer"),
        ({"episode_id": "../bad"}, "episode_id"),
        ({"episode_id": ""}, "episode_id"),
    ],
)
def test_invalid_arguments_rejected(tmp_path: Path, kwargs: dict[str, Any], match: str) -> None:
    root = tmp_path / "bad"
    with pytest.raises(DemoEpisodeError, match=match):
        generate_demo_episode(root, **kwargs)
    assert not root.exists()


def test_demo_episode_error_is_value_error() -> None:
    assert issubclass(DemoEpisodeError, ValueError)


# --------------------------------------------------------------------------- #
# Source hygiene
# --------------------------------------------------------------------------- #
def test_module_exports_and_hygiene() -> None:
    assert set(demo_episode.__all__) >= {"DemoEpisodeResult", "DemoEpisodeError", "generate_demo_episode"}
    for name in demo_episode.__all__:
        assert hasattr(demo_episode, name)
    banned_modules = {"requests", "http", "urllib", "socket", "httpx", "aiohttp"}
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        for token in ("no" + "qa", "type:" + " ignore", "prag" + "ma"):
            assert token not in text
        for token in ("/" + "workspace/", "/" + "home/box/"):
            assert token not in text
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in banned_modules
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned_modules
