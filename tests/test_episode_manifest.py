"""Offline tests for the EpisodeManifest multi-scene rollup contract."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from animepipe.contract import episode_manifest as em
from animepipe.contract.episode_manifest import (
    EpisodeManifest,
    EpisodeManifestError,
    SceneRef,
    build_episode_manifest,
    compute_episode_runtime,
    compute_season_runtime,
    safe_episode_id,
    validate_episode_manifest,
)


def _scenes() -> list[dict]:
    return [
        {"scene_id": "scene_b", "sequence_path": "scenes/b/sequence.json", "duration_s": 10.5, "order": 2},
        {"scene_id": "scene_a", "sequence_path": "scenes/a/sequence.json", "duration_s": 4.25, "order": 1},
        {"scene_id": "scene_c", "sequence_path": "scenes/c/sequence.json", "duration_s": 5.25, "order": 3},
    ]


def _built(**kw) -> dict:
    return build_episode_manifest("ep_01", _scenes(), **kw)


def test_exports_listed_in_all() -> None:
    for name in (
        "SceneRef", "EpisodeManifest", "EpisodeValidationResult", "safe_episode_id",
        "build_episode_manifest", "validate_episode_manifest", "compute_episode_runtime",
    ):
        assert name in em.__all__
        assert hasattr(em, name)


def test_build_orders_by_explicit_order_and_renumbers() -> None:
    m = _built()
    assert [s["scene_id"] for s in m["scenes"]] == ["scene_a", "scene_b", "scene_c"]
    assert [s["order"] for s in m["scenes"]] == [1, 2, 3]
    assert m["total_duration_s"] == 20.0
    assert m["episode_id"] == "ep_01"
    assert validate_episode_manifest(m).passed


def test_build_is_deterministic_regardless_of_input_order() -> None:
    a = build_episode_manifest("ep_01", _scenes())
    b = build_episode_manifest("ep_01", list(reversed(_scenes())))
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_build_without_order_keeps_input_order() -> None:
    scenes = [{k: v for k, v in s.items() if k != "order"} for s in _scenes()]
    m = build_episode_manifest("ep_01", scenes)
    assert [s["scene_id"] for s in m["scenes"]] == ["scene_b", "scene_a", "scene_c"]
    assert [s["order"] for s in m["scenes"]] == [1, 2, 3]


def test_order_ties_keep_input_position() -> None:
    scenes = [
        {"scene_id": "x", "sequence_path": "x.json", "duration_s": 1, "order": 1},
        {"scene_id": "y", "sequence_path": "y.json", "duration_s": 1, "order": 1},
    ]
    m = build_episode_manifest("ep", scenes)
    assert [s["scene_id"] for s in m["scenes"]] == ["x", "y"]


def test_build_accepts_scene_refs_and_optional_fields() -> None:
    refs = [SceneRef("s1", "s1/sequence.json", 3.0, title="Opening")]
    m = build_episode_manifest("ep_02", refs, season_id="season_1", episode_number=2, title="Two", fps=24)
    assert m["season_id"] == "season_1"
    assert m["episode_number"] == 2
    assert m["title"] == "Two"
    assert m["fps"] == 24
    assert m["scenes"][0]["title"] == "Opening"
    assert validate_episode_manifest(m).passed


def test_build_does_not_mutate_input() -> None:
    scenes = _scenes()
    before = copy.deepcopy(scenes)
    build_episode_manifest("ep_01", scenes)
    assert scenes == before


def test_build_rejects_duplicate_scene_ids() -> None:
    scenes = _scenes()
    scenes[2]["scene_id"] = "scene_a"
    with pytest.raises(EpisodeManifestError, match="duplicate scene_id"):
        build_episode_manifest("ep_01", scenes)


@pytest.mark.parametrize("bad", [[], "scene", {"scene_id": "x"}])
def test_build_rejects_empty_or_non_list_scenes(bad) -> None:
    with pytest.raises(EpisodeManifestError):
        build_episode_manifest("ep_01", bad)


def test_build_rejects_missing_keys_and_unknown_keys() -> None:
    with pytest.raises(EpisodeManifestError, match="missing required key"):
        build_episode_manifest("ep", [{"scene_id": "a", "duration_s": 1}])
    with pytest.raises(EpisodeManifestError, match="unknown keys"):
        build_episode_manifest("ep", [{"scene_id": "a", "sequence_path": "a.json", "duration_s": 1, "x": 1}])
    with pytest.raises(EpisodeManifestError):
        build_episode_manifest("ep", [42])


def test_build_rejects_bad_episode_fields() -> None:
    with pytest.raises(EpisodeManifestError):
        build_episode_manifest("", _scenes())
    with pytest.raises(EpisodeManifestError):
        build_episode_manifest("ep", _scenes(), episode_number=0)
    with pytest.raises(EpisodeManifestError):
        build_episode_manifest("ep", _scenes(), fps=0)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("ep_01", "ep_01"),
        ("../../escape", "_.._escape"),
        ("a/b\\c", "a_b_c"),
        ("..", "episode"),
        ("", "episode"),
        (None, "episode"),
        (".hidden.", "hidden"),
        ("ep 01:pilot", "ep_01_pilot"),
    ],
)
def test_safe_episode_id(raw, expected) -> None:
    safe = safe_episode_id(raw)
    assert safe == expected
    assert "/" not in safe and "\\" not in safe
    assert Path(safe).name == safe


def test_validate_reports_duplicates() -> None:
    m = _built()
    m["scenes"][1]["scene_id"] = m["scenes"][0]["scene_id"]
    res = validate_episode_manifest(m)
    assert not res.passed
    assert res.duplicate_scene_ids == ["scene_a"]
    assert any("duplicate" in e for e in res.errors)


@pytest.mark.parametrize(
    "path",
    ["/abs/sequence.json", "../up/sequence.json", "scenes/../../x.json", "C:\\x\\sequence.json", "", "~/s.json"],
)
def test_validate_rejects_unsafe_sequence_paths(path) -> None:
    m = _built()
    m["scenes"][0]["sequence_path"] = path
    res = validate_episode_manifest(m)
    assert not res.passed
    assert any("sequence_path" in e for e in res.errors)
    with pytest.raises(EpisodeManifestError):
        scenes = _scenes()
        scenes[0]["sequence_path"] = path
        build_episode_manifest("ep", scenes)


def test_build_normalises_backslashes() -> None:
    m = build_episode_manifest("ep", [{"scene_id": "a", "sequence_path": "scenes\\a\\s.json", "duration_s": 1}])
    assert m["scenes"][0]["sequence_path"] == "scenes/a/s.json"


@pytest.mark.parametrize("dur", [-1, float("nan"), float("inf"), True, "3"])
def test_validate_rejects_bad_durations(dur) -> None:
    m = _built()
    m["scenes"][0]["duration_s"] = dur
    res = validate_episode_manifest(m)
    assert not res.passed
    assert res.total_duration_s is None


def test_validate_detects_runtime_mismatch() -> None:
    m = _built()
    m["total_duration_s"] = 99
    res = validate_episode_manifest(m)
    assert not res.passed
    assert any("total_duration_s" in e for e in res.errors)


def test_validate_warns_on_unsafe_episode_id_and_order_issues() -> None:
    m = _built()
    m["episode_id"] = "../ep"
    res = validate_episode_manifest(m)
    assert res.passed
    assert res.safe_episode_id == "_ep"
    assert any("filesystem-safe" in w for w in res.warnings)

    m2 = _built()
    m2["scenes"] = list(reversed(m2["scenes"]))
    res2 = validate_episode_manifest(m2)
    assert res2.passed
    assert any("ascending" in w for w in res2.warnings)

    m3 = _built()
    del m3["scenes"][0]["order"]
    assert any("partly explicit" in w for w in validate_episode_manifest(m3).warnings)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m.update({"bogus": 1}),
        lambda m: m.update({"manifest_version": "9"}),
        lambda m: m.update({"scenes": []}),
        lambda m: m.update({"scenes": "x"}),
        lambda m: m["scenes"].append("bad"),
        lambda m: m["scenes"].append({"scene_id": "z", "duration_s": 1}),
        lambda m: m["scenes"][0].update({"extra": 1}),
        lambda m: m["scenes"][0].update({"scene_id": "bad id"}),
        lambda m: m["scenes"][0].update({"order": 0}),
        lambda m: m["scenes"][0].update({"title": 5}),
        lambda m: m.update({"season_id": "bad season"}),
        lambda m: m.update({"episode_number": True}),
        lambda m: m.update({"title": 1}),
        lambda m: m.update({"fps": 240}),
        lambda m: m.pop("episode_id"),
    ],
)
def test_validate_structural_errors(mutate) -> None:
    m = _built()
    mutate(m)
    assert not validate_episode_manifest(m).passed


def test_validate_non_mapping() -> None:
    res = validate_episode_manifest([1, 2])
    assert not res.passed
    assert res.to_dict()["passed"] is False


def test_typed_round_trip() -> None:
    m = _built(season_id="s1")
    typed = EpisodeManifest.from_dict(m)
    assert typed.to_dict() == m
    assert validate_episode_manifest(typed).passed
    assert compute_episode_runtime(typed) == 20.0
    with pytest.raises(EpisodeManifestError):
        EpisodeManifest.from_dict({"episode_id": "e", "scenes": {}})


def test_compute_episode_runtime_and_invalid() -> None:
    assert compute_episode_runtime(_built()) == 20.0
    bad = _built()
    bad["scenes"] = []
    with pytest.raises(EpisodeManifestError):
        compute_episode_runtime(bad)


def test_season_rollup() -> None:
    a = _built()
    b = build_episode_manifest("ep_02", [{"scene_id": "s", "sequence_path": "s.json", "duration_s": 1.5}])
    assert compute_season_runtime([a, b]) == 21.5
    assert compute_season_runtime([]) == 0.0


def test_result_to_dict_shape() -> None:
    d = validate_episode_manifest(_built()).to_dict()
    assert set(d) == {
        "passed", "errors", "warnings", "duplicate_scene_ids", "total_duration_s", "safe_episode_id",
    }
    assert d["total_duration_s"] == 20.0
