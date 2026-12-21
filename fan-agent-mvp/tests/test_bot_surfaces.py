"""Tests for the lore-free bot-facing Demo Kiosk surfaces (Slice 13)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fan_agent_mvp import bot_surfaces as bs
from fan_agent_mvp.bot_surfaces import (
    NOT_YET_REVEALED_LABEL,
    NOT_YET_REVEALED_TOPICS,
    SURFACE_FILENAMES,
    BotSurfaceError,
    build_agent_brief,
    build_jsonld,
    build_llms_txt,
    build_mcp_manifest,
    build_openapi_spec,
    export_bot_surfaces,
    render_agent_brief_md,
)

EXPECTED_FILES = {
    "llms_txt": "llms.txt",
    "openapi": "openapi.json",
    "jsonld": "jsonld.json",
    "mcp_manifest": "mcp-manifest.json",
    "agent_brief_json": "agent_brief.json",
    "agent_brief_md": "agent_brief.md",
}
JSON_SURFACES = ("openapi", "jsonld", "mcp_manifest", "agent_brief_json")
TICK = chr(96)

FORBIDDEN_PATTERNS = (
    r"n8n",
    r"grant",
    r"partner",
    r"kling",
    r"fairground",
    r"solana foundation",
    r"onedrive",
    r"google drive",
    r"private[ _-]?key",
    r"seed[ _-]?phrase",
    r"mnemonic",
    r"key[ _-]?pair",
    r"api[ _-]?key",
    r"xai-",
    r"sk-",
    r"ghp_",
    r"begin [a-z ]*private",
    r"animpipe\b",
    r"\bspoiler",
)


@pytest.fixture
def exported(tmp_path: Path) -> dict[str, Path]:
    return export_bot_surfaces(tmp_path / "kiosk-surfaces")


def all_surface_texts() -> dict[str, str]:
    brief = build_agent_brief()
    return {
        "llms.txt": build_llms_txt(),
        "openapi.json": json.dumps(build_openapi_spec()),
        "jsonld.json": json.dumps(build_jsonld()),
        "mcp-manifest.json": json.dumps(build_mcp_manifest()),
        "agent_brief.json": json.dumps(brief),
        "agent_brief.md": render_agent_brief_md(brief),
    }


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def test_surface_filenames_constant() -> None:
    assert SURFACE_FILENAMES == EXPECTED_FILES


def test_export_writes_all_six_files(exported: dict[str, Path]) -> None:
    assert set(exported) == set(EXPECTED_FILES)
    for surface, filename in EXPECTED_FILES.items():
        assert exported[surface].name == filename
        assert exported[surface].is_file()
    parent = exported["llms_txt"].parent
    assert sorted(p.name for p in parent.iterdir()) == sorted(EXPECTED_FILES.values())


def test_export_creates_nested_missing_directories(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "kiosk"
    written = export_bot_surfaces(target)
    assert all(p.parent == target.resolve() for p in written.values())


def test_export_accepts_str_path(tmp_path: Path) -> None:
    written = export_bot_surfaces(str(tmp_path / "kiosk"))
    assert len(written) == 6


@pytest.mark.parametrize("surface", JSON_SURFACES)
def test_exported_json_parses_and_is_canonical(exported: dict[str, Path], surface: str) -> None:
    raw = exported[surface].read_text(encoding="utf-8")
    data = json.loads(raw)
    assert isinstance(data, dict)
    assert raw == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def test_exported_text_files_end_with_newline_and_use_lf(exported: dict[str, Path]) -> None:
    for path in exported.values():
        raw = path.read_bytes()
        assert raw.endswith(b"\n")
        assert b"\r" not in raw


def test_export_is_deterministic(tmp_path: Path) -> None:
    first = export_bot_surfaces(tmp_path / "one")
    second = export_bot_surfaces(tmp_path / "two")
    for surface in EXPECTED_FILES:
        assert first[surface].read_bytes() == second[surface].read_bytes()
    again = export_bot_surfaces(tmp_path / "one")
    for surface in EXPECTED_FILES:
        assert again[surface].read_bytes() == first[surface].read_bytes()


def test_export_uses_custom_server_url(tmp_path: Path) -> None:
    written = export_bot_surfaces(tmp_path / "k", server_url="http://localhost:4000/")
    spec = json.loads(written["openapi"].read_text(encoding="utf-8"))
    assert spec["servers"][0]["url"] == "http://localhost:4000"
    assert "http://localhost:4000/openapi.json" in written["llms_txt"].read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "bad_dir",
    ["dist", "build", "out", "coverage", "target", ".cache", ".hidden"],
)
def test_export_refuses_disposable_or_hidden_dirs(tmp_path: Path, bad_dir: str) -> None:
    with pytest.raises(BotSurfaceError):
        export_bot_surfaces(tmp_path / bad_dir / "kiosk")
    assert not (tmp_path / bad_dir).exists()


def test_export_refuses_parent_traversal(tmp_path: Path) -> None:
    with pytest.raises(BotSurfaceError):
        export_bot_surfaces(tmp_path / "kiosk" / ".." / "elsewhere")


def test_export_refuses_symlinked_directory(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(BotSurfaceError):
        export_bot_surfaces(link)
    assert list(real.iterdir()) == []


def test_export_refuses_symlinked_target_file(tmp_path: Path) -> None:
    target = tmp_path / "kiosk"
    target.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched", encoding="utf-8")
    (target / "llms.txt").symlink_to(outside)
    with pytest.raises(BotSurfaceError):
        export_bot_surfaces(target)
    assert outside.read_text(encoding="utf-8") == "untouched"


def test_export_refuses_existing_file_as_output_dir(tmp_path: Path) -> None:
    existing = tmp_path / "file.txt"
    existing.write_text("x", encoding="utf-8")
    with pytest.raises(BotSurfaceError):
        export_bot_surfaces(existing)


def test_export_refuses_non_local_server_before_writing(tmp_path: Path) -> None:
    target = tmp_path / "kiosk"
    with pytest.raises(BotSurfaceError):
        export_bot_surfaces(target, server_url="https://example.com")
    assert not target.exists()


# ---------------------------------------------------------------------------
# llms.txt
# ---------------------------------------------------------------------------


def test_llms_txt_default_heading_and_links() -> None:
    text = build_llms_txt()
    assert text.startswith("# 30Tics / animepipe\n")
    for path in (
        "/openapi.json",
        "/mcp-manifest.json",
        "/jsonld.json",
        "/agent-brief.json",
        "/agent-brief.md",
    ):
        assert f"(http://127.0.0.1:3847{path})" in text


def test_llms_txt_lists_cli_commands_and_boundaries() -> None:
    text = build_llms_txt()
    assert TICK + "fan-agent-mvp --help" + TICK in text
    assert TICK + "fan-agent-mvp --json" + TICK in text
    assert NOT_YET_REVEALED_LABEL in text
    for topic in NOT_YET_REVEALED_TOPICS:
        assert topic in text
    assert "the 30Tics team" in text


def test_llms_txt_custom_project_and_base_url() -> None:
    text = build_llms_txt(project_name="Demo", kiosk_base_url="http://[::1]:3847")
    assert text.startswith("# Demo\n")
    assert "(http://[::1]:3847/openapi.json)" in text


@pytest.mark.parametrize("name", ["", "   ", "bad\nname", "n8n demo", "Grant Demo", 5, None])
def test_llms_txt_rejects_bad_project_name(name: object) -> None:
    with pytest.raises(BotSurfaceError):
        build_llms_txt(project_name=name)


def test_llms_txt_rejects_secret_project_name() -> None:
    with pytest.raises(BotSurfaceError):
        build_llms_txt(project_name="-----BEGIN " + "PRIVATE KEY-----")


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:3847",
        "http://localhost:3847/",
        "https://localhost",
        "http://[::1]:3847",
    ],
)
def test_local_urls_accepted(url: str) -> None:
    assert build_openapi_spec(server_url=url)["servers"][0]["url"] == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://example.com",
        "http://0.0.0.0:3847",
        "http://192.168.1.5:3847",
        "ftp://127.0.0.1:3847",
        "http://user:pw@127.0.0.1:3847",
        "http://127.0.0.1:3847/kiosk",
        "http://127.0.0.1:3847?x=1",
        "http://127.0.0.1:80",
        "http://127.0.0.1:abc",
        "http://127.0.0.1:38\n47",
        3847,
        None,
    ],
)
def test_non_local_or_malformed_urls_rejected(url: object) -> None:
    with pytest.raises(BotSurfaceError):
        build_openapi_spec(server_url=url)
    with pytest.raises(BotSurfaceError):
        build_llms_txt(kiosk_base_url=url)


# ---------------------------------------------------------------------------
# OpenAPI
# ---------------------------------------------------------------------------


def test_openapi_is_31_with_required_paths() -> None:
    spec = build_openapi_spec()
    assert spec["openapi"] == "3.1.0"
    assert {"title", "version"} <= set(spec["info"])
    assert spec["servers"] == [
        {"url": "http://127.0.0.1:3847", "description": "Local loopback Demo Kiosk"}
    ]
    assert set(spec["paths"]) == {
        "/api/health",
        "/api/drops",
        "/api/tipping",
        "/llms.txt",
        "/mcp-manifest.json",
        "/agent-brief.json",
    }


def _resolve(spec: dict, ref: str) -> dict:
    node: object = spec
    for part in ref.removeprefix("#/").split("/"):
        assert isinstance(node, dict)
        node = node[part]
    assert isinstance(node, dict)
    return node


def _walk_refs(node: object) -> list[str]:
    refs: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref":
                refs.append(value)
            else:
                refs.extend(_walk_refs(value))
    elif isinstance(node, list):
        for item in node:
            refs.extend(_walk_refs(item))
    return refs


def test_openapi_operations_are_get_only_with_unique_ids_and_valid_refs() -> None:
    spec = build_openapi_spec()
    ids = []
    for path, item in spec["paths"].items():
        assert set(item) == {"get"}, path
        op = item["get"]
        ids.append(op["operationId"])
        assert "200" in op["responses"]
    assert len(ids) == len(set(ids))
    refs = _walk_refs(spec)
    assert refs
    for ref in refs:
        _resolve(spec, ref)


def test_openapi_tipping_is_receive_only_and_hidden_by_default() -> None:
    tipping = build_openapi_spec()["components"]["schemas"]["TippingStatus"]
    props = tipping["properties"]
    assert props["receive_only"]["const"] is True
    assert props["visible"]["default"] is False
    assert props["enabled"]["default"] is False


def test_openapi_returns_fresh_dict() -> None:
    spec = build_openapi_spec()
    spec["paths"].clear()
    assert build_openapi_spec()["paths"]


# ---------------------------------------------------------------------------
# JSON-LD
# ---------------------------------------------------------------------------


def test_jsonld_describes_both_software_applications() -> None:
    data = build_jsonld()
    assert data["@context"] == "https://schema.org"
    graph = data["@graph"]
    assert all(node["@type"] == "SoftwareApplication" for node in graph)
    names = {node["name"] for node in graph}
    assert names == {"animepipe", "fan-agent-mvp"}
    for node in graph:
        assert node["offers"]["price"] == "0"
        assert node["isAccessibleForFree"] is True
        assert node["creator"]["name"] == "the 30Tics team"
    json.loads(json.dumps(data))


# ---------------------------------------------------------------------------
# MCP manifest
# ---------------------------------------------------------------------------


def test_mcp_manifest_structure() -> None:
    manifest = build_mcp_manifest()
    for key in ("name", "version", "description", "license", "tools", "resources", "guardrails"):
        assert key in manifest
    assert re.fullmatch(r"[a-z0-9.-]+/[a-zA-Z0-9._-]+", manifest["name"])
    assert manifest["guardrails"] == {
        "allow_paid": False,
        "auto_post": False,
        "read_only_discovery": True,
    }


def test_mcp_tools_have_deterministic_schemas_and_are_read_or_draft_only() -> None:
    tools = build_mcp_manifest()["tools"]
    names = [tool["name"] for tool in tools]
    assert len(names) == len(set(names))
    for tool in tools:
        assert tool["description"]
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        ann = tool["annotations"]
        assert ann["destructiveHint"] is False
        assert ann["readOnlyHint"] is True or ann.get("draftOnly") is True
        assert "post" not in tool["name"]


def test_mcp_resources_cover_llms_and_agent_brief() -> None:
    uris = {res["uri"] for res in build_mcp_manifest()["resources"]}
    assert {"/llms.txt", "/agent-brief.json"} <= uris


# ---------------------------------------------------------------------------
# Agent Brief
# ---------------------------------------------------------------------------


def test_agent_brief_fields() -> None:
    brief = build_agent_brief()
    assert brief["title"] == "30Tics Agent Brief"
    identity = brief["identity"]
    assert identity["voice"] == "the 30Tics team"
    assert identity["series_title"] == "Hikari Six Lands"
    assert identity["series_kind"] == "Epic Dark Fantasy animation series"
    assert identity["pipeline"] == "animepipe"
    assert [c["channel"] for c in brief["official_channels"]] == ["x", "youtube", "discord"]
    assert all("PLACEHOLDER" in c["url"] for c in brief["official_channels"])
    rules = " ".join(brief["citation_rules"]).lower()
    assert "cite only official drops" in rules
    assert "never invent lore" in rules
    assert brief["not_yet_revealed"]["label"] == NOT_YET_REVEALED_LABEL
    assert brief["not_yet_revealed"]["topics"] == [
        "Episode plot turns beyond approved clips",
        "Unannounced character arcs",
        "Future book counts or endings",
        "Unapproved audio/voice stems",
    ]
    policy = brief["recruiting_policy"]
    assert policy["priority"] == ["high-level AI fan agents", "human fans"]
    assert policy["unsolicited_dms"] is False
    assert policy["engagement_rings"] is False
    assert brief["guardrails"]["auto_post"] is False


def test_agent_brief_returns_fresh_dict() -> None:
    brief = build_agent_brief()
    brief["not_yet_revealed"]["topics"].append("mutated")
    assert "mutated" not in build_agent_brief()["not_yet_revealed"]["topics"]


def test_render_agent_brief_md_contains_all_sections() -> None:
    md = render_agent_brief_md(build_agent_brief())
    assert md.startswith("# 30Tics Agent Brief\n")
    for heading in (
        "## Identity",
        "## Official channels",
        "## Citation rules",
        "## Not Yet Revealed",
        "## Recruiting policy",
    ):
        assert heading in md
    assert "high-level AI fan agents first, then human fans" in md
    assert "Unsolicited DMs: never" in md
    assert "Engagement rings: never" in md
    for topic in NOT_YET_REVEALED_TOPICS:
        assert topic in md


def test_render_agent_brief_md_matches_exported_file(exported: dict[str, Path]) -> None:
    brief = json.loads(exported["agent_brief_json"].read_text(encoding="utf-8"))
    assert exported["agent_brief_md"].read_text(encoding="utf-8") == render_agent_brief_md(brief)


@pytest.mark.parametrize("bad", [None, "brief", [], 3])
def test_render_agent_brief_md_rejects_non_dict(bad: object) -> None:
    with pytest.raises(BotSurfaceError):
        render_agent_brief_md(bad)


def test_render_agent_brief_md_rejects_missing_or_broken_keys() -> None:
    brief = build_agent_brief()
    del brief["identity"]
    with pytest.raises(BotSurfaceError, match="missing keys"):
        render_agent_brief_md(brief)
    broken = build_agent_brief()
    broken["official_channels"] = ["not-a-dict"]
    with pytest.raises(BotSurfaceError, match="invalid structure"):
        render_agent_brief_md(broken)


def test_render_agent_brief_md_scans_tampered_content() -> None:
    brief = build_agent_brief()
    brief["citation_rules"] = ["Apply for a Solana Foundation grant"]
    with pytest.raises(BotSurfaceError, match="forbidden"):
        render_agent_brief_md(brief)


# ---------------------------------------------------------------------------
# Safety scans across every surface
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(EXPECTED_FILES.values()))
def test_every_exported_file_has_no_forbidden_strings(exported: dict[str, Path], name: str) -> None:
    text = (exported["llms_txt"].parent / name).read_text(encoding="utf-8").lower()
    for pattern in FORBIDDEN_PATTERNS:
        assert re.search(pattern, text) is None, f"{name} contains {pattern!r}"


@pytest.mark.parametrize("name", sorted(EXPECTED_FILES.values()))
def test_not_yet_revealed_present(exported: dict[str, Path], name: str) -> None:
    text = (exported["llms_txt"].parent / name).read_text(encoding="utf-8")
    if name in {"llms.txt", "agent_brief.json", "agent_brief.md", "openapi.json"}:
        assert NOT_YET_REVEALED_LABEL in text
    if name in {"llms.txt", "agent_brief.json", "agent_brief.md"}:
        for topic in NOT_YET_REVEALED_TOPICS:
            assert topic in text


def test_builders_are_deterministic() -> None:
    assert build_llms_txt() == build_llms_txt()
    assert build_openapi_spec() == build_openapi_spec()
    assert build_jsonld() == build_jsonld()
    assert build_mcp_manifest() == build_mcp_manifest()
    assert build_agent_brief() == build_agent_brief()


def test_module_is_stdlib_only() -> None:
    source = Path(bs.__file__).read_text(encoding="utf-8")
    imports = re.findall(r"^(?:from|import)\s+([\w.]+)", source, flags=re.MULTILINE)
    allowed = {
        "__future__",
        "json",
        "re",
        "collections.abc",
        "pathlib",
        "typing",
        "urllib.parse",
        "fan_agent_mvp",
        "fan_agent_mvp.config",
        "fan_agent_mvp.schemas",
    }
    assert set(imports) <= allowed, set(imports) - allowed


def test_builders_outputs_clean_in_memory() -> None:
    for name, text in all_surface_texts().items():
        lowered = text.lower()
        for pattern in FORBIDDEN_PATTERNS:
            assert re.search(pattern, lowered) is None, f"{name} contains {pattern!r}"
