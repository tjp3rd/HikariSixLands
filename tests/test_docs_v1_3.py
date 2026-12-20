"""Checks for the v1.3 Diataxis docs: brief intake, release packaging, and ecosystem seams.

Checks:
1. Each new doc exists and is non-empty.
2. Each doc is plain Markdown: starts with an H1, has balanced code fences, no raw HTML.
3. How-to guides use the how-to title form and the reference uses the reference title form.
4. Every relative link resolves.
5. Each doc uses canonical terms, and all 12 canonical terms appear across the new docs.
6. No retired terms, IGS abbreviation, bot names, internal paths, or private lore.
7. Documented commands and Python APIs exist.
8. Documented preset tables match the code.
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
    "how-to/intake-brief-and-social-exports.md",
    "how-to/package-and-audit-release.md",
    "reference/ecosystem-integration-seams.md",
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
    ("animepipe.adapter.brief_intake", "validate_brief_request"),
    ("animepipe.adapter.brief_intake", "compile_brief_to_shot_contract"),
    ("animepipe.adapter.brief_intake", "compile_brief_to_sequence"),
    ("animepipe.adapter.event_bus", "EventBus"),
    ("animepipe.adapter.event_bus", "EventFilter"),
    ("animepipe.adapter.event_bus", "emit_stage_event"),
    ("animepipe.adapter.event_bus", "read_event_log"),
    ("animepipe.adapter.event_bus", "verify_event_signature"),
    ("animepipe.adapter.event_bus", "canonical_json"),
    ("animepipe.adapter.campaign_bridge", "build_distribution_manifest"),
    ("animepipe.adapter.campaign_bridge", "match_exports_to_slots"),
    ("animepipe.adapter.campaign_bridge", "validate_distribution_manifest"),
    ("animepipe.adapter.campaign_bridge", "CampaignSlot"),
    ("animepipe.post.social_reframe", "reframe_clip"),
    ("animepipe.post.social_reframe", "compute_crop_rect"),
    ("animepipe.post.social_reframe", "ReframeConfig"),
    ("animepipe.post.teaser_cutdown", "plan_cutdown_segments"),
    ("animepipe.post.teaser_cutdown", "build_teaser_cutdown"),
    ("animepipe.post.teaser_cutdown", "CutdownSpec"),
    ("animepipe.post.thumbnail_picker", "pick_hero_thumbnail"),
    ("animepipe.post.thumbnail_picker", "extract_thumbnail_candidates"),
    ("animepipe.post.caption_burnin", "burn_in_captions"),
    ("animepipe.post.caption_burnin", "validate_caption_safe_area"),
    ("animepipe.post.caption_burnin", "CaptionStyle"),
    ("animepipe.qa.hook_pacing", "analyze_shot_pacing"),
    ("animepipe.qa.hook_pacing", "evaluate_hook_strength"),
    ("animepipe.qa.safe_zone", "audit_frame_safe_zones"),
    ("animepipe.qa.safe_zone", "PLATFORM_SAFE_ZONES"),
    ("animepipe.contract.provenance", "record_asset_provenance"),
    ("animepipe.contract.provenance", "verify_provenance_ledger"),
    ("animepipe.contract.provenance", "check_clearance_ready"),
    ("animepipe.contract.episode_manifest", "build_episode_manifest"),
    ("animepipe.contract.episode_manifest", "validate_episode_manifest"),
    ("animepipe.contract.episode_manifest", "compute_season_runtime"),
    ("animepipe.contract.episode_manifest", "safe_episode_id"),
    ("animepipe.contract.migration", "detect_contract_version"),
    ("animepipe.contract.migration", "migrate_shot_contract"),
    ("animepipe.contract.migration", "migrate_sequence_contract"),
    ("animepipe.ops.release_packager", "build_release_package"),
    ("animepipe.ops.release_packager", "verify_release_package"),
    ("animepipe.qa.delivery_audit", "audit_delivery_package"),
    ("animepipe.skinning.style_bible", "load_style_bible"),
    ("animepipe.skinning.style_bible", "validate_style_bible"),
    ("animepipe.skinning.style_bible", "merge_style_into_prompt"),
    ("animepipe.skinning.handoff_verify", "verify_returned_clip"),
    ("animepipe.skinning.handoff_verify", "verify_dropbox_batch"),
    ("animepipe.ops.telemetry_summary", "aggregate_run_reports"),
    ("animepipe.ops.telemetry_summary", "render_digest_markdown"),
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
    trailing = [n for n, line in enumerate(text.splitlines(), 1) if line != line.rstrip()]
    assert not trailing, f"docs/{rel} has trailing whitespace on lines {trailing}"
    assert text.endswith("\n"), f"docs/{rel} must end with a newline"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_title_matches_diataxis_kind(rel: str):
    first = next(line for line in _read(rel).splitlines() if line.strip())
    if rel.startswith("how-to/"):
        assert first.startswith("# How to "), f"docs/{rel} title must start with '# How to '"
    else:
        assert first.startswith("# Reference: "), f"docs/{rel} title must start with '# Reference: '"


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
    assert not missing, f"canonical terms missing from the v1.3 docs: {missing}"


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


def test_this_test_file_has_no_internal_paths_or_private_lore():
    text = Path(__file__).read_text(encoding="utf-8").lower()
    assert "/workspace" "/" not in text
    assert "/home" "/box" not in text
    assert not contains_private_term(text)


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
    exported = getattr(mod, "__all__", None)
    assert exported is None or name in exported, f"{module}.{name} is not listed in __all__"


def test_reframe_preset_table_matches_code():
    from animepipe.post.social_reframe import PRESET_SPECS

    text = _read("how-to/intake-brief-and-social-exports.md")
    for spec in PRESET_SPECS.values():
        label = spec.preset.value
        row = next((line for line in text.splitlines() if line.startswith("| `" + label + "` |")), None)
        assert row is not None, f"reframe table has no row for preset {label!r}"
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        assert cells[1] == f"{spec.out_width}x{spec.out_height}", f"preset {label!r} size mismatch"


def test_safe_zone_presets_are_documented():
    from animepipe.qa.safe_zone import PLATFORM_SAFE_ZONES

    text = _read("how-to/package-and-audit-release.md")
    missing = [name for name in PLATFORM_SAFE_ZONES if f"`{name}`" not in text]
    assert not missing, f"safe-zone presets missing from the release guide: {missing}"


def test_cutdown_targets_match_code():
    from animepipe.post.teaser_cutdown import TARGET_DURATIONS_S

    text = _read("how-to/intake-brief-and-social-exports.md")
    expected = ", ".join(f"{t:g}" for t in TARGET_DURATIONS_S[:-1]) + ", or " + f"{TARGET_DURATIONS_S[-1]:g}"
    assert f"must be {expected} seconds" in text, f"cutdown targets in docs differ from code: {expected}"
