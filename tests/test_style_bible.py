"""Tests for animepipe.skinning.style_bible (Wave 5 Slice 14, animepipe v1.3)."""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from animepipe.skinning import style_bible as sb
from animepipe.skinning.style_bible import (
    StyleBible,
    StyleTokenSet,
    load_style_bible,
    merge_style_into_prompt,
    validate_style_bible,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(sb.__file__)
TEST_PATH = Path(__file__)

PROVIDERS = ("grok_imagine", "kling", "seedance", "runway", "generic")


def bible_data(**over: object) -> dict:
    data: dict = {
        "schema_version": "1.0",
        "bible_id": "syn_gritty_style",
        "lighting": ["low-key lighting", "hard rim light"],
        "palette": ["muted earth tones"],
        "line_weight": ["confident ink lines"],
        "atmosphere": ["clear air"],
        "negative_prompt": ["blurry", "watermark"],
        "provider_overrides": {"kling": {"palette": ["cold steel accents"]}},
    }
    data.update(over)
    return data


def write_bible(tmp_path: Path, data: object, name: str = "style.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# Exports
# --------------------------------------------------------------------------- #
def test_exports_are_exact() -> None:
    assert sb.__all__ == [
        "StyleBible",
        "StyleTokenSet",
        "load_style_bible",
        "merge_style_into_prompt",
        "validate_style_bible",
    ]
    for name in sb.__all__:
        assert hasattr(sb, name)


def test_supported_providers_match_prompt_compiler() -> None:
    assert sb.SUPPORTED_STYLE_PROVIDERS == PROVIDERS


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def test_valid_bible_has_no_problems() -> None:
    assert validate_style_bible(bible_data()) == []


def test_minimal_bible_only_needs_id() -> None:
    assert validate_style_bible({"bible_id": "minimal"}) == []


@pytest.mark.parametrize("bad", [None, [], "text", 3, True])
def test_non_object_is_rejected(bad: object) -> None:
    assert validate_style_bible(bad) == ["style bible must be a JSON object"]


@pytest.mark.parametrize("bad_id", [None, "", "Upper", "has space", "-lead", 5, "a" * 65, "a/b"])
def test_bad_bible_id_is_rejected(bad_id: object) -> None:
    problems = validate_style_bible(bible_data(bible_id=bad_id))
    assert any("bible_id" in p for p in problems)


def test_missing_bible_id_is_rejected() -> None:
    data = bible_data()
    del data["bible_id"]
    assert any("bible_id" in p for p in validate_style_bible(data))


def test_unknown_schema_version_is_rejected() -> None:
    assert any("schema_version" in p for p in validate_style_bible(bible_data(schema_version="2.0")))
    assert any("schema_version" in p for p in validate_style_bible(bible_data(schema_version=1.0)))


def test_unknown_top_level_key_is_rejected() -> None:
    assert "style bible has unknown key 'story'" in validate_style_bible(bible_data(story=["x"]))


@pytest.mark.parametrize(
    ("value", "fragment"),
    [
        ("low-key", "lighting must be a list of strings"),
        ({"a": 1}, "lighting must be a list of strings"),
        ([1], "lighting[0] must be a string"),
        ([None], "lighting[0] must be a string"),
        (["   "], "lighting[0] must not be empty"),
        (["..."], "lighting[0] must not be empty"),
        (["x" * 201], "lighting[0] exceeds 200 characters"),
    ],
)
def test_bad_token_lists_are_rejected(value: object, fragment: str) -> None:
    assert fragment in validate_style_bible(bible_data(lighting=value))


def test_negative_token_conflicting_with_positive_is_rejected() -> None:
    problems = validate_style_bible(bible_data(negative_prompt=["Low-Key Lighting."]))
    assert any("also appears as a positive token" in p for p in problems)


def test_override_conflicts_with_base_are_rejected() -> None:
    problems = validate_style_bible(bible_data(provider_overrides={"runway": {"lighting": ["blurry"]}}))
    assert any("conflicts with base negative token" in p for p in problems)
    problems = validate_style_bible(
        bible_data(provider_overrides={"runway": {"negative_prompt": ["clear air"]}})
    )
    assert any("conflicts with a base positive token" in p for p in problems)


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ([], "provider_overrides must be an object"),
        ({"unknown_engine": {}}, "unknown provider"),
        ({"kling": ["a"]}, "provider_overrides.kling must be an object"),
        ({"kling": {"bible_id": "x"}}, "provider_overrides.kling has unknown key 'bible_id'"),
        ({"kling": {"palette": [2]}}, "provider_overrides.kling.palette[0] must be a string"),
    ],
)
def test_bad_overrides_are_rejected(overrides: object, fragment: str) -> None:
    problems = validate_style_bible(bible_data(provider_overrides=overrides))
    assert any(fragment in p for p in problems), problems


def test_validate_does_not_mutate_input() -> None:
    data = bible_data(lighting=["Low-key  lighting", "low-key lighting"])
    before = copy.deepcopy(data)
    validate_style_bible(data)
    assert data == before


def test_validate_accepts_style_bible_instance(tmp_path: Path) -> None:
    bible = load_style_bible(write_bible(tmp_path, bible_data()))
    assert validate_style_bible(bible) == []


def test_validation_problems_are_deterministic() -> None:
    data = bible_data(zeta=1, alpha=2, lighting=[3, ""])
    assert validate_style_bible(data) == validate_style_bible(copy.deepcopy(data))
    problems = validate_style_bible(data)
    assert problems.index("style bible has unknown key 'alpha'") < problems.index(
        "style bible has unknown key 'zeta'"
    )


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def test_load_returns_normalized_frozen_bible(tmp_path: Path) -> None:
    data = bible_data(lighting=["  low-key   lighting ", "LOW-KEY LIGHTING", "hard rim light."])
    bible = load_style_bible(write_bible(tmp_path, data))
    assert isinstance(bible, StyleBible)
    assert isinstance(bible.tokens, StyleTokenSet)
    assert bible.bible_id == "syn_gritty_style"
    assert bible.tokens.lighting == ("low-key lighting", "hard rim light")
    assert bible.provider_overrides == (
        ("kling", StyleTokenSet(palette=("cold steel accents",))),
    )
    with pytest.raises(AttributeError):
        bible.bible_id = "other"


def test_load_accepts_str_path(tmp_path: Path) -> None:
    assert load_style_bible(str(write_bible(tmp_path, bible_data()))).bible_id == "syn_gritty_style"


def test_canonical_json_and_fingerprint_are_deterministic(tmp_path: Path) -> None:
    a = load_style_bible(write_bible(tmp_path, bible_data(), "a.json"))
    reordered = dict(reversed(list(bible_data().items())))
    b = load_style_bible(write_bible(tmp_path, reordered, "b.json"))
    assert a.to_json() == b.to_json()
    assert a.fingerprint() == b.fingerprint()
    assert json.loads(a.to_json()) == a.to_dict()
    assert len(a.fingerprint()) == 64


def test_round_trip_through_canonical_json(tmp_path: Path) -> None:
    bible = load_style_bible(write_bible(tmp_path, bible_data()))
    again = tmp_path / "again.json"
    again.write_text(bible.to_json(), encoding="utf-8")
    assert load_style_bible(again) == bible


def test_load_missing_file_names_only_basename(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not found: nope.json") as info:
        load_style_bible(tmp_path / "nope.json")
    assert str(tmp_path) not in str(info.value)


def test_load_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="is a directory"):
        load_style_bible(tmp_path)


def test_load_invalid_json_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON: bad.json"):
        load_style_bible(path)


def test_load_non_utf8_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "latin.json"
    path.write_bytes(b'{"bible_id": "caf\xe9"}')
    with pytest.raises(ValueError, match="not valid UTF-8"):
        load_style_bible(path)


def test_load_invalid_bible_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid style bible bad_id.json"):
        load_style_bible(write_bible(tmp_path, {"bible_id": "BAD"}, "bad_id.json"))


def test_load_rejects_non_path_type() -> None:
    with pytest.raises(TypeError):
        load_style_bible(42)


def test_load_keeps_non_ascii_tokens(tmp_path: Path) -> None:
    bible = load_style_bible(write_bible(tmp_path, bible_data(atmosphere=["café glow"])))
    assert bible.tokens.atmosphere == ("café glow",)
    assert "café glow" in bible.to_json()


# --------------------------------------------------------------------------- #
# tokens_for
# --------------------------------------------------------------------------- #
def test_tokens_for_adds_only_matching_provider_override() -> None:
    bible = _coerce_for_test(bible_data())
    assert bible.tokens_for("kling").palette == ("muted earth tones", "cold steel accents")
    assert bible.tokens_for("runway").palette == ("muted earth tones",)


def test_tokens_for_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="unknown style provider"):
        _coerce_for_test(bible_data()).tokens_for("other")


def test_positive_tokens_follow_category_order() -> None:
    tokens = StyleTokenSet(lighting=("l",), palette=("p",), line_weight=("w",), atmosphere=("a",))
    assert tokens.positive_tokens() == ("l", "p", "w", "a")
    assert list(tokens.to_dict()) == ["lighting", "palette", "line_weight", "atmosphere", "negative_prompt"]


def _coerce_for_test(data: dict) -> StyleBible:
    return sb._coerce(data)


# --------------------------------------------------------------------------- #
# Merging
# --------------------------------------------------------------------------- #
def test_merge_generic_appends_tokens_in_order() -> None:
    merged = merge_style_into_prompt("A lone traveler on a ridge.", bible_data())
    assert merged == (
        "A lone traveler on a ridge. low-key lighting. hard rim light. muted earth tones. "
        "confident ink lines. clear air. negative prompt: blurry, watermark."
    )


def test_merge_kling_uses_comma_joiner() -> None:
    merged = merge_style_into_prompt("A lone traveler on a ridge.", bible_data(), "kling")
    assert merged == (
        "A lone traveler on a ridge, low-key lighting, hard rim light, muted earth tones, "
        "cold steel accents, confident ink lines, clear air, negative prompt: blurry, watermark."
    )


@pytest.mark.parametrize("provider", ["grok_imagine", "seedance", "runway", "generic"])
def test_merge_period_providers_match_generic(provider: str) -> None:
    data = bible_data()
    assert merge_style_into_prompt("Wide shot.", data, provider) == merge_style_into_prompt(
        "Wide shot.", data, "generic"
    )


def test_merge_default_provider_is_generic() -> None:
    assert merge_style_into_prompt("Wide shot.", bible_data()) == merge_style_into_prompt(
        "Wide shot.", bible_data(), "generic"
    )


def test_merge_dedupes_across_categories_case_insensitively() -> None:
    data = bible_data(palette=["Muted earth tones", "HARD RIM LIGHT"], provider_overrides={})
    merged = merge_style_into_prompt("Wide shot", data)
    assert merged.lower().count("hard rim light") == 1
    assert merged.lower().count("muted earth tones") == 1


def test_merge_skips_tokens_already_in_prompt() -> None:
    merged = merge_style_into_prompt("Low-key lighting over the valley", bible_data())
    assert merged.lower().count("low-key lighting") == 1
    assert merged.startswith("Low-key lighting over the valley.")


def test_merge_respects_word_boundaries() -> None:
    data = bible_data(lighting=["red"], palette=[], line_weight=[], atmosphere=[], negative_prompt=[])
    data["provider_overrides"] = {}
    merged = merge_style_into_prompt("A shredded banner", data)
    assert merged == "A shredded banner. red."


def test_merge_skips_negative_already_in_prompt() -> None:
    merged = merge_style_into_prompt("Wide shot, no watermark", bible_data())
    assert "watermark" not in merged.split("negative prompt:")[1]
    assert "blurry" in merged


def test_merge_with_empty_prompt() -> None:
    merged = merge_style_into_prompt("", bible_data())
    assert merged.startswith("low-key lighting.")
    assert merged.endswith("negative prompt: blurry, watermark.")


def test_merge_with_empty_bible_returns_prompt() -> None:
    assert merge_style_into_prompt("Wide shot", {"bible_id": "empty"}) == "Wide shot."


def test_merge_normalizes_whitespace_and_trailing_punctuation() -> None:
    merged = merge_style_into_prompt("  Wide   shot,,  ", {"bible_id": "empty"})
    assert merged == "Wide shot."


def test_merge_is_deterministic_and_idempotent() -> None:
    first = merge_style_into_prompt("Wide shot.", bible_data(), "kling")
    assert first == merge_style_into_prompt("Wide shot.", bible_data(), "kling")
    assert merge_style_into_prompt(first, bible_data(), "kling") == first


def test_merge_accepts_loaded_bible(tmp_path: Path) -> None:
    bible = load_style_bible(write_bible(tmp_path, bible_data()))
    assert merge_style_into_prompt("Wide shot.", bible) == merge_style_into_prompt("Wide shot.", bible_data())


def test_merge_does_not_mutate_mapping() -> None:
    data = bible_data()
    before = copy.deepcopy(data)
    merge_style_into_prompt("Wide shot.", data)
    assert data == before


@pytest.mark.parametrize("provider", ["other", "", None, 3])
def test_merge_rejects_unknown_provider(provider: object) -> None:
    with pytest.raises(ValueError, match="unknown style provider"):
        merge_style_into_prompt("Wide shot.", bible_data(), provider)


def test_merge_rejects_non_string_prompt() -> None:
    with pytest.raises(TypeError):
        merge_style_into_prompt(None, bible_data())


def test_merge_rejects_invalid_bible() -> None:
    with pytest.raises(ValueError, match="invalid style bible"):
        merge_style_into_prompt("Wide shot.", {"bible_id": "BAD"})
    with pytest.raises(TypeError):
        merge_style_into_prompt("Wide shot.", ["not", "a", "bible"])


# --------------------------------------------------------------------------- #
# Guardrails on this slice's own files
# --------------------------------------------------------------------------- #
def test_no_network_imports_in_module() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib"}
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    assert not (found & banned)


def test_slice_files_have_no_private_terms_paths_or_retired_terms() -> None:
    retired = ("ani" + "mpipe", "Shot" + "Manifest", "Sheet" + "Manifest")
    paths = ("/work" + "space/", "/home" + "/box/")
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text), path.name
        for term in retired:
            assert term.lower() not in text.lower(), (path.name, term)
        assert ("IG" + "S") not in text.split(), path.name
    module_text = MODULE_PATH.read_text(encoding="utf-8")
    for literal in paths:
        assert literal not in module_text


def test_module_file_io_declares_utf8() -> None:
    text = MODULE_PATH.read_text(encoding="utf-8")
    assert text.count(".open(") == text.count('encoding="utf-8"')
