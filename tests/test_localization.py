"""Offline tests for the LocalizationPack multi-language dub/subtitle pack contract."""

from __future__ import annotations

import ast
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.contract import localization as loc_mod
from animepipe.contract.localization import (
    LocaleTrack,
    LocalizationPack,
    LocalizationPackError,
    build_localization_pack,
    canonical_locale,
    check_locale_parity,
    validate_localization_pack,
)
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "animepipe" / "contract" / "localization.py"
TEST_PATH = Path(__file__).resolve()


def _tracks() -> list[dict]:
    return [
        {"locale": "es-419", "kind": "subtitle", "path": "loc/es/subs.srt",
         "line_ids": ["L1", "L2", "L3"], "format": "srt"},
        {"locale": "EN_us", "kind": "dub", "path": "loc\\en\\dub.wav", "duration_s": 120.0},
        {"locale": "en-US", "kind": "subtitle", "path": "loc/en/subs.srt",
         "line_ids": ["L1", "L2", "L3"], "duration_s": 120.0, "format": "srt"},
        {"locale": "es-419", "kind": "dub", "path": "loc/es/dub.wav", "duration_s": 120.25},
    ]


def _built(**kw) -> dict:
    return build_localization_pack("ep_01", "en-us", _tracks(), **kw)


def test_required_exports_listed_in_all() -> None:
    for name in ("LocaleTrack", "LocalizationPack", "build_localization_pack",
                 "validate_localization_pack", "check_locale_parity"):
        assert name in loc_mod.__all__
        assert hasattr(loc_mod, name)
    assert len(loc_mod.__all__) == len(set(loc_mod.__all__))


def test_build_is_deterministic_canonical_and_sorted() -> None:
    pack = _built()
    assert pack["pack_version"] == "1.0"
    assert pack["source_locale"] == "en-US"
    assert [(t["locale"], t["kind"]) for t in pack["tracks"]] == [
        ("en-US", "dub"), ("en-US", "subtitle"), ("es-419", "dub"), ("es-419", "subtitle"),
    ]
    assert pack["tracks"][0]["path"] == "loc/en/dub.wav"
    assert pack["locales"] == ["en-US", "es-419"]
    assert pack["kinds"] == ["dub", "subtitle"]
    assert pack["track_count"] == 4
    shuffled = list(reversed(_tracks()))
    assert build_localization_pack("ep_01", "en-US", shuffled) == pack
    text = json.dumps(pack, sort_keys=True, ensure_ascii=False)
    assert json.loads(text) == pack


@pytest.mark.parametrize(("raw", "expected"), [
    ("en", "en"), ("EN_us", "en-US"), ("zh-hant-tw", "zh-Hant-TW"), ("es-419", "es-419"),
    ("pt_br", "pt-BR"), ("  fr ", "fr"),
])
def test_canonical_locale(raw: str, expected: str) -> None:
    assert canonical_locale(raw) == expected


@pytest.mark.parametrize("bad", ["", "  ", "e", "english-language-xx", 5, None, "en--US"])
def test_canonical_locale_rejects_bad_tags(bad: object) -> None:
    with pytest.raises(LocalizationPackError):
        canonical_locale(bad)


def test_locale_track_roundtrip_and_dataclass_input() -> None:
    track = LocaleTrack("ja", "subtitle", "loc/ja/subs.ass", ("L1",), 10.1234567, "ass")
    d = track.to_dict()
    assert d == {"locale": "ja", "kind": "subtitle", "path": "loc/ja/subs.ass",
                 "line_ids": ["L1"], "duration_s": 10.123457, "format": "ass"}
    assert LocaleTrack.from_obj(d) == LocaleTrack("ja", "subtitle", "loc/ja/subs.ass", ("L1",), 10.123457, "ass")
    pack = build_localization_pack("ep_02", "en", [
        LocaleTrack("en", "subtitle", "a.srt"), track,
    ])
    typed = LocalizationPack.from_dict(pack)
    assert typed.to_dict() == pack
    assert validate_localization_pack(typed).passed


@pytest.mark.parametrize("path", ["/abs/subs.srt", "../up.srt", "a/../../b.srt", "C:\\subs.srt",
                                  "~/subs.srt", "", "   "])
def test_build_rejects_unsafe_paths(path: str) -> None:
    tracks = _tracks()
    tracks[0]["path"] = path
    with pytest.raises(LocalizationPackError, match="path"):
        build_localization_pack("ep_01", "en-US", tracks)


@pytest.mark.parametrize(("mutate", "match"), [
    (lambda t: t[0].update(kind="voiceover"), "kind"),
    (lambda t: t[0].update(line_ids=["L1", "L1"]), "duplicate line id"),
    (lambda t: t[0].update(line_ids=["bad id"]), "invalid line id"),
    (lambda t: t[0].update(line_ids="L1"), "line_ids"),
    (lambda t: t[1].update(duration_s=-1), "duration_s"),
    (lambda t: t[1].update(duration_s=float("nan")), "duration_s"),
    (lambda t: t[1].update(duration_s=True), "duration_s"),
    (lambda t: t[0].update(format="not ok"), "format"),
    (lambda t: t[0].update(extra=1), "unknown keys"),
    (lambda t: t[0].pop("path"), "missing required key"),
    (lambda t: t.append(dict(t[0], locale="ES_419")), "duplicate locale/kind"),
])
def test_build_rejects_invalid_tracks(mutate, match: str) -> None:
    tracks = _tracks()
    mutate(tracks)
    with pytest.raises(LocalizationPackError, match=match):
        build_localization_pack("ep_01", "en-US", tracks)


def test_build_rejects_bad_top_level_inputs() -> None:
    with pytest.raises(LocalizationPackError, match="content_id"):
        build_localization_pack("bad id", "en", _tracks())
    with pytest.raises(LocalizationPackError, match="at least one"):
        build_localization_pack("ep_01", "en", [])
    with pytest.raises(LocalizationPackError, match="tracks must be a list"):
        build_localization_pack("ep_01", "en", {"locale": "en"})
    with pytest.raises(LocalizationPackError, match="source_locale"):
        build_localization_pack("ep_01", "fr", _tracks())
    assert build_localization_pack("ep_01", "fr", _tracks(), require_source_track=False)["source_locale"] == "fr"


def test_validate_accepts_built_pack() -> None:
    result = validate_localization_pack(_built())
    assert result.passed and result.errors == [] and result.warnings == []
    assert result.locales == ["en-US", "es-419"]
    assert result.to_dict()["passed"] is True


def test_validate_reports_problems() -> None:
    assert not validate_localization_pack(["not", "a", "mapping"]).passed
    pack = _built()

    bad = copy.deepcopy(pack)
    bad["surprise"] = 1
    assert any("unknown keys" in e for e in validate_localization_pack(bad).errors)

    bad = copy.deepcopy(pack)
    bad["pack_version"] = "9.9"
    assert any("pack_version" in e for e in validate_localization_pack(bad).errors)

    bad = copy.deepcopy(pack)
    bad["track_count"] = 99
    assert any("track_count" in e for e in validate_localization_pack(bad).errors)

    bad = copy.deepcopy(pack)
    bad["locales"] = ["en-US"]
    assert any("locales" in e for e in validate_localization_pack(bad).errors)

    bad = copy.deepcopy(pack)
    bad["tracks"][0]["path"] = "loc\\en\\dub.wav"
    assert any("POSIX" in e for e in validate_localization_pack(bad).errors)

    bad = copy.deepcopy(pack)
    bad["tracks"].append(copy.deepcopy(bad["tracks"][0]))
    res = validate_localization_pack(bad)
    assert not res.passed and res.duplicate_tracks == ["en-US/dub"]

    bad = copy.deepcopy(pack)
    bad["tracks"] = []
    assert not validate_localization_pack(bad).passed

    bad = copy.deepcopy(pack)
    del bad["source_locale"]
    assert any("source_locale" in e for e in validate_localization_pack(bad).errors)


def test_validate_warns_on_non_canonical_or_unsorted() -> None:
    pack = _built()
    warn = copy.deepcopy(pack)
    warn["tracks"][0]["locale"] = "en-us"
    warn["locales"] = sorted({t["locale"] for t in warn["tracks"]})
    res = validate_localization_pack(warn)
    assert res.passed and any("not canonical" in w for w in res.warnings)

    unsorted = copy.deepcopy(pack)
    unsorted["tracks"].reverse()
    res = validate_localization_pack(unsorted)
    assert res.passed and any("sorted order" in w for w in res.warnings)

    missing_source = copy.deepcopy(pack)
    missing_source["source_locale"] = "fr"
    res = validate_localization_pack(missing_source)
    assert res.passed and any("no track for source_locale" in w for w in res.warnings)


def test_parity_passes_for_complete_pack() -> None:
    res = check_locale_parity(_built())
    assert res.passed and res.reference_locale == "en-US"
    assert res.errors == [] and res.missing_kinds == {}
    assert res.to_dict()["reference_locale"] == "en-US"


def test_parity_detects_missing_kind_and_lines() -> None:
    pack = _built()
    no_dub = copy.deepcopy(pack)
    no_dub["tracks"] = [t for t in no_dub["tracks"] if not (t["locale"] == "es-419" and t["kind"] == "dub")]
    no_dub.pop("kinds")
    no_dub.pop("track_count")
    res = check_locale_parity(no_dub)
    assert not res.passed and res.missing_kinds == {"es-419": ["dub"]}

    gap = copy.deepcopy(pack)
    for t in gap["tracks"]:
        if t["locale"] == "es-419" and t["kind"] == "subtitle":
            t["line_ids"] = ["L1", "L4"]
    res = check_locale_parity(gap)
    assert not res.passed
    assert res.missing_line_ids == {"es-419/subtitle": ["L2", "L3"]}
    assert res.extra_line_ids == {"es-419/subtitle": ["L4"]}


def test_parity_duration_drift_error_for_dub_warning_for_text() -> None:
    pack = _built()
    drift = copy.deepcopy(pack)
    for t in drift["tracks"]:
        if t["locale"] == "es-419" and t["kind"] == "dub":
            t["duration_s"] = 123.0
    res = check_locale_parity(drift)
    assert not res.passed and res.duration_drift == {"es-419/dub": 3.0}
    assert check_locale_parity(drift, duration_tolerance_s=5).passed

    text = copy.deepcopy(pack)
    for t in text["tracks"]:
        if t["locale"] == "es-419" and t["kind"] == "subtitle":
            t["duration_s"] = 130.0
    res = check_locale_parity(text)
    assert res.passed and res.duration_drift == {"es-419/subtitle": 10.0}
    assert any("duration differs" in w for w in res.warnings)


def test_parity_options_and_invalid_inputs() -> None:
    pack = _built()
    res = check_locale_parity(pack, required_kinds=["caption"])
    assert not res.passed
    assert res.missing_kinds["en-US"] == ["caption"] and res.missing_kinds["es-419"] == ["caption"]

    res = check_locale_parity(pack, reference_locale="es_419")
    assert res.passed and res.reference_locale == "es-419"

    res = check_locale_parity(pack, reference_locale="de")
    assert not res.passed and any("reference locale" in e for e in res.errors)

    one_sided = copy.deepcopy(pack)
    for t in one_sided["tracks"]:
        if t["locale"] == "es-419" and t["kind"] == "subtitle":
            del t["line_ids"]
    res = check_locale_parity(one_sided)
    assert res.passed and any("only one side" in w for w in res.warnings)

    broken = copy.deepcopy(pack)
    broken["tracks"][0]["kind"] = "bogus"
    res = check_locale_parity(broken)
    assert not res.passed and res.errors[0].startswith("invalid pack")

    with pytest.raises(LocalizationPackError):
        check_locale_parity(pack, duration_tolerance_s=-1)
    with pytest.raises(LocalizationPackError):
        check_locale_parity(pack, required_kinds="dub")
    with pytest.raises(LocalizationPackError):
        check_locale_parity(pack, required_kinds=["nope"])

    typed = LocalizationPack.from_dict(pack)
    assert check_locale_parity(typed).passed


def test_module_is_stdlib_only_and_offline() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "math", "re", "dataclasses", "pathlib", "typing"}
    banned = {"socket", "http", "urllib", "requests", "httpx", "ftplib", "aiohttp"}
    assert not imported & banned
    proc = subprocess.run(
        [sys.executable, "-B", "-c",
         "import animepipe.contract.localization as m; print(len(m.__all__))"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(len(loc_mod.__all__))


def test_hygiene_of_new_files() -> None:
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"]
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text), path.name
        low = text.lower()
        assert not any(term in low for term in retired), path.name
        assert "/" + "workspace/" not in text and "/" + "home/box/" not in text, path.name
        for marker in ("no" + "qa", "type: " + "ignore", "prag" + "ma"):
            assert "# " + marker not in text and "#" + marker not in text, path.name
