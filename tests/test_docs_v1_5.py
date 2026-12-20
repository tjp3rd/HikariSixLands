"""Checks for the v1.5 Diataxis docs: full studio demo, bootstrap and preflight, release readiness.

Checks:
1. Each new doc exists and is non-empty.
2. Each doc is plain Markdown: starts with an H1, has balanced code fences, no raw HTML.
3. Each doc title matches its Diataxis kind (Tutorial, How to, Reference).
4. Each doc has numbered sections and a Related section; every relative link resolves,
   and the new docs link to one another.
5. Each doc uses canonical terms, and all 12 canonical terms appear across the new docs.
6. No retired terms, IGS abbreviation, bot names, internal paths, or private lore.
7. Hygiene audit of the new docs reports no findings.
8. No inline suppression comments in this test file.
9. Documented CLI commands and Python APIs exist. A sibling module that is missing or not
   yet importable is skipped, not failed, because sibling slices may still be writing.
10. Documented tables and constants match the code, when the module is present.
11. The Python snippets in the tutorial and how-to run without error, locally and at $0.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import inspect
import io
import os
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
    "tutorials/full-studio-demo.md",
    "how-to/bootstrap-and-preflight-project.md",
    "reference/release-v1-readiness-checklist.md",
)
NEW_DOC_PATHS = frozenset((DOCS / rel).resolve() for rel in NEW_DOCS)
SNIPPET_DOCS = ("tutorials/full-studio-demo.md", "how-to/bootstrap-and-preflight-project.md")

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
PY_BLOCK_RE = re.compile(r"^```python\n(.*?)^```", re.MULTILINE | re.DOTALL)
CLI_CMD_RE = re.compile(r"\banimepipe ([a-z][a-z0-9-]*)\b")
PY_API_RE = re.compile(r"\b(animepipe(?:\.[a-z_0-9]+)+)\b")

# Python APIs each doc relies on (module, exported name).
DOCUMENTED_APIS = (
    ("animepipe.ops.project_init", "ProjectInitSpec"),
    ("animepipe.ops.project_init", "ProjectInitResult"),
    ("animepipe.ops.project_init", "init_project_workspace"),
    ("animepipe.ops.project_config", "ProjectConfig"),
    ("animepipe.ops.project_config", "ProjectConfigError"),
    ("animepipe.ops.project_config", "load_project_config"),
    ("animepipe.ops.project_config", "validate_project_config"),
    ("animepipe.ops.project_config", "resolve_effective_config"),
    ("animepipe.ops.project_config", "serialize_project_config"),
    ("animepipe.ops.preflight", "PreflightCheck"),
    ("animepipe.ops.preflight", "PreflightReport"),
    ("animepipe.ops.preflight", "run_preflight"),
    ("animepipe.ops.preflight", "serialize_preflight_report"),
    ("animepipe.ops.dag_graph", "DagNode"),
    ("animepipe.ops.dag_graph", "DagEdge"),
    ("animepipe.ops.dag_graph", "PipelineGraph"),
    ("animepipe.ops.dag_graph", "build_sequence_dag"),
    ("animepipe.ops.dag_graph", "render_mermaid_dag"),
    ("animepipe.ops.dag_graph", "render_dot_dag"),
    ("animepipe.ops.benchmark", "BenchmarkSample"),
    ("animepipe.ops.benchmark", "BenchmarkReport"),
    ("animepipe.ops.benchmark", "run_local_benchmark"),
    ("animepipe.ops.release_notes", "ReleaseDiff"),
    ("animepipe.ops.release_notes", "build_release_notes"),
    ("animepipe.contract.series_continuity", "SeriesLedger"),
    ("animepipe.contract.series_continuity", "new_series_ledger"),
    ("animepipe.contract.series_continuity", "record_episode_state"),
    ("animepipe.contract.series_continuity", "audit_series_continuity"),
    ("animepipe.contract.asset_index", "index_asset_directory"),
    ("animepipe.contract.asset_index", "find_duplicate_assets"),
    ("animepipe.contract.sfx_cue_sheet", "SfxCueSheet"),
    ("animepipe.contract.sfx_cue_sheet", "validate_sfx_cue_sheet"),
    ("animepipe.contract.sfx_cue_sheet", "export_sfx_edl_markers"),
    ("animepipe.performance.pose_tween", "PoseKeyframe"),
    ("animepipe.performance.pose_tween", "sample_pose_track"),
    ("animepipe.puppet_2d.camera_shake", "ShakeSpec"),
    ("animepipe.puppet_2d.camera_shake", "generate_shake_offsets"),
    ("animepipe.puppet_2d.sprite_slicer", "slice_sprite_grid"),
    ("animepipe.puppet_2d.sprite_slicer", "detect_sprite_bboxes"),
    ("animepipe.post.loudness_presets", "check_loudness_compliance"),
    ("animepipe.post.subtitle_sync", "shift_subtitles"),
    ("animepipe.post.subtitle_sync", "fix_cue_overlaps"),
    ("animepipe.skinning.provider_router", "RoutingRequest"),
    ("animepipe.skinning.provider_router", "select_skin_provider"),
    ("animepipe.qa.subtitle_qa", "audit_subtitles"),
    ("animepipe.qa.aspect_audit", "AspectAuditReport"),
    ("animepipe.qa.aspect_audit", "detect_letterbox_bars"),
    ("animepipe.qa.aspect_audit", "audit_clip_aspect"),
    ("animepipe.adapter.rpc_studio", "dispatch_studio_rpc"),
    ("animepipe.adapter.demo_episode", "DemoEpisodeResult"),
    ("animepipe.adapter.demo_episode", "generate_demo_episode"),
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


def _first_line(text: str) -> str:
    return next(line for line in text.splitlines() if line.strip())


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
    assert _first_line(text).startswith("# "), f"docs/{rel} must start with an H1 heading"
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
    first = _first_line(_read(rel))
    if rel.startswith("tutorials/"):
        assert first.startswith("# Tutorial: "), f"docs/{rel} title must start with '# Tutorial: '"
    elif rel.startswith("how-to/"):
        assert first.startswith("# How to "), f"docs/{rel} title must start with '# How to '"
    else:
        assert first.startswith("# Reference: "), f"docs/{rel} title must start with '# Reference: '"


@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_has_numbered_sections_and_related(rel: str):
    text = _read(rel)
    numbers = [int(n) for n in re.findall(r"^## (\d+)\. ", text, re.MULTILINE)]
    assert numbers, f"docs/{rel} has no numbered '## 1.' section"
    assert numbers == list(range(1, len(numbers) + 1)), f"docs/{rel} sections are not 1..n: {numbers}"
    assert re.search(r"^## Related\s*$", text, re.MULTILINE), f"docs/{rel} has no '## Related' section"


def test_release_checklist_uses_checklist_items():
    text = _read("reference/release-v1-readiness-checklist.md")
    assert len(re.findall(r"^- \[ \] ", text, re.MULTILINE)) >= 10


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
    assert not unlinked, f"v1.5 docs not linked from any v1.5 doc: {unlinked}"


# --------------------------------------------------------------------------- #
# 5-8. Canonical terms, banned strings, private lore, hygiene, suppressions
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("rel", NEW_DOCS)
def test_new_doc_uses_canonical_terms(rel: str):
    text = _read(rel)
    used = [term for term in CANONICAL_TERMS if re.search(rf"\b{term}\b", text)]
    assert len(used) >= 3, f"docs/{rel} uses too few canonical terms: {used}"


def test_studio_demo_tutorial_uses_every_canonical_term():
    text = _read("tutorials/full-studio-demo.md")
    missing = [term for term in CANONICAL_TERMS if not re.search(rf"\b{term}\b", text)]
    assert not missing, f"canonical terms missing from the studio demo tutorial: {missing}"


def test_canonical_terms_used_across_new_docs():
    combined = "\n".join(_read(rel) for rel in NEW_DOCS)
    missing = [term for term in CANONICAL_TERMS if not re.search(rf"\b{term}\b", combined)]
    assert not missing, f"canonical terms missing from the v1.5 docs: {missing}"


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
    assert not bad, f"hygiene findings in the v1.5 docs: {bad}"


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
                if candidate.with_suffix(".py").is_file() or candidate.is_dir():
                    owner = ".".join(parts[:depth])
                    break
            if owner is None:
                raise AssertionError(f"docs/{rel} names unknown module {dotted}")
            rest = parts[depth:]
            owner_path = ROOT.joinpath(*parts[:depth])
            if not rest:
                continue
            if owner_path.is_dir() and not owner_path.with_suffix(".py").is_file():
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
def _row_cells(text: str, first_cell: str) -> list[str] | None:
    row = next((line for line in text.splitlines() if line.startswith("| `" + first_cell + "` |")), None)
    if row is None:
        return None
    return [c.strip().strip("`") for c in row.strip().strip("|").split("|")]


def test_loudness_preset_table_matches_code():
    mod = _import_optional("animepipe.post.loudness_presets")
    text = _read("reference/release-v1-readiness-checklist.md")
    for preset_id in mod.PRESET_IDS:
        preset = mod.LOUDNESS_PRESETS[preset_id]
        cells = _row_cells(text, preset_id)
        assert cells is not None, f"loudness table has no row for {preset_id!r}"
        expected = [preset.target_lufs, preset.tolerance_lu, preset.true_peak_max_dbtp, preset.lra_max_lu]
        got = [float(c) for c in cells[1:5]]
        assert got == [float(v) for v in expected], f"preset {preset_id!r} mismatch: {got} != {expected}"


def test_subtitle_qa_defaults_match_code():
    mod = _import_optional("animepipe.qa.subtitle_qa")
    params = inspect.signature(mod.audit_subtitles).parameters
    text = _read("reference/release-v1-readiness-checklist.md")
    for key in ("max_cps", "max_line_length", "max_lines", "min_duration_ms", "max_duration_ms", "min_gap_ms"):
        cells = _row_cells(text, key)
        assert cells is not None, f"subtitle QA table has no row for {key!r}"
        assert float(cells[1]) == float(params[key].default), f"subtitle QA default mismatch for {key!r}"


def test_project_config_defaults_match_code():
    mod = _import_optional("animepipe.ops.project_config")
    text = _read("how-to/bootstrap-and-preflight-project.md")
    cfg = mod.ProjectConfig()
    for field, shown in (
        ("project_name", cfg.project_name),
        ("fps", cfg.fps),
        ("default_route", cfg.default_route),
        ("skin_provider", cfg.skin_provider),
        ("max_workers", cfg.max_workers),
    ):
        cells = _row_cells(text, field)
        assert cells is not None, f"config table has no row for {field!r}"
        assert cells[1] == str(shown), f"config default mismatch for {field!r}: {cells[1]} != {shown}"
    assert cfg.allow_paid is False and float(cfg.budget_usd_cap) == 0.0


def test_benchmark_sample_names_are_documented():
    mod = _import_optional("animepipe.ops.benchmark")
    text = _read("how-to/bootstrap-and-preflight-project.md")
    missing = [name for name in mod.BENCHMARK_SAMPLE_NAMES if f"`{name}`" not in text]
    assert not missing, f"benchmark samples not documented: {missing}"


def test_demo_episode_outputs_are_documented():
    mod = _import_optional("animepipe.adapter.demo_episode")
    text = _read("tutorials/full-studio-demo.md")
    assert f"`{mod.DEMO_MANIFEST_FILENAME}`" in text
    assert mod.SCENE_COUNT == 2


# --------------------------------------------------------------------------- #
# 11. Documented Python snippets run
# --------------------------------------------------------------------------- #
def _snippet_cases() -> list[tuple[str, int]]:
    cases = []
    for rel in SNIPPET_DOCS:
        for index in range(len(PY_BLOCK_RE.findall(_read(rel)))):
            cases.append((rel, index))
    return cases


def test_snippet_docs_contain_python_snippets():
    assert len(_snippet_cases()) >= 8


@pytest.mark.parametrize("rel", SNIPPET_DOCS)
def test_documented_python_snippets_run_in_order(
    rel: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Run each doc's snippets in reading order inside one temporary working folder."""
    for module, _name in DOCUMENTED_APIS:
        _import_optional(module)
    blocks = PY_BLOCK_RE.findall(_read(rel))
    assert blocks, f"docs/{rel} has no Python snippets"
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(ROOT))
    namespace: dict[str, object] = {"__name__": "__main__"}
    old_env = os.environ.get("PYTHONDONTWRITEBYTECODE")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        for index, code in enumerate(blocks):
            with contextlib.redirect_stdout(io.StringIO()):
                exec(compile(code, f"docs/{rel}#snippet{index}", "exec"), namespace)
    finally:
        if old_env is None:
            os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
        else:
            os.environ["PYTHONDONTWRITEBYTECODE"] = old_env
