"""Existing dialogue, assembly and timeline outputs must match the recorded baseline."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "_mvm_golden_capture", ROOT / "tests/mvm_golden/capture.py"
)
assert _spec is not None and _spec.loader is not None
capture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(capture)

GROUPS = (
    "inputs",
    "dialogue_wav_envelope",
    "dialogue_seeded_prng",
    "other_shots",
    "renderer_direct",
    "episode_assembly",
    "dailies_reel",
    "timeline_exports",
    "sequence_plan",
)


@pytest.fixture(scope="module")
def golden():
    return json.loads(capture.GOLDEN.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("mvm_golden").resolve()


@pytest.fixture(scope="module")
def current(workspace: Path):
    return capture.capture(workspace)


def _diff(expected: dict, actual: dict) -> list[str]:
    problems = []
    for name in sorted(set(expected) | set(actual)):
        if name not in actual:
            problems.append(f"missing: {name}")
        elif name not in expected:
            problems.append(f"unexpected: {name}")
        elif expected[name] != actual[name]:
            problems.append(f"changed: {name}: expected {expected[name]}, got {actual[name]}")
    return problems


@pytest.mark.parametrize("group", GROUPS)
def test_baseline_output_group_is_unchanged(group, golden, current) -> None:
    assert golden["outputs"]["groups"][group]
    problems = _diff(golden["outputs"]["groups"][group], current["groups"].get(group, {}))
    assert not problems, "\n".join(problems)


def test_all_groups_and_run_results_match(golden, current, workspace: Path) -> None:
    assert set(golden["outputs"]["groups"]) == set(current["groups"]) == set(GROUPS)
    assert current["runs"] == golden["outputs"]["runs"]
    assert current["mouth_drivers"] == {
        "wav_envelope": "wav_envelope",
        "seeded_prng": "seeded_prng",
    }
    for label in ("wav_envelope", "seeded_prng"):
        doc = capture.read_json(workspace / f"direct/{label}.json")
        assert len(doc["frame_sha256"]) == len(doc["drawn_mouths"]) == 48
        assert len(set(doc["drawn_mouths"])) > 1
    for run in current["runs"].values():
        assert run["passed"] is True
        assert run["cost_usd"] == 0.0


def test_golden_file_documents_every_normalization(golden) -> None:
    modes = set()
    for artifacts in golden["outputs"]["groups"].values():
        for rel, entry in artifacts.items():
            assert entry["mode"] == capture.mode_for(rel)
            assert len(entry["sha256"]) == 64
            int(entry["sha256"], 16)
            modes.add(entry["mode"])
    assert modes == set(golden["normalization"])
    assert golden["baseline_commit"] == "9bd7c54571aa2c69401f6a848b35947ba4e93310"


def test_normalization_preserves_content_and_detects_changes(tmp_path: Path) -> None:
    """Only documented volatile fields are ignored; content changes still change hashes."""
    results = []
    for name, stamp, start in (
        ("first", "2026-01-01T00:00:00Z", 0),
        ("second", "2026-01-02T00:00:00Z", 0),
        ("third", "2026-01-02T00:00:00Z", 1),
    ):
        ws = (tmp_path / name).resolve()
        seq = ws / "assembled/sequence.json"
        reel = ws / "assembled/dailies_reel.mp4"
        capture.write_json(seq, {"path": str(reel), "start_s": start})
        reel.write_bytes(b"synthetic media")

        def sha(path: Path) -> str:
            return hashlib.sha256(path.read_bytes()).hexdigest()

        capture.write_json(ws / "assembled/dailies.receipt.json", {
            "timestamp_utc": stamp,
            "output_paths": [str(reel), str(seq)],
            "output_hashes": [sha(reel), sha(seq)],
        })
        results.append({
            rel: capture.artifact(ws, rel)
            for rel in (
                "assembled/sequence.json",
                "assembled/dailies_reel.mp4",
                "assembled/dailies.receipt.json",
            )
        })
    assert results[0] == results[1]
    assert results[0]["assembled/sequence.json"] != results[2]["assembled/sequence.json"]
    assert results[0]["assembled/dailies.receipt.json"] != results[2]["assembled/dailies.receipt.json"]

    ws = (tmp_path / "third").resolve()
    (ws / "assembled/dailies_reel.mp4").write_bytes(b"changed media")
    assert capture.artifact(ws, "assembled/dailies_reel.mp4") != results[2]["assembled/dailies_reel.mp4"]
    with pytest.raises(AssertionError, match="output hash does not match"):
        capture.artifact(ws, "assembled/dailies.receipt.json")
    assert _diff({"a": 1, "b": 2}, {"a": 3, "c": 4}) == [
        "changed: a: expected 1, got 3",
        "missing: b",
        "unexpected: c",
    ]
