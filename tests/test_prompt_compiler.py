"""Tests for the deterministic prompt compiler and linter (animepipe v1.2)."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import pytest

from animepipe.performance.registry import get_recipe
from animepipe.skinning import prompt_compiler as pc
from animepipe.skinning.prompt_compiler import (
    CompiledPrompt,
    PromptCompileError,
    compile_beat_sheet_prompts,
    compile_provider_prompt,
    fingerprint_prompt,
    lint_prompt,
    normalize_prompt_text,
)

MODULE_PATH = Path(pc.__file__)
TEST_PATH = Path(__file__)

# Generic tokens and split fragments only; this file never spells a retired term.
RETIRED_A = "ani" + "mpipe"
RETIRED_ABBR = "IG" + "S"
INTERNAL_PREFIX = "/work" + "space/"


def post_block() -> dict:
    return {
        "strip_ai_audio": True,
        "dedup_frames": True,
        "hit_stop": None,
        "impact_flash": None,
        "camera_shake": None,
        "upscale": "none",
        "grade": "elden_dark_fantasy",
        "loudnorm": True,
    }


def blueprint_contract(provider: str = "grok_imagine", control_mode: str = "image_to_video", **bp_over) -> dict:
    bp = {
        "control_mode": control_mode,
        "execution_mode": "manual_handoff",
        "provider": provider,
        "prompt": "synthetic placeholder subject, neutral studio backdrop",
        "image": "frames/syn_first.png",
    }
    bp.update(bp_over)
    return {
        "shot_id": "syn_shot_002",
        "route": "BlueprintRoute",
        "duration_s": 2.0,
        "fps": 24,
        "resolution": {"width": 1920, "height": 1080},
        "cadence": "on_2s",
        "screen_direction": "L_to_R",
        "transition": "cut",
        "asset_pack": "packs/synthetic_subject_a",
        "seed": 7,
        "blueprint": bp,
        "post": post_block(),
        "budget": {"allow_paid": False, "max_cost_usd": 0.0, "estimated_cost_usd": 0.0},
    }


def puppet_contract() -> dict:
    c = blueprint_contract()
    c.pop("blueprint")
    c.update(shot_id="syn_shot_001", route="PuppetRoute", puppet={"mode": "dialogue", "mouth_cue_fps": 24})
    return c


def beat_sheet(*beats: dict) -> dict:
    if not beats:
        beats = (
            {"beat_id": "b1", "shot_id": "syn_shot_002", "label": "slow approach", "performance_recipe": "resolve"},
        )
    return {"beat_sheet_id": "bs_syn", "beats": list(beats)}


# --------------------------------------------------------------------------- #
# Compilation
# --------------------------------------------------------------------------- #
def test_compile_basic_grok_prompt_sections_and_order():
    result = compile_provider_prompt(blueprint_contract(), beat_sheet())
    assert isinstance(result, CompiledPrompt)
    assert result.provider == "grok_imagine"
    assert result.shot_id == "syn_shot_002"
    directives = get_recipe("resolve")["prompt_directives"]
    assert result.sections[0] == "synthetic placeholder subject, neutral studio backdrop"
    assert result.sections[1] == "slow approach"
    assert list(result.sections[2 : 2 + len(directives)]) == [d.rstrip(" .,;:") for d in directives]
    assert result.sections[-4:] == (
        "animation held on twos",
        "screen direction left to right",
        "2 second shot",
        "image to video control",
    )
    assert result.prompt == ". ".join(result.sections) + "."
    assert result.performance_recipe == "resolve"
    assert result.beat_ids == ("b1",)
    assert result.lint.passed
    assert result.truncated is False
    assert re.fullmatch(r"[0-9a-f]{64}", result.fingerprint)


def test_provider_normalization_uses_provider_joiner():
    contract = blueprint_contract()
    grok = compile_provider_prompt(contract, beat_sheet())
    kling = compile_provider_prompt(contract, beat_sheet(), provider="kling")
    assert kling.provider == "kling"
    assert kling.prompt == ", ".join(grok.sections) + "."
    assert kling.sections == grok.sections
    assert kling.fingerprint != grok.fingerprint


def test_provider_defaults_to_blueprint_provider_then_generic():
    seed = blueprint_contract("seedance", "text_to_video")
    assert compile_provider_prompt(seed).provider == "seedance"
    assert compile_provider_prompt(puppet_contract()).provider == "generic"


def test_unknown_provider_rejected():
    with pytest.raises(PromptCompileError, match="unknown prompt provider"):
        compile_provider_prompt(blueprint_contract(), provider="unknown_provider")


def test_explicit_recipe_overrides_beat_sheet_recipe():
    result = compile_provider_prompt(blueprint_contract(), beat_sheet(), "hope")
    assert result.performance_recipe == "hope"
    for directive in get_recipe("hope")["prompt_directives"]:
        assert directive.rstrip(" .,;:") in result.sections


def test_recipe_mapping_accepted():
    result = compile_provider_prompt(
        blueprint_contract(), None, {"recipe_id": "custom_test", "prompt_directives": ["eyes narrow slowly"]}
    )
    assert result.performance_recipe == "custom_test"
    assert "eyes narrow slowly" in result.sections


def test_unknown_recipe_rejected():
    with pytest.raises(PromptCompileError, match="unknown performance_recipe"):
        compile_provider_prompt(blueprint_contract(), None, "no_such_recipe")


def test_bad_recipe_mapping_rejected():
    with pytest.raises(PromptCompileError, match="prompt_directives"):
        compile_provider_prompt(blueprint_contract(), None, {"prompt_directives": "not a list"})
    with pytest.raises(PromptCompileError, match="prompt_directives"):
        compile_provider_prompt(blueprint_contract(), None, {"prompt_directives": [1]})
    with pytest.raises(PromptCompileError, match="performance_recipe must be"):
        compile_provider_prompt(blueprint_contract(), None, 5)


def test_normalization_of_authored_prompt():
    contract = blueprint_contract(prompt="  wide\n\nshot\t,  slow   move.  ")
    result = compile_provider_prompt(contract)
    assert result.sections[0] == "wide shot , slow move"
    assert "\n" not in result.prompt and "  " not in result.prompt


def test_normalize_prompt_text_handles_none_and_zero_width():
    assert normalize_prompt_text(None) == ""
    assert normalize_prompt_text("a\u200bb   c") == "a b c"


def test_duplicate_sections_removed_case_insensitively():
    sheet = beat_sheet({"beat_id": "b1", "shot_id": "syn_shot_002", "label": "Slow Approach"},
                       {"beat_id": "b2", "shot_id": "syn_shot_002", "label": "slow approach"})
    result = compile_provider_prompt(blueprint_contract(), sheet)
    assert result.beat_ids == ("b1", "b2")
    assert sum(1 for s in result.sections if s.lower() == "slow approach") == 1


def test_unmatched_beat_sheet_warns_but_compiles():
    sheet = beat_sheet({"beat_id": "b9", "shot_id": "other_shot", "label": "elsewhere"})
    result = compile_provider_prompt(blueprint_contract(), sheet)
    assert result.beat_ids == ()
    assert any("no beat" in w for w in result.warnings)


def test_inputs_not_mutated():
    contract, sheet = blueprint_contract(), beat_sheet()
    before = copy.deepcopy((contract, sheet))
    compile_provider_prompt(contract, sheet)
    assert (contract, sheet) == before


# --------------------------------------------------------------------------- #
# Determinism and fingerprint
# --------------------------------------------------------------------------- #
def test_repeat_compile_is_identical():
    a = compile_provider_prompt(blueprint_contract(), beat_sheet())
    b = compile_provider_prompt(blueprint_contract(), beat_sheet())
    assert a == b
    assert json.dumps(a.to_dict(), sort_keys=True) == json.dumps(b.to_dict(), sort_keys=True)


def test_fingerprint_matches_canonical_payload():
    r = compile_provider_prompt(blueprint_contract(), beat_sheet())
    payload = {
        "shot_id": r.shot_id,
        "provider": r.provider,
        "prompt": r.prompt,
        "sections": list(r.sections),
        "performance_recipe": r.performance_recipe,
        "beat_ids": list(r.beat_ids),
        "truncated": r.truncated,
        "max_chars": r.max_chars,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert r.fingerprint == hashlib.sha256(blob.encode("utf-8")).hexdigest()
    assert fingerprint_prompt({"b": 1, "a": 2}) == fingerprint_prompt({"a": 2, "b": 1})


def test_fingerprint_changes_when_prompt_changes():
    a = compile_provider_prompt(blueprint_contract())
    b = compile_provider_prompt(blueprint_contract(prompt="different synthetic subject"))
    assert a.fingerprint != b.fingerprint


def test_to_dict_is_json_serializable_and_path_free(tmp_path):
    r = compile_provider_prompt(blueprint_contract(), beat_sheet())
    out = tmp_path / "compiled.json"
    out.write_text(json.dumps(r.to_dict(), sort_keys=True), encoding="utf-8")
    text = out.read_text(encoding="utf-8")
    assert INTERNAL_PREFIX not in text
    assert json.loads(text)["fingerprint"] == r.fingerprint


# --------------------------------------------------------------------------- #
# Length limits
# --------------------------------------------------------------------------- #
def test_overflow_raises_by_default():
    with pytest.raises(PromptCompileError, match="limit") as info:
        compile_provider_prompt(blueprint_contract(), beat_sheet(), max_chars=40)
    assert info.value.issues[0].code == "prompt_too_long"


def test_overflow_truncate_cuts_at_word_boundary():
    r = compile_provider_prompt(blueprint_contract(), beat_sheet(), max_chars=40, on_overflow="truncate")
    full = compile_provider_prompt(blueprint_contract(), beat_sheet())
    assert r.truncated is True
    assert r.char_count <= 40
    assert full.prompt.startswith(r.prompt)
    assert r.lint.passed
    assert any("truncated" in w for w in r.warnings)


def test_provider_default_limits():
    assert pc.provider_prompt_limit("kling") == 2500
    assert pc.provider_prompt_limit("kling", 10) == 10
    for bad in (0, -1, True, 2.5):
        with pytest.raises(PromptCompileError):
            pc.provider_prompt_limit("kling", bad)
    with pytest.raises(PromptCompileError):
        pc.provider_prompt_limit("nope")


def test_bad_overflow_policy_rejected():
    with pytest.raises(PromptCompileError, match="on_overflow"):
        compile_provider_prompt(blueprint_contract(), on_overflow="drop")


# --------------------------------------------------------------------------- #
# Linter
# --------------------------------------------------------------------------- #
def test_lint_clean_prompt_passes():
    report = lint_prompt("synthetic placeholder subject, slow push in")
    assert report.passed
    assert report.issues == ()


def test_lint_empty_prompt_fails():
    report = lint_prompt("   ")
    assert not report.passed
    assert report.errors[0].code == "empty_prompt"
    assert lint_prompt("", require_nonempty=False).passed


def test_lint_detects_retired_terms_case_insensitively():
    report = lint_prompt("a " + RETIRED_A.upper() + " prompt")
    assert not report.passed
    assert any(i.code == "banned_term" and i.term == RETIRED_A for i in report.issues)


def test_lint_detects_retired_abbreviation_as_whole_word_only():
    assert not lint_prompt("use " + RETIRED_ABBR + " here").passed
    assert lint_prompt("the " + RETIRED_ABBR.replace("IG", "RIG") + " move").passed


def test_lint_detects_internal_path():
    report = lint_prompt("frame from " + INTERNAL_PREFIX + "runs/a.png")
    assert not report.passed
    assert any(i.term == INTERNAL_PREFIX for i in report.issues)


def test_lint_caller_banned_terms_for_private_lists():
    report = lint_prompt("a scene at testlore_place", extra_banned_terms=["TestLore_Place", "unused_token"])
    assert not report.passed
    hits = [i for i in report.issues if i.code == "caller_banned_term"]
    assert [i.term for i in hits] == ["TestLore_Place"]


def test_lint_rejects_bad_banned_term_arguments():
    with pytest.raises(PromptCompileError):
        lint_prompt("ok prompt", extra_banned_terms="bare string")
    with pytest.raises(PromptCompileError):
        lint_prompt("ok prompt", extra_banned_terms=[3])
    with pytest.raises(PromptCompileError):
        lint_prompt(None)


def test_lint_warns_on_unnormalized_text():
    report = lint_prompt("double  space")
    assert report.passed
    assert [i.code for i in report.issues] == ["not_normalized"]


def test_lint_length_limit():
    report = lint_prompt("x" * 11, max_chars=10)
    assert not report.passed
    assert report.errors[0].code == "prompt_too_long"


def test_compile_rejects_banned_terms_in_strict_mode():
    contract = blueprint_contract(prompt="subject near " + RETIRED_A)
    with pytest.raises(PromptCompileError, match="failed lint") as info:
        compile_provider_prompt(contract)
    assert info.value.issues and info.value.issues[0].code == "banned_term"


def test_compile_non_strict_returns_failing_lint():
    contract = blueprint_contract(prompt="subject near testlore_token")
    r = compile_provider_prompt(contract, extra_banned_terms=["testlore_token"], strict=False)
    assert not r.lint.passed


def test_compile_rejects_caller_banned_term_from_beat_label():
    sheet = beat_sheet({"beat_id": "b1", "shot_id": "syn_shot_002", "label": "at testlore_gate"})
    with pytest.raises(PromptCompileError, match="failed lint"):
        compile_provider_prompt(blueprint_contract(), sheet, extra_banned_terms=["testlore_gate"])


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def test_invalid_shot_contract_rejected():
    bad = blueprint_contract()
    bad["duration_s"] = -1
    with pytest.raises(PromptCompileError, match="ValidationGate"):
        compile_provider_prompt(bad)
    with pytest.raises(PromptCompileError, match="mapping"):
        compile_provider_prompt(["not", "a", "contract"])


def test_invalid_beat_sheet_rejected():
    with pytest.raises(PromptCompileError, match="beat_sheet failed"):
        compile_provider_prompt(blueprint_contract(), {"beat_sheet_id": "x", "beats": []})
    with pytest.raises(PromptCompileError, match="beat_sheet must be"):
        compile_provider_prompt(blueprint_contract(), ["nope"])


def test_validate_false_still_requires_shot_id():
    with pytest.raises(PromptCompileError, match="shot_id"):
        compile_provider_prompt({}, validate=False)


# --------------------------------------------------------------------------- #
# BeatSheet batch
# --------------------------------------------------------------------------- #
def test_compile_beat_sheet_prompts_in_beat_order():
    c1 = blueprint_contract()
    c2 = blueprint_contract()
    c2["shot_id"] = "syn_shot_003"
    sheet = beat_sheet(
        {"beat_id": "b1", "shot_id": "syn_shot_003", "label": "second shot first"},
        {"beat_id": "b2", "shot_id": "syn_shot_002", "label": "first shot second", "performance_recipe": "hope"},
    )
    results = compile_beat_sheet_prompts(sheet, [c1, c2])
    assert [r.shot_id for r in results] == ["syn_shot_003", "syn_shot_002"]
    assert results[1].performance_recipe == "hope"
    assert results == compile_beat_sheet_prompts(sheet, [c2, c1])


def test_compile_beat_sheet_prompts_errors():
    c1 = blueprint_contract()
    with pytest.raises(PromptCompileError, match="unknown shot_id"):
        compile_beat_sheet_prompts(beat_sheet({"beat_id": "b1", "shot_id": "missing"}), [c1])
    with pytest.raises(PromptCompileError, match="duplicate shot_id"):
        compile_beat_sheet_prompts(beat_sheet(), [c1, copy.deepcopy(c1)])
    with pytest.raises(PromptCompileError, match="sequence"):
        compile_beat_sheet_prompts(beat_sheet(), "nope")
    with pytest.raises(PromptCompileError, match="mapping with shot_id"):
        compile_beat_sheet_prompts(beat_sheet(), [{"no_id": 1}])


# --------------------------------------------------------------------------- #
# Hygiene of this slice
# --------------------------------------------------------------------------- #
def test_slice_sources_are_clean():
    suppression = re.compile(r"#\s*(no" + r"qa|type:\s*ign" + r"ore|prag" + r"ma)")
    net = re.compile(r"^\s*(?:from|import)\s+(requests|httpx|urllib|http\.client|socket|aiohttp)\b", re.M)
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not suppression.search(text), path.name
        assert INTERNAL_PREFIX not in text, path.name
        assert RETIRED_A not in text.lower(), path.name
        assert not net.search(text), path.name


def test_runway_prompt_provider_parity_with_registry():
    from animepipe.skinning.registry import list_skin_providers

    assert "runway" in pc.SUPPORTED_PROMPT_PROVIDERS
    assert set(list_skin_providers()).issubset(set(pc.SUPPORTED_PROMPT_PROVIDERS))
    assert set(pc.SUPPORTED_PROMPT_PROVIDERS) == set(pc.PROVIDER_PROMPT_LIMITS) == set(pc.PROVIDER_SECTION_JOINER)
    assert pc.PROVIDER_PROMPT_LIMITS["runway"] == 2000
    assert pc.PROVIDER_SECTION_JOINER["runway"] == ". "


def test_runway_contract_compiles_prompt_without_override():
    contract = blueprint_contract(provider="runway", control_mode="image_to_video")
    result = compile_provider_prompt(contract, beat_sheet())
    assert result.provider == "runway"
    assert result.lint.passed
