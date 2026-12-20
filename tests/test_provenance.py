"""Offline tests for animepipe.contract.provenance (synthetic assets in tmp_path only)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from animepipe.contract import provenance
from animepipe.contract.provenance import (
    ProvenanceEntry,
    ProvenanceError,
    ProvenanceLedger,
    check_clearance_ready,
    record_asset_provenance,
    verify_provenance_ledger,
)
from tests.private_term_hashes import contains_private_term

MODULE_FILE = Path(provenance.__file__)


def _write(root: Path, rel: str, data: bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "assets"
    _write(r, "images/hero.png", b"hero-bytes")
    _write(r, "audio/theme.wav", b"theme-bytes")
    _write(r, "top.txt", b"top")
    return r


def _ledger(root: Path) -> ProvenanceLedger:
    return ProvenanceLedger(root=str(root))


def test_exports_are_exact() -> None:
    assert provenance.__all__ == [
        "ProvenanceEntry",
        "ProvenanceLedger",
        "check_clearance_ready",
        "record_asset_provenance",
        "verify_provenance_ledger",
    ]
    for name in provenance.__all__:
        assert hasattr(provenance, name)


def test_record_stores_hash_size_origin_and_clearance(root: Path) -> None:
    led = _ledger(root)
    entry = record_asset_provenance(led, "images/hero.png", "in-house render", "cleared")
    assert isinstance(entry, ProvenanceEntry)
    assert entry.path == "images/hero.png"
    assert entry.sha256 == hashlib.sha256(b"hero-bytes").hexdigest()
    assert entry.size_bytes == len(b"hero-bytes")
    assert entry.origin == "in-house render"
    assert entry.clearance == "cleared"
    assert led.entries == [entry]


def test_entries_sorted_and_rerecord_replaces(root: Path) -> None:
    led = _ledger(root)
    record_asset_provenance(led, "top.txt", "a", "pending")
    record_asset_provenance(led, "images/hero.png", "b", "cleared")
    record_asset_provenance(led, "audio/theme.wav", "c", "cleared")
    assert [e.path for e in led.entries] == ["audio/theme.wav", "images/hero.png", "top.txt"]
    record_asset_provenance(led, "./top.txt", "a2", "CLEARED")
    assert len(led.entries) == 3
    top = led.get("top.txt")
    assert top is not None and top.origin == "a2" and top.clearance == "cleared"


def test_path_normalization(root: Path) -> None:
    led = _ledger(root)
    e = record_asset_provenance(led, "images/./hero.png", "x", "cleared")
    assert e.path == "images/hero.png"


def test_absolute_path_inside_root_becomes_portable(root: Path) -> None:
    led = _ledger(root)
    e = record_asset_provenance(led, str(root / "audio" / "theme.wav"), "x", "cleared")
    assert e.path == "audio/theme.wav"


def test_absolute_path_without_root_is_rejected(root: Path) -> None:
    led = ProvenanceLedger()
    with pytest.raises(ProvenanceError):
        record_asset_provenance(led, str(root / "top.txt"), "x", "cleared")


def test_absolute_path_outside_root_is_rejected(root: Path, tmp_path: Path) -> None:
    outside = _write(tmp_path, "outside.bin", b"x")
    with pytest.raises(ProvenanceError):
        record_asset_provenance(_ledger(root), str(outside), "x", "cleared")


@pytest.mark.parametrize("bad", ["../escape.txt", "images/../../escape.txt", "/abs/file.txt", "", "   ", ".", ".."])
def test_traversal_and_invalid_paths_rejected(root: Path, bad: str) -> None:
    with pytest.raises(ProvenanceError):
        record_asset_provenance(_ledger(root), bad, "x", "cleared")


def test_symlink_escape_rejected_at_record(root: Path, tmp_path: Path) -> None:
    outside = _write(tmp_path, "secret.bin", b"s")
    os.symlink(outside, root / "link.bin")
    with pytest.raises(ProvenanceError):
        record_asset_provenance(_ledger(root), "link.bin", "x", "cleared")


def test_missing_and_directory_assets_rejected(root: Path) -> None:
    led = _ledger(root)
    with pytest.raises(ProvenanceError):
        record_asset_provenance(led, "nope.png", "x", "cleared")
    with pytest.raises(ProvenanceError):
        record_asset_provenance(led, "images", "x", "cleared")


@pytest.mark.parametrize("bad", ["", "  ", None, 3])
def test_invalid_origin_rejected(root: Path, bad: object) -> None:
    with pytest.raises(ProvenanceError):
        record_asset_provenance(_ledger(root), "top.txt", bad, "cleared")


@pytest.mark.parametrize("bad", ["approved", "", "clear", None])
def test_invalid_clearance_rejected(root: Path, bad: object) -> None:
    with pytest.raises(ProvenanceError):
        record_asset_provenance(_ledger(root), "top.txt", "x", bad)


def test_record_requires_ledger(root: Path) -> None:
    with pytest.raises(ProvenanceError):
        record_asset_provenance({}, "top.txt", "x", "cleared")


def test_relative_path_without_root_uses_cwd(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(root)
    led = ProvenanceLedger()
    e = record_asset_provenance(led, "top.txt", "x", "cleared")
    assert e.path == "top.txt"


def test_verify_passes_for_unchanged_files(root: Path) -> None:
    led = _ledger(root)
    record_asset_provenance(led, "images/hero.png", "x", "cleared")
    record_asset_provenance(led, "top.txt", "x", "pending")
    report = verify_provenance_ledger(led, root)
    assert report["ok"] is True
    assert report["checked"] == 2
    assert report["issues"] == []
    assert report["root"] == "assets"


def test_verify_detects_modified_and_missing(root: Path) -> None:
    led = _ledger(root)
    record_asset_provenance(led, "images/hero.png", "x", "cleared")
    record_asset_provenance(led, "top.txt", "x", "cleared")
    (root / "images" / "hero.png").write_bytes(b"tampered!!")
    (root / "top.txt").unlink()
    report = verify_provenance_ledger(led, root)
    assert report["ok"] is False
    assert [(i["path"], i["code"]) for i in report["issues"]] == [
        ("images/hero.png", "hash_mismatch"),
        ("top.txt", "missing"),
    ]


def test_verify_detects_size_mismatch_with_same_hash(root: Path) -> None:
    led = _ledger(root)
    e = record_asset_provenance(led, "top.txt", "x", "cleared")
    led.entries = [ProvenanceEntry(e.path, e.sha256, e.size_bytes + 1, e.origin, e.clearance)]
    report = verify_provenance_ledger(led, root)
    assert [i["code"] for i in report["issues"]] == ["size_mismatch"]


def test_verify_detects_directory_target(root: Path) -> None:
    led = _ledger(root)
    e = record_asset_provenance(led, "top.txt", "x", "cleared")
    led.entries = [ProvenanceEntry("images", e.sha256, e.size_bytes, e.origin, e.clearance)]
    report = verify_provenance_ledger(led, root)
    assert [i["code"] for i in report["issues"]] == ["not_a_file"]


def test_verify_rejects_traversal_in_loaded_entry(root: Path, tmp_path: Path) -> None:
    _write(tmp_path, "outside.bin", b"o")
    led = ProvenanceLedger(
        entries=[ProvenanceEntry("../outside.bin", hashlib.sha256(b"o").hexdigest(), 1, "x", "cleared")]
    )
    report = verify_provenance_ledger(led, root)
    assert report["ok"] is False
    assert report["issues"][0]["code"] == "path_escape"


def test_verify_rejects_symlink_escape(root: Path, tmp_path: Path) -> None:
    outside = _write(tmp_path, "outside.bin", b"o")
    os.symlink(outside, root / "link.bin")
    led = ProvenanceLedger(
        entries=[ProvenanceEntry("link.bin", hashlib.sha256(b"o").hexdigest(), 1, "x", "cleared")]
    )
    report = verify_provenance_ledger(led, root)
    assert [i["code"] for i in report["issues"]] == ["path_escape"]


def test_verify_missing_root(root: Path, tmp_path: Path) -> None:
    report = verify_provenance_ledger(_ledger(root), tmp_path / "absent")
    assert report["ok"] is False
    assert report["issues"][0]["code"] == "missing_root"


def test_verify_report_has_no_absolute_paths(root: Path) -> None:
    led = _ledger(root)
    record_asset_provenance(led, "top.txt", "x", "cleared")
    (root / "top.txt").unlink()
    text = json.dumps(verify_provenance_ledger(led, root))
    assert str(root) not in text


def test_clearance_ready_all_cleared(root: Path) -> None:
    led = _ledger(root)
    record_asset_provenance(led, "top.txt", "x", "cleared")
    record_asset_provenance(led, "images/hero.png", "x", "cleared")
    res = check_clearance_ready(led)
    assert res["ready"] is True
    assert res["total"] == 2
    assert res["blocking"] == []
    assert res["counts"] == {"cleared": 2, "pending": 0, "restricted": 0, "rejected": 0}


@pytest.mark.parametrize("status", ["pending", "restricted", "rejected"])
def test_clearance_not_ready_when_any_not_cleared(root: Path, status: str) -> None:
    led = _ledger(root)
    record_asset_provenance(led, "top.txt", "x", "cleared")
    record_asset_provenance(led, "images/hero.png", "x", status)
    res = check_clearance_ready(led)
    assert res["ready"] is False
    assert res["blocking"] == [{"clearance": status, "path": "images/hero.png"}]
    assert res["counts"][status] == 1


def test_empty_ledger_not_ready() -> None:
    res = check_clearance_ready(ProvenanceLedger())
    assert res["ready"] is False
    assert res["total"] == 0


def test_json_round_trip_is_deterministic(root: Path) -> None:
    led = _ledger(root)
    record_asset_provenance(led, "top.txt", "x", "pending")
    record_asset_provenance(led, "images/hero.png", "y", "cleared")
    text = led.to_json()
    again = ProvenanceLedger.from_json(text)
    assert again.to_json() == text
    assert again.entries == sorted(led.entries, key=lambda e: e.path)
    assert again.root is None
    shuffled = ProvenanceLedger(entries=list(reversed(led.entries)))
    assert shuffled.to_json() == text
    doc = json.loads(text)
    assert doc["ledger_version"] == "1"
    assert list(doc) == sorted(doc)


def test_save_and_load_file(root: Path, tmp_path: Path) -> None:
    led = _ledger(root)
    record_asset_provenance(led, "audio/theme.wav", "x", "restricted")
    out = tmp_path / "ledger.json"
    led.save(out)
    assert out.read_text(encoding="utf-8") == led.to_json()
    assert ProvenanceLedger.load(out).to_json() == led.to_json()


@pytest.mark.parametrize(
    "doc",
    [
        [],
        {"entries": {}},
        {"ledger_version": "99", "entries": []},
        {"entries": [{"path": "../x", "sha256": "a" * 64, "size_bytes": 1, "origin": "o", "clearance": "cleared"}]},
        {"entries": [{"path": "a", "sha256": "zz", "size_bytes": 1, "origin": "o", "clearance": "cleared"}]},
        {"entries": [{"path": "a", "sha256": "a" * 64, "size_bytes": -1, "origin": "o", "clearance": "cleared"}]},
        {"entries": [{"path": "a", "sha256": "a" * 64, "size_bytes": 1, "origin": "", "clearance": "cleared"}]},
        {"entries": [{"path": "a", "sha256": "a" * 64, "size_bytes": 1, "origin": "o", "clearance": "maybe"}]},
        {"entries": [
            {"path": "a", "sha256": "a" * 64, "size_bytes": 1, "origin": "o", "clearance": "cleared"},
            {"path": "a", "sha256": "a" * 64, "size_bytes": 1, "origin": "o", "clearance": "cleared"},
        ]},
        {"entries": ["not-an-object"]},
    ],
)
def test_from_dict_rejects_invalid_documents(doc: object) -> None:
    with pytest.raises(ProvenanceError):
        ProvenanceLedger.from_dict(doc)


def test_from_json_rejects_malformed_text() -> None:
    with pytest.raises(ProvenanceError):
        ProvenanceLedger.from_json("{not json")


def test_module_and_tests_are_clean() -> None:
    for path in (MODULE_FILE, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        low = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in low
        assert "/" + "workspace/" not in text
        assert "/" + "home/box/" not in text
