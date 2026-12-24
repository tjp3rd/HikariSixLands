"""Tests for the read-only fan-core catalog feeds (Phase 1, Slice A1)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from PIL import Image

from fan_agent_mvp.catalog_api import (
    DEMO_STUDIO,
    CatalogCardSummary,
    CatalogDropSummary,
    CatalogError,
    ProvenanceRecord,
    build_cards_v1,
    build_catalog_v1,
    build_drop_detail_v1,
    build_provenance_v1,
    compute_etag,
    render_rss_feed,
)
from fan_agent_mvp.config import FanAgentConfig
from fan_agent_mvp.process_once import run_process_once

CLEARED = "drop-cleared-01"
PENDING = "drop-pending-02"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_cleared_drop(inbox: Path, drop_id: str, title: str = "Visual preview frame") -> str:
    drop_dir = inbox / drop_id
    drop_dir.mkdir(parents=True, exist_ok=True)
    still = drop_dir / "keyframe.png"
    Image.new("RGB", (320, 180), (15, 25, 45)).save(still)
    digest = _sha(still)
    payload = {
        "drop_id": drop_id,
        "channel": "x",
        "title": title,
        "body": "Silent visual frame preview. Pending owner sign-off.",
        "assets": [
            {
                "path": "keyframe.png",
                "sha256": digest,
                "asset_kind": "still",
                "provider": "in-house",
                "model": "blender",
                "model_version": "4.2",
                "license_ref": "studio-original",
                "clearance": "cleared",
                "social_cleared": True,
                "requires_ai_disclosure": False,
            }
        ],
        "lore_receipt": {
            "drop_id": drop_id,
            "visual_reviewed": True,
            "caption_reviewed": True,
            "elowen_verdict": "PASS",
            "tashika_verdict": "AGREE",
            "flagged_issues": [],
            "reviewed_at_utc": "2026-12-21T06:00:00Z",
        },
    }
    (drop_dir / "drop.json").write_text(json.dumps(payload), encoding="utf-8")
    return digest


@pytest.fixture
def workspace(tmp_path: Path) -> tuple[Path, str]:
    cfg = FanAgentConfig(workspace_root=tmp_path / "workspace")
    assert cfg.inbox_dir is not None
    cfg.inbox_dir.mkdir(parents=True, exist_ok=True)
    digest = _write_cleared_drop(cfg.inbox_dir, CLEARED)
    pending = cfg.inbox_dir / PENDING
    pending.mkdir()
    Image.new("RGB", (320, 180), (1, 2, 3)).save(pending / "p.png")
    run_process_once(cfg, export_surfaces=False)
    _approve_four_gate(cfg.workspace_root, CLEARED)
    return cfg.workspace_root, digest


def _approve_four_gate(root: Path, drop_id: str) -> None:
    """Simulate LEO Gate 4 sign-off so the drop is fully four-gate approved."""
    path = root / "clearance" / f"{drop_id}_four_gate.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for key in ("gate1_lore", "gate2_rights", "gate3_platform", "gate4_owner", "overall"):
        data[key] = "approved"
    data["ready_for_leo_publish"] = True
    data["reasons"] = []
    path.write_text(json.dumps(data), encoding="utf-8")


def _snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): (_sha(p) if p.is_file() else "<dir>")
        for p in sorted(root.rglob("*"))
    }


# --- demo mode --------------------------------------------------------------


def test_demo_catalog_shape_and_locks() -> None:
    cat = build_catalog_v1("/nonexistent/ignored", demo_mode=True)
    assert cat["schema_version"] == "1.0"
    assert cat["mode"] == "demo"
    assert cat["studio"] == DEMO_STUDIO == "Example Studio"
    assert cat["drops_count"] == len(cat["drops"]) == 3
    assert cat["cards_count"] == 3
    assert cat["allow_paid"] is False and cat["auto_post"] is False
    assert cat["etag"] == compute_etag(cat)
    for drop in cat["drops"]:
        assert set(drop) == {f.name for f in dataclasses.fields(CatalogDropSummary)}
        assert drop["cleared"] is True


def test_demo_mode_is_deterministic_and_lore_free() -> None:
    a = build_catalog_v1("x", demo_mode=True)
    b = build_catalog_v1("y", demo_mode=True)
    assert a == b
    blob = json.dumps(
        [
            a,
            build_cards_v1("x", demo_mode=True),
            build_drop_detail_v1("x", "example-001", demo_mode=True),
        ]
    )
    for banned in ("30Tics", "30tics", "Hikari", "/workspace/", "/home/box/"):
        assert banned not in blob
    assert "anim" + "pipe" not in blob.lower()


def test_demo_drop_detail_and_unknown() -> None:
    detail = build_drop_detail_v1("x", "example-002", demo_mode=True)
    assert detail is not None
    assert detail["drop"]["drop_id"] == "example-002"
    assert detail["body"] and detail["provenance"][0]["receipt_source"] == "demo-fixture"
    assert build_drop_detail_v1("x", "example-404", demo_mode=True) is None


def test_demo_cards_feed() -> None:
    cards = build_cards_v1("x", demo_mode=True)
    assert cards["mode"] == "demo" and cards["cards_count"] == 3
    assert cards["offchain_playable"] is True
    for card in cards["cards"]:
        assert set(card) == {f.name for f in dataclasses.fields(CatalogCardSummary)}
        assert card["offchain_playable"] is True
    prov = build_provenance_v1("x", cards["cards"][0]["provenance_sha256"], demo_mode=True)
    assert prov is not None and prov["provenance"]["asset_name"] == cards["cards"][0]["card_id"]


def test_demo_provenance_lookup() -> None:
    cat = build_catalog_v1("x", demo_mode=True)
    sha = cat["drops"][1]["sha256"]
    prov = build_provenance_v1("x", sha.upper(), demo_mode=True)
    assert prov is not None
    assert set(prov["provenance"]) == {f.name for f in dataclasses.fields(ProvenanceRecord)}
    assert prov["provenance"]["drop_id"] == "example-002"
    assert build_provenance_v1("x", "0" * 64, demo_mode=True) is None


def test_dataclasses_are_frozen() -> None:
    rec = ProvenanceRecord("a" * 64, "d", "n", True, "approved", "src")
    with pytest.raises(dataclasses.FrozenInstanceError):
        rec.verified = False  # type-free assignment attempt
    assert issubclass(CatalogError, ValueError)


# --- workspace mode ---------------------------------------------------------


def test_workspace_lists_only_cleared_drops(workspace: tuple[Path, str]) -> None:
    root, digest = workspace
    cat = build_catalog_v1(root)
    assert cat["mode"] == "workspace"
    assert [d["drop_id"] for d in cat["drops"]] == [CLEARED]
    drop = cat["drops"][0]
    assert drop["sha256"] == digest
    assert drop["status"] == "cleared" and drop["cleared"] is True
    assert drop["provenance_url"].endswith("/api/v1/provenance/" + digest)
    assert cat["etag"] == compute_etag(cat)
    assert "/workspace" not in json.dumps(cat) and str(root) not in json.dumps(cat)


def test_workspace_reads_are_read_only(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    before = _snapshot(root)
    build_catalog_v1(root)
    build_drop_detail_v1(root, CLEARED)
    build_cards_v1(root)
    assert _snapshot(root) == before


def test_workspace_drop_detail(workspace: tuple[Path, str]) -> None:
    root, digest = workspace
    detail = build_drop_detail_v1(root, CLEARED)
    assert detail is not None
    assert detail["channels"] == ["x"]
    assert detail["provenance"][0]["sha256"] == digest
    assert detail["provenance"][0]["asset_name"] == "keyframe.png"
    assert detail["provenance"][0]["gate_status"] == "approved"
    assert build_drop_detail_v1(root, PENDING) is None
    assert build_drop_detail_v1(root, "no-such-drop") is None


def test_workspace_provenance(workspace: tuple[Path, str]) -> None:
    root, digest = workspace
    prov = build_provenance_v1(root, digest)
    assert prov is not None
    assert prov["provenance"]["drop_id"] == CLEARED
    assert prov["provenance"]["verified"] is True
    assert prov["provenance"]["receipt_source"] == f"clearance/{CLEARED}.json"
    assert build_provenance_v1(root, "f" * 64) is None


def test_workspace_drop_without_handoff_is_not_catalogued(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    (root / "drafts" / CLEARED / "yuna_handoff.json").unlink()
    assert build_catalog_v1(root)["drops"] == []


def test_workspace_blocked_four_gate_excludes_drop(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    path = root / "clearance" / f"{CLEARED}_four_gate.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["gate3_platform"] = "blocked"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert build_catalog_v1(root)["drops"] == []
    assert build_drop_detail_v1(root, CLEARED) is None


def test_workspace_tampered_clearance_is_not_trusted(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    path = root / "clearance" / f"{CLEARED}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["assets"][0]["social_cleared"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    assert build_catalog_v1(root)["drops"] == []


def test_workspace_custom_base_url(workspace: tuple[Path, str]) -> None:
    root, digest = workspace
    cat = build_catalog_v1(root, base_url="https://example.test/hub/")
    assert (
        cat["drops"][0]["provenance_url"] == f"https://example.test/hub/api/v1/provenance/{digest}"
    )


def test_empty_workspace(tmp_path: Path) -> None:
    cat = build_catalog_v1(tmp_path)
    assert cat["drops"] == [] and cat["drops_count"] == 0 and cat["cards_count"] == 0
    assert build_cards_v1(tmp_path)["cards"] == []


def test_workspace_cards(workspace: tuple[Path, str]) -> None:
    root, digest = workspace
    (root / "catalog").mkdir()
    rows = [
        {
            "card_id": "card-b",
            "name": "Card B",
            "rarity": "rare",
            "set_code": "S1",
            "provenance_sha256": digest,
        },
        {
            "card_id": "card-a",
            "name": "Card A",
            "rarity": "common",
            "set_code": "S1",
            "provenance_sha256": "a" * 64,
            "offchain_playable": False,
            "metadata": {"attack": 3},
        },
    ]
    (root / "catalog" / "cards.json").write_text(json.dumps({"cards": rows}), encoding="utf-8")
    cards = build_cards_v1(root)
    assert [c["card_id"] for c in cards["cards"]] == ["card-a", "card-b"]
    assert cards["cards"][0]["metadata"] == {"attack": 3}
    assert cards["cards"][0]["offchain_playable"] is False
    assert build_catalog_v1(root)["cards_count"] == 2
    prov = build_provenance_v1(root, "a" * 64)
    assert prov is not None and prov["provenance"]["receipt_source"] == "catalog/cards.json"


@pytest.mark.parametrize(
    "rows",
    [
        {"cards": [{"card_id": "x"}]},
        {"cards": ["not-an-object"]},
        {
            "cards": [
                {
                    "card_id": "a",
                    "name": "n",
                    "rarity": "r",
                    "set_code": "s",
                    "provenance_sha256": "zz",
                }
            ]
        },
        {
            "cards": [
                {
                    "card_id": "",
                    "name": "n",
                    "rarity": "r",
                    "set_code": "s",
                    "provenance_sha256": "a" * 64,
                }
            ]
        },
        {
            "cards": [
                {
                    "card_id": "a",
                    "name": "n",
                    "rarity": "r",
                    "set_code": "s",
                    "provenance_sha256": "a" * 64,
                    "offchain_playable": 1,
                }
            ]
        },
        {
            "cards": [
                {
                    "card_id": "a",
                    "name": "n",
                    "rarity": "r",
                    "set_code": "s",
                    "provenance_sha256": "a" * 64,
                    "metadata": [],
                }
            ]
        },
        {"nope": 1},
    ],
)
def test_invalid_cards_fail_closed(tmp_path: Path, rows: Any) -> None:
    (tmp_path / "catalog").mkdir()
    (tmp_path / "catalog" / "cards.json").write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(CatalogError):
        build_cards_v1(tmp_path)


def test_card_with_box_path_metadata_refused(tmp_path: Path) -> None:
    (tmp_path / "catalog").mkdir()
    row = {
        "card_id": "a",
        "name": "n",
        "rarity": "r",
        "set_code": "s",
        "provenance_sha256": "a" * 64,
        "metadata": {"src": "/workspace/private/x.png"},
    }
    (tmp_path / "catalog" / "cards.json").write_text(json.dumps([row]), encoding="utf-8")
    with pytest.raises(CatalogError, match="box path"):
        build_cards_v1(tmp_path)


def test_corrupt_json_fails_closed(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    (root / "clearance" / f"{CLEARED}.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(CatalogError):
        build_catalog_v1(root)


def test_corrupt_draft_fails_closed(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    (root / "drafts" / CLEARED / "x_draft.json").write_text("[]", encoding="utf-8")
    with pytest.raises(CatalogError):
        build_catalog_v1(root)


def test_draft_drop_id_mismatch_fails_closed(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    path = root / "drafts" / CLEARED / "x_draft.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["drop_id"] = "other-drop"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CatalogError, match="mismatch"):
        build_catalog_v1(root)


def test_secret_in_draft_refused(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    path = root / "drafts" / CLEARED / "x_draft.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["title"] = "leak ghp_" + "a" * 30
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CatalogError):
        build_catalog_v1(root)


# --- path safety ------------------------------------------------------------


def test_symlinked_workspace_root_refused(workspace: tuple[Path, str], tmp_path: Path) -> None:
    root, _ = workspace
    link = tmp_path / "root-link"
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(CatalogError):
        build_catalog_v1(link)


def test_symlinked_drafts_dir_refused(workspace: tuple[Path, str], tmp_path: Path) -> None:
    root, _ = workspace
    shutil.move(str(root / "drafts"), str(tmp_path / "drafts-real"))
    (root / "drafts").symlink_to(tmp_path / "drafts-real", target_is_directory=True)
    with pytest.raises(CatalogError):
        build_catalog_v1(root)


def test_symlinked_entry_refused(workspace: tuple[Path, str], tmp_path: Path) -> None:
    root, _ = workspace
    (root / "drafts" / "evil-link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(CatalogError, match="symlink"):
        build_catalog_v1(root)


def test_symlinked_clearance_file_refused(workspace: tuple[Path, str], tmp_path: Path) -> None:
    root, _ = workspace
    target = root / "clearance" / f"{CLEARED}.json"
    moved = tmp_path / "moved.json"
    shutil.move(str(target), str(moved))
    target.symlink_to(moved)
    with pytest.raises(CatalogError):
        build_catalog_v1(root)


def test_broken_symlink_fails_closed(workspace: tuple[Path, str]) -> None:
    root, _ = workspace
    (root / "clearance" / "broken.json").symlink_to(root / "missing.json")
    with pytest.raises(CatalogError):
        build_catalog_v1(root)


def test_traversal_in_workspace_root_refused(tmp_path: Path) -> None:
    with pytest.raises(CatalogError):
        build_catalog_v1(str(tmp_path) + "/../" + tmp_path.name)


def test_missing_workspace_root_refused(tmp_path: Path) -> None:
    with pytest.raises(CatalogError):
        build_catalog_v1(tmp_path / "missing")


def test_non_path_workspace_root_refused() -> None:
    bad_root: Any = 42
    with pytest.raises(CatalogError):
        build_catalog_v1(bad_root)


@pytest.mark.parametrize(
    "bad",
    ["../etc", "a/b", "..", "", ".hidden", "a\b", "a b", "/abs", "x" * 129, "a..b/..", None, 7],
)
def test_drop_id_traversal_rejected(bad: Any) -> None:
    with pytest.raises(CatalogError):
        build_drop_detail_v1("x", bad, demo_mode=True)


@pytest.mark.parametrize("bad", ["", "abc", "g" * 64, "a" * 63, "a" * 65, None, 5, "a" * 64 + "\n"])
def test_invalid_sha256_rejected(bad: Any) -> None:
    with pytest.raises(CatalogError):
        build_provenance_v1("x", bad, demo_mode=True)


@pytest.mark.parametrize("bad", ["yes", 1, None])
def test_non_bool_demo_mode_rejected(bad: Any) -> None:
    with pytest.raises(CatalogError):
        build_catalog_v1("x", demo_mode=bad)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "ftp://x.test",
        "example.test",
        "http://u:p@x.test",
        "http://x.test/?a=1",
        "http://x .test",
        3,
    ],
)
def test_bad_base_url_rejected(bad: Any) -> None:
    with pytest.raises(CatalogError):
        build_catalog_v1("x", demo_mode=True, base_url=bad)


# --- etag -------------------------------------------------------------------


def test_etag_deterministic_and_order_independent() -> None:
    assert compute_etag({"a": 1, "b": 2}) == compute_etag({"b": 2, "a": 1})
    assert compute_etag({"a": 1}) != compute_etag({"a": 2})
    tag = compute_etag("hello")
    assert tag == '"' + hashlib.sha256(b"hello").hexdigest() + '"'
    payload = {"a": 1}
    assert compute_etag({**payload, "etag": "whatever"}) == compute_etag(payload)


def test_etag_rejects_bad_types() -> None:
    with pytest.raises(CatalogError):
        bad: Any = 5
        compute_etag(bad)
    with pytest.raises(CatalogError):
        compute_etag({"bad": object()})


# --- RSS --------------------------------------------------------------------


def test_rss_is_valid_deterministic_rss2() -> None:
    cat = build_catalog_v1("x", demo_mode=True)
    feed = render_rss_feed(cat)
    assert feed == render_rss_feed(cat)
    root = ET.fromstring(feed)
    assert root.tag == "rss" and root.attrib["version"] == "2.0"
    items = root.findall("./channel/item")
    assert len(items) == 3
    assert items[0].findtext("guid") == "example-001"
    assert items[0].findtext("pubDate") == "Thu, 01 Jan 2026 00:00:00 GMT"
    assert feed.startswith('<?xml version="1.0" encoding="UTF-8"?>')


def test_rss_escapes_xml_and_strips_invalid_chars() -> None:
    payload = {
        "studio": "A & B",
        "drops": [
            {
                "drop_id": "d1",
                "title": "<script>alert('x')</script> & more",
                "body_preview": "badchar ]]> ok",
                "created_utc": "not-a-date",
            }
        ],
    }
    feed = render_rss_feed(payload, site_url="https://example.test")
    assert "<script>" not in feed and "&lt;script&gt;" in feed
    item = ET.fromstring(feed).find("./channel/item")
    assert item is not None
    assert item.findtext("title") == "<script>alert('x')</script> & more"
    assert item.findtext("description") == "badchar ]]> ok"
    assert item.find("pubDate") is None
    assert item.findtext("link") == "https://example.test/api/v1/drops/d1"


def test_rss_rejects_bad_payloads() -> None:
    with pytest.raises(CatalogError):
        bad: Any = ["not", "a", "dict"]
        render_rss_feed(bad)
    with pytest.raises(CatalogError):
        render_rss_feed({"drops": "nope"})
    with pytest.raises(CatalogError):
        render_rss_feed({"drops": ["nope"]})
    with pytest.raises(CatalogError):
        render_rss_feed({"drops": []}, site_url="javascript:alert(1)")
    with pytest.raises(CatalogError):
        render_rss_feed({"drops": [], "studio": "/workspace/leak"})


# ---
# Wave A samwise review regressions
# ---


def _rss_guids(root: Path) -> list[str | None]:
    feed = render_rss_feed(build_catalog_v1(root))
    return [item.findtext("guid") for item in ET.fromstring(feed).findall("./channel/item")]


def _assert_drop_absent(root: Path, drop_id: str, digest: str) -> None:
    assert drop_id not in [d["drop_id"] for d in build_catalog_v1(root)["drops"]]
    assert build_drop_detail_v1(root, drop_id) is None
    assert build_provenance_v1(root, digest) is None
    assert drop_id not in _rss_guids(root)


def test_regression_fully_approved_drop_is_published_everywhere(
    workspace: tuple[Path, str],
) -> None:
    root, digest = workspace
    assert [d["drop_id"] for d in build_catalog_v1(root)["drops"]] == [CLEARED]
    assert build_drop_detail_v1(root, CLEARED) is not None
    prov = build_provenance_v1(root, digest)
    assert prov is not None and prov["provenance"]["verified"] is True
    assert prov["provenance"]["verification_status"] == "verified"
    assert _rss_guids(root) == [CLEARED]


def test_regression_pending_gate4_drop_is_never_published(workspace: tuple[Path, str]) -> None:
    root, digest = workspace
    path = root / "clearance" / f"{CLEARED}_four_gate.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["gate4_owner"] = "pending"
    data["overall"] = "pending"
    data["ready_for_leo_publish"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    _assert_drop_absent(root, CLEARED, digest)


def test_regression_missing_four_gate_report_is_never_published(
    workspace: tuple[Path, str],
) -> None:
    root, digest = workspace
    (root / "clearance" / f"{CLEARED}_four_gate.json").unlink()
    _assert_drop_absent(root, CLEARED, digest)


_GATE_KEYS = ("gate1_lore", "gate2_rights", "gate3_platform", "gate4_owner")


@pytest.mark.parametrize("gate", _GATE_KEYS)
@pytest.mark.parametrize("value", ["pending", "blocked", "APPROVED", True, None])
def test_regression_any_non_approved_gate_is_never_published(
    workspace: tuple[Path, str], gate: str, value: Any
) -> None:
    root, digest = workspace
    path = root / "clearance" / f"{CLEARED}_four_gate.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data[gate] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    if value == "blocked" or value in ("pending", "APPROVED", True, None):
        ids = [d["drop_id"] for d in build_catalog_v1(root)["drops"]]
        assert CLEARED not in ids
        assert build_provenance_v1(root, digest) is None


@pytest.mark.parametrize(
    "mutate",
    [
        {"overall": "pending"},
        {"overall": "blocked"},
        {"ready_for_leo_publish": False},
        {"ready_for_leo_publish": 1},
        {"ready_for_leo_publish": "true"},
        {"drop_id": "someone-else"},
    ],
)
def test_regression_inconsistent_four_gate_report_is_never_published(
    workspace: tuple[Path, str], mutate: dict[str, Any]
) -> None:
    root, digest = workspace
    path = root / "clearance" / f"{CLEARED}_four_gate.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(mutate)
    path.write_text(json.dumps(data), encoding="utf-8")
    _assert_drop_absent(root, CLEARED, digest)


@pytest.mark.parametrize("content", ["{not json", "[]", "null", '"approved"'])
def test_regression_malformed_four_gate_report_is_never_published(
    workspace: tuple[Path, str], content: str
) -> None:
    root, digest = workspace
    (root / "clearance" / f"{CLEARED}_four_gate.json").write_text(content, encoding="utf-8")
    _assert_drop_absent(root, CLEARED, digest)


def test_regression_symlinked_four_gate_report_is_never_published(
    workspace: tuple[Path, str], tmp_path: Path
) -> None:
    root, digest = workspace
    path = root / "clearance" / f"{CLEARED}_four_gate.json"
    moved = tmp_path / "moved_four_gate.json"
    shutil.move(str(path), str(moved))
    path.symlink_to(moved)
    # A symlinked report is refused outright (CatalogError) or treated as unapproved.
    try:
        ids = [d["drop_id"] for d in build_catalog_v1(root)["drops"]]
    except CatalogError:
        return
    assert CLEARED not in ids
    assert build_provenance_v1(root, digest) is None


def _asset_copies(root: Path) -> list[Path]:
    return [p for p in sorted(root.rglob("keyframe.png")) if p.is_file()]


def test_regression_provenance_rehashes_asset_bytes_on_disk(
    workspace: tuple[Path, str],
) -> None:
    root, digest = workspace
    before = build_provenance_v1(root, digest)
    assert before is not None
    assert before["provenance"]["verified"] is True
    assert before["provenance"]["verification_status"] == "verified"
    copies = _asset_copies(root)
    assert copies
    Image.new("RGB", (320, 180), (200, 10, 10)).save(copies[0])
    assert _sha(copies[0]) != digest
    after = build_provenance_v1(root, digest)
    assert after is not None
    assert after["provenance"]["verified"] is False
    assert after["provenance"]["verification_status"] == "hash_mismatch"
    detail = build_drop_detail_v1(root, CLEARED)
    assert detail is not None
    assert detail["provenance"][0]["verified"] is False


def test_regression_provenance_missing_asset_is_not_verified(
    workspace: tuple[Path, str],
) -> None:
    root, digest = workspace
    copies = _asset_copies(root)
    assert copies
    for path in copies:
        path.unlink()
    prov = build_provenance_v1(root, digest)
    assert prov is not None
    assert prov["provenance"]["verified"] is False
    assert prov["provenance"]["verification_status"] == "asset_missing"


def test_regression_provenance_symlinked_asset_is_not_verified(
    workspace: tuple[Path, str], tmp_path: Path
) -> None:
    root, digest = workspace
    copies = _asset_copies(root)
    assert copies
    outside = tmp_path / "outside.png"
    shutil.copyfile(copies[0], outside)
    for path in copies:
        path.unlink()
        path.symlink_to(outside)
    prov = build_provenance_v1(root, digest)
    assert prov is not None
    assert prov["provenance"]["verified"] is False
    assert prov["provenance"]["verification_status"] == "unsafe_asset_path"


def test_regression_provenance_refuses_traversal_asset_path(
    workspace: tuple[Path, str],
) -> None:
    root, digest = workspace
    path = root / "clearance" / f"{CLEARED}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["assets"][0]["path"] = "../../outside/keyframe.png"
    path.write_text(json.dumps(data), encoding="utf-8")
    try:
        prov = build_provenance_v1(root, digest)
    except CatalogError:
        return
    if prov is not None:
        assert prov["provenance"]["verified"] is False


@pytest.mark.parametrize(
    "bad",
    ["a\x00b", "\ud800", "../x", "a?b=1", "bad id", "", 5, None, "a/b", "a#b"],
)
def test_regression_rss_rejects_invalid_drop_id(bad: Any) -> None:
    payload = {"studio": "Example Studio", "drops": [{"drop_id": bad, "title": "t"}]}
    with pytest.raises(CatalogError):
        render_rss_feed(payload)


def test_regression_rss_accepts_safe_drop_ids() -> None:
    payload = {"drops": [{"drop_id": "drop-ok_1.v2", "title": "t"}]}
    feed = render_rss_feed(payload)
    assert ET.fromstring(feed).findtext("./channel/item/guid") == "drop-ok_1.v2"

@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com:99999",
        "https://[::1",
        "https://example.com\\evil",
        "https://:secret@example.com",
        "https://@example.com",
        "https://:8080",
        "https://example.com/\u202eabc",
    ],
)
def test_catalog_base_url_rejects_malformed_credentials_backslash_and_bidi(
    tmp_path: Path, bad_url: str
) -> None:
    with pytest.raises(CatalogError):
        build_catalog_v1(tmp_path, demo_mode=True, base_url=bad_url)


def test_catalog_compute_etag_rejects_nan_and_circular_refs() -> None:
    with pytest.raises(CatalogError):
        compute_etag({"v": float("nan")})

    cyclic: dict[str, Any] = {}
    cyclic["self"] = cyclic
    with pytest.raises(CatalogError):
        compute_etag(cyclic)


# --- EL-33 Slice 1 polish: base_url edge cases and deep nesting ---------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com#",
        "https://example.com?",
        "https://example.com/#",
        "https://example.com/?",
        "https://example.com/hub#",
    ],
)
def test_catalog_base_url_rejects_bare_query_or_fragment_marker(
    tmp_path: Path, bad_url: str
) -> None:
    with pytest.raises(CatalogError, match="query or fragment"):
        build_catalog_v1(tmp_path, demo_mode=True, base_url=bad_url)
    with pytest.raises(CatalogError, match="query or fragment"):
        render_rss_feed({"drops": []}, site_url=bad_url)


@pytest.mark.parametrize("space", ["\u00a0", "\u3000", "\u2003", "\u2028"])
@pytest.mark.parametrize(
    "template",
    ["https://example{s}.com", "https://example.com/{s}hub", "https://example.com/hub{s}"],
)
def test_catalog_base_url_rejects_unicode_whitespace(
    tmp_path: Path, space: str, template: str
) -> None:
    bad_url = template.format(s=space)
    with pytest.raises(CatalogError, match="whitespace"):
        build_catalog_v1(tmp_path, demo_mode=True, base_url=bad_url)


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com:",
        "https://example.com:/",
        "https://example.com:/hub",
        "http://[::1]:",
        "http://127.0.0.1:/",
    ],
)
def test_catalog_base_url_rejects_empty_port(tmp_path: Path, bad_url: str) -> None:
    with pytest.raises(CatalogError, match="empty port"):
        build_catalog_v1(tmp_path, demo_mode=True, base_url=bad_url)


@pytest.mark.parametrize(
    "good_url",
    ["https://example.com", "https://example.com:8443/hub/", "http://[::1]:3847/"],
)
def test_catalog_base_url_still_accepts_valid_urls(tmp_path: Path, good_url: str) -> None:
    payload = build_catalog_v1(tmp_path, demo_mode=True, base_url=good_url)
    assert payload["drops"]


def _deeply_nested_list(depth: int) -> list[Any]:
    node: list[Any] = []
    for _ in range(depth):
        node = [node]
    return node


@pytest.mark.parametrize("depth", [100, 5000, 200_000])
def test_catalog_rss_rejects_deeply_nested_payload(depth: int) -> None:
    payload = {"drops": [{"drop_id": "d", "extra": _deeply_nested_list(depth)}]}
    with pytest.raises(CatalogError, match="nested too deeply"):
        render_rss_feed(payload)


@pytest.mark.parametrize("depth", [20_000, 200_000])
def test_catalog_compute_etag_rejects_deeply_nested_payload(depth: int) -> None:
    with pytest.raises(CatalogError, match="nested too deeply"):
        compute_etag({"deep": _deeply_nested_list(depth)})


def test_catalog_rss_accepts_moderately_nested_payload() -> None:
    node: Any = "ok"
    for _ in range(20):
        node = {"k": [node]}
    feed = render_rss_feed({"drops": [{"drop_id": "d", "extra": node}]})
    assert "<rss" in feed
