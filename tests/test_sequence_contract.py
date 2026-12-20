"""Offline tests for SequenceContract (schema, loader, semantic checks, canonical JSON)."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from typing import Any, cast
import pytest
from jsonschema import Draft202012Validator

from animepipe.contract import sequence as seq_mod
from animepipe.contract.sequence import (
    SequenceContract,
    canonical_sequence_json,
    load_sequence_contract,
    validate_sequence_contract,
)
from animepipe.contract.validation_gate import SCHEMA_DIR, load_schema

ROOT = Path(__file__).resolve().parents[1]
SYN = ROOT / "tests" / "fixtures" / "synthetic_3shot"
SHOT_FILES = ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json")
SHOT_IDS = ("syn_shot_01_dialogue", "syn_shot_02_bridge", "syn_shot_03_hold")


@pytest.fixture()
def seq_dir(tmp_path: Path) -> Path:
    """Copy of the synthetic 3-shot fixture so tests can edit contracts freely."""
    dst = tmp_path / "seq"
    shutil.copytree(SYN, dst)
    return dst


def _doc(**overrides) -> dict:
    doc = {
        "sequence_id": "syn_sequence_01",
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "shots": [
            {"shot_id": sid, "contract_path": fname, "scene_id": "scene_01"}
            for sid, fname in zip(SHOT_IDS, SHOT_FILES)
        ],
    }
    doc.update(overrides)
    return doc


def _write(seq_dir: Path, doc: dict, name: str = "sequence_contract.json") -> Path:
    path = seq_dir / name
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


def _edit_shot(seq_dir: Path, fname: str, **changes) -> None:
    path = seq_dir / fname
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _errors(seq_dir: Path, doc: dict, check_files: bool = True) -> list[str]:
    return SequenceContract(doc, seq_dir).validate(check_files=check_files).errors


# ----------------------------------------------------------------------- schema
def test_schema_is_draft_2020_12_and_valid_metaschema():
    schema = load_schema("sequence_contract")
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["title"] == "SequenceContract"
    Draft202012Validator.check_schema(schema)
    assert (SCHEMA_DIR / "sequence_contract.schema.json").is_file()


def test_schema_declares_expected_fields():
    schema = load_schema("sequence_contract")
    assert set(schema["required"]) == {"sequence_id", "fps", "resolution", "shots"}
    assert {"audio_bed_cues", "asset_pack_refs", "budget"} <= set(schema["properties"])
    entry = schema["$defs"]["shot_entry"]
    assert set(entry["required"]) == {"shot_id", "contract_path"}
    assert {"scene_id", "transition_in", "transition_out", "audio_bed_cues", "asset_pack_refs", "budget"} <= set(
        entry["properties"]
    )


# ------------------------------------------------------------------- happy path
def test_valid_sequence_passes(seq_dir: Path):
    res = load_sequence_contract(_write(seq_dir, _doc())).validate()
    assert res.passed, res.errors
    assert res.errors == []
    assert res.resolved_contract_paths == [str((seq_dir / f).resolve()) for f in SHOT_FILES]
    assert res.to_dict()["passed"] is True


def test_valid_sequence_with_all_optional_fields_passes(seq_dir: Path):
    (seq_dir / "bed.wav").write_bytes((seq_dir / "audio" / "shot1_dialogue.wav").read_bytes())
    doc = _doc(
        asset_pack_refs=["asset_pack"],
        budget={"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0},
        audio_bed_cues=[
            {"cue_id": "bed_01", "path": "bed.wav", "start_shot_id": SHOT_IDS[0], "end_shot_id": SHOT_IDS[2]}
        ],
    )
    for shot in doc["shots"]:
        shot.update(transition_in="cut", transition_out="cut", asset_pack_refs=["asset_pack/sheet.json"])
    res = SequenceContract(doc, seq_dir).validate()
    assert res.passed, res.errors


def test_module_level_validate_accepts_path_and_dict(seq_dir: Path):
    path = _write(seq_dir, _doc())
    assert validate_sequence_contract(path).passed
    assert validate_sequence_contract(_doc(), base_dir=seq_dir).passed


def test_relative_paths_resolve_against_sequence_dir_from_other_cwd(seq_dir: Path, tmp_path: Path):
    path = _write(seq_dir, _doc())
    other = tmp_path / "elsewhere"
    other.mkdir()
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    code = (
        "import json,sys;from animepipe.contract.sequence import load_sequence_contract;"
        "r=load_sequence_contract(sys.argv[1]).validate();print(json.dumps(r.to_dict()))"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code, os.path.relpath(path, other)],
        cwd=other, env=env, capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["passed"] is True


# ------------------------------------------------------------------ load errors
def test_load_missing_file(tmp_path: Path):
    with pytest.raises(ValueError, match="not found"):
        SequenceContract.load(tmp_path / "nope.json")


def test_load_invalid_json(seq_dir: Path):
    bad = seq_dir / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not readable JSON"):
        SequenceContract.load(bad)


def test_load_non_object_json(seq_dir: Path):
    bad = seq_dir / "arr.json"
    bad.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        SequenceContract.load(bad)


# ---------------------------------------------------------------- schema errors
@pytest.mark.parametrize("key", ["sequence_id", "fps", "resolution", "shots"])
def test_missing_required_top_level_key(seq_dir: Path, key: str):
    doc = _doc()
    del doc[key]
    errs = _errors(seq_dir, doc)
    assert errs and all(e.startswith("schema:sequence_contract") for e in errs)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(shots=[]),
        lambda d: d.update(extra_key=1),
        lambda d: d.update(sequence_id="bad id"),
        lambda d: d.update(fps=0),
        lambda d: d.update(fps=24.5),
        lambda d: d["resolution"].update(width=1921),
        lambda d: d["shots"][0].pop("contract_path"),
        lambda d: d["shots"][0].update(contract_path=""),
        lambda d: d["shots"][0].update(transition_in="fade"),
        lambda d: d["shots"][0].update(unknown=True),
        lambda d: d.update(budget={"allow_paid": False, "max_cost_usd": -1}),
        lambda d: d.update(asset_pack_refs=["asset_pack", "asset_pack"]),
        lambda d: d.update(audio_bed_cues=[{"cue_id": "c1"}]),
    ],
)
def test_schema_rejects_invalid_documents(seq_dir: Path, mutate):
    doc = _doc()
    mutate(doc)
    errs = _errors(seq_dir, doc)
    assert errs and all(e.startswith("schema:sequence_contract") for e in errs)


def test_non_object_document_fails_schema(seq_dir: Path):
    res = SequenceContract(cast(Any, []), seq_dir).validate()
    assert not res.passed and res.errors[0].startswith("schema:sequence_contract")


# ------------------------------------------------------------- duplicate shots
def test_duplicate_shot_id_reported(seq_dir: Path):
    doc = _doc()
    doc["shots"][2] = {"shot_id": SHOT_IDS[0], "contract_path": SHOT_FILES[0], "scene_id": "scene_01"}
    errs = _errors(seq_dir, doc)
    assert any(e.startswith("duplicate_shot_id") and SHOT_IDS[0] in e for e in errs)


# ------------------------------------------------------- missing contract paths
def test_missing_relative_contract_path_reported(seq_dir: Path):
    doc = _doc()
    doc["shots"][1]["contract_path"] = "does_not_exist.json"
    errs = _errors(seq_dir, doc)
    assert any(e.startswith("missing_contract") and "does_not_exist.json" in e for e in errs)


def test_missing_contract_is_warning_when_files_not_checked(seq_dir: Path):
    doc = _doc()
    doc["shots"][1]["contract_path"] = "does_not_exist.json"
    res = SequenceContract(doc, seq_dir).validate(check_files=False)
    assert res.passed
    assert any("not checked" in w for w in res.warnings)


def test_missing_contract_in_subfolder_relative_path(seq_dir: Path):
    sub = seq_dir / "manifests"
    sub.mkdir()
    doc = _doc()
    for shot, fname in zip(doc["shots"], SHOT_FILES):
        shot["contract_path"] = f"../{fname}"
    assert SequenceContract(doc, sub).validate().passed
    doc["shots"][0]["contract_path"] = "../missing.json"
    assert any(e.startswith("missing_contract") for e in SequenceContract(doc, sub).validate().errors)


def test_contract_file_with_invalid_json(seq_dir: Path):
    (seq_dir / SHOT_FILES[0]).write_text("{broken", encoding="utf-8")
    assert any("cannot read" in e for e in _errors(seq_dir, _doc()))


def test_contract_file_that_is_json_array(seq_dir: Path):
    (seq_dir / SHOT_FILES[0]).write_text("[]", encoding="utf-8")
    assert any("must be a JSON object" in e for e in _errors(seq_dir, _doc()))


def test_invalid_shot_contract_reported(seq_dir: Path):
    _edit_shot(seq_dir, SHOT_FILES[1], route="NotARoute")
    errs = _errors(seq_dir, _doc())
    assert any(e.startswith("shot_contract: shots[1]") for e in errs)


def test_shot_id_mismatch_with_contract(seq_dir: Path):
    doc = _doc()
    doc["shots"][0]["shot_id"] = "other_id"
    assert any(e.startswith("shot_id_mismatch") for e in _errors(seq_dir, doc))


def test_fps_and_resolution_mismatch(seq_dir: Path):
    _edit_shot(seq_dir, SHOT_FILES[2], fps=30)
    errs = _errors(seq_dir, _doc())
    assert any(e.startswith("format_mismatch") and "fps" in e for e in errs)
    doc = _doc(resolution={"width": 1280, "height": 720})
    errs = _errors(seq_dir, doc)
    assert sum(e.startswith("format_mismatch") and "resolution" in e for e in errs) >= 3


# ---------------------------------------------------------- AssetPack checks
def _second_pack(seq_dir: Path) -> str:
    shutil.copytree(seq_dir / "asset_pack", seq_dir / "asset_pack_b")
    return "asset_pack_b"


def test_declared_asset_pack_ref_mismatch(seq_dir: Path):
    other = _second_pack(seq_dir)
    doc = _doc(asset_pack_refs=[other])
    errs = _errors(seq_dir, doc)
    assert sum(e.startswith("asset_pack_consistency") and "not in the declared" in e for e in errs) == 3


def test_shot_level_asset_pack_ref_must_be_in_sequence_refs(seq_dir: Path):
    other = _second_pack(seq_dir)
    doc = _doc(asset_pack_refs=["asset_pack"])
    doc["shots"][1]["asset_pack_refs"] = [other]
    errs = _errors(seq_dir, doc)
    assert any("not listed in sequence asset_pack_refs" in e for e in errs)
    assert any("not in the declared asset_pack_refs" in e for e in errs)


def test_missing_asset_pack_ref_on_disk(seq_dir: Path):
    doc = _doc(asset_pack_refs=["no_such_pack"])
    assert any("asset_pack_refs[0] not found" in e for e in _errors(seq_dir, doc))
    doc = _doc()
    doc["shots"][0]["asset_pack_refs"] = ["no_such_pack"]
    assert any("shots[0].asset_pack_refs[0] not found" in e for e in _errors(seq_dir, doc))


def test_cross_shot_pack_mix_within_scene_without_refs(seq_dir: Path):
    other = _second_pack(seq_dir)
    _edit_shot(seq_dir, SHOT_FILES[1], asset_pack=other)
    errs = _errors(seq_dir, _doc())
    assert any("mixes AssetPacks" in e for e in errs)


def test_cross_shot_pack_mix_allowed_when_declared(seq_dir: Path):
    other = _second_pack(seq_dir)
    _edit_shot(seq_dir, SHOT_FILES[1], asset_pack=other)
    res = SequenceContract(_doc(asset_pack_refs=["asset_pack", other]), seq_dir).validate()
    assert res.passed, res.errors


def test_cross_shot_pack_mix_across_scenes_ok(seq_dir: Path):
    other = _second_pack(seq_dir)
    _edit_shot(seq_dir, SHOT_FILES[2], asset_pack=other)
    doc = _doc()
    doc["shots"][2]["scene_id"] = "scene_02"
    res = SequenceContract(doc, seq_dir).validate()
    assert res.passed, res.errors


def test_sheet_json_ref_matches_pack_dir(seq_dir: Path):
    res = SequenceContract(_doc(asset_pack_refs=["asset_pack/sheet.json"]), seq_dir).validate()
    assert res.passed, res.errors


# ------------------------------------------------------------- scene ordering
def test_scene_reentry_is_rejected(seq_dir: Path):
    doc = _doc()
    doc["shots"][0]["scene_id"] = "scene_01"
    doc["shots"][1]["scene_id"] = "scene_02"
    doc["shots"][2]["scene_id"] = "scene_01"
    assert any(e.startswith("scene_order") for e in _errors(seq_dir, doc))


def test_contiguous_scenes_pass(seq_dir: Path):
    doc = _doc()
    doc["shots"][2]["scene_id"] = "scene_02"
    assert SequenceContract(doc, seq_dir).validate().passed


def test_scene_id_optional_everywhere(seq_dir: Path):
    doc = _doc()
    for shot in doc["shots"]:
        del shot["scene_id"]
    assert SequenceContract(doc, seq_dir).validate().passed


# ------------------------------------------------------------- transitions
def test_transition_mismatch_between_neighbours(seq_dir: Path):
    doc = _doc()
    doc["shots"][0]["transition_out"] = "whip_pan"
    doc["shots"][1]["transition_in"] = "cut"
    assert any(e.startswith("transition_mismatch") for e in _errors(seq_dir, doc))
    doc["shots"][1]["transition_in"] = "whip_pan"
    assert SequenceContract(doc, seq_dir).validate().passed


# ------------------------------------------------------------------ audio beds
def test_audio_bed_unknown_shot_and_reversed_range(seq_dir: Path):
    (seq_dir / "bed.wav").write_bytes(b"x")
    doc = _doc(audio_bed_cues=[{"cue_id": "b1", "path": "bed.wav", "start_shot_id": "ghost"}])
    assert any("is not a shot_id" in e for e in _errors(seq_dir, doc))
    doc = _doc(
        audio_bed_cues=[
            {"cue_id": "b1", "path": "bed.wav", "start_shot_id": SHOT_IDS[2], "end_shot_id": SHOT_IDS[0]}
        ]
    )
    assert any("comes after" in e for e in _errors(seq_dir, doc))


def test_audio_bed_duplicate_cue_id_and_missing_file(seq_dir: Path):
    doc = _doc(audio_bed_cues=[{"cue_id": "b1", "path": "missing.wav"}, {"cue_id": "b1", "path": "missing.wav"}])
    errs = _errors(seq_dir, doc)
    assert any("duplicate cue_id" in e for e in errs)
    assert sum("path not found" in e for e in errs) == 2
    assert not any("path not found" in e for e in _errors(seq_dir, doc, check_files=False))


def test_shot_level_audio_bed_cue_checked(seq_dir: Path):
    doc = _doc()
    doc["shots"][0]["audio_bed_cues"] = [{"cue_id": "b1", "path": "missing.wav"}]
    assert any("shots[0].audio_bed_cues[0].path not found" in e for e in _errors(seq_dir, doc))


# --------------------------------------------------------------------- budget
@pytest.mark.parametrize("key", ["estimated_cost_usd", "max_cost_usd"])
def test_sequence_budget_above_zero_rejected_when_not_paid(seq_dir: Path, key: str):
    doc = _doc(budget={key: 1.5})
    assert any(e.startswith("budget_gate: budget") for e in _errors(seq_dir, doc))
    doc = _doc(budget={key: 1.5, "allow_paid": False})
    assert any(e.startswith("budget_gate") for e in _errors(seq_dir, doc))


def test_shot_entry_budget_above_zero_rejected_when_not_paid(seq_dir: Path):
    doc = _doc()
    doc["shots"][1]["budget"] = {"estimated_cost_usd": 2}
    assert any("shots[1].budget" in e for e in _errors(seq_dir, doc))


def test_budget_allowed_when_paid_within_max(seq_dir: Path):
    doc = _doc(budget={"allow_paid": True, "max_cost_usd": 5, "estimated_cost_usd": 2})
    assert SequenceContract(doc, seq_dir).validate().passed
    doc = _doc(budget={"allow_paid": True, "max_cost_usd": 1, "estimated_cost_usd": 2})
    assert any("exceeds max_cost_usd" in e for e in _errors(seq_dir, doc))


def test_shot_contract_budget_above_zero_rejected(seq_dir: Path):
    _edit_shot(seq_dir, SHOT_FILES[0], budget={"allow_paid": False, "max_cost_usd": 3, "estimated_cost_usd": 0})
    assert any("ShotContract budget max_cost_usd" in e for e in _errors(seq_dir, _doc()))


# ------------------------------------------------------- canonical serialization
def test_canonical_json_is_deterministic_and_sorted(seq_dir: Path):
    doc = _doc(asset_pack_refs=["asset_pack"])
    a = SequenceContract(copy.deepcopy(doc), seq_dir).canonical_json()
    reordered = dict(reversed(list(doc.items())))
    b = SequenceContract(reordered, seq_dir).canonical_json()
    assert a == b
    assert a.endswith("\n")
    parsed = json.loads(a)
    assert list(parsed) == sorted(parsed)
    assert [s["shot_id"] for s in parsed["shots"]] == list(SHOT_IDS)
    assert canonical_sequence_json(doc, seq_dir) == a


def test_canonical_json_rewrites_absolute_paths_relative(seq_dir: Path):
    (seq_dir / "bed.wav").write_bytes(b"x")
    doc = _doc(asset_pack_refs=[str((seq_dir / "asset_pack").resolve())])
    doc["shots"][0]["contract_path"] = str((seq_dir / SHOT_FILES[0]).resolve())
    doc["audio_bed_cues"] = [{"cue_id": "b1", "path": str((seq_dir / "bed.wav").resolve())}]
    doc["shots"][1]["asset_pack_refs"] = [str((seq_dir / "asset_pack").resolve())]
    original = copy.deepcopy(doc)
    text = SequenceContract(doc, seq_dir).canonical_json()
    assert doc == original  # input not mutated
    assert "/" + "workspace" + "/" not in text
    assert str(seq_dir.resolve()) not in text
    parsed = json.loads(text)
    assert parsed["shots"][0]["contract_path"] == SHOT_FILES[0]
    assert parsed["asset_pack_refs"] == ["asset_pack"]
    assert parsed["audio_bed_cues"][0]["path"] == "bed.wav"
    assert parsed["shots"][1]["asset_pack_refs"] == ["asset_pack"]
    assert SequenceContract(parsed, seq_dir).validate().passed


def test_canonical_json_absolute_path_outside_base_is_relative(seq_dir: Path, tmp_path: Path):
    outside = tmp_path / "outside.json"
    doc = _doc()
    doc["shots"][0]["contract_path"] = str(outside)
    parsed = json.loads(SequenceContract(doc, seq_dir).canonical_json())
    assert parsed["shots"][0]["contract_path"] == "../outside.json"


def test_canonical_json_keeps_relative_paths_and_normalizes_backslashes(seq_dir: Path):
    doc = _doc()
    doc["shots"][0]["contract_path"] = "sub\\shot.json"
    parsed = json.loads(SequenceContract(doc, seq_dir).canonical_json())
    assert parsed["shots"][0]["contract_path"] == "sub/shot.json"
    assert parsed["shots"][1]["contract_path"] == SHOT_FILES[1]


def test_resolved_contract_paths_empty_for_malformed_shots(seq_dir: Path):
    assert SequenceContract({"shots": "nope"}, seq_dir).resolved_contract_paths() == []
    assert SequenceContract({}, seq_dir).resolved_contract_paths() == []


def test_module_exports_public_names():
    for name in seq_mod.__all__:
        assert hasattr(seq_mod, name)
