"""Tests for the idempotent forward-migrator of ShotContract and SequenceContract."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from animepipe.contract import migration
from animepipe.contract.migration import (
    CONTRACT_VERSIONS,
    LATEST_CONTRACT_VERSION,
    MigrationResult,
    MigrationStep,
    detect_contract_version,
    migrate_sequence_contract,
    migrate_shot_contract,
)
from animepipe.contract.sequence import validate_sequence_contract
from animepipe.contract.validation_gate import ValidationGate
from tests.private_term_hashes import contains_private_term

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "synthetic_3shot"
MODULE_PATH = Path(migration.__file__).resolve()


def _load(name: str) -> dict[str, Any]:
    with (FIXTURES / name).open("r", encoding="utf-8") as fh:
        data: dict[str, Any] = json.load(fh)
    return data


def _shot() -> dict[str, Any]:
    return _load("shot_01_dialogue.json")


def _sequence() -> dict[str, Any]:
    return {
        "sequence_id": "syn_seq_01",
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "shots": [
            {"shot_id": "syn_shot_01_dialogue", "contract_path": "shot_01_dialogue.json"},
            {"shot_id": "syn_shot_02_bridge", "contract_path": "shot_02_bridge.json"},
        ],
        "budget": {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0},
    }


def _v0_shot() -> dict[str, Any]:
    doc = _shot()
    doc["version"] = "v0"
    doc["resolution"] = {"width": 1281, "height": 719}
    doc["post"]["upscale"] = "realesrgan"
    del doc["budget"]
    del doc["fps"]
    return doc


# ------------------------------------------------------------------ exports


def test_exports_are_explicit_and_complete() -> None:
    required = {
        "MigrationStep",
        "MigrationResult",
        "detect_contract_version",
        "migrate_shot_contract",
        "migrate_sequence_contract",
    }
    assert required <= set(migration.__all__)
    for name in migration.__all__:
        assert hasattr(migration, name)
    assert LATEST_CONTRACT_VERSION in CONTRACT_VERSIONS


def test_result_and_step_serialise() -> None:
    result = migrate_shot_contract(_v0_shot())
    assert isinstance(result, MigrationResult)
    assert all(isinstance(s, MigrationStep) for s in result.steps)
    payload = result.to_dict()
    json.dumps(payload)
    assert payload["migrated"] == result.migrated
    payload["migrated"]["shot_id"] = "changed"
    assert result.migrated["shot_id"] != "changed"


# ------------------------------------------------------------------ detection


def test_detect_current_fixture_is_latest() -> None:
    for name in ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json"):
        assert detect_contract_version(_load(name)) == LATEST_CONTRACT_VERSION


def test_detect_v0_shot_by_legacy_shape() -> None:
    assert detect_contract_version(_v0_shot()) == "v0"
    doc = _shot()
    doc["resolution"] = [1920, 1080]
    assert detect_contract_version(doc) == "v0"
    doc = _shot()
    doc["resolution"] = "1920x1080"
    assert detect_contract_version(doc) == "v0"


def test_detect_v1_0_and_v1_1_by_missing_defaults() -> None:
    doc = _shot()
    del doc["budget"]
    assert detect_contract_version(doc) == "v1.0"
    doc = _shot()
    doc["budget"] = {"max_cost_usd": 0}
    assert detect_contract_version(doc) == "v1.1"



def test_detect_explicit_labels_win_and_normalise() -> None:
    for label, expected in (
        ("v0", "v0"),
        ("0.1.0", "v0"),
        ("v1.0", "v1.0"),
        ("1.1", "v1.1"),
        ("v1.1", "v1.1"),
        ("v1.2", LATEST_CONTRACT_VERSION),
        ("latest", LATEST_CONTRACT_VERSION),
    ):
        doc = _shot()
        doc["contract_version"] = label
        assert detect_contract_version(doc) == expected
    doc = _shot()
    doc["schema_version"] = 1.1
    assert detect_contract_version(doc) == "v1.1"


def test_detect_unknown_for_non_objects_and_does_not_mutate() -> None:
    assert detect_contract_version(None) == "unknown"
    assert detect_contract_version([1, 2]) == "unknown"
    doc = _v0_shot()
    before = copy.deepcopy(doc)
    detect_contract_version(doc)
    assert doc == before


def test_detect_sequence_versions() -> None:
    assert detect_contract_version(_sequence()) == LATEST_CONTRACT_VERSION
    seq = _sequence()
    del seq["budget"]
    assert detect_contract_version(seq) == "v1.0"
    seq = _sequence()
    seq["budget"] = {}
    assert detect_contract_version(seq) == "v1.1"
    seq = _sequence()
    seq["shots"] = ["shot_01_dialogue.json"]
    assert detect_contract_version(seq) == "v0"


# ------------------------------------------------------------------ purity


def test_shot_migration_never_mutates_input() -> None:
    doc = _v0_shot()
    before = copy.deepcopy(doc)
    result = migrate_shot_contract(doc)
    assert doc == before
    result.migrated["resolution"]["width"] = 10
    result.migrated["post"]["upscale"] = "none"
    assert doc == before


def test_sequence_migration_never_mutates_input() -> None:
    seq = _sequence()
    seq["shots"] = {"syn_shot_01_dialogue": "shot_01_dialogue.json"}
    del seq["budget"]
    before = copy.deepcopy(seq)
    result = migrate_sequence_contract(seq)
    assert seq == before
    result.migrated["shots"][0]["shot_id"] = "other"
    assert seq == before


def test_current_shot_is_returned_equal_but_not_same_object() -> None:
    doc = _shot()
    result = migrate_shot_contract(doc)
    assert result.migrated == doc
    assert result.migrated is not doc
    assert result.migrated["puppet"] is not doc["puppet"]
    assert result.changed is False
    assert result.steps == []
    assert result.valid is True


def test_non_mapping_input_raises_type_error() -> None:
    with pytest.raises(TypeError):
        migrate_shot_contract([1])
    with pytest.raises(TypeError):
        migrate_sequence_contract("nope")


# ------------------------------------------------------------------ shot migration


def test_v0_shot_migrates_to_valid_latest() -> None:
    result = migrate_shot_contract(_v0_shot())
    out = result.migrated
    assert result.source_version == "v0"
    assert result.target_version == LATEST_CONTRACT_VERSION
    assert result.changed is True
    assert "version" not in out
    assert out["resolution"] == {"width": 1282, "height": 720}
    assert out["post"]["upscale"] == "ffmpeg_lanczos"
    assert out["fps"] == 24
    assert out["budget"] == {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}
    assert result.valid is True, result.errors
    assert ValidationGate().validate_shot_contract(out).passed
    names = [s.step for s in result.steps]
    assert "remove_version_label" in names
    assert "even_resolution" in names
    assert "replace_retired_upscale" in names


def test_resolution_pair_and_string_forms() -> None:
    doc = _shot()
    doc["resolution"] = [1280, 720]
    assert migrate_shot_contract(doc).migrated["resolution"] == {"width": 1280, "height": 720}
    doc["resolution"] = " 640 X 360 "
    assert migrate_shot_contract(doc).migrated["resolution"] == {"width": 640, "height": 360}
    doc["resolution"] = {"width": 1920.0, "height": 1080.0}
    out = migrate_shot_contract(doc).migrated["resolution"]
    assert out == {"width": 1920, "height": 1080}
    assert type(out["width"]) is int


def test_top_level_width_height_become_resolution() -> None:
    doc = _shot()
    del doc["resolution"]
    doc["width"] = 1920
    doc["height"] = 1080
    result = migrate_shot_contract(doc)
    assert result.migrated["resolution"] == {"width": 1920, "height": 1080}
    assert "width" not in result.migrated
    assert result.valid


def test_legacy_key_aliases_are_renamed() -> None:
    doc = _shot()
    doc["duration"] = doc.pop("duration_s")
    doc["frame_rate"] = doc.pop("fps")
    result = migrate_shot_contract(doc)
    assert result.migrated["duration_s"] == 2
    assert result.migrated["fps"] == 24
    assert "duration" not in result.migrated
    assert result.valid


def test_route_alias_is_normalised() -> None:
    doc = _shot()
    doc["route"] = "puppet"
    result = migrate_shot_contract(doc)
    assert result.migrated["route"] == "PuppetRoute"
    assert result.valid


def test_budget_defaults_fill_only_missing_keys() -> None:
    doc = _shot()
    doc["budget"] = {"max_cost_usd": 0}
    out = migrate_shot_contract(doc).migrated
    assert out["budget"]["allow_paid"] is False
    assert out["budget"]["estimated_cost_usd"] == 0
    doc["budget"] = {"allow_paid": True, "max_cost_usd": 1}
    out = migrate_shot_contract(doc).migrated
    assert out["budget"]["allow_paid"] is True


def test_blueprint_execution_mode_default() -> None:
    doc = _load("shot_02_bridge.json")
    if "blueprint" not in doc:
        raise AssertionError("fixture has no blueprint block")
    doc["blueprint"].pop("execution_mode", None)
    result = migrate_shot_contract(doc)
    assert result.migrated["blueprint"]["execution_mode"] == "manual_handoff"


def test_unknown_keys_are_kept_and_reported_invalid() -> None:
    doc = _shot()
    doc["mystery_key"] = 1
    result = migrate_shot_contract(doc)
    assert result.migrated["mystery_key"] == 1
    assert result.valid is False
    assert result.errors


def test_unfixable_resolution_is_left_and_reported() -> None:
    doc = _shot()
    doc["resolution"] = "big"
    result = migrate_shot_contract(doc)
    assert result.migrated["resolution"] == "big"
    assert result.valid is False


# ------------------------------------------------------------------ sequence migration


def test_current_sequence_is_valid_and_unchanged() -> None:
    seq = _sequence()
    result = migrate_sequence_contract(seq)
    assert result.migrated == seq
    assert result.changed is False
    assert result.valid is True, result.errors
    assert validate_sequence_contract(seq, base_dir=FIXTURES, check_files=False).passed


def test_sequence_budget_defaults_and_mapping_shots() -> None:
    seq = _sequence()
    del seq["budget"]
    seq["shots"] = {
        "syn_shot_01_dialogue": "shot_01_dialogue.json",
        "syn_shot_02_bridge": {"contract_path": "shot_02_bridge.json"},
    }
    result = migrate_sequence_contract(seq)
    out = result.migrated
    assert out["budget"] == {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}
    assert out["shots"] == [
        {"shot_id": "syn_shot_01_dialogue", "contract_path": "shot_01_dialogue.json"},
        {"shot_id": "syn_shot_02_bridge", "contract_path": "shot_02_bridge.json"},
    ]
    assert result.source_version == "v0"
    assert result.valid is True, result.errors


def test_sequence_string_and_legacy_entry_keys() -> None:
    seq = _sequence()
    seq["shots"] = [
        "shot_01_dialogue.json",
        {"id": "syn_shot_02_bridge", "path": "shot_02_bridge.json", "budget": {}},
        {"contract_path": "shots/shot_03_hold.json"},
    ]
    out = migrate_sequence_contract(seq).migrated
    assert out["shots"][0] == {
        "shot_id": "shot_01_dialogue",
        "contract_path": "shot_01_dialogue.json",
    }
    assert out["shots"][1]["shot_id"] == "syn_shot_02_bridge"
    assert out["shots"][1]["contract_path"] == "shot_02_bridge.json"
    assert out["shots"][1]["budget"]["allow_paid"] is False
    assert out["shots"][2]["shot_id"] == "shot_03_hold"


def test_sequence_resolution_and_fps_alias_and_cue_default() -> None:
    seq = _sequence()
    seq["resolution"] = "1921x1080"
    seq["frame_rate"] = seq.pop("fps")
    seq["audio_bed_cues"] = [{"cue_id": "bed_01", "path": "audio/bed.wav"}]
    result = migrate_sequence_contract(seq)
    out = result.migrated
    assert out["resolution"] == {"width": 1922, "height": 1080}
    assert out["fps"] == 24
    assert out["audio_bed_cues"][0]["start_offset_s"] == 0
    assert result.valid is True, result.errors


def test_sequence_version_label_removed() -> None:
    seq = _sequence()
    seq["contract_version"] = "v1.1"
    result = migrate_sequence_contract(seq)
    assert result.source_version == "v1.1"
    assert "contract_version" not in result.migrated
    assert result.valid


# ------------------------------------------------------------------ idempotence


def _shot_variants() -> list[dict[str, Any]]:
    variants = [_shot(), _v0_shot()]
    doc = _shot()
    doc["resolution"] = [1281, 719]
    doc["budget"] = {}
    variants.append(doc)
    doc = _shot()
    doc["duration"] = doc.pop("duration_s")
    doc["contract_version"] = "v1.0"
    variants.append(doc)
    doc = _shot()
    doc["mystery_key"] = {"nested": [1, 2]}
    variants.append(doc)
    return variants


def test_shot_migration_is_idempotent() -> None:
    for doc in _shot_variants():
        first = migrate_shot_contract(doc)
        second = migrate_shot_contract(first.migrated)
        assert second.migrated == first.migrated
        assert second.steps == []
        assert second.changed is False
        assert second.valid == first.valid


def test_sequence_migration_is_idempotent() -> None:
    variants = [_sequence()]
    seq = _sequence()
    seq["shots"] = ["shot_01_dialogue.json", {"path": "shot_02_bridge.json"}]
    del seq["budget"]
    seq["resolution"] = [1921, 1081]
    variants.append(seq)
    seq = _sequence()
    seq["shots"] = {"a": "shot_01_dialogue.json"}
    seq["version"] = "v0"
    variants.append(seq)
    for doc in variants:
        first = migrate_sequence_contract(doc)
        second = migrate_sequence_contract(first.migrated)
        assert second.migrated == first.migrated
        assert second.steps == []
        assert second.changed is False


def test_migrated_latest_detects_as_latest() -> None:
    out = migrate_shot_contract(_v0_shot()).migrated
    assert detect_contract_version(out) == LATEST_CONTRACT_VERSION


# ------------------------------------------------------------------ guardrails


def test_module_has_no_network_imports_or_private_terms() -> None:
    import ast

    source = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in banned
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned
    for path in (MODULE_PATH, Path(__file__).resolve()):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        for retired in ("anim" + "pipe", "Shot" + "Manifest", "Sheet" + "Manifest"):
            assert retired not in text
        assert ("/" + "workspace" + "/") not in text
        assert ("/" + "home" + "/" + "box" + "/") not in text
