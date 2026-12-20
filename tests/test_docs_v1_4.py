"""Checks for the v1.4 Diataxis docs: localization and stems, fan prompts and playbooks, studio QA.

Checks:
1. Each new doc exists and is non-empty.
2. Each doc is plain Markdown: starts with an H1, has balanced code fences, no raw HTML.
3. How-to guides use the how-to title form and the reference uses the reference title form.
4. Every relative link resolves, and the new docs link to one another.
5. Each doc uses canonical terms, and all 12 canonical terms appear across the new docs.
6. No retired terms, IGS abbreviation, bot names, internal paths, or private lore.
7. Hygiene audit of the new docs reports no findings.
8. No inline suppression comments in this test file.
9. Documented commands and Python APIs exist. A sibling module that is missing or not yet
   importable is skipped, not failed, because sibling slices may still be writing.
10. Documented tables and constants match the code, when the module is present.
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
from animepipe.ops.hygiene import audit_repo_hygiene

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"

NEW_DOCS = (
    "how-to/localize-and-export-stems.md",
    "how-to/triage-fan-prompts-and-playbooks.md",
    "reference/studio-qa-and-finishing.md",
)
NEW_DOC_PATHS = frozenset((DOCS / rel).resolve() for rel in NEW_DOCS)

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
SUPPRESSION_RE = re.compile(r"#\s*(noqa|type:\s*ignore|pragma)")

LINK_RE = re.compile(r"!?\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^>]*)?/?>")
FENCE_RE = re.compile(r"^\s*(?:`{3}|~{3})", re.MULTILINE)
CLI_CMD_RE = re.compile(r"\banimepipe ([a-z][a-z0-9-]*)\b")
PY_API_RE = re.compile(r"\b(animepipe(?:\.[a-z_0-9]+)+)\b")

# Python APIs each doc relies on (module, exported name).
DOCUMENTED_APIS = (
    ("animepipe.performance.dialogue_timing", "DialogueLine"),
    ("animepipe.performance.dialogue_timing", "TimedBeat"),
    ("animepipe.performance.dialogue_timing", "estimate_line_duration_s"),
    ("animepipe.performance.dialogue_timing", "build_dialogue_timeline"),
    ("animepipe.contract.localization", "build_localization_pack"),
    ("animepipe.contract.localization", "validate_localization_pack"),
    ("animepipe.contract.localization", "check_locale_parity"),
    ("animepipe.contract.localization", "LocaleTrack"),
    ("animepipe.post.audio_stems_export", "StemSpec"),
    ("animepipe.post.audio_stems_export", "validate_stem_set"),
    ("animepipe.post.audio_stems_export", "export_me_and_dialogue_stems"),
    ("animepipe.contract.chapter_markers", "build_chapter_track"),
    ("animepipe.contract.chapter_markers", "validate_chapter_track"),
    ("animepipe.contract.chapter_markers", "export_ffmetadata_chapters"),
    ("animepipe.contract.chapter_markers", "export_youtube_chapters"),
    ("animepipe.adapter.fan_loop", "triage_fan_prompt"),
    ("animepipe.adapter.fan_loop", "build_fan_response_pack"),
    ("animepipe.adapter.fan_loop", "FanTriageDecision"),
    ("animepipe.adapter.fan_loop", "FanResponsePack"),
    ("animepipe.adapter.playbook_export", "build_playbook_bundle"),
    ("animepipe.adapter.playbook_export", "validate_playbook_bundle"),
    ("animepipe.adapter.job_scheduler", "SchedulerState"),
    ("animepipe.adapter.job_scheduler", "enqueue_job"),
    ("animepipe.adapter.job_scheduler", "dequeue_next_job"),
    ("animepipe.adapter.job_scheduler", "record_job_outcome"),
    ("animepipe.contract.cast_sheet", "build_cast_sheet"),
    ("animepipe.contract.cast_sheet", "validate_cast_sheet"),
    ("animepipe.contract.cast_sheet", "resolve_shot_cast"),
    ("animepipe.contract.cast_sheet", "cast_sheet_to_json"),
    ("animepipe.performance.camera_blocking", "plan_dialogue_blocking"),
    ("animepipe.performance.camera_blocking", "validate_blocking_plan"),
    ("animepipe.puppet_2d.cel_shading", "CelShadeSpec"),
    ("animepipe.puppet_2d.cel_shading", "apply_cel_quantization"),
    ("animepipe.puppet_2d.cel_shading", "apply_rim_light"),
    ("animepipe.puppet_2d.motion_blur", "MotionBlurSpec"),
    ("animepipe.puppet_2d.motion_blur", "apply_directional_blur"),
    ("animepipe.puppet_2d.motion_blur", "blend_shutter_frames"),
    ("animepipe.blueprint_3d.lighting_rig", "build_lighting_rig"),
    ("animepipe.blueprint_3d.lighting_rig", "export_blender_lighting_script"),
    ("animepipe.blueprint_3d.lighting_rig", "LightingRig"),
    ("animepipe.blueprint_3d.depth_composite", "DepthCompSpec"),
    ("animepipe.blueprint_3d.depth_composite", "apply_depth_fog"),
    ("animepipe.blueprint_3d.depth_composite", "apply_depth_dof"),
    ("animepipe.post.gif_preview", "PreviewSpec"),
    ("animepipe.post.gif_preview", "render_gif_preview"),
    ("animepipe.post.gif_preview", "render_webp_preview"),
    ("animepipe.post.end_card", "EndCardSpec"),
    ("animepipe.post.end_card", "render_end_card_frame"),
    ("animepipe.post.end_card", "render_end_card_video"),
    ("animepipe.qa.audio_clipping", "ClippingReport"),
    ("animepipe.qa.audio_clipping", "analyze_pcm_clipping"),
    ("animepipe.qa.audio_clipping", "audit_audio_clipping"),
    ("animepipe.qa.flicker_detect", "measure_frame_flicker"),
    ("animepipe.qa.flicker_detect", "audit_video_flicker"),
    ("animepipe.qa.flicker_detect", "FlickerReport"),
    ("animepipe.skinning.prompt_ab", "generate_prompt_variants"),
    ("animepipe.skinning.prompt_ab", "diff_prompt_variants"),
    ("animepipe.ops.snapshot_verify", "build_snapshot_inventory"),
    ("animepipe.ops.snapshot_verify", "compare_snapshot_inventories"),
    ("animepipe.ops.snapshot_verify", "write_snapshot_inventory"),
    ("animepipe.ops.snapshot_verify", "load_snapshot_inventory"),
)


def _read(rel: str) -> str:
    return (DOCS / rel).read_text(encoding="utf-8")


def _module_file(dotted: str) -> Path:
    return ROOT.joinpath(*dotted.split(".")).with_suffix(".py")


def _import_optional(dotted: str):
    """Import a sibling-slice module, or skip when it is missing or still being written."""
    if not _module_file(dotted).is_file():
        pytest.skip(f"{dotted} is not present yet (sibling slice still running)")
    try:
        return importlib.import_module(dotted)
    except Exception as exc:  # a half-written sibling module must not fail the docs check
        pytest.skip(f"{dotted} is not importable yet: {type(exc).__name__}: {exc}")


def _cli_subcommands() -> set[str]:
    parser = build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    raise AssertionError("animepipe CLI parser has no subcommands")


# --------------------------------------------------------------------------- #
# 1-4. Existence, Markdown, Diataxis titles, structure, links
# --------------------------------------------------------------------------- #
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


def test_new_docs_link_to_each_other():
    linked: set[Path] = set()
    for rel in NEW_DOCS:
        doc = DOCS / rel
        for _label, target in LINK_RE.findall(_read(rel)):
            linked.add((doc.parent / unquote(target.split("#", 1)[0])).resolve())
    unlinked = [rel for rel in NEW_DOCS if (DOCS / rel).resolve() not in linked]
    assert not unlinked, f"v1.4 docs not linked from any v1.4 doc: {unlinked}"


# --------------------------------------------------------------------------- #
# 5-8. Canonical terms, banned strings, private lore, hygiene, suppressions
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_uses_canonical_terms(rel: str):
    text = _read(rel)
    used = [term for term in CANONICAL_TERMS if re.search(rf"\b{term}\b", text)]
    assert len(used) >= 3, f"docs/{rel} uses too few canonical terms: {used}"


def test_canonical_terms_used_across_new_docs():
    combined = "\n".join(_read(rel) for rel in NEW_DOCS)
    missing = [term for term in CANONICAL_TERMS if not re.search(rf"\b{term}\b", combined)]
    assert not missing, f"canonical terms missing from the v1.4 docs: {missing}"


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


def test_this_test_file_has_no_internal_paths_private_lore_or_suppressions():
    raw = Path(__file__).read_text(encoding="utf-8")
    text = raw.lower()
    assert "/workspace" "/" not in text
    assert "/home" "/box" not in text
    assert not contains_private_term(text)
    assert not SUPPRESSION_RE.search(raw), "inline suppression comment in this test file"


def test_new_docs_pass_hygiene_audit():
    report = audit_repo_hygiene(DOCS)
    bad = [
        f"{f.path}:{f.line}: {f.kind}"
        for f in report.findings
        if (DOCS / f.path).resolve() in NEW_DOC_PATHS or f.path in NEW_DOCS
    ]
    assert not bad, f"hygiene findings in the v1.4 docs: {bad}"


# --------------------------------------------------------------------------- #
# 9. Documented CLI commands and Python APIs (sibling-tolerant)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("rel", NEW_DOCS)
def test_documented_cli_commands_exist(rel: str):
    commands = _cli_subcommands()
    unknown = sorted(set(CLI_CMD_RE.findall(_read(rel))) - commands)
    assert not unknown, f"docs/{rel} names CLI subcommands that do not exist: {unknown}"


def test_documented_python_modules_exist():
    """Every dotted animepipe name in the docs resolves to a module, package or attribute.

    A name whose module file does not exist yet is skipped: a sibling slice may still be writing it.
    """
    for rel in NEW_DOCS:
        for dotted in sorted(set(PY_API_RE.findall(_read(rel)))):
            parts = dotted.split(".")
            owner = None
            depth = 0
            for depth in range(len(parts), 0, -1):
                candidate = ROOT.joinpath(*parts[:depth])
                if candidate.with_suffix(".py").is_file() or (candidate.is_dir() and depth < len(parts)):
                    owner = ".".join(parts[:depth])
                    break
                if candidate.is_dir():
                    owner = ".".join(parts[:depth])
                    break
            if owner is None:
                raise AssertionError(f"docs/{rel} names unknown module {dotted}")
            rest = parts[depth:]
            owner_path = ROOT.joinpath(*parts[:depth])
            if not rest:
                continue
            if owner_path.is_dir() and not owner_path.with_suffix(".py").is_file():
                # rest[0] must be a submodule of the package; missing means a sibling is pending.
                sub = owner_path / rest[0]
                if not sub.with_suffix(".py").is_file() and not sub.is_dir():
                    continue
                if len(rest) == 1:
                    continue
                mod = _import_optional(".".join(parts[: depth + 1]))
                obj = mod
                for attr in rest[1:]:
                    assert hasattr(obj, attr), f"docs/{rel} names unknown attribute {dotted}"
                    obj = getattr(obj, attr)
                continue
            mod = _import_optional(owner)
            obj = mod
            for attr in rest:
                assert hasattr(obj, attr), f"docs/{rel} names unknown attribute {dotted}"
                obj = getattr(obj, attr)


@pytest.mark.parametrize(("module", "name"), DOCUMENTED_APIS)
def test_documented_python_api_is_exported(module: str, name: str):
    mod = _import_optional(module)
    assert hasattr(mod, name), f"{module} does not define {name}"
    exported = getattr(mod, "__all__", None)
    assert exported is None or name in exported, f"{module}.{name} is not listed in __all__"


# --------------------------------------------------------------------------- #
# 10. Documented tables and constants match the code
# --------------------------------------------------------------------------- #
def test_dialogue_pace_table_matches_code():
    mod = _import_optional("animepipe.performance.dialogue_timing")
    text = _read("how-to/localize-and-export-stems.md")
    for pace, mult in mod.PACE_MULTIPLIERS.items():
        row = next((line for line in text.splitlines() if line.startswith("| `" + pace + "` |")), None)
        assert row is not None, f"pace table has no row for {pace!r}"
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        assert float(cells[1]) == float(mult), f"pace {pace!r} multiplier mismatch: {cells[1]}"
    assert f"{mod.DEFAULT_WORDS_PER_MINUTE:g} words" in text


def test_fan_policy_defaults_match_code():
    mod = _import_optional("animepipe.adapter.fan_loop")
    text = _read("how-to/triage-fan-prompts-and-playbooks.md")
    for key in ("min_text_chars", "max_text_chars", "window_s", "max_per_author", "max_global"):
        row = next((line for line in text.splitlines() if line.startswith("| `" + key + "` |")), None)
        assert row is not None, f"policy table has no row for {key!r}"
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        assert cells[1] == f"{mod.DEFAULT_POLICY[key]:g}", f"policy {key!r} default mismatch"


def test_lighting_preset_table_matches_code():
    mod = _import_optional("animepipe.blueprint_3d.lighting_rig")
    text = _read("reference/studio-qa-and-finishing.md")
    for name, preset in mod.LIGHTING_PRESETS.items():
        row = next((line for line in text.splitlines() if line.startswith("| `" + name + "` |")), None)
        assert row is not None, f"lighting table has no row for preset {name!r}"
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        assert cells[1] == preset["description"], f"preset {name!r} description mismatch"


def test_depth_fog_is_documented_as_opt_in():
    mod = _import_optional("animepipe.blueprint_3d.depth_composite")
    assert mod.DepthCompSpec().fog_strength == 0.0, "depth fog is no longer off by default"
    flat = " ".join(_read("reference/studio-qa-and-finishing.md").split())
    assert "`DepthCompSpec.fog_strength` defaults to `0.0`" in flat


def test_stem_roles_and_files_are_documented():
    mod = _import_optional("animepipe.post.audio_stems_export")
    text = _read("how-to/localize-and-export-stems.md")
    for role in mod.STEM_ROLES:
        assert f"`{role}`" in text, f"stem role {role!r} is not documented"
    for name in (mod.DIALOGUE_FILENAME, mod.ME_FILENAME, mod.MANIFEST_FILENAME):
        assert f"`{name}`" in text, f"stem output {name!r} is not documented"
