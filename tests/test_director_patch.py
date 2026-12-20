"""Offline tests for animepipe.contract.director_patch (DirectorRevision patch applier)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from animepipe.contract import director_patch as dp
from animepipe.contract.director_patch import (
    DirectorPatchError,
    DirectorRevision,
    NoteAmendment,
    PromptAmendment,
    apply_director_revision,
    apply_director_revisions,
    canonical_contract_json,
    contract_fingerprint,
    parse_director_revision,
)
from animepipe.contract.validation_gate import ValidationGate

GATE = ValidationGate()


def _post(**over: Any) -> dict[str, Any]:
    post: dict[str, Any] = {
        "strip_ai_audio": True,
        "dedup_frames": False,
        "hit_stop": None,
        "impact_flash": None,
        "camera_shake": None,
        "upscale": "none",
        "grade": "elden_dark_fantasy",
        "loudnorm": True,
    }
    post.update(over)
    return post


def puppet_contract(**puppet: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {"mode": "parallax", "camera_pan_px": 100, "blink_hold_s": 0.2}
    cfg.update(puppet)
    return {
        "shot_id": "syn_shot_p1",
        "route": "PuppetRoute",
        "duration_s": 4,
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "cadence": "on_2s",
        "screen_direction": "L_to_R",
        "transition": "cut",
        "asset_pack": "asset_pack",
        "seed": 7,
        "puppet": cfg,
        "post": _post(hit_stop={"timestamp_s": 1.0, "hold_frames": 2}),
        "budget": {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0},
    }


def blueprint_contract(prompt: str = "wide shot, slow move") -> dict[str, Any]:
    return {
        "shot_id": "syn_shot_b1",
        "route": "BlueprintRoute",
        "duration_s": 5,
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "cadence": "on_2s",
        "screen_direction": "neutral",
        "transition": "cut",
        "asset_pack": "asset_pack",
        "seed": 9,
        "blueprint": {
            "control_mode": "image_to_video",
            "execution_mode": "manual_handoff",
            "provider": "grok_imagine",
            "prompt": prompt,
        },
        "post": _post(),
        "budget": {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0},
    }


def rev(shot_id: str = "syn_shot_p1", **kw: Any) -> DirectorRevision:
    return DirectorRevision(revision_id=kw.pop("revision_id", "rev_01"), shot_id=shot_id, **kw)


def assert_valid(contract: dict[str, Any]) -> None:
    res = GATE.validate_shot_contract(contract)
    assert res.passed, res.errors


@pytest.fixture(autouse=True)
def _fixtures_are_valid() -> None:
    assert_valid(puppet_contract())
    assert_valid(blueprint_contract())


# ---------------------------------------------------------------- public surface
def test_public_symbols_exported() -> None:
    for name in dp.__all__:
        assert hasattr(dp, name)
    assert "apply_director_revision" in dp.__all__
    assert "DirectorRevision" in dp.__all__


# ---------------------------------------------------------------- timing
def test_timing_delta_positive() -> None:
    src = puppet_contract()
    out = apply_director_revision(src, rev(duration_delta_s=1.5))
    assert out.contract["duration_s"] == 5.5
    assert_valid(out.contract)
    op = out.audit_log["operations"][0]
    assert (op["op"], op["path"], op["before"], op["after"], op["index"]) == ("timing_delta", "duration_s", 4, 5.5, 0)


def test_timing_delta_negative_keeps_int() -> None:
    out = apply_director_revision(puppet_contract(), rev(duration_delta_s=-1))
    assert out.contract["duration_s"] == 3
    assert isinstance(out.contract["duration_s"], int)


@pytest.mark.parametrize("delta", [-4, -10, 11.5])
def test_timing_delta_out_of_range_rejected(delta: float) -> None:
    with pytest.raises(DirectorPatchError, match="duration_s would become"):
        apply_director_revision(puppet_contract(), rev(duration_delta_s=delta))


def test_cadence_change() -> None:
    out = apply_director_revision(puppet_contract(), rev(cadence="on_3s"))
    assert out.contract["cadence"] == "on_3s"
    assert out.audit_log["operations"][0]["op"] == "timing_cadence"


def test_invalid_cadence_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="cadence"):
        rev(cadence="on_4s")


# ---------------------------------------------------------------- holds
def test_hold_extension_adds_duration() -> None:
    out = apply_director_revision(puppet_contract(), rev(hold_extension_s=0.5))
    assert out.contract["duration_s"] == 4.5
    assert out.audit_log["operations"][0]["op"] == "hold_extension"


def test_timing_delta_and_hold_extension_combined() -> None:
    out = apply_director_revision(puppet_contract(), rev(duration_delta_s=-1, hold_extension_s=2))
    assert out.contract["duration_s"] == 5
    ops = out.audit_log["operations"]
    assert [o["op"] for o in ops] == ["timing_delta", "hold_extension"]
    assert ops[0]["after"] == 3 and ops[1]["before"] == 3 and ops[1]["after"] == 5


def test_negative_hold_extension_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="hold_extension_s"):
        rev(hold_extension_s=-0.1)


def test_hit_stop_hold_frames_extension() -> None:
    out = apply_director_revision(puppet_contract(), rev(hit_stop_hold_frames_delta=1))
    assert out.contract["post"]["hit_stop"]["hold_frames"] == 3
    assert_valid(out.contract)


def test_hit_stop_hold_frames_beyond_schema_max_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="hold_frames"):
        apply_director_revision(puppet_contract(), rev(hit_stop_hold_frames_delta=2))


def test_hit_stop_hold_frames_requires_existing_hit_stop() -> None:
    with pytest.raises(DirectorPatchError, match="post.hit_stop"):
        apply_director_revision(blueprint_contract(), rev("syn_shot_b1", hit_stop_hold_frames_delta=1))


def test_hit_stop_delta_must_be_int() -> None:
    with pytest.raises(DirectorPatchError, match="integer"):
        rev(hit_stop_hold_frames_delta=1.5)


def test_blink_hold_extension() -> None:
    out = apply_director_revision(puppet_contract(), rev(blink_hold_delta_s=0.1))
    assert out.contract["puppet"]["blink_hold_s"] == pytest.approx(0.3)
    assert_valid(out.contract)


def test_blink_hold_non_positive_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="blink_hold_s"):
        apply_director_revision(puppet_contract(), rev(blink_hold_delta_s=-0.2))


def test_blink_hold_requires_field() -> None:
    src = puppet_contract()
    del src["puppet"]["blink_hold_s"]
    with pytest.raises(DirectorPatchError, match="blink_hold_s"):
        apply_director_revision(src, rev(blink_hold_delta_s=0.1))


# ---------------------------------------------------------------- camera speed
def test_camera_speed_scales_scalar_pan() -> None:
    out = apply_director_revision(puppet_contract(), rev(camera_speed_factor=1.5))
    assert out.contract["puppet"]["camera_pan_px"] == 150
    assert out.audit_log["operations"][0]["path"] == "puppet.camera_pan_px"


def test_camera_speed_scales_pair_pan() -> None:
    src = puppet_contract(camera_pan_px=[40, -20])
    out = apply_director_revision(src, rev(camera_speed_factor=0.5))
    assert out.contract["puppet"]["camera_pan_px"] == [20, -10]
    assert_valid(out.contract)


@pytest.mark.parametrize("factor", [0, -1, float("inf"), float("nan")])
def test_camera_speed_bad_factor_rejected(factor: float) -> None:
    with pytest.raises(DirectorPatchError, match="camera_speed_factor"):
        rev(camera_speed_factor=factor)


def test_camera_speed_requires_pan_field() -> None:
    src = puppet_contract()
    del src["puppet"]["camera_pan_px"]
    with pytest.raises(DirectorPatchError, match="camera_pan_px"):
        apply_director_revision(src, rev(camera_speed_factor=2))


def test_camera_speed_on_blueprint_route_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="camera_pan_px"):
        apply_director_revision(blueprint_contract(), rev("syn_shot_b1", camera_speed_factor=2))


def test_bool_is_not_a_number() -> None:
    with pytest.raises(DirectorPatchError, match="number"):
        rev(duration_delta_s=True)


# ---------------------------------------------------------------- grade
@pytest.mark.parametrize("grade", ["none", "elden_dark_fantasy"])
def test_grade_shift(grade: str) -> None:
    out = apply_director_revision(puppet_contract(), rev(grade=grade))
    assert out.contract["post"]["grade"] == grade
    assert_valid(out.contract)


def test_grade_noop_marked_unchanged() -> None:
    out = apply_director_revision(puppet_contract(), rev(grade="elden_dark_fantasy"))
    assert out.audit_log["operations"][0]["changed"] is False
    assert out.audit_log["changed"] is False


def test_invalid_grade_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="grade"):
        rev(grade="sepia")


# ---------------------------------------------------------------- prompt amendments
@pytest.mark.parametrize(
    ("mode", "text", "expected"),
    [
        ("replace", "close shot", "close shot"),
        ("append", "slow push", "wide shot, slow move slow push"),
        ("prepend", "night", "night wide shot, slow move"),
        ("remove", ", slow move", "wide shot"),
    ],
)
def test_prompt_amendment_modes(mode: str, text: str, expected: str) -> None:
    out = apply_director_revision(
        blueprint_contract(), rev("syn_shot_b1", prompt_amendment=PromptAmendment(mode, text))
    )
    assert out.contract["blueprint"]["prompt"] == expected
    assert out.audit_log["operations"][0]["op"] == "prompt_amendment"
    assert_valid(out.contract)


def test_prompt_append_to_empty_prompt() -> None:
    out = apply_director_revision(
        blueprint_contract(""), rev("syn_shot_b1", prompt_amendment=PromptAmendment("append", "dawn"))
    )
    assert out.contract["blueprint"]["prompt"] == "dawn"


def test_prompt_custom_separator() -> None:
    out = apply_director_revision(
        blueprint_contract(), rev("syn_shot_b1", prompt_amendment=PromptAmendment("append", "rain", ", "))
    )
    assert out.contract["blueprint"]["prompt"] == "wide shot, slow move, rain"


def test_prompt_remove_missing_text_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="not found"):
        apply_director_revision(
            blueprint_contract(), rev("syn_shot_b1", prompt_amendment=PromptAmendment("remove", "absent"))
        )


def test_prompt_amendment_on_puppet_route_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="blueprint"):
        apply_director_revision(puppet_contract(), rev(prompt_amendment=PromptAmendment("replace", "x")))


def test_prompt_bad_mode_and_empty_remove_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="mode"):
        PromptAmendment("rewrite", "x")
    with pytest.raises(DirectorPatchError, match="non-empty"):
        PromptAmendment("remove", "")
    with pytest.raises(DirectorPatchError, match="string"):
        PromptAmendment("replace", 5)
    with pytest.raises(DirectorPatchError, match="separator"):
        PromptAmendment("append", "x", 3)


def test_prompt_amendment_type_checked() -> None:
    with pytest.raises(DirectorPatchError, match="PromptAmendment"):
        rev(prompt_amendment={"mode": "replace", "text": "x"})


# ---------------------------------------------------------------- notes
def test_note_amendments_go_to_audit_only() -> None:
    notes = (NoteAmendment("n1", "hold longer on the end pose", "hold"), NoteAmendment("n2", "check grade"))
    src = puppet_contract()
    out = apply_director_revision(src, rev(note_amendments=notes))
    assert out.contract == src
    assert out.audit_log["notes"] == [n.to_dict() for n in notes]
    assert [o["op"] for o in out.audit_log["operations"]] == ["note_amendment", "note_amendment"]
    assert "notes" not in out.contract
    assert_valid(out.contract)


def test_note_validation() -> None:
    with pytest.raises(DirectorPatchError, match="note_id"):
        NoteAmendment("bad id", "x")
    with pytest.raises(DirectorPatchError, match="non-empty"):
        NoteAmendment("n1", "  ")
    with pytest.raises(DirectorPatchError, match="category"):
        NoteAmendment("n1", "x", "story")
    with pytest.raises(DirectorPatchError, match="duplicate"):
        rev(note_amendments=(NoteAmendment("n1", "a"), NoteAmendment("n1", "b")))
    with pytest.raises(DirectorPatchError, match="sequence"):
        rev(note_amendments="n1")
    with pytest.raises(DirectorPatchError, match="NoteAmendment"):
        rev(note_amendments=({"note_id": "n1", "text": "a"},))


# ---------------------------------------------------------------- revision validation
def test_revision_requires_changes() -> None:
    with pytest.raises(DirectorPatchError, match="no changes"):
        rev()
    with pytest.raises(DirectorPatchError, match="no changes"):
        rev(reason="just a comment")


def test_revision_id_validation() -> None:
    with pytest.raises(DirectorPatchError, match="revision_id"):
        DirectorRevision(revision_id="", shot_id="syn_shot_p1", grade="none")
    with pytest.raises(DirectorPatchError, match="shot_id"):
        DirectorRevision(revision_id="r", shot_id="bad id", grade="none")
    with pytest.raises(DirectorPatchError, match="reason"):
        rev(grade="none", reason=3)


def test_shot_id_mismatch_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="targets shot_id"):
        apply_director_revision(puppet_contract(), rev("other_shot", grade="none"))


def test_revision_roundtrip_to_dict() -> None:
    r = rev(
        duration_delta_s=1,
        cadence="on_1s",
        camera_speed_factor=2,
        grade="none",
        hold_extension_s=0.5,
        hit_stop_hold_frames_delta=1,
        blink_hold_delta_s=0.1,
        note_amendments=(NoteAmendment("n1", "text"),),
        reason="pacing",
    )
    assert parse_director_revision(json.loads(json.dumps(r.to_dict()))) == r
    rb = DirectorRevision(
        revision_id="rb", shot_id="syn_shot_b1", prompt_amendment=PromptAmendment("append", "rain", ", ")
    )
    assert parse_director_revision(rb.to_dict()) == rb


# ---------------------------------------------------------------- parsing
def test_parse_full_mapping() -> None:
    data = {
        "revision_id": "rev_02",
        "shot_id": "syn_shot_b1",
        "duration_delta_s": 0.5,
        "prompt_amendment": {"mode": "append", "text": "mist"},
        "note_amendments": [{"note_id": "n1", "text": "note", "category": "prompt"}],
        "reason": "pacing",
    }
    r = parse_director_revision(data)
    assert r.prompt_amendment == PromptAmendment("append", "mist")
    assert r.note_amendments == (NoteAmendment("n1", "note", "prompt"),)
    out = apply_director_revision(blueprint_contract(), data)
    assert out.contract["duration_s"] == 5.5
    assert out.contract["blueprint"]["prompt"] == "wide shot, slow move mist"


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ([], "object"),
        ({"revision_id": "r", "shot_id": "s", "grade": "none", "extra": 1}, "unknown key"),
        ({"shot_id": "s", "grade": "none"}, "missing required"),
        ({"revision_id": "r", "grade": "none"}, "missing required"),
        ({"revision_id": "r", "shot_id": "s", "prompt_amendment": "x"}, "must be an object"),
        ({"revision_id": "r", "shot_id": "s", "prompt_amendment": {"mode": "append"}}, "requires"),
        ({"revision_id": "r", "shot_id": "s", "prompt_amendment": {"mode": "append", "text": "a", "z": 1}}, "unknown"),
        ({"revision_id": "r", "shot_id": "s", "note_amendments": "x"}, "must be a list"),
        ({"revision_id": "r", "shot_id": "s", "note_amendments": ["x"]}, "must be an object"),
        ({"revision_id": "r", "shot_id": "s", "note_amendments": [{"note_id": "n"}]}, "requires"),
        ({"revision_id": "r", "shot_id": "s", "note_amendments": [{"note_id": "n", "text": "t", "q": 1}]}, "unknown"),
    ],
)
def test_parse_rejects_malformed(data: Any, match: str) -> None:
    with pytest.raises(DirectorPatchError, match=match):
        parse_director_revision(data)


def test_null_values_in_mapping_are_treated_as_absent() -> None:
    r = parse_director_revision({"revision_id": "r", "shot_id": "syn_shot_p1", "grade": "none", "cadence": None})
    assert r.cadence is None


# ---------------------------------------------------------------- inputs / validation
def test_input_contract_not_mutated() -> None:
    src = puppet_contract()
    snapshot = copy.deepcopy(src)
    out = apply_director_revision(src, rev(duration_delta_s=1, grade="none", camera_speed_factor=2))
    assert src == snapshot
    out.contract["post"]["grade"] = "elden_dark_fantasy"
    assert src == snapshot


def test_non_mapping_contract_rejected() -> None:
    with pytest.raises(DirectorPatchError, match="mapping"):
        apply_director_revision([], rev(grade="none"))
    with pytest.raises(DirectorPatchError, match="DirectorRevision or mapping"):
        apply_director_revision(puppet_contract(), 5)


def test_invalid_source_contract_rejected() -> None:
    src = puppet_contract()
    src["unexpected"] = 1
    with pytest.raises(DirectorPatchError, match="source ShotContract failed"):
        apply_director_revision(src, rev(grade="none"))


def test_patch_breaking_gate_rule_rejected() -> None:
    src = puppet_contract()
    src["blueprint"] = None
    src.pop("blueprint")
    src["post"]["hit_stop"] = {"timestamp_s": 3.5, "hold_frames": 2}
    assert_valid(src)
    with pytest.raises(DirectorPatchError, match="patched ShotContract failed"):
        apply_director_revision(src, rev(duration_delta_s=-1))


# ---------------------------------------------------------------- determinism / audit
def test_deterministic_output_and_audit() -> None:
    r = rev(duration_delta_s=0.25, grade="none", camera_speed_factor=1.25, note_amendments=(NoteAmendment("n", "t"),))
    a = apply_director_revision(puppet_contract(), r)
    b = apply_director_revision(puppet_contract(), r)
    assert canonical_contract_json(a.to_dict()) == canonical_contract_json(b.to_dict())


def test_audit_log_fingerprints_and_shape() -> None:
    src = puppet_contract()
    out = apply_director_revision(src, rev(grade="none", reason="lighter"))
    log = out.audit_log
    assert log["audit_kind"] == "director_revision"
    assert log["source_sha256"] == contract_fingerprint(src)
    assert log["result_sha256"] == contract_fingerprint(out.contract)
    assert log["source_sha256"] != log["result_sha256"]
    assert log["reason"] == "lighter"
    assert log["revision"]["grade"] == "none"
    assert len(log["source_sha256"]) == 64


def test_result_to_dict_is_copy() -> None:
    out = apply_director_revision(puppet_contract(), rev(grade="none"))
    d = out.to_dict()
    d["contract"]["post"]["grade"] = "elden_dark_fantasy"
    d["audit_log"]["notes"].append("x")
    assert out.contract["post"]["grade"] == "none"
    assert out.audit_log["notes"] == []


def test_audit_log_serialisable_to_file(tmp_path: Path) -> None:
    out = apply_director_revision(puppet_contract(), rev(duration_delta_s=1))
    target = tmp_path / "audit.json"
    target.write_text(json.dumps(out.audit_log, sort_keys=True, indent=2), encoding="utf-8")
    assert json.loads(target.read_text(encoding="utf-8"))["revision_id"] == "rev_01"


# ---------------------------------------------------------------- sequences
def test_apply_sequence_of_revisions() -> None:
    revs = [
        rev(revision_id="r1", duration_delta_s=1),
        {"revision_id": "r2", "shot_id": "syn_shot_p1", "grade": "none"},
        rev(revision_id="r3", hold_extension_s=1),
    ]
    out = apply_director_revisions(puppet_contract(), revs)
    assert out.contract["duration_s"] == 6
    assert out.contract["post"]["grade"] == "none"
    assert [s["revision_id"] for s in out.audit_log["steps"]] == ["r1", "r2", "r3"]
    assert out.audit_log["source_sha256"] == contract_fingerprint(puppet_contract())
    assert out.audit_log["result_sha256"] == contract_fingerprint(out.contract)
    assert_valid(out.contract)


def test_apply_empty_sequence_returns_validated_copy() -> None:
    src = puppet_contract()
    out = apply_director_revisions(src, [])
    assert out.contract == src and out.contract is not src
    assert out.audit_log["steps"] == [] and out.audit_log["changed"] is False


def test_sequence_rejects_duplicates_and_bad_inputs() -> None:
    with pytest.raises(DirectorPatchError, match="duplicate revision_id"):
        apply_director_revisions(puppet_contract(), [rev(grade="none"), rev(grade="elden_dark_fantasy")])
    with pytest.raises(DirectorPatchError, match="sequence"):
        apply_director_revisions(puppet_contract(), "r1")
    with pytest.raises(DirectorPatchError, match="mapping"):
        apply_director_revisions([], [])
    bad = puppet_contract()
    bad["duration_s"] = 0
    with pytest.raises(DirectorPatchError, match="source"):
        apply_director_revisions(bad, [])
