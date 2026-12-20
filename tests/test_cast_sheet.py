"""Tests for the pure-data continuity sheet contract (animepipe.contract.cast_sheet)."""

from __future__ import annotations

import ast
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.contract import cast_sheet
from animepipe.contract.cast_sheet import (
    CastEntry,
    CastSheet,
    CastSheetError,
    build_cast_sheet,
    cast_sheet_to_json,
    resolve_shot_cast,
    validate_cast_sheet,
)
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
OWN_FILES = (
    ROOT / "animepipe" / "contract" / "cast_sheet.py",
    ROOT / "tests" / "test_cast_sheet.py",
)


def _entries() -> list[dict[str, object]]:
    return [
        {"entry_id": "loc_b", "kind": "location", "reference_paths": ["locations/b/bg.png"]},
        {
            "entry_id": "char_a",
            "kind": "character",
            "label": "Lead A",
            "asset_pack_path": "packs/char_a",
            "variants": ["default", "alt_outfit"],
            "default_variant": "default",
            "aliases": ["lead", "a1"],
            "tags": ["zeta", "alpha"],
        },
        {"entry_id": "prop_x", "kind": "prop", "aliases": ["item_x"]},
        {"entry_id": "char_b", "kind": "character"},
        {"entry_id": "loc_a", "kind": "location"},
    ]


def _sheet() -> dict[str, object]:
    return build_cast_sheet("sheet_01", _entries())


def test_required_exports_in_all() -> None:
    for name in ("CastEntry", "CastSheet", "build_cast_sheet", "validate_cast_sheet", "resolve_shot_cast"):
        assert name in cast_sheet.__all__
        assert hasattr(cast_sheet, name)


def test_build_orders_by_kind_then_id_and_counts() -> None:
    sheet = _sheet()
    ids = [e["entry_id"] for e in sheet["entries"]]
    assert ids == ["char_a", "char_b", "prop_x", "loc_a", "loc_b"]
    assert sheet["counts"] == {"character": 2, "prop": 1, "location": 2}
    assert sheet["sheet_version"] == "1.0"
    assert sheet["sheet_id"] == "sheet_01"


def test_build_is_independent_of_input_order() -> None:
    base = cast_sheet_to_json(_sheet())
    rng = random.Random(7)
    for _ in range(10):
        shuffled = _entries()
        rng.shuffle(shuffled)
        assert cast_sheet_to_json(build_cast_sheet("sheet_01", shuffled)) == base


def test_aliases_and_tags_sorted_and_optional_keys_omitted() -> None:
    sheet = _sheet()
    char_a = sheet["entries"][0]
    assert char_a["aliases"] == ["a1", "lead"]
    assert char_a["tags"] == ["alpha", "zeta"]
    char_b = sheet["entries"][1]
    assert set(char_b) == {"entry_id", "kind"}


def test_build_accepts_cast_entry_objects_and_tuples() -> None:
    sheet = build_cast_sheet("s", [CastEntry("p1", "prop", aliases=("z", "a"), reference_paths=("a/b.png",))])
    assert sheet["entries"][0]["aliases"] == ["a", "z"]
    assert sheet["entries"][0]["reference_paths"] == ["a/b.png"]


def test_roundtrip_via_cast_sheet_and_json() -> None:
    sheet = _sheet()
    typed = CastSheet.from_dict(sheet)
    assert typed.to_dict() == sheet
    assert validate_cast_sheet(typed).passed
    text = cast_sheet_to_json(sheet)
    assert text.endswith("\n")
    assert json.loads(text) == sheet
    assert cast_sheet_to_json(json.loads(text)) == text


@pytest.mark.parametrize(
    "bad",
    [
        {"entry_id": "bad id", "kind": "prop"},
        {"entry_id": "", "kind": "prop"},
        {"entry_id": "p", "kind": "vehicle"},
        {"entry_id": "p"},
        {"kind": "prop"},
        {"entry_id": "p", "kind": "prop", "colour": "red"},
        {"entry_id": "p", "kind": "prop", "label": "  "},
        {"entry_id": "p", "kind": "prop", "asset_pack_path": "/abs/pack"},
        {"entry_id": "p", "kind": "prop", "asset_pack_path": "../pack"},
        {"entry_id": "p", "kind": "prop", "asset_pack_path": "packs\\p"},
        {"entry_id": "p", "kind": "prop", "asset_pack_path": "~/pack"},
        {"entry_id": "p", "kind": "prop", "asset_pack_path": "C:/pack"},
        {"entry_id": "p", "kind": "prop", "reference_paths": ["ok.png", "/etc/x.png"]},
        {"entry_id": "p", "kind": "prop", "reference_paths": "ok.png"},
        {"entry_id": "p", "kind": "prop", "reference_paths": ["a.png", "a.png"]},
        {"entry_id": "p", "kind": "prop", "variants": ["a b"]},
        {"entry_id": "p", "kind": "prop", "variants": ["a"], "default_variant": "b"},
        {"entry_id": "p", "kind": "prop", "default_variant": "b"},
        {"entry_id": "p", "kind": "prop", "aliases": ["p"]},
        {"entry_id": "p", "kind": "prop", "aliases": "x"},
        {"entry_id": "p", "kind": "prop", "tags": [1]},
        "not-a-mapping",
    ],
)
def test_build_rejects_invalid_entries(bad: object) -> None:
    with pytest.raises(CastSheetError):
        build_cast_sheet("s", [bad])


@pytest.mark.parametrize("sheet_id", ["", "has space", "/x", 5])
def test_build_rejects_bad_sheet_id(sheet_id: object) -> None:
    with pytest.raises(CastSheetError, match="sheet_id"):
        build_cast_sheet(sheet_id, [{"entry_id": "p", "kind": "prop"}])


@pytest.mark.parametrize("entries", [[], "abc", {"entry_id": "p"}, None])
def test_build_rejects_bad_entries_container(entries: object) -> None:
    with pytest.raises(CastSheetError):
        build_cast_sheet("s", entries)


def test_build_rejects_duplicate_ids() -> None:
    with pytest.raises(CastSheetError, match="duplicate entry_id"):
        build_cast_sheet("s", [{"entry_id": "p", "kind": "prop"}, {"entry_id": "p", "kind": "location"}])


def test_build_rejects_alias_collisions() -> None:
    with pytest.raises(CastSheetError, match="collides with an entry_id"):
        build_cast_sheet("s", [{"entry_id": "p", "kind": "prop"}, {"entry_id": "q", "kind": "prop", "aliases": ["p"]}])
    with pytest.raises(CastSheetError, match="several entries"):
        build_cast_sheet(
            "s",
            [
                {"entry_id": "p", "kind": "prop", "aliases": ["shared"]},
                {"entry_id": "q", "kind": "prop", "aliases": ["shared"]},
            ],
        )


def test_validate_passes_built_sheet() -> None:
    result = validate_cast_sheet(_sheet())
    assert result.passed
    assert result.errors == []
    assert result.warnings == []
    assert result.to_dict()["counts"] == {"character": 2, "prop": 1, "location": 2}


def test_validate_reports_problems_without_raising() -> None:
    assert not validate_cast_sheet(None).passed
    assert not validate_cast_sheet([]).passed
    sheet = _sheet()
    sheet["extra"] = 1
    sheet["sheet_version"] = "9"
    result = validate_cast_sheet(sheet)
    assert not result.passed
    assert any("unknown keys" in e for e in result.errors)
    assert any("sheet_version" in e for e in result.errors)


def test_validate_detects_duplicates_and_count_mismatch() -> None:
    sheet = _sheet()
    sheet["entries"].append(dict(sheet["entries"][0]))
    sheet["counts"] = {"character": 99, "prop": 0, "location": 0}
    result = validate_cast_sheet(sheet)
    assert not result.passed
    assert result.duplicate_entry_ids == ["char_a"]
    assert any("counts" in e for e in result.errors)


def test_validate_warns_on_non_canonical_order() -> None:
    sheet = _sheet()
    sheet["entries"] = list(reversed(sheet["entries"]))
    result = validate_cast_sheet(sheet)
    assert result.passed
    assert any("canonical" in w for w in result.warnings)


def test_validate_empty_entries() -> None:
    result = validate_cast_sheet({"sheet_id": "s", "entries": []})
    assert not result.passed


def test_resolve_list_and_aliases() -> None:
    out = resolve_shot_cast(_sheet(), ["lead", "prop_x", "loc_a"])
    assert [r["entry_id"] for r in out["resolved"]] == ["char_a", "prop_x", "loc_a"]
    assert out["resolved"][0]["variant"] == "default"
    assert out["resolved"][0]["asset_pack_path"] == "packs/char_a"
    assert out["resolved"][1]["variant"] is None
    assert out["by_kind"] == {"character": ["char_a"], "prop": ["prop_x"], "location": ["loc_a"]}
    assert out["unresolved"] == []
    assert "shot_id" not in out


def test_resolve_mapping_with_location_and_variants() -> None:
    shot = {
        "shot_id": "sh010",
        "location": "loc_b",
        "cast": [{"entry_id": "a1", "variant": "alt_outfit"}, "char_b", "item_x"],
    }
    out = resolve_shot_cast(_sheet(), shot)
    assert out["shot_id"] == "sh010"
    assert out["resolved"][0]["entry_id"] == "loc_b"
    assert out["resolved"][0]["reference_paths"] == ["locations/b/bg.png"]
    assert out["resolved"][1]["variant"] == "alt_outfit"
    assert out["by_kind"]["location"] == ["loc_b"]


def test_resolve_duplicate_reference_warns_and_keeps_first() -> None:
    out = resolve_shot_cast(_sheet(), ["char_a", {"entry_id": "lead", "variant": "alt_outfit"}])
    assert len(out["resolved"]) == 1
    assert out["resolved"][0]["variant"] == "default"
    assert out["warnings"]


def test_resolve_unknown_reference_strict_and_lenient() -> None:
    with pytest.raises(CastSheetError, match="unknown cast reference"):
        resolve_shot_cast(_sheet(), ["nobody"])
    out = resolve_shot_cast(_sheet(), ["nobody", "char_b"], strict=False)
    assert [r["entry_id"] for r in out["resolved"]] == ["char_b"]
    assert len(out["unresolved"]) == 1


def test_resolve_unknown_variant() -> None:
    with pytest.raises(CastSheetError, match="unknown variant"):
        resolve_shot_cast(_sheet(), [{"entry_id": "char_a", "variant": "nope"}])
    with pytest.raises(CastSheetError, match="unknown variant"):
        resolve_shot_cast(_sheet(), [{"entry_id": "char_b", "variant": "default"}])
    out = resolve_shot_cast(_sheet(), [{"entry_id": "char_a", "variant": 3}], strict=False)
    assert out["unresolved"]


def test_resolve_location_must_be_location_kind() -> None:
    with pytest.raises(CastSheetError, match="not a location"):
        resolve_shot_cast(_sheet(), {"location": "char_a"})
    with pytest.raises(CastSheetError, match="unknown cast reference"):
        resolve_shot_cast(_sheet(), {"location": "missing_loc"})


@pytest.mark.parametrize(
    "shot",
    [
        "char_a",
        None,
        {"cast": "char_a"},
        {"location": 5},
        {"shot_id": 5},
        [5],
        [{"variant": "default"}],
        [{"entry_id": "char_a", "x": 1}],
        [""],
    ],
)
def test_resolve_rejects_malformed_shot(shot: object) -> None:
    with pytest.raises(CastSheetError):
        resolve_shot_cast(_sheet(), shot)


def test_resolve_and_json_reject_invalid_sheet() -> None:
    with pytest.raises(CastSheetError, match="invalid cast sheet"):
        resolve_shot_cast({"sheet_id": "s", "entries": []}, [])
    with pytest.raises(CastSheetError, match="invalid cast sheet"):
        cast_sheet_to_json({})


def test_resolve_is_deterministic() -> None:
    a = resolve_shot_cast(_sheet(), ["char_b", "lead"])
    b = resolve_shot_cast(json.loads(cast_sheet_to_json(_sheet())), ["char_b", "lead"])
    assert a == b


def test_subprocess_import_is_clean() -> None:
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.contract.cast_sheet as m; print(len(m.__all__))"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(len(cast_sheet.__all__))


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
