"""ValidationGate checks for the optional BeatSheet beat performance_recipe hook."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from animepipe.contract import ValidationGate, load_schema
from animepipe.performance import list_recipes

GATE = ValidationGate()
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "synthetic_3shot"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def beat_sheet() -> dict:
    return _load("beat_sheet.json")


@pytest.fixture
def contracts() -> list[dict]:
    return [_load(f"shot_0{i}_{n}.json") for i, n in ((1, "dialogue"), (2, "bridge"), (3, "hold"))]


def test_fixture_beat_sheet_has_no_performance_recipe(beat_sheet: dict):
    assert all("performance_recipe" not in beat for beat in beat_sheet["beats"])


def test_beat_sheet_without_performance_recipe_passes(beat_sheet: dict, contracts: list[dict]):
    result = GATE.validate_beat_sheet(beat_sheet, contracts)
    assert result.passed, result.errors
    assert result.errors == []


def test_beat_sheet_with_valid_performance_recipe_passes(beat_sheet: dict, contracts: list[dict]):
    assert "wonder" in list_recipes()
    beat_sheet["beats"][0]["performance_recipe"] = "wonder"
    beat_sheet["beats"][2]["performance_recipe"] = "grief"
    result = GATE.validate_beat_sheet(beat_sheet, contracts)
    assert result.passed, result.errors


@pytest.mark.parametrize("recipe_id", list_recipes())
def test_every_known_recipe_id_passes(recipe_id: str, beat_sheet: dict, contracts: list[dict]):
    beat_sheet["beats"][1]["performance_recipe"] = recipe_id
    assert GATE.validate_beat_sheet(beat_sheet, contracts).passed


def test_beat_sheet_with_unknown_performance_recipe_fails(beat_sheet: dict, contracts: list[dict]):
    beat_sheet["beats"][1]["performance_recipe"] = "nonexistent_mood"
    result = GATE.validate_beat_sheet(beat_sheet, contracts)
    assert not result.passed
    assert any(
        e.startswith("beat_sheet: beat 'beat_02' has unknown performance_recipe 'nonexistent_mood'")
        for e in result.errors
    ), result.errors


def test_unknown_recipe_is_case_sensitive(beat_sheet: dict, contracts: list[dict]):
    beat_sheet["beats"][0]["performance_recipe"] = "Wonder"
    result = GATE.validate_beat_sheet(beat_sheet, contracts)
    assert not result.passed
    assert any("unknown performance_recipe 'Wonder'" in e for e in result.errors), result.errors


@pytest.mark.parametrize("bad", ["", 3, None, ["wonder"]])
def test_malformed_performance_recipe_fails_schema(bad, beat_sheet: dict, contracts: list[dict]):
    beat_sheet["beats"][0]["performance_recipe"] = bad
    result = GATE.validate_beat_sheet(beat_sheet, contracts)
    assert not result.passed
    assert any(e.startswith("schema:beat_sheet: beats/0/performance_recipe") for e in result.errors), result.errors


def test_other_unknown_beat_keys_still_rejected(beat_sheet: dict, contracts: list[dict]):
    beat_sheet["beats"][0]["performance_recipie"] = "wonder"
    result = GATE.validate_beat_sheet(beat_sheet, contracts)
    assert not result.passed
    assert any(e.startswith("schema:beat_sheet") for e in result.errors), result.errors


def test_schema_keeps_performance_recipe_optional_and_closed():
    items = load_schema("beat_sheet")["properties"]["beats"]["items"]
    assert items["additionalProperties"] is False
    assert "performance_recipe" not in items["required"]
    assert items["properties"]["performance_recipe"]["type"] == "string"
    assert items["properties"]["performance_recipe"]["minLength"] == 1


def test_unknown_recipe_does_not_hide_axis_errors(beat_sheet: dict, contracts: list[dict]):
    # Recipe errors are reported alongside the other BeatSheet checks.
    bs = copy.deepcopy(beat_sheet)
    bs["beats"][0]["performance_recipe"] = "nonexistent_mood"
    bs["beats"][0]["shot_id"] = "ghost"
    result = GATE.validate_beat_sheet(bs, contracts)
    assert not result.passed
    assert any("unknown performance_recipe" in e for e in result.errors), result.errors
    assert any("unknown shot_id" in e for e in result.errors), result.errors


def test_package_reexports_public_api():
    import animepipe.performance as perf
    from animepipe.performance import enrich, registry

    for name in perf.__all__:
        assert hasattr(perf, name), name
    public = {
        n for mod in (registry, enrich) for n, v in vars(mod).items()
        if not n.startswith("_") and getattr(v, "__module__", None) == mod.__name__
    } | {"DATA_DIR"}
    assert public <= set(perf.__all__), sorted(public - set(perf.__all__))
