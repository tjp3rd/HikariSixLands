"""Checks for the v1.2 Diataxis docs: episode sequence, master delivery, and QA reference.

Checks:
1. Each new doc exists and is non-empty.
2. Each doc is plain Markdown: starts with an H1, has balanced code fences, no raw HTML.
3. Every relative link resolves.
4. Each doc uses canonical terms, and all 12 canonical terms appear across the new docs.
5. No retired terms, IGS abbreviation, bot names, internal paths, or private lore.
6. Documented commands and Python APIs exist, and documented QA profiles match the code.
"""

from __future__ import annotations

import argparse
import importlib
import re
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_term_hashes import contains_private_term

from animepipe.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"

NEW_DOCS = (
    "how-to/run-episode-sequence.md",
    "how-to/master-delivery-exports.md",
    "reference/qa-and-continuity-checks.md",
)

CANONICAL_TERMS = (
    "ShotContract", "AssetPack", "PuppetRoute", "BlueprintRoute", "ControlPass", "HeroFrame",
    "BeatSheet", "Skinning", "SkinProvider", "PostRecipe", "ValidationGate", "Keeper",
)

# Split literals so this file does not trip the repository-wide retired-term sweep.
BANNED_SUBSTRINGS = (
    "ani" "mpipe", "shot" "manifest", "sheet" "manifest", "/workspace" "/",
    "/home" "/box",
)
IGS_RE = re.compile(r"\b" "IG" "S" r"\b")

LINK_RE = re.compile(r"!?\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^>]*)?/?>")
FENCE_RE = re.compile(r"^\s*(?:`{3}|~{3})", re.MULTILINE)
CLI_CMD_RE = re.compile(r"\banimepipe ([a-z][a-z0-9-]*)\b")
PY_API_RE = re.compile(r"\b(animepipe(?:\.[a-z_0-9]+)+)\b")

# Python APIs each doc relies on (module, exported name).
DOCUMENTED_APIS = (
    ("animepipe.adapter.sequence_runner", "plan_sequence"),
    ("animepipe.adapter.sequence_runner", "run_sequence"),
    ("animepipe.adapter.sequence_runner", "default_checkpoint_path"),
    ("animepipe.adapter.sequence_runner", "load_checkpoint"),
    ("animepipe.adapter.render_queue", "RenderQueue"),
    ("animepipe.adapter.render_queue", "RetryPolicy"),
    ("animepipe.contract.director_patch", "apply_director_revision"),
    ("animepipe.contract.director_patch", "apply_director_revisions"),
    ("animepipe.contract.sequence", "load_sequence_contract"),
    ("animepipe.post.color_lut", "load_cube_lut"),
    ("animepipe.post.color_lut", "validate_cube_lut"),
    ("animepipe.post.color_lut", "build_lut3d_filter"),
    ("animepipe.post.timeline", "export_srt_subtitles"),
    ("animepipe.performance.action_compiler", "compile_action_timing"),
    ("animepipe.performance.action_compiler", "post_recipe_hints"),
)


def _read(rel: str) -> str:
    return (DOCS / rel).read_text(encoding="utf-8")


def _cli_subcommands() -> set[str]:
    parser = build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    raise AssertionError("animepipe CLI parser has no subcommands")


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_exists_and_is_non_empty(rel: str):
    path = DOCS / rel
    assert path.is_file(), f"missing doc: docs/{rel}"
    assert path.read_text(encoding="utf-8").strip(), f"empty doc: docs/{rel}"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_is_valid_markdown(rel: str):
    text = _read(rel)
    first = next(line for line in text.splitlines() if line.strip())
    assert first.startswith("# "), f"docs/{rel} must start with an H1 heading"
    assert len(FENCE_RE.findall(text)) % 2 == 0, f"docs/{rel} has an unclosed code fence"
    prose = re.sub(r"(?ms)^\s*`{3}.*?^\s*`{3}", "", text)
    prose = re.sub(r"`[^`\n]*`", "", prose)
    assert not HTML_RE.search(prose), f"docs/{rel} contains raw HTML"
    assert "\t" not in text, f"docs/{rel} contains tab characters"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_has_numbered_sections_and_related(rel: str):
    text = _read(rel)
    assert re.search(r"^## 1\. ", text, re.MULTILINE), f"docs/{rel} has no numbered '## 1.' section"
    assert re.search(r"^## Related\s*$", text, re.MULTILINE), f"docs/{rel} has no '## Related' section"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_relative_links_resolve(rel: str):
    doc = DOCS / rel
    broken = []
    for _label, target in LINK_RE.findall(_read(rel)):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path_part = unquote(target.split("#", 1)[0])
        if path_part and not (doc.parent / path_part).resolve().exists():
            broken.append(target)
    assert not broken, f"docs/{rel} has broken relative links: {broken}"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_uses_canonical_terms(rel: str):
    text = _read(rel)
    used = [term for term in CANONICAL_TERMS if re.search(rf"\b{term}\b", text)]
    assert len(used) >= 3, f"docs/{rel} uses too few canonical terms: {used}"


def test_canonical_terms_used_across_new_docs():
    combined = "\n".join(_read(rel) for rel in NEW_DOCS)
    missing = [term for term in CANONICAL_TERMS if not re.search(rf"\b{term}\b", combined)]
    assert not missing, f"canonical terms missing from the v1.2 docs: {missing}"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_has_no_banned_strings_or_private_lore(rel: str):
    text = _read(rel)
    lowered = text.lower()
    hits = [banned for banned in BANNED_SUBSTRINGS if banned in lowered]
    if contains_private_term(lowered):
        hits.append("private term (hash match)")
    if IGS_RE.search(text):
        hits.append("IGS")
    assert not hits, f"docs/{rel} contains banned strings: {hits}"


def test_this_test_file_has_no_internal_paths():
    text = Path(__file__).read_text(encoding="utf-8").lower()
    assert "/workspace" "/" not in text


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_documented_cli_commands_exist(rel: str):
    commands = _cli_subcommands()
    unknown = sorted(set(CLI_CMD_RE.findall(_read(rel))) - commands)
    assert not unknown, f"docs/{rel} names CLI subcommands that do not exist: {unknown}"


def test_documented_python_modules_exist():
    for rel in NEW_DOCS:
        for dotted in sorted(set(PY_API_RE.findall(_read(rel)))):
            parts = dotted.split(".")
            module = None
            end = 0
            for end in range(len(parts), 0, -1):
                try:
                    module = importlib.import_module(".".join(parts[:end]))
                    break
                except ModuleNotFoundError:
                    continue
            assert module is not None, f"docs/{rel} names unknown module {dotted}"
            if end < len(parts):
                assert hasattr(module, parts[end]), f"docs/{rel} names unknown attribute {dotted}"


@pytest.mark.parametrize(("module", "name"), DOCUMENTED_APIS)
def test_documented_python_api_is_exported(module: str, name: str):
    mod = importlib.import_module(module)
    assert hasattr(mod, name), f"{module} does not define {name}"


def test_qa_reference_profiles_match_code():
    from animepipe.qa.gate import PROFILES

    text = _read("reference/qa-and-continuity-checks.md")
    for name, profile in PROFILES.items():
        row = next((line for line in text.splitlines() if line.startswith("| `" + name + "`")), None)
        assert row is not None, f"QA reference has no table row for profile {name!r}"
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        expected = [
            f"{profile.black_frame_ratio_warn:.2f} / {profile.black_frame_ratio_fail:.2f}",
            f"{profile.frozen_dup_run_warn} / {profile.frozen_dup_run_fail}",
            f"{profile.luminance_clipping_ratio_warn:.2f} / {profile.luminance_clipping_ratio_fail:.2f}",
            f"{profile.long_silence_warn_s:.1f} s",
            f"{profile.av_drift_warn_s:.2f} s / {profile.av_drift_fail_s:.2f} s",
        ]
        assert cells[1:6] == expected, f"profile {name!r} row {cells[1:6]} != code {expected}"
