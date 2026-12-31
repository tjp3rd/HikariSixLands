"""Tests for animepipe.contract.scene_splitter (Wave 4 slice 3)."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from animepipe.contract.scene_splitter import (
    HeroFrameCarry,
    SceneSplitError,
    SceneSplitResult,
    SplitShot,
    canonical_shot_json,
    end_hero_frame,
    split_scene_to_shots,
    write_scene_split,
)
from animepipe.contract.sequence import SequenceContract
from animepipe.contract.validation_gate import ValidationGate

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "synthetic_3shot"
S1 = "syn_shot_01_dialogue"
S2 = "syn_shot_02_bridge"
S3 = "syn_shot_03_hold"


def _load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE / name).read_text(encoding="utf-8"))


@pytest.fixture()
def work(tmp_path: Path) -> Path:
    dst = tmp_path / "pack"
    shutil.copytree(FIXTURE, dst)
    return dst


def _sequence(scenes: tuple[str | None, str | None, str | None] = (None, None, None)) -> dict[str, Any]:
    shots = []
    for sid, fname, scene in zip(
        (S1, S2, S3), ("shot_01_dialogue.json", "shot_02_bridge.json", "shot_03_hold.json"), scenes, strict=True
    ):
        entry: dict[str, Any] = {"shot_id": sid, "contract_path": fname}
        if scene is not None:
            entry["scene_id"] = scene
        shots.append(entry)
    return {
        "sequence_id": "syn_seq",
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "shots": shots,
    }


def _blueprint_hold(work: Path, last_frame: str | None = "asset_pack/hero_slash_end.png") -> dict[str, Any]:
    """Turn shot 3 into a BlueprintRoute pinned_keyframes shot that declares an end HeroFrame."""
    doc = _load("shot_03_hold.json")
    doc["route"] = "BlueprintRoute"
    doc.pop("puppet", None)
    doc["cadence"] = "on_1s"
    doc["post"]["upscale"] = "ffmpeg_lanczos"
    doc["blueprint"] = {
        "control_mode": "pinned_keyframes",
        "execution_mode": "manual_handoff",
        "provider": "grok_imagine",
        "prompt": "Synthetic placeholder hold.",
        "image": "asset_pack/char_angle_front.png",
    }
    if last_frame is not None:
        doc["blueprint"]["last_frame"] = last_frame
    (work / "shot_03_hold.json").write_text(json.dumps(doc), encoding="utf-8")
    return doc


def _two_beats_on_s2() -> dict[str, Any]:
    bs = _load("beat_sheet.json")
    bs["beats"].insert(2, {"beat_id": "beat_02b", "shot_id": S2})
    return bs


def _assert_all_valid(contracts: list[dict[str, Any]]) -> None:
    gate = ValidationGate()
    for c in contracts:
        res = gate.validate_shot_contract(c, check_files=False)
        assert res.passed, (c["shot_id"], res.errors)


def test_one_beat_per_shot_keeps_ids_and_contracts(work: Path) -> None:
    res = split_scene_to_shots(_load("beat_sheet.json"), _sequence(), base_dir=work)
    assert isinstance(res, SceneSplitResult)
    assert res.shot_ids == [S1, S2, S3]
    assert [c["shot_id"] for c in res.shot_contracts] == [S1, S2, S3]
    assert res.shot_contracts[0] == _load("shot_01_dialogue.json")
    assert res.shot_contracts[1] == _load("shot_02_bridge.json")
    assert all(isinstance(s, SplitShot) and s.part_count == 1 for s in res.shots)
    assert [s.beat_id for s in res.shots] == ["beat_01", "beat_02", "beat_03"]
    _assert_all_valid(res.shot_contracts)


def test_sequence_shot_without_beat_is_emitted_once(work: Path) -> None:
    bs = _load("beat_sheet.json")
    bs["beats"] = [b for b in bs["beats"] if b["shot_id"] != S2]
    res = split_scene_to_shots(bs, _sequence(), base_dir=work)
    assert res.shot_ids == [S1, S2, S3]
    assert res.shots[1].beat_id is None


def test_multi_beat_split_has_deterministic_ids_and_conserves_frames(work: Path) -> None:
    res = split_scene_to_shots(_two_beats_on_s2(), _sequence(), base_dir=work)
    assert res.shot_ids == [S1, f"{S2}__b01", f"{S2}__b02", S3]
    a, b = res.shot_contracts[1], res.shot_contracts[2]
    assert a["duration_s"] == 0.75 and b["duration_s"] == 0.75
    assert res.shots[1].frame_count + res.shots[2].frame_count == 36
    assert (res.shots[1].source_start_frame, res.shots[2].source_start_frame) == (0, 18)
    assert [s.beat_id for s in res.shots[1:3]] == ["beat_02", "beat_02b"]
    # hit_stop at 0.75 s (frame 18) lands at the start of the second part.
    assert a["post"]["hit_stop"] is None
    assert b["post"]["hit_stop"] == {"timestamp_s": 0.0, "hold_frames": 2}
    assert b["post"]["impact_flash"] == {"timestamp_s": 0.0}
    _assert_all_valid(res.shot_contracts)


def test_three_beat_split_distributes_remainder_frames_first(work: Path) -> None:
    bs = _load("beat_sheet.json")
    bs["beats"][2:2] = []
    idx = 2
    bs["beats"][idx:idx] = [{"beat_id": "beat_02b", "shot_id": S2}, {"beat_id": "beat_02c", "shot_id": S2}]
    res = split_scene_to_shots(bs, _sequence(), base_dir=work)
    assert res.shot_ids == [S1, f"{S2}__b01", f"{S2}__b02", f"{S2}__b03", S3]
    assert [s.frame_count for s in res.shots[1:4]] == [12, 12, 12]
    bs1 = _load("beat_sheet.json")
    bs1["beats"].insert(1, {"beat_id": "beat_01b", "shot_id": S1})
    res1 = split_scene_to_shots(bs1, _sequence(), base_dir=work)
    assert [s.frame_count for s in res1.shots[:2]] == [24, 24]


def test_split_is_deterministic(work: Path) -> None:
    first = split_scene_to_shots(_two_beats_on_s2(), _sequence(), base_dir=work)
    second = split_scene_to_shots(_two_beats_on_s2(), _sequence(), base_dir=work)
    assert json.dumps(first.to_dict(), sort_keys=True) == json.dumps(second.to_dict(), sort_keys=True)
    assert [canonical_shot_json(c) for c in first.shot_contracts] == [
        canonical_shot_json(c) for c in second.shot_contracts
    ]


def test_inputs_are_not_mutated(work: Path) -> None:
    bs, seq = _two_beats_on_s2(), _sequence()
    bs_copy, seq_copy = copy.deepcopy(bs), copy.deepcopy(seq)
    split_scene_to_shots(bs, seq, base_dir=work)
    assert bs == bs_copy and seq == seq_copy


def test_hero_frame_carry_end_to_start_between_blueprint_shots(work: Path) -> None:
    _blueprint_hold(work, last_frame=None)
    res = split_scene_to_shots(_load("beat_sheet.json"), _sequence(), base_dir=work)
    assert len(res.carries) == 1
    carry = res.carries[0]
    assert isinstance(carry, HeroFrameCarry)
    assert (carry.from_shot_id, carry.to_shot_id, carry.applied) == (S2, S3, True)
    assert carry.hero_frame == "asset_pack/hero_slash_end.png"
    assert carry.previous_start_image == "asset_pack/char_angle_front.png"
    assert res.shot_contracts[2]["blueprint"]["image"] == "asset_pack/hero_slash_end.png"
    _assert_all_valid(res.shot_contracts)


def test_carry_to_puppet_route_is_recorded_not_applied(work: Path) -> None:
    res = split_scene_to_shots(_load("beat_sheet.json"), _sequence(), base_dir=work)
    assert [(c.to_shot_id, c.applied) for c in res.carries] == [(S3, False)]
    assert "blueprint" not in res.shot_contracts[2]
    assert any("PuppetRoute" in w for w in res.warnings)


def test_carry_disabled(work: Path) -> None:
    _blueprint_hold(work, last_frame=None)
    res = split_scene_to_shots(_load("beat_sheet.json"), _sequence(), base_dir=work, carry_hero_frames=False)
    assert res.carries == []
    assert res.shot_contracts[2]["blueprint"]["image"] == "asset_pack/char_angle_front.png"


def test_carry_does_not_cross_scene_boundary(work: Path) -> None:
    _blueprint_hold(work, last_frame=None)
    res = split_scene_to_shots(_load("beat_sheet.json"), _sequence(("sc_a", "sc_a", "sc_b")), base_dir=work)
    assert res.carries == []
    assert res.shot_contracts[2]["blueprint"]["image"] == "asset_pack/char_angle_front.png"


def test_carry_skips_parts_of_the_same_split_shot(work: Path) -> None:
    res = split_scene_to_shots(_two_beats_on_s2(), _sequence(), base_dir=work)
    assert all(c.from_shot_id != f"{S2}__b01" for c in res.carries)
    assert res.shot_contracts[2]["blueprint"]["image"] == "asset_pack/hero_slash_start.png"


def test_carry_into_image_to_video_clears_rejected_inputs(work: Path) -> None:
    doc = _blueprint_hold(work, last_frame=None)
    doc["blueprint"]["control_mode"] = "image_to_video"
    doc["post"]["upscale"] = "none"
    (work / "shot_03_hold.json").write_text(json.dumps(doc), encoding="utf-8")
    res = split_scene_to_shots(_load("beat_sheet.json"), _sequence(), base_dir=work)
    bp = res.shot_contracts[2]["blueprint"]
    assert bp["image"] == "asset_pack/hero_slash_end.png"
    assert bp.get("last_frame") is None
    assert not bp.get("keyframes") and not bp.get("reference_images")
    _assert_all_valid(res.shot_contracts)


def test_carry_rebases_path_between_contract_directories(work: Path, tmp_path: Path) -> None:
    sub = work / "sub"
    sub.mkdir()
    doc = _blueprint_hold(work, last_frame=None)
    doc["asset_pack"] = "../asset_pack"
    doc["blueprint"]["image"] = "../asset_pack/char_angle_front.png"
    (sub / "shot_03_hold.json").write_text(json.dumps(doc), encoding="utf-8")
    seq = _sequence()
    seq["shots"][2]["contract_path"] = "sub/shot_03_hold.json"
    res = split_scene_to_shots(_load("beat_sheet.json"), seq, base_dir=work)
    assert res.shot_contracts[2]["blueprint"]["image"] == "../asset_pack/hero_slash_end.png"
    out = tmp_path / "out"
    written = write_scene_split(res, out)
    assert [p.name for p in written] == [f"{S1}.json", f"{S2}.json", f"{S3}.json"]
    third = json.loads(written[2].read_text(encoding="utf-8"))
    assert (out / third["blueprint"]["image"]).resolve() == (work / "asset_pack" / "hero_slash_end.png").resolve()
    assert (out / third["asset_pack"]).resolve() == (work / "asset_pack").resolve()
    gate = ValidationGate()
    from animepipe.contract.paths import resolve_contract_paths

    for p in written:
        c = json.loads(p.read_text(encoding="utf-8"))
        assert gate.validate_shot_contract(resolve_contract_paths(c, p.parent), check_files=True).passed


def test_scene_filter(work: Path) -> None:
    res = split_scene_to_shots(
        _load("beat_sheet.json"), _sequence(("sc_a", "sc_a", "sc_b")), base_dir=work, scene_id="sc_a"
    )
    assert res.shot_ids == [S1, S2]
    assert all(s.scene_id == "sc_a" for s in res.shots)
    with pytest.raises(SceneSplitError, match="scene_id"):
        split_scene_to_shots(_load("beat_sheet.json"), _sequence(), base_dir=work, scene_id="nope")


def test_accepts_paths_and_sequence_object(work: Path) -> None:
    seq_path = work / "sequence.json"
    seq_path.write_text(json.dumps(_sequence()), encoding="utf-8")
    by_path = split_scene_to_shots(work / "beat_sheet.json", seq_path)
    by_obj = split_scene_to_shots(work / "beat_sheet.json", SequenceContract.load(seq_path))
    assert by_path.shot_ids == by_obj.shot_ids == [S1, S2, S3]
    assert by_path.shot_contracts == by_obj.shot_contracts


def test_shot_contracts_mapping_without_files(work: Path) -> None:
    mapping = {S1: _load("shot_01_dialogue.json"), S2: _load("shot_02_bridge.json"), S3: _load("shot_03_hold.json")}
    seq = _sequence()
    for entry in seq["shots"]:
        entry["contract_path"] = "missing/" + entry["contract_path"]
    res = split_scene_to_shots(_load("beat_sheet.json"), seq, base_dir=work, shot_contracts=mapping)
    assert res.shot_ids == [S1, S2, S3]


def test_end_hero_frame_priority() -> None:
    base = {"route": "BlueprintRoute", "duration_s": 2.0}
    assert end_hero_frame({**base, "blueprint": {"last_frame": "end.png", "hero_frames": ["h.png"]}}) == "end.png"
    assert (
        end_hero_frame(
            {**base, "blueprint": {"keyframes": [{"timestamp_s": 1.0, "image": "mid.png"}, {"timestamp_s": 2.0, "image": "k.png"}]}}
        )
        == "k.png"
    )
    assert end_hero_frame({**base, "blueprint": {"hero_frames": ["a.png", "b.png"]}}) == "b.png"
    assert end_hero_frame({**base, "blueprint": {"image": "start.png"}}) is None
    assert end_hero_frame({"route": "PuppetRoute", "duration_s": 2.0, "puppet": {"mode": "harmony_hold"}}) is None


def test_write_scene_split_is_canonical_and_repeatable(work: Path, tmp_path: Path) -> None:
    res = split_scene_to_shots(_two_beats_on_s2(), _sequence(), base_dir=work)
    a = write_scene_split(res, tmp_path / "a")
    b = write_scene_split(res, tmp_path / "b")
    assert [p.read_bytes() for p in a] == [p.read_bytes() for p in b]
    text = a[0].read_text(encoding="utf-8")
    assert text.endswith("\n") and text == canonical_shot_json(json.loads(text))
    first = json.loads((work / "shot_01_dialogue.json").read_text(encoding="utf-8"))
    written = json.loads(text)
    assert (tmp_path / "a" / written["asset_pack"]).resolve() == (work / first["asset_pack"]).resolve()


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda bs: bs["beats"][0].update(shot_id="unknown_shot"), "not in the SequenceContract"),
        (lambda bs: bs["beats"][1].update(beat_id="beat_01"), "duplicate beat_id"),
        (lambda bs: bs.update(extra=1), "BeatSheet is invalid"),
        (lambda bs: bs["beats"].reverse(), "disagrees"),
    ],
)
def test_invalid_beat_sheets_raise(work: Path, mutate: Any, match: str) -> None:
    bs = _load("beat_sheet.json")
    mutate(bs)
    with pytest.raises(SceneSplitError, match=match):
        split_scene_to_shots(bs, _sequence(), base_dir=work)


def test_non_contiguous_beats_raise(work: Path) -> None:
    bs = _load("beat_sheet.json")
    bs["beats"] = [
        {"beat_id": "b1", "shot_id": S2},
        {"beat_id": "b2", "shot_id": S3},
        {"beat_id": "b3", "shot_id": S2},
    ]
    with pytest.raises(SceneSplitError):
        split_scene_to_shots(bs, _sequence(), base_dir=work)


def test_invalid_sequence_and_source_raise(work: Path) -> None:
    with pytest.raises(SceneSplitError, match="SequenceContract is invalid"):
        split_scene_to_shots(_load("beat_sheet.json"), {"sequence_id": "x"}, base_dir=work)
    bad = _load("shot_02_bridge.json")
    bad["duration_s"] = 0
    (work / "shot_02_bridge.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(SceneSplitError, match="invalid"):
        split_scene_to_shots(_load("beat_sheet.json"), _sequence(), base_dir=work)


def test_too_many_beats_for_frames_raises(work: Path) -> None:
    bs = _load("beat_sheet.json")
    bs["beats"][1:1] = [{"beat_id": f"x{k}", "shot_id": S2} for k in range(40)]
    with pytest.raises(SceneSplitError, match="fewer frames than beats"):
        split_scene_to_shots(bs, _sequence(), base_dir=work)


def test_derived_id_collision_raises(work: Path) -> None:
    seq = _sequence()
    doc = _load("shot_03_hold.json")
    doc["shot_id"] = f"{S2}__b02"
    (work / "shot_03_hold.json").write_text(json.dumps(doc), encoding="utf-8")
    seq["shots"][2]["shot_id"] = f"{S2}__b02"
    bs = _two_beats_on_s2()
    bs["beats"][3]["shot_id"] = f"{S2}__b02"
    with pytest.raises(SceneSplitError, match="collides"):
        split_scene_to_shots(bs, seq, base_dir=work)


def test_kling_split_under_three_seconds_names_minimum(work: Path) -> None:
    doc = _load("shot_02_bridge.json")
    doc["duration_s"] = 6.0
    doc["blueprint"]["provider"] = "kling"
    doc["blueprint"]["control_mode"] = "start_end_frame"
    doc["blueprint"].pop("gap_bridge_s", None)
    doc["blueprint"].pop("reference_images", None)
    doc["post"]["upscale"] = "none"
    (work / "shot_02_bridge.json").write_text(json.dumps(doc), encoding="utf-8")
    bs = _load("beat_sheet.json")
    bs["beats"][1:2] = [
        {"beat_id": "beat_02a", "shot_id": S2},
        {"beat_id": "beat_02b", "shot_id": S2},
        {"beat_id": "beat_02c", "shot_id": S2},
    ]
    with pytest.raises(SceneSplitError, match="Kling minimum 3 s"):
        split_scene_to_shots(bs, _sequence(), base_dir=work)


def test_module_has_no_network_imports_or_banned_literals() -> None:
    import animepipe.contract.scene_splitter as mod

    text = Path(mod.__file__).read_text(encoding="utf-8")
    for banned in ("import requests", "import urllib", "import http", "import socket", "/" + "workspace/"):
        assert banned not in text
