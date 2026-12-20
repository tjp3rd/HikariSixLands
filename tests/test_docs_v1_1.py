"""Checks for the v1.1 Diataxis docs: sequence/EDL, QA gate, and provider matrix.

Checks:
1. Each new doc exists and is non-empty.
2. Each doc is plain Markdown: starts with an H1, has balanced code fences, no raw HTML.
3. Every relative link resolves.
4. The 12 canonical terms appear across the new docs.
5. No retired terms, IGS abbreviation, bot names, internal paths, or private lore.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"

NEW_DOCS = (
    "how-to/assemble-sequence-and-edl.md",
    "how-to/run-qa-gate-and-regression.md",
    "reference/provider-matrix.md",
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

LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^>]*)?/?>")
FENCE_RE = re.compile(r"^\s*(?:`{3}|~{3})", re.MULTILINE)


def _read(rel: str) -> str:
    return (DOCS / rel).read_text(encoding="utf-8")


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
    # Strip fenced blocks first so their backticks do not confuse the inline-code strip.
    prose = re.sub(r"(?ms)^\s*`{3}.*?^\s*`{3}", "", text)
    prose = re.sub(r"`[^`\n]*`", "", prose)
    assert not HTML_RE.search(prose), f"docs/{rel} contains raw HTML"
    assert "\t" not in text, f"docs/{rel} contains tab characters"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_relative_links_resolve(rel: str):
    doc = DOCS / rel
    broken = []
    for target in LINK_RE.findall(_read(rel)):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path_part = unquote(target.split("#", 1)[0])
        if path_part and not (doc.parent / path_part).resolve().exists():
            broken.append(target)
    assert not broken, f"docs/{rel} has broken relative links: {broken}"


def test_canonical_terms_used_across_new_docs():
    combined = "\n".join(_read(rel) for rel in NEW_DOCS)
    missing = [term for term in CANONICAL_TERMS if not re.search(rf"\b{term}\b", combined)]
    assert not missing, f"canonical terms missing from the v1.1 docs: {missing}"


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

def test_provider_matrix_matches_schema_provider_enum():

    from animepipe.contract.validation_gate import load_schema

    enum = load_schema("shot_contract")["properties"]["blueprint"]["properties"]["provider"]["enum"]
    text = _read("reference/provider-matrix.md")
    assert "not yet a schema value" not in text
    listed = ", ".join(f"{chr(96)}{name}{chr(96)}" for name in enum[:-1]) + f", and {chr(96)}{enum[-1]}{chr(96)}"
    assert f"accepts {chr(96)}blueprint.provider{chr(96)} values {listed}" in " ".join(text.split())
    for name in enum:
        assert f"{chr(96)}{name}{chr(96)}" in text

