"""Tests for animepipe.adapter.campaign_bridge (distribution playbook handoff seam)."""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from animepipe.adapter import campaign_bridge as cb
from animepipe.adapter.campaign_bridge import (
    CampaignBridgeError,
    CampaignSlot,
    DistributionManifest,
    build_distribution_manifest,
    match_exports_to_slots,
    validate_distribution_manifest,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(cb.__file__)
TEST_PATH = Path(__file__)

HOST = "/" + "workspace" + "/"
HOME = "/" + "home" + "/"
RETIRED = ("ani" + "mpipe", "Shot" + "Manifest", "Sheet" + "Manifest", "I" + "GS")


def _slots() -> list[dict]:
    return [
        {"slot_id": "wide-main", "aspect_ratio": "16:9", "max_duration_s": 600, "formats": ["mp4"]},
        {"slot_id": "vertical-short", "aspect_ratio": "9:16", "max_duration_s": 60,
         "formats": [".MP4"], "require_thumbnail": True, "require_captions": True,
         "channel": "short_vertical"},
        {"slot_id": "square-feed", "aspect_ratio": "1:1", "max_duration_s": 90},
    ]


def _artifacts() -> list[dict]:
    return [
        {"path": "exports/master_16x9.mp4", "aspect_ratio": "16:9", "duration_s": 540,
         "clearance": "cleared"},
        {"path": "exports/vertical_45s.mp4", "aspect_ratio": "9:16", "duration_s": 45,
         "clearance": "cleared"},
        {"path": "exports/vertical_30s.mp4", "aspect_ratio": "9:16", "duration_s": 30,
         "clearance": "cleared"},
        {"path": "exports/vertical_90s.mp4", "aspect_ratio": "9:16", "duration_s": 90,
         "clearance": "cleared"},
        {"path": "thumbs/vertical.png", "kind": "thumbnail", "aspect_ratio": "9:16",
         "clearance": "cleared"},
        {"path": "captions/vertical.srt", "kind": "caption", "clearance": "cleared"},
        {"path": "exports/square.webm", "aspect_ratio": "1:1", "duration_s": 80,
         "clearance": "pending"},
    ]


def _match(manifest: DistributionManifest, slot_id: str) -> dict:
    return next(m for m in manifest.matches if m["slot_id"] == slot_id)


# --------------------------------------------------------------------------- #
# Exports and slots
# --------------------------------------------------------------------------- #
def test_public_exports() -> None:
    required = {
        "CampaignSlot", "DistributionManifest", "build_distribution_manifest",
        "validate_distribution_manifest", "match_exports_to_slots",
    }
    assert required <= set(cb.__all__)
    for name in cb.__all__:
        assert hasattr(cb, name)


def test_slot_normalizes_fields() -> None:
    slot = CampaignSlot("s1", "1920x1080", 30, formats=("MP4", ".mov", "mp4"))
    assert slot.aspect_ratio == "16:9"
    assert slot.formats == ("mov", "mp4")
    assert slot.max_duration_s == 30.0
    assert slot.channel == "generic"
    assert slot.accepted_clearance == ("cleared",)
    assert CampaignSlot.from_dict(slot.to_dict()) == slot


@pytest.mark.parametrize(
    "kwargs",
    [
        {"slot_id": "", "aspect_ratio": "16:9"},
        {"slot_id": "bad id", "aspect_ratio": "16:9"},
        {"slot_id": "s", "aspect_ratio": "wide"},
        {"slot_id": "s", "aspect_ratio": "0:9"},
        {"slot_id": "s", "aspect_ratio": "16:9", "max_duration_s": 0},
        {"slot_id": "s", "aspect_ratio": "16:9", "max_duration_s": float("inf")},
        {"slot_id": "s", "aspect_ratio": "16:9", "max_duration_s": True},
        {"slot_id": "s", "aspect_ratio": "16:9", "formats": ("m p4",)},
        {"slot_id": "s", "aspect_ratio": "16:9", "require_thumbnail": "yes"},
        {"slot_id": "s", "aspect_ratio": "16:9", "channel": "bad label!"},
        {"slot_id": "s", "aspect_ratio": "16:9", "accepted_clearance": ()},
    ],
)
def test_slot_rejects_invalid(kwargs: dict) -> None:
    with pytest.raises(CampaignBridgeError):
        CampaignSlot(**kwargs)


def test_slot_from_dict_rejects_unknown_and_missing() -> None:
    with pytest.raises(CampaignBridgeError):
        CampaignSlot.from_dict({"slot_id": "s", "aspect_ratio": "1:1", "platform": "x"})
    with pytest.raises(CampaignBridgeError):
        CampaignSlot.from_dict({"slot_id": "s"})
    with pytest.raises(CampaignBridgeError):
        CampaignSlot.from_dict(["s"])


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #
def test_build_matches_by_all_criteria() -> None:
    m = build_distribution_manifest(_slots(), _artifacts())
    wide = _match(m, "wide-main")
    assert wide["status"] == "matched"
    assert wide["video"]["path"] == "exports/master_16x9.mp4"

    vert = _match(m, "vertical-short")
    assert vert["status"] == "matched"
    assert vert["video"]["path"] == "exports/vertical_45s.mp4"  # longest fitting cut
    assert vert["thumbnail"]["path"] == "thumbs/vertical.png"
    assert vert["caption"]["path"] == "captions/vertical.srt"
    assert vert["rejected"] == {"aspect_ratio": 2, "duration_ceiling": 1}

    square = _match(m, "square-feed")
    assert square["status"] == "unmatched"
    assert square["missing"] == ["video"]
    assert square["rejected"]["clearance"] == 1

    assert m.ready is False
    assert m.summary == {
        "slots": 3, "matched": 2, "partial": 0, "unmatched": 1, "unassigned_artifacts": 3,
    }
    unassigned = {a["path"] for a in m.unassigned_artifacts}
    assert unassigned == {
        "exports/vertical_30s.mp4", "exports/vertical_90s.mp4", "exports/square.webm",
    }


def test_partial_when_required_sidecar_missing() -> None:
    arts = [a for a in _artifacts() if a.get("kind") != "caption"]
    m = build_distribution_manifest(_slots(), arts)
    vert = _match(m, "vertical-short")
    assert vert["status"] == "partial"
    assert vert["missing"] == ["caption"]


def test_format_mismatch_rejected_and_duration_at_ceiling_allowed() -> None:
    slots = [{"slot_id": "v", "aspect_ratio": "9:16", "max_duration_s": 45, "formats": ["mov"]}]
    res = match_exports_to_slots(_artifacts(), slots)
    assert res["slots"][0]["status"] == "unmatched"
    assert res["slots"][0]["rejected"]["format"] == 3
    slots = [{"slot_id": "v", "aspect_ratio": "9:16", "max_duration_s": 45}]
    res = match_exports_to_slots(_artifacts(), slots)
    assert res["slots"][0]["video"]["path"] == "exports/vertical_45s.mp4"


def test_slot_may_widen_accepted_clearance() -> None:
    slots = [{"slot_id": "sq", "aspect_ratio": "1:1", "accepted_clearance": ["cleared", "pending"]}]
    res = match_exports_to_slots(_artifacts(), slots)
    assert res["slots"][0]["video"]["path"] == "exports/square.webm"


def test_same_artifact_can_fill_multiple_slots() -> None:
    slots = [
        {"slot_id": "a", "aspect_ratio": "16:9"},
        {"slot_id": "b", "aspect_ratio": "16:9", "max_duration_s": 600},
    ]
    res = match_exports_to_slots(_artifacts(), slots)
    assert [s["video"]["path"] for s in res["slots"]] == ["exports/master_16x9.mp4"] * 2


def test_deterministic_regardless_of_input_order() -> None:
    a = build_distribution_manifest(_slots(), _artifacts()).to_json()
    b = build_distribution_manifest(list(reversed(_slots())), list(reversed(_artifacts()))).to_json()
    c = build_distribution_manifest(
        [CampaignSlot.from_dict(s) for s in _slots()], _artifacts()
    ).to_json()
    assert a == b == c
    assert a.endswith("\n")
    assert [s["slot_id"] for s in json.loads(a)["slots"]] == ["square-feed", "vertical-short", "wide-main"]


def test_ready_when_all_slots_matched() -> None:
    m = build_distribution_manifest(
        [{"slot_id": "wide-main", "aspect_ratio": "16:9"}], _artifacts()
    )
    assert m.ready is True
    assert build_distribution_manifest([], []).ready is False


def test_paths_are_portable_relative() -> None:
    arts = _artifacts()
    arts[0]["path"] = "./exports//master_16x9.mp4"
    arts[1]["path"] = "exports\\vertical_45s.mp4"
    m = build_distribution_manifest(_slots(), arts)
    text = m.to_json()
    assert HOST not in text and HOME not in text
    assert _match(m, "wide-main")["video"]["path"] == "exports/master_16x9.mp4"
    assert _match(m, "vertical-short")["video"]["path"] == "exports/vertical_45s.mp4"


@pytest.mark.parametrize(
    "bad",
    [HOST + "animepipe-v0/exports/a.mp4", HOME + "box/a.mp4", "/abs/a.mp4", "C:\\a.mp4",
     "../outside/a.mp4", "exports/../../a.mp4", "file:///a.mp4", "", None],
)
def test_rejects_non_portable_paths(bad: object) -> None:
    arts = [{"path": bad, "aspect_ratio": "16:9", "duration_s": 10, "clearance": "cleared"}]
    with pytest.raises(CampaignBridgeError):
        build_distribution_manifest(_slots(), arts)


@pytest.mark.parametrize(
    "bad",
    [
        {"path": "a.mp4", "duration_s": 1},
        {"path": "a.mp4", "aspect_ratio": "16:9"},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": -1},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": float("nan")},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "kind": "audio"},
        {"path": "a.mp4", "aspect_ratio": "16:9", "duration_s": 1, "extra": 1},
        {"path": "noext", "aspect_ratio": "16:9", "duration_s": 1},
        "not-an-object",
    ],
)
def test_rejects_malformed_artifacts(bad: object) -> None:
    with pytest.raises(CampaignBridgeError):
        build_distribution_manifest(_slots(), [bad])


def test_rejects_duplicates_and_non_lists() -> None:
    with pytest.raises(CampaignBridgeError):
        build_distribution_manifest(_slots() + [_slots()[0]], _artifacts())
    with pytest.raises(CampaignBridgeError):
        build_distribution_manifest(_slots(), _artifacts() + [_artifacts()[0]])
    with pytest.raises(CampaignBridgeError):
        build_distribution_manifest({"slot_id": "x"}, _artifacts())
    with pytest.raises(CampaignBridgeError):
        match_exports_to_slots({"path": "a.mp4"}, _slots())


def test_inputs_are_not_mutated() -> None:
    slots, arts = _slots(), _artifacts()
    s0, a0 = copy.deepcopy(slots), copy.deepcopy(arts)
    build_distribution_manifest(slots, arts)
    assert slots == s0 and arts == a0


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def test_validate_accepts_built_manifest_in_all_forms() -> None:
    m = build_distribution_manifest(_slots(), _artifacts())
    for form in (m, m.to_dict(), m.to_json()):
        report = validate_distribution_manifest(form)
        assert report == {"ok": True, "errors": [], "warnings": []}


def test_validate_detects_tampering() -> None:
    base = build_distribution_manifest(_slots(), _artifacts()).to_dict()

    d = copy.deepcopy(base)
    d["matches"][1]["video"]["duration_s"] = 500
    assert not validate_distribution_manifest(d)["ok"]

    d = copy.deepcopy(base)
    d["matches"][1]["video"]["path"] = HOST + "x.mp4"
    rep = validate_distribution_manifest(d)
    assert not rep["ok"] and any("host path" in e for e in rep["errors"])

    d = copy.deepcopy(base)
    d["matches"][1]["video"]["clearance"] = "blocked"
    assert not validate_distribution_manifest(d)["ok"]

    d = copy.deepcopy(base)
    d["matches"][0]["slot_id"] = "ghost"
    assert not validate_distribution_manifest(d)["ok"]

    d = copy.deepcopy(base)
    d["ready"] = True
    assert not validate_distribution_manifest(d)["ok"]

    d = copy.deepcopy(base)
    d["summary"]["matched"] = 3
    assert not validate_distribution_manifest(d)["ok"]

    d = copy.deepcopy(base)
    d["matches"][2]["status"] = "unmatched"
    assert not validate_distribution_manifest(d)["ok"]

    d = copy.deepcopy(base)
    d["matches"].pop()
    assert not validate_distribution_manifest(d)["ok"]

    d = copy.deepcopy(base)
    d["schema"] = "other"
    d["version"] = "9"
    d["surprise"] = 1
    assert len(validate_distribution_manifest(d)["errors"]) >= 3


def test_validate_rejects_bad_top_level() -> None:
    assert not validate_distribution_manifest("{not json")["ok"]
    assert not validate_distribution_manifest(42)["ok"]
    assert not validate_distribution_manifest([])["ok"]
    assert not validate_distribution_manifest({})["ok"]


def test_validate_warns_on_unsorted_slots() -> None:
    d = build_distribution_manifest(_slots(), _artifacts()).to_dict()
    d["slots"].reverse()
    rep = validate_distribution_manifest(d)
    assert rep["warnings"] == ["slots are not sorted by slot_id"]


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_no_network_imports_suppressions_or_host_paths() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib"}
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & banned
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned
        for token in ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma"):
            assert token not in text.lower()
    module_text = MODULE_PATH.read_text(encoding="utf-8")
    assert HOST not in module_text and HOME not in module_text


def test_no_private_or_retired_terms() -> None:
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        for term in RETIRED:
            assert term.lower() not in text.lower()
