"""Docs drift check: keeps the Diataxis docs/ library in sync with the code and clean-room.

Checks:
1. The 30 required docs/ files exist and are non-empty.
2. CLI subcommand parity between animepipe/cli.py and docs/reference/cli-reference.md.
3. All 12 canonical terms appear in the glossary and in docs/INDEX.md.
4. No retired terms, bot names, internal paths, or private lore in the animepipe REQUIRED_DOCS subset.
5. The locked authorization sentence appears in docs/INDEX.md.
6. No broken relative Markdown links inside docs/.
"""

from __future__ import annotations

import argparse
import sys
import re
from pathlib import Path
from urllib.parse import unquote

import pytest

from animepipe.cli import build_parser

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
RUNS = ROOT / "runs"

REQUIRED_DOCS = (
    "INDEX.md",
    "tutorials/quickstart-v0.md",
    "tutorials/full-studio-demo.md",
    "how-to/prepare-asset-pack.md",
    "how-to/prepare-audio-stems.md",
    "how-to/author-shot-contract.md",
    "how-to/manual-handoff-grok-imagine.md",
    "how-to/run-post-recipe.md",
    "how-to/mark-keeper-handoff.md",
    "how-to/troubleshoot-fallback-and-gc.md",
    "how-to/direct-performance-beats.md",
    "how-to/assemble-sequence-and-edl.md",
    "how-to/run-qa-gate-and-regression.md",
    "how-to/run-episode-sequence.md",
    "how-to/master-delivery-exports.md",
    "how-to/intake-brief-and-social-exports.md",
    "how-to/package-and-audit-release.md",
    "how-to/localize-and-export-stems.md",
    "how-to/triage-fan-prompts-and-playbooks.md",
    "how-to/bootstrap-and-preflight-project.md",
    "reference/glossary-12-terms.md",
    "reference/cli-reference.md",
    "reference/receipt-and-cache-spec.md",
    "reference/performance-vocabulary.md",
    "reference/provider-matrix.md",
    "reference/qa-and-continuity-checks.md",
    "reference/ecosystem-integration-seams.md",
    "reference/studio-qa-and-finishing.md",
    "reference/release-v1-readiness-checklist.md",
    "explanation/architecture-and-guardrails.md",
)

CANONICAL_TERMS = (
    "ShotContract", "AssetPack", "PuppetRoute", "BlueprintRoute", "ControlPass", "HeroFrame",
    "BeatSheet", "Skinning", "SkinProvider", "PostRecipe", "ValidationGate", "Keeper",
)

# Retired names, bot names, internal paths, and private lore that must never appear in docs/
# or in run artifacts. Stored here (not in docs/) so the docs themselves stay clean.
# Split literals so this file itself does not trip the repository-wide retired-term sweep.
BANNED_STRINGS = (
    "ani" "mpipe", "shot" "manifest", "sheet" "manifest",
    "/home" "/box", "/workspace" "/bot army",
)

LOCKED_AUTHORIZATION_SENTENCE = (
    "All consequential actions (push, merge, spend, publish, delete shared skills) "
    "require explicit user authorization; 3-way consensus is a quality gate only."
)

RUNS_TEXT_SUFFIXES = {".json", ".txt", ".md"}

LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HEADING_RE = re.compile(r"^(#{2,4})\s+(.*?)\s*#*\s*$", re.MULTILINE)


def _doc_files() -> list[Path]:
    """Animepipe docs only. Pre-existing repository docs stay outside this check."""
    return [DOCS / rel for rel in REQUIRED_DOCS]


def _cli_subcommands() -> set[str]:
    parser = build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    raise AssertionError("animepipe CLI parser has no subcommands")


def _documented_subcommand_headings(text: str) -> set[str]:
    r"""Subcommand names from headings such as '### \`run\`' in the CLI reference."""
    names: set[str] = set()
    for _level, title in HEADING_RE.findall(text):
        m = re.fullmatch(r"\`([a-z][a-z0-9-]*)\`", title.strip())
        if m:
            names.add(m.group(1))
    return names


# --------------------------------------------------------------------------- #
# 1. Required doc tree
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("rel", REQUIRED_DOCS)
def test_required_doc_exists_and_is_non_empty(rel: str):
    path = DOCS / rel
    assert path.is_file(), f"missing required doc: docs/{rel}"
    assert path.read_text(encoding="utf-8").strip(), f"empty required doc: docs/{rel}"


def test_no_unexpected_markdown_files_in_docs():
    animepipe_dirs = ("how-to", "reference", "explanation", "tutorials")
    found = set()
    for folder in animepipe_dirs:
        found.update(
            p.relative_to(DOCS).as_posix()
            for p in (DOCS / folder).rglob("*.md")
        )
    if (DOCS / "INDEX.md").is_file():
        found.add("INDEX.md")
    expected = set(REQUIRED_DOCS)
    assert found == expected, f"animepipe docs differ: extra={sorted(found - expected)} missing={sorted(expected - found)}"


# --------------------------------------------------------------------------- #
# 2. CLI subcommand parity
# --------------------------------------------------------------------------- #
def test_every_cli_subcommand_is_documented():
    text = (DOCS / "reference" / "cli-reference.md").read_text(encoding="utf-8")
    missing = sorted(cmd for cmd in _cli_subcommands() if not re.search(rf"\banimepipe {re.escape(cmd)}\b", text))
    assert not missing, f"CLI subcommands missing from cli-reference.md: {missing}"
    undocumented = sorted(_cli_subcommands() - _documented_subcommand_headings(text))
    assert not undocumented, f"CLI subcommands without a heading in cli-reference.md: {undocumented}"


def test_no_phantom_subcommand_headings():
    text = (DOCS / "reference" / "cli-reference.md").read_text(encoding="utf-8")
    phantom = sorted(_documented_subcommand_headings(text) - _cli_subcommands())
    assert not phantom, f"cli-reference.md documents subcommands the CLI does not have: {phantom}"


# --------------------------------------------------------------------------- #
# 3. Canonical terminology
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("rel", ["reference/glossary-12-terms.md", "INDEX.md"])
def test_all_canonical_terms_present(rel: str):
    text = (DOCS / rel).read_text(encoding="utf-8")
    missing = [t for t in CANONICAL_TERMS if not re.search(rf"\b{t}\b", text)]
    assert not missing, f"docs/{rel} is missing canonical terms: {missing}"


# --------------------------------------------------------------------------- #
# 4. Clean-room sweep
# --------------------------------------------------------------------------- #
def _neutralize_checkout_root(text: str) -> str:
    """Replace only the checkout root so a generated run path is not a private-term hit."""
    forms = []
    for value in (str(ROOT), ROOT.as_posix()):
        for form in (value, value.lower()):
            if form and form not in forms:
                forms.append(form)
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "<repo_root>")
    return text


def _banned_hits(paths: list[Path], base: Path, *, neutralize_root: bool = False) -> list[str]:
    hits = []
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        if neutralize_root:
            text = _neutralize_checkout_root(text)
        lowered = text.lower()
        for banned in BANNED_STRINGS:
            if banned in lowered:
                hits.append(f"{path.relative_to(base).as_posix()}: {banned!r}")
        if contains_private_term(lowered):
            hits.append(f"{path.relative_to(base).as_posix()}: private term (hash match)")
    return hits


DOCS_ONLY_BANNED_STRINGS = ("/workspace" "/",)


def test_docs_contain_no_retired_terms_bot_names_or_private_lore():
    paths = _doc_files()
    hits = _banned_hits(paths, ROOT)
    for path in paths:
        if DOCS_ONLY_BANNED_STRINGS[0] in path.read_text(encoding="utf-8", errors="replace").lower():
            hits.append(f"{path.relative_to(ROOT).as_posix()}: {DOCS_ONLY_BANNED_STRINGS[0]!r}")
    assert not hits, "banned strings in docs/: " + "; ".join(hits)


def test_runs_contain_no_retired_terms_bot_names_or_private_lore(smoke_run: Path):
    # The generated smoke run lives outside the checkout; keep sweeping it too.
    smoke_paths = sorted(
        p for p in smoke_run.rglob("*")
        if p.is_file() and p.suffix.lower() in RUNS_TEXT_SUFFIXES
    )
    smoke_hits = _banned_hits(smoke_paths, smoke_run, neutralize_root=True)
    assert not smoke_hits, "banned strings in session smoke run: " + "; ".join(smoke_hits)
    if not RUNS.is_dir():
        return
    # Pre-existing cold-open run notes stay outside this animepipe sweep.
    untouched = RUNS / "2026-12-04-full-takes"
    paths = sorted(
        p for p in RUNS.rglob("*")
        if p.is_file()
        and p.suffix.lower() in RUNS_TEXT_SUFFIXES
        and untouched not in p.parents
        and p != untouched
    )
    # Generated smoke-run files embed the checkout root. Neutralize only that path
    # so a directory name on the runner cannot mask a real private term in runs/.
    hits = _banned_hits(paths, ROOT, neutralize_root=True)
    assert not hits, "banned strings in runs/: " + "; ".join(hits)


# --------------------------------------------------------------------------- #
# 5. Standing guardrails sentence
# --------------------------------------------------------------------------- #
def test_index_contains_locked_authorization_sentence():
    text = (DOCS / "INDEX.md").read_text(encoding="utf-8")
    assert LOCKED_AUTHORIZATION_SENTENCE in text


# --------------------------------------------------------------------------- #
# 6. Relative links
# --------------------------------------------------------------------------- #
def test_no_broken_relative_links_in_docs():
    broken = []
    checked = 0
    for doc in _doc_files():
        text = doc.read_text(encoding="utf-8")
        for target in LINK_RE.findall(text):
            if target.startswith(("http://", "https://", "mailto:")) or target.startswith("#"):
                continue
            path_part = unquote(target.split("#", 1)[0])
            if not path_part:
                continue
            checked += 1
            resolved = (doc.parent / path_part).resolve()
            if not resolved.exists():
                broken.append(f"{doc.relative_to(ROOT).as_posix()} -> {target}")
    assert checked > 0, "no relative links found in docs/; link parsing may be broken"
    assert not broken, "broken relative links: " + "; ".join(broken)
