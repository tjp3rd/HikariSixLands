"""Tests for the deterministic A/B prompt variant generator (animepipe.skinning.prompt_ab)."""

from __future__ import annotations

import ast
import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.skinning import prompt_ab
from animepipe.skinning.prompt_ab import (
    PromptABError,
    PromptABReport,
    PromptVariant,
    diff_prompt_variants,
    generate_prompt_variants,
    tokenize_prompt,
)
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
OWN_FILES = (
    ROOT / "animepipe" / "skinning" / "prompt_ab.py",
    ROOT / "tests" / "test_prompt_ab.py",
)
BASE = "A lone traveler crosses a stone bridge, misty valley below, dawn light."


def test_exports_match_required_all() -> None:
    assert prompt_ab.__all__ == [
        "PromptVariant",
        "PromptABReport",
        "generate_prompt_variants",
        "diff_prompt_variants",
    ]
    for name in prompt_ab.__all__:
        assert hasattr(prompt_ab, name)


def test_baseline_is_first_and_normalized() -> None:
    variants = generate_prompt_variants("  A lone\t traveler  crosses  ")
    first = variants[0]
    assert first.variant_id == "A"
    assert first.strategy == "baseline"
    assert first.is_baseline is True
    assert first.prompt == "A lone traveler crosses"
    assert all(not v.is_baseline for v in variants[1:])


def test_default_count_ids_and_distinct_prompts() -> None:
    variants = generate_prompt_variants(BASE)
    assert len(variants) == prompt_ab.DEFAULT_MAX_VARIANTS
    assert [v.variant_id for v in variants] == ["A", "B", "C", "D"]
    prompts = [v.prompt.casefold() for v in variants]
    assert len(set(prompts)) == len(prompts)


def test_generation_is_deterministic() -> None:
    a = generate_prompt_variants(BASE, max_variants=9)
    b = generate_prompt_variants(BASE, max_variants=9)
    assert a == b
    assert [v.fingerprint for v in a] == [v.fingerprint for v in b]


def test_strategy_order_is_respected() -> None:
    variants = generate_prompt_variants(BASE, strategies=["camera_close", "lighting_warm"], max_variants=5)
    assert [v.strategy for v in variants] == ["baseline", "camera_close", "lighting_warm"]
    assert variants[1].prompt.endswith("close framing on the subject")
    assert variants[2].prompt.endswith("warm key light with soft shadows")


def test_clause_strategies() -> None:
    variants = generate_prompt_variants(
        "one, two, three", strategies=["clause_rotate", "clause_reverse"], max_variants=3
    )
    by_strategy = {v.strategy: v.prompt for v in variants}
    assert by_strategy["clause_rotate"] == "two, three, one"
    assert by_strategy["clause_reverse"] == "three, two, one"


def test_clause_strategies_skipped_without_commas() -> None:
    variants = generate_prompt_variants(
        "single clause only", strategies=["clause_rotate", "clause_reverse"], max_variants=3
    )
    assert [v.strategy for v in variants] == ["baseline"]


def test_max_variants_one_returns_only_baseline() -> None:
    variants = generate_prompt_variants(BASE, max_variants=1)
    assert len(variants) == 1 and variants[0].is_baseline


def test_custom_modifiers() -> None:
    variants = generate_prompt_variants(
        BASE, strategies=["fog_light"], custom_modifiers={"fog_light": "thin ground mist."}, max_variants=3
    )
    assert [v.strategy for v in variants] == ["baseline", "fog_light"]
    assert variants[1].prompt.endswith(", thin ground mist")


def test_custom_modifiers_added_after_defaults_sorted() -> None:
    variants = generate_prompt_variants(
        BASE, custom_modifiers={"zeta_mod": "z phrase", "alpha_mod": "a phrase"}, max_variants=20
    )
    strategies = [v.strategy for v in variants]
    assert strategies[-2:] == ["alpha_mod", "zeta_mod"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"custom_modifiers": {"baseline": "x"}},
        {"custom_modifiers": {"ok": "  "}},
        {"custom_modifiers": ["not", "a", "mapping"]},
        {"strategies": ["no_such_strategy"]},
        {"strategies": "baseline"},
        {"max_variants": 0},
        {"max_variants": True},
        {"max_variants": 2.5},
    ],
)
def test_invalid_generation_arguments_raise(kwargs: dict) -> None:
    with pytest.raises(PromptABError):
        generate_prompt_variants(BASE, **kwargs)


@pytest.mark.parametrize("bad", ["", "   ", "\u200b", None, 5])
def test_invalid_base_prompt_raises(bad: object) -> None:
    with pytest.raises(PromptABError):
        generate_prompt_variants(bad)


def test_variants_are_frozen_and_serializable() -> None:
    variant = generate_prompt_variants(BASE)[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        variant.prompt = "x"
    data = variant.to_dict()
    assert data["token_count"] == len(variant.tokens) == variant.token_count
    assert data["char_count"] == len(variant.prompt)
    json.dumps(data)


def test_tokenize_prompt() -> None:
    assert tokenize_prompt("Dawn's Light, over the Hill!") == ("dawn's", "light", "over", "the", "hill")


def test_diff_identical_variants() -> None:
    report = diff_prompt_variants(["red fox runs", "Red fox runs."])
    diff = report.reference_diffs[0]
    assert diff.identical
    assert diff.jaccard == 1.0 and diff.overlap == 1.0
    assert diff.added_tokens == () and diff.removed_tokens == ()


def test_diff_counts_added_and_removed() -> None:
    report = diff_prompt_variants(["red fox runs fast", "red wolf runs"])
    diff = report.reference_diffs[0]
    assert diff.reference_id == "A" and diff.candidate_id == "B"
    assert diff.added_tokens == ("wolf",)
    assert diff.removed_tokens == ("fast", "fox")
    assert diff.shared_tokens == ("red", "runs")
    assert (diff.shared_count, diff.added_count, diff.removed_count) == (2, 1, 2)
    assert diff.jaccard == pytest.approx(2 / 5)
    assert diff.overlap == pytest.approx(4 / 7)


def test_diff_multiset_counts_repeats() -> None:
    report = diff_prompt_variants(["go go go", "go"])
    diff = report.reference_diffs[0]
    assert diff.shared_count == 1
    assert diff.removed_count == 2
    assert diff.jaccard == 1.0


def test_diff_uses_baseline_as_reference() -> None:
    variants = generate_prompt_variants(BASE)
    report = diff_prompt_variants(variants)
    assert isinstance(report, PromptABReport)
    assert report.reference_id == "A"
    assert report.variant_ids == tuple(v.variant_id for v in variants)
    assert len(report.reference_diffs) == len(variants) - 1
    n = len(variants)
    assert len(report.pairwise_diffs) == n * (n - 1) // 2
    assert all(isinstance(v, PromptVariant) for v in report.variants)


def test_diff_explicit_reference_and_lookup() -> None:
    variants = generate_prompt_variants(BASE)
    report = diff_prompt_variants(variants, reference_id="C")
    assert report.reference_id == "C"
    assert report.diff_for("C") is None
    d = report.diff_for("A")
    assert d is not None and d.reference_id == "C"


def test_most_similar_and_different() -> None:
    report = diff_prompt_variants(["a b c d", "a b c e", "x y z", "a b c d"])
    assert report.most_similar_id == "D"
    assert report.most_different_id == "C"


def test_single_variant_report() -> None:
    report = diff_prompt_variants(["only one"])
    assert report.reference_diffs == ()
    assert report.pairwise_diffs == ()
    assert report.most_similar_id is None and report.most_different_id is None


def test_report_is_deterministic_and_serializable() -> None:
    variants = generate_prompt_variants(BASE, max_variants=6)
    a = diff_prompt_variants(variants)
    b = diff_prompt_variants(generate_prompt_variants(BASE, max_variants=6))
    assert a == b
    text = json.dumps(a.to_dict(), sort_keys=True)
    assert json.loads(text)["schema"] == prompt_ab.REPORT_SCHEMA
    assert "/" + "workspace" not in text


@pytest.mark.parametrize(
    "args, kwargs",
    [
        ([], {}),
        ("a string", {}),
        (["ok", ""], {}),
        (["ok", 3], {}),
        (["a", "b"], {"reference_id": "Z"}),
    ],
)
def test_invalid_diff_inputs_raise(args: object, kwargs: dict) -> None:
    with pytest.raises(PromptABError):
        diff_prompt_variants(args, **kwargs)


def test_duplicate_variant_ids_raise() -> None:
    v = generate_prompt_variants(BASE)[0]
    with pytest.raises(PromptABError):
        diff_prompt_variants([v, v])


def test_subprocess_import_is_clean() -> None:
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.skinning.prompt_ab as m; print(len(m.__all__))"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(len(prompt_ab.__all__))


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
        assert word not in text.split() and (word + ".") not in text, path.name
        assert all(h not in text for h in host), path.name
        for token in ("no" + "qa", "type: " + "ignore", "prag" + "ma"):
            assert token not in low, path.name
