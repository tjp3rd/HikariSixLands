"""Tests for the generic multi-episode continuity ledger (animepipe.contract.series_continuity)."""

from __future__ import annotations

import ast
import dataclasses
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.contract import series_continuity
from animepipe.contract.series_continuity import (
    ContinuityFact,
    SeriesContinuityError,
    SeriesLedger,
    audit_series_continuity,
    new_series_ledger,
    record_episode_state,
    series_ledger_to_json,
)
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
OWN_FILES = (
    ROOT / "animepipe" / "contract" / "series_continuity.py",
    ROOT / "tests" / "test_series_continuity.py",
)


def _fact(entity: str, attribute: str, value: object, shot: str, **extra: object) -> dict[str, object]:
    out: dict[str, object] = {"entity_id": entity, "attribute": attribute, "value": value, "shot_id": shot}
    out.update(extra)
    return out


def _clean_ledger() -> SeriesLedger:
    ledger = new_series_ledger("series_01")
    ledger = record_episode_state(
        ledger,
        "ep_01",
        [
            _fact("actor_01", "outfit", "travel_cloak", "shot_001", locked=True),
            _fact("prop_lantern", "state", "lit", "shot_001"),
            _fact("loc_courtyard", "time_of_day", "dusk", "shot_002"),
        ],
    )
    ledger = record_episode_state(
        ledger,
        "ep_02",
        [
            _fact("actor_01", "outfit", "travel_cloak", "shot_001"),
            _fact("prop_lantern", "state", "unlit", "shot_003", notes="actor_01 snuffs the lantern"),
            _fact("loc_courtyard", "time_of_day", "dusk", "shot_002"),
        ],
    )
    return record_episode_state(
        ledger,
        "ep_10",
        [_fact("prop_lantern", "state", "unlit", "shot_001"), _fact("actor_01", "outfit", "travel_cloak", "shot_004")],
    )


def _codes(report: object) -> list[str]:
    return [f.code for f in report.findings]


def test_required_exports_in_all() -> None:
    for name in ("ContinuityFact", "SeriesLedger", "record_episode_state", "audit_series_continuity"):
        assert name in series_continuity.__all__
        assert hasattr(series_continuity, name)
    assert series_continuity.__all__ == sorted(series_continuity.__all__)
    assert len(set(series_continuity.__all__)) == len(series_continuity.__all__)


def test_fact_and_ledger_are_frozen() -> None:
    fact = ContinuityFact("actor_01", "outfit", "travel_cloak", "ep_01", "shot_001")
    with pytest.raises(dataclasses.FrozenInstanceError):
        fact.value = "other"
    ledger = new_series_ledger("series_01")
    with pytest.raises(dataclasses.FrozenInstanceError):
        ledger.series_id = "other"
    assert fact.locked is False
    assert fact.notes == ""


def test_clean_multi_episode_progression_passes() -> None:
    ledger = _clean_ledger()
    assert ledger.episodes == ("ep_01", "ep_02", "ep_10")
    assert len(ledger.facts) == 8
    report = audit_series_continuity(ledger)
    assert report.passed is True
    assert report.findings == ()
    assert report.episodes_checked == 3
    assert report.facts_checked == 8
    assert report.to_dict()["counts"]["unexplained_state_flip"] == 0


def test_record_returns_new_ledger_and_leaves_input_unchanged() -> None:
    base = new_series_ledger("series_01")
    nxt = record_episode_state(base, "ep_01", [_fact("actor_01", "outfit", "a", "shot_001")])
    assert base.episodes == ()
    assert base.facts == ()
    assert nxt is not base
    assert nxt.episodes == ("ep_01",)


def test_record_fills_missing_episode_id_and_is_order_independent() -> None:
    facts = [
        _fact("prop_lantern", "state", "lit", "shot_010"),
        _fact("actor_01", "outfit", "travel_cloak", "shot_002"),
        _fact("loc_courtyard", "weather", "clear", "shot_002"),
    ]
    a = record_episode_state(new_series_ledger("series_01"), "ep_01", facts)
    assert all(f.episode_id == "ep_01" for f in a.facts)
    rng = random.Random(3)
    for _ in range(8):
        shuffled = list(facts)
        rng.shuffle(shuffled)
        b = record_episode_state(new_series_ledger("series_01"), "ep_01", shuffled)
        assert series_ledger_to_json(b) == series_ledger_to_json(a)


def test_facts_sorted_by_episode_then_natural_shot_order() -> None:
    ledger = new_series_ledger("series_01")
    ledger = record_episode_state(
        ledger,
        "ep_01",
        [_fact("actor_01", "x", 1, "shot_10"), _fact("actor_01", "x", 1, "shot_2")],
    )
    ledger = record_episode_state(ledger, "ep_02", [_fact("actor_01", "x", 1, "shot_1")])
    assert [(f.episode_id, f.shot_id) for f in ledger.facts] == [
        ("ep_01", "shot_2"),
        ("ep_01", "shot_10"),
        ("ep_02", "shot_1"),
    ]


def test_record_accepts_continuity_fact_objects_and_mapping_ledger() -> None:
    fact = ContinuityFact("actor_01", "outfit", "travel_cloak", "ep_01", "shot_001", True)
    ledger = record_episode_state(new_series_ledger("series_01").to_dict(), "ep_01", [fact])
    assert ledger.facts == (fact,)


def test_duplicate_episode_rejected() -> None:
    ledger = record_episode_state(new_series_ledger("series_01"), "ep_01", [])
    with pytest.raises(SeriesContinuityError, match="already recorded"):
        record_episode_state(ledger, "ep_01", [])


@pytest.mark.parametrize("bad", ["ep_01", "ep_00", "ep_1"])
def test_non_monotonic_episode_rejected(bad: str) -> None:
    ledger = record_episode_state(new_series_ledger("series_01"), "ep_02", [])
    with pytest.raises(SeriesContinuityError):
        record_episode_state(ledger, bad, [])


@pytest.mark.parametrize("bad", ["", "  ", "-ep", "ep 1", None, 3])
def test_invalid_episode_id_rejected(bad: object) -> None:
    with pytest.raises(SeriesContinuityError, match="episode_id"):
        record_episode_state(new_series_ledger("series_01"), bad, [])


@pytest.mark.parametrize("bad", ["", "bad id", None])
def test_invalid_series_id_rejected(bad: object) -> None:
    with pytest.raises(SeriesContinuityError, match="series_id"):
        new_series_ledger(bad)


def test_fact_for_other_episode_rejected() -> None:
    with pytest.raises(SeriesContinuityError, match="does not match"):
        record_episode_state(
            new_series_ledger("series_01"),
            "ep_01",
            [_fact("actor_01", "outfit", "a", "shot_001", episode_id="ep_02")],
        )


@pytest.mark.parametrize(
    "fact",
    [
        {"attribute": "outfit", "value": "a", "shot_id": "shot_001"},
        {"entity_id": "", "attribute": "outfit", "value": "a", "shot_id": "shot_001"},
        {"entity_id": "actor_01", "attribute": "out fit", "value": "a", "shot_id": "shot_001"},
        {"entity_id": "actor_01", "attribute": "outfit", "value": ["a"], "shot_id": "shot_001"},
        {"entity_id": "actor_01", "attribute": "outfit", "value": float("nan"), "shot_id": "shot_001"},
        {"entity_id": "actor_01", "attribute": "outfit", "value": "a", "shot_id": ""},
        {"entity_id": "actor_01", "attribute": "outfit", "value": "a", "shot_id": "shot_001", "locked": "yes"},
        {"entity_id": "actor_01", "attribute": "outfit", "value": "a", "shot_id": "shot_001", "notes": 5},
        {"entity_id": "actor_01", "attribute": "outfit", "value": "a", "shot_id": "shot_001", "extra": 1},
        "actor_01",
    ],
)
def test_invalid_facts_rejected(fact: object) -> None:
    with pytest.raises(SeriesContinuityError):
        record_episode_state(new_series_ledger("series_01"), "ep_01", [fact])


@pytest.mark.parametrize("facts", ["abc", {"entity_id": "actor_01"}, None])
def test_invalid_facts_container_rejected(facts: object) -> None:
    with pytest.raises(SeriesContinuityError, match="facts must be"):
        record_episode_state(new_series_ledger("series_01"), "ep_01", facts)


def test_record_rejects_invalid_ledger() -> None:
    with pytest.raises(SeriesContinuityError, match="ledger must be"):
        record_episode_state(42, "ep_01", [])
    broken = SeriesLedger(series_id="series_01", episodes=("ep_02", "ep_01"))
    with pytest.raises(SeriesContinuityError, match="invalid ledger"):
        record_episode_state(broken, "ep_03", [])


def test_locked_fact_violation_detected() -> None:
    ledger = new_series_ledger("series_01")
    ledger = record_episode_state(
        ledger, "ep_01", [_fact("actor_01", "outfit", "travel_cloak", "shot_001", locked=True)]
    )
    ledger = record_episode_state(
        ledger, "ep_02", [_fact("actor_01", "outfit", "armor", "shot_002", notes="changes outfit")]
    )
    report = audit_series_continuity(ledger)
    assert report.passed is False
    locked = [f for f in report.findings if f.code == "locked_fact_violation"]
    assert len(locked) == 1
    assert locked[0].entity_id == "actor_01"
    assert locked[0].episode_id == "ep_02"
    assert locked[0].expected == "travel_cloak"
    assert locked[0].observed == "armor"
    assert "unexplained_state_flip" not in _codes(report)


def test_locked_fact_violation_within_same_episode_later_shot() -> None:
    ledger = record_episode_state(
        new_series_ledger("series_01"),
        "ep_01",
        [
            _fact("prop_lantern", "state", "lit", "shot_001", locked=True),
            _fact("prop_lantern", "state", "broken", "shot_005", notes="dropped"),
        ],
    )
    assert "locked_fact_violation" in _codes(audit_series_continuity(ledger))


def test_same_shot_conflict_detected() -> None:
    ledger = record_episode_state(
        new_series_ledger("series_01"),
        "ep_01",
        [
            _fact("loc_courtyard", "time_of_day", "dusk", "shot_002"),
            _fact("loc_courtyard", "time_of_day", "noon", "shot_002"),
        ],
    )
    report = audit_series_continuity(ledger)
    assert report.passed is False
    assert _codes(report) == ["same_shot_conflict"]
    finding = report.findings[0]
    assert (finding.episode_id, finding.shot_id, finding.entity_id) == ("ep_01", "shot_002", "loc_courtyard")


def test_identical_duplicate_facts_in_same_shot_are_not_conflicts() -> None:
    ledger = record_episode_state(
        new_series_ledger("series_01"),
        "ep_01",
        [_fact("actor_01", "outfit", "a", "shot_001"), _fact("actor_01", "outfit", "a", "shot_001")],
    )
    assert audit_series_continuity(ledger).passed is True


def test_bool_and_int_values_are_distinct() -> None:
    ledger = record_episode_state(
        new_series_ledger("series_01"),
        "ep_01",
        [_fact("prop_lantern", "lit", True, "shot_001"), _fact("prop_lantern", "lit", 1, "shot_001")],
    )
    assert _codes(audit_series_continuity(ledger)) == ["same_shot_conflict"]


def test_unexplained_state_flip_detected_and_notes_explain() -> None:
    ledger = new_series_ledger("series_01")
    ledger = record_episode_state(ledger, "ep_01", [_fact("prop_lantern", "state", "lit", "shot_001")])
    ledger = record_episode_state(ledger, "ep_02", [_fact("prop_lantern", "state", "unlit", "shot_001")])
    report = audit_series_continuity(ledger)
    assert _codes(report) == ["unexplained_state_flip"]
    assert report.findings[0].expected == "lit"
    assert report.findings[0].observed == "unlit"

    explained = record_episode_state(
        record_episode_state(
            new_series_ledger("series_01"), "ep_01", [_fact("prop_lantern", "state", "lit", "shot_001")]
        ),
        "ep_02",
        [_fact("prop_lantern", "state", "unlit", "shot_001", notes="wind blew it out")],
    )
    assert audit_series_continuity(explained).passed is True


def test_flip_back_without_notes_detected() -> None:
    ledger = new_series_ledger("series_01")
    ledger = record_episode_state(ledger, "ep_01", [_fact("actor_01", "injury", "none", "shot_001")])
    ledger = record_episode_state(
        ledger, "ep_02", [_fact("actor_01", "injury", "bandaged", "shot_001", notes="hurt in ep_01 finale")]
    )
    ledger = record_episode_state(ledger, "ep_03", [_fact("actor_01", "injury", "none", "shot_001")])
    report = audit_series_continuity(ledger)
    assert _codes(report) == ["unexplained_state_flip"]
    assert report.findings[0].episode_id == "ep_03"


def test_findings_are_deterministic_across_fact_order() -> None:
    facts_1 = [_fact("actor_01", "outfit", "travel_cloak", "shot_001", locked=True)]
    facts_2 = [
        _fact("actor_01", "outfit", "armor", "shot_001"),
        _fact("loc_courtyard", "weather", "rain", "shot_002"),
        _fact("loc_courtyard", "weather", "clear", "shot_002"),
    ]
    ledger = record_episode_state(new_series_ledger("series_01"), "ep_01", facts_1)
    ledger = record_episode_state(ledger, "ep_02", facts_2)
    a = audit_series_continuity(ledger).to_dict()
    shuffled = SeriesLedger(ledger.series_id, ledger.episodes, tuple(reversed(ledger.facts)))
    b = audit_series_continuity(shuffled).to_dict()
    assert a == b
    assert json.dumps(a, sort_keys=True) == json.dumps(audit_series_continuity(ledger).to_dict(), sort_keys=True)
    assert a["counts"]["locked_fact_violation"] == 1
    assert a["counts"]["same_shot_conflict"] == 1


def test_json_round_trip() -> None:
    ledger = _clean_ledger()
    text = series_ledger_to_json(ledger)
    assert text.endswith("\n")
    data = json.loads(text)
    restored = SeriesLedger.from_dict(data)
    assert restored == ledger
    assert SeriesLedger.from_dict(json.loads(json.dumps(restored.to_dict()))) == ledger
    assert series_ledger_to_json(restored) == text
    assert audit_series_continuity(data).to_dict() == audit_series_continuity(ledger).to_dict()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update({"extra": 1}),
        lambda d: d.update({"ledger_version": "9.9"}),
        lambda d: d.update({"series_id": ""}),
        lambda d: d.update({"episodes": "ep_01"}),
        lambda d: d.update({"episodes": [""]}),
        lambda d: d.update({"facts": {}}),
        lambda d: d["facts"][0].pop("episode_id"),
        lambda d: d["facts"][0].update({"bogus": 1}),
        lambda d: d["facts"].append("x"),
    ],
)
def test_from_dict_validation_errors(mutate: object) -> None:
    data = json.loads(series_ledger_to_json(_clean_ledger()))
    mutate(data)
    with pytest.raises(SeriesContinuityError):
        SeriesLedger.from_dict(data)


def test_from_dict_rejects_non_mapping() -> None:
    with pytest.raises(SeriesContinuityError):
        SeriesLedger.from_dict([])


def test_audit_reports_structural_problems_without_raising() -> None:
    ledger = SeriesLedger(
        series_id="series_01",
        episodes=("ep_02", "ep_02"),
        facts=(ContinuityFact("actor_01", "outfit", "a", "ep_09", "shot_001"),),
    )
    report = audit_series_continuity(ledger)
    assert report.passed is False
    assert "invalid_episode_tracking" in _codes(report)
    assert "unknown_episode" in _codes(report)
    with pytest.raises(SeriesContinuityError):
        audit_series_continuity(7)
    with pytest.raises(SeriesContinuityError, match="invalid ledger"):
        series_ledger_to_json(ledger)


def test_subprocess_import_is_clean() -> None:
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.contract.series_continuity as m; print(len(m.__all__))"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(len(series_continuity.__all__))


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_module_has_no_network_imports() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "ssl", "aiohttp"}
    assert _imported_modules(OWN_FILES[0]).isdisjoint(banned)


def test_module_source_has_no_paid_flag_enabled() -> None:
    assert "allow_paid=True" not in OWN_FILES[0].read_text(encoding="utf-8")


def test_own_files_respect_privacy_and_path_guardrails() -> None:
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"]
    word = "IG" + "S"
    host = ["/" + "workspace" + "/", "/" + "home" + "/" + "box" + "/"]
    for path in OWN_FILES:
        text = path.read_text(encoding="utf-8")
        low = text.lower()
        assert not contains_private_term(text), path.name
        assert all(term not in low for term in retired), path.name
        assert word not in text.split() and f"{word}." not in text, path.name
        assert all(h not in text for h in host), path.name
        for token in ("no" + "qa", "type: " + "ignore", "prag" + "ma"):
            assert token not in low, path.name


def test_locked_fact_violation_detected_for_earlier_disagreement() -> None:
    ledger = new_series_ledger("series_01")
    ledger = record_episode_state(ledger, "ep_01", [_fact("actor_01", "outfit", "armor", "shot_001")])
    ledger = record_episode_state(
        ledger,
        "ep_02",
        [_fact("actor_01", "outfit", "travel_cloak", "shot_001", locked=True, notes="outfit fixed for series")],
    )
    report = audit_series_continuity(ledger)
    assert _codes(report) == ["locked_fact_violation"]
    assert report.findings[0].episode_id == "ep_01"
    assert report.findings[0].expected == "travel_cloak"


def test_conflicting_locked_facts_detected() -> None:
    ledger = new_series_ledger("series_01")
    ledger = record_episode_state(
        ledger, "ep_01", [_fact("prop_lantern", "state", "lit", "shot_001", locked=True)]
    )
    ledger = record_episode_state(
        ledger, "ep_02", [_fact("prop_lantern", "state", "unlit", "shot_001", locked=True)]
    )
    report = audit_series_continuity(ledger)
    assert report.passed is False
    assert "locked_fact_violation" in _codes(report)
