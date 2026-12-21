"""Tests for the live MCP server (Slice A3)."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from PIL import Image
from test_catalog_api import _approve_four_gate, _write_cleared_drop

from fan_agent_mvp.bot_surfaces import build_agent_brief, build_llms_txt, build_mcp_manifest
from fan_agent_mvp.config import FanAgentConfig
from fan_agent_mvp.mcp_server import FanAgentMcpServer, McpServerError
from fan_agent_mvp.process_once import run_process_once

ROOT = Path(__file__).resolve().parents[1]


def _req(method: str, params: dict[str, Any] | None = None, msg_id: Any = 1) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _call(
    server: FanAgentMcpServer, name: str, args: dict[str, Any] | None = None
) -> dict[str, Any]:
    params: dict[str, Any] = {"name": name}
    if args is not None:
        params["arguments"] = args
    response = server.handle_jsonrpc_message(_req("tools/call", params))
    assert response is not None
    return response


def _payload(response: dict[str, Any]) -> dict[str, Any]:
    result = response["result"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return dict(result["structuredContent"])


def _refresh_digest(drop_dir: Path) -> None:
    meta = drop_dir / "drop.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    data["assets"][0]["sha256"] = hashlib.sha256(
        (drop_dir / "keyframe.png").read_bytes()
    ).hexdigest()
    meta.write_text(json.dumps(data), encoding="utf-8")


APPROVED = "drop-a"
APPROVED_B = "drop-b"


def _build_workspace(tmp_path: Path, approved: tuple[str, ...]) -> FanAgentConfig:
    """Run the real pipeline for each drop, then LEO-approve only ``approved``."""
    cfg = FanAgentConfig(workspace_root=tmp_path / "ws")
    assert cfg.inbox_dir is not None
    cfg.inbox_dir.mkdir(parents=True, exist_ok=True)
    for index, drop_id in enumerate((APPROVED, APPROVED_B)):
        _write_cleared_drop(cfg.inbox_dir, drop_id)
        still = cfg.inbox_dir / drop_id / "keyframe.png"
        Image.new("RGB", (320, 180), (40 + index * 60, 90, 150)).save(still)
        _refresh_digest(cfg.inbox_dir / drop_id)
        run_process_once(cfg, export_surfaces=False)
    for drop_id in approved:
        _approve_four_gate(cfg.workspace_root, drop_id)
    return cfg


@pytest.fixture
def config(tmp_path: Path) -> FanAgentConfig:
    return _build_workspace(tmp_path, (APPROVED, APPROVED_B))


@pytest.fixture
def server(config: FanAgentConfig) -> FanAgentMcpServer:
    return FanAgentMcpServer(config)


def test_error_type_is_value_error() -> None:
    assert issubclass(McpServerError, ValueError)


def test_constructor_rejects_bad_inputs() -> None:
    with pytest.raises(McpServerError):
        FanAgentMcpServer(demo_mode=cast(Any, 1))
    with pytest.raises(McpServerError):
        FanAgentMcpServer(catalog_provider=cast(Any, 3))
    with pytest.raises(McpServerError):
        FanAgentMcpServer(config=cast(Any, "x"))


def test_initialize_ping_and_notification(server: FanAgentMcpServer) -> None:
    init = server.handle_jsonrpc_message(_req("initialize", {"protocolVersion": "2025-06-18"}))
    assert init is not None
    assert init["jsonrpc"] == "2.0" and init["id"] == 1
    assert init["result"]["serverInfo"]["name"] == build_mcp_manifest()["name"]
    assert "tools" in init["result"]["capabilities"]
    assert "resources" in init["result"]["capabilities"]
    assert (
        server.handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
        is None
    )
    assert server.initialized is True
    assert (
        server.handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/other"}) is None
    )
    ping = server.handle_jsonrpc_message(_req("ping", msg_id="p"))
    assert ping == {"jsonrpc": "2.0", "id": "p", "result": {}}


def test_tools_list_matches_manifest_exactly(server: FanAgentMcpServer) -> None:
    response = server.handle_jsonrpc_message(_req("tools/list"))
    assert response is not None
    assert response["result"]["tools"] == build_mcp_manifest()["tools"]
    names = [t["name"] for t in response["result"]["tools"]]
    assert names == ["kiosk_health", "list_approved_drops", "get_agent_brief", "prepare_draft_pack"]


def test_resources_list_matches_manifest_exactly(server: FanAgentMcpServer) -> None:
    response = server.handle_jsonrpc_message(_req("resources/list"))
    assert response is not None
    assert response["result"]["resources"] == build_mcp_manifest()["resources"]


@pytest.mark.parametrize(
    ("uri", "mime"),
    [
        ("/llms.txt", "text/plain"),
        ("fan-agent://llms.txt", "text/plain"),
        ("/agent-brief.json", "application/json"),
        ("fan-agent://agent-brief.json", "application/json"),
    ],
)
def test_resources_read(server: FanAgentMcpServer, uri: str, mime: str) -> None:
    response = server.handle_jsonrpc_message(_req("resources/read", {"uri": uri}))
    assert response is not None
    content = response["result"]["contents"][0]
    assert content["uri"] == uri and content["mimeType"] == mime
    if uri.endswith("llms.txt"):
        assert content["text"] == build_llms_txt()
    else:
        assert json.loads(content["text"]) == build_agent_brief()


def test_unknown_resource_and_bad_uri(server: FanAgentMcpServer) -> None:
    for params in ({"uri": "/nope"}, {"uri": "../../etc/passwd"}, {"uri": 5}, {}):
        response = server.handle_jsonrpc_message(_req("resources/read", params))
        assert response is not None
        assert response["error"]["code"] == -32602


def test_protocol_errors(server: FanAgentMcpServer) -> None:
    unknown = server.handle_jsonrpc_message(_req("tools/nope"))
    assert unknown is not None and unknown["error"]["code"] == -32601
    bad_version = server.handle_jsonrpc_message({"jsonrpc": "1.0", "id": 2, "method": "ping"})
    assert bad_version is not None and bad_version["error"]["code"] == -32600
    no_method = server.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 3})
    assert no_method is not None and no_method["error"]["code"] == -32600
    bad_id = server.handle_jsonrpc_message({"jsonrpc": "2.0", "id": [1], "method": "ping"})
    assert bad_id is not None and bad_id["error"]["code"] == -32600
    not_object = server.handle_jsonrpc_message([1, 2])
    assert not_object is not None and not_object["error"]["code"] == -32600
    list_params = server.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 4, "method": "ping", "params": []}
    )
    assert list_params is not None and list_params["error"]["code"] == -32602


def test_unknown_tool_and_bad_call_params(server: FanAgentMcpServer) -> None:
    for params in (
        {"name": "delete_everything"},
        {"name": 7},
        {},
        {"name": "list_drops", "arguments": 1},
    ):
        response = server.handle_jsonrpc_message(_req("tools/call", params))
        assert response is not None
        assert response["error"]["code"] == -32602
        assert "Traceback" not in json.dumps(response)


def test_health_and_agent_brief(server: FanAgentMcpServer) -> None:
    health = _payload(_call(server, "kiosk_health"))
    assert health["status"] == "ok"
    assert health["allow_paid"] is False and health["auto_post"] is False
    brief = _payload(_call(server, "get_agent_brief"))
    assert brief["agent_brief"] == build_agent_brief()
    extra = _call(server, "kiosk_health", {"x": 1})
    assert extra["result"]["isError"] is True


def test_list_drops_local(server: FanAgentMcpServer, config: FanAgentConfig) -> None:
    payload = _payload(_call(server, "list_approved_drops"))
    assert payload["count"] == 2
    assert [d["drop_id"] for d in payload["drops"]] == ["drop-a", "drop-b"]
    assert payload["drops"][0]["sha256"]
    assert payload["drops"][0]["cleared"] is True
    alias = _payload(_call(server, "list_drops"))
    assert alias["drops"] == payload["drops"]
    assert config.workspace_root is not None
    assert str(config.workspace_root) not in json.dumps(payload)


def test_list_drops_without_config_is_empty() -> None:
    payload = _payload(_call(FanAgentMcpServer(), "list_approved_drops"))
    assert payload == {
        "drops": [],
        "count": 0,
        "source": "local_drafts",
        "allow_paid": False,
        "auto_post": False,
    }


def test_list_drops_demo_mode(config: FanAgentConfig) -> None:
    server = FanAgentMcpServer(config, demo_mode=True)
    payload = _payload(_call(server, "list_approved_drops"))
    assert payload["source"] == "Example Studio"
    assert payload["count"] == 3
    assert "30Tics" not in json.dumps(payload["drops"])
    # Wave B carry-forward: every demo drop returned by list_approved_drops
    # must be accepted by prepare_draft_pack.
    first_id = payload["drops"][0]["drop_id"]
    draft_resp = _call(server, "prepare_draft_pack", {"drop_id": first_id, "channel": "x"})
    assert draft_resp["result"]["isError"] is False
    draft_payload = _payload(draft_resp)
    assert draft_payload["draft"]["drop_id"] == first_id
    assert draft_payload["posted"] is False


def test_list_drops_catalog_provider_decouples_catalog() -> None:
    server = FanAgentMcpServer(
        catalog_provider=lambda: {
            "drops": [
                {"drop_id": "c1", "cleared": True, "status": "cleared"},
                {"drop_id": "c-pending", "cleared": False, "status": "pending"},
                {"drop_id": "c-unmarked"},
                {"drop_id": "../escape", "cleared": True, "status": "cleared"},
            ]
        }
    )
    payload = _payload(_call(server, "list_approved_drops"))
    assert payload["drops"] == [{"drop_id": "c1", "cleared": True, "status": "cleared"}]
    assert payload["source"] == "catalog_provider"
    # Unapproved provider rows are also refused by prepare_draft_pack.
    rejected = _call(server, "prepare_draft_pack", {"drop_id": "c-pending", "channel": "x"})
    assert rejected["error"]["code"] == -32602
    rejected_unmarked = _call(
        server, "prepare_draft_pack", {"drop_id": "c-unmarked", "channel": "x"}
    )
    assert rejected_unmarked["error"]["code"] == -32602
    listed = _payload(
        _call(
            FanAgentMcpServer(
                catalog_provider=lambda: [{"drop_id": "c2", "status": "approved"}]
            ),
            "list_drops",
        )
    )
    assert listed["count"] == 1
    bad = _call(FanAgentMcpServer(catalog_provider=lambda: 42), "list_approved_drops")
    assert bad["result"]["isError"] is True


def test_list_drops_skips_symlinks(config: FanAgentConfig, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.txt").write_text("x", encoding="utf-8")
    assert config.drafts_dir is not None
    (config.drafts_dir / "linked").symlink_to(outside, target_is_directory=True)
    (config.drafts_dir / "drop-a" / "link.json").symlink_to(outside / "leak.txt")
    response = _call(FanAgentMcpServer(config), "list_approved_drops")
    if "result" in response and response["result"]["isError"] is False:
        payload = _payload(response)
        text = json.dumps(payload)
        assert "linked" not in text and "link.json" not in text
    else:
        # Fail closed: a symlinked drafts entry is refused, never followed.
        assert "leak" not in json.dumps(response)
        assert str(outside) not in json.dumps(response)


def test_prepare_draft_pack_is_draft_only(
    server: FanAgentMcpServer, config: FanAgentConfig
) -> None:
    before = sorted(p.as_posix() for p in config.workspace_root.rglob("*"))
    response = _call(server, "prepare_draft_pack", {"drop_id": "drop-a", "channel": "x"})
    payload = _payload(response)
    assert response["result"]["isError"] is False
    assert payload["auto_post"] is False and payload["allow_paid"] is False
    assert payload["draft"]["auto_post"] is False
    assert payload["draft"]["author_voice"] == "the 30Tics team"
    assert payload["stored"] is False and payload["posted"] is False
    assert sorted(p.as_posix() for p in config.workspace_root.rglob("*")) == before
    again = _payload(_call(server, "prepare_draft_pack", {"drop_id": "drop-a", "channel": "x"}))
    assert again == payload


def test_prepare_draft_pack_rejects_unsafe_inputs(server: FanAgentMcpServer) -> None:
    missing = _call(server, "prepare_draft_pack", {"drop_id": "drop-a"})
    assert missing["error"]["code"] == -32602
    for args in (
        {"drop_id": "../escape", "channel": "x"},
        {"drop_id": "drop-a", "channel": "tiktok"},
        {"drop_id": 5, "channel": "x"},
        {"drop_id": "grant-drop", "channel": "x"},
        {"drop_id": "partner", "channel": "x"},
        {"drop_id": "seed phrase words", "channel": "x"},
        {"drop_id": "drop-a", "channel": "x", "title": "extra"},
    ):
        response = _call(server, "prepare_draft_pack", args)
        assert "result" in response, response
        assert response["result"]["isError"] is True, args
        payload = _payload(response)
        assert payload["auto_post"] is False and payload["allow_paid"] is False


def test_verify_provenance_uses_structured_approved_catalog(
    server: FanAgentMcpServer, config: FanAgentConfig
) -> None:
    root = config.workspace_root
    record = json.loads((root / "clearance" / f"{APPROVED}.json").read_text(encoding="utf-8"))
    digest = record["assets"][0]["sha256"]
    hit = _payload(_call(server, "verify_provenance", {"sha256": digest.upper()}))
    assert hit["verified"] is True
    assert hit["verification_status"] == "verified"
    assert hit["matches"][0]["drop_id"] == APPROVED
    miss = server.verify_provenance("0" * 64)
    assert miss["verified"] is False and miss["matches"] == []
    assert miss["allow_paid"] is False and miss["auto_post"] is False


@pytest.mark.parametrize("bad", ["abc", "g" * 64, "0" * 63, 12, None, "../" + "0" * 61])
def test_verify_provenance_rejects_bad_digest(server: FanAgentMcpServer, bad: Any) -> None:
    with pytest.raises(McpServerError):
        server.verify_provenance(bad)
    response = _call(server, "verify_provenance", {"sha256": bad})
    if "result" in response:
        assert response["result"]["isError"] is True
    else:
        assert response["error"]["code"] == -32602


def test_verify_provenance_never_follows_symlinked_sums(
    server: FanAgentMcpServer, config: FanAgentConfig, tmp_path: Path
) -> None:
    outside = tmp_path / "secret_sums"
    outside.write_text(f"{'a' * 64}  x\n", encoding="utf-8")
    (config.workspace_root / "SHA256SUMS").symlink_to(outside)
    # Structured lookup ignores loose checksum files entirely.
    assert server.verify_provenance("a" * 64)["verified"] is False


def test_verify_provenance_demo_mode_ignores_local(config: FanAgentConfig) -> None:
    (config.workspace_root / "SHA256SUMS").write_text(f"{'b' * 64}  x\n", encoding="utf-8")
    assert (
        FanAgentMcpServer(config, demo_mode=True).verify_provenance("b" * 64)["verified"] is False
    )


def test_stdio_loop_is_deterministic(server: FanAgentMcpServer) -> None:
    lines = [
        json.dumps(_req("initialize", msg_id=1)),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        "",
        "{not json",
        json.dumps(_req("tools/list", msg_id=2)),
        json.dumps(
            _req(
                "tools/call",
                {
                    "name": "prepare_draft_pack",
                    "arguments": {"drop_id": "drop-a", "channel": "discord"},
                },
                3,
            )
        ),
        json.dumps([1]),
    ]
    outputs = []
    for _ in range(2):
        out = io.StringIO()
        server.serve_stdio(io.StringIO("\n".join(lines) + "\n"), out)
        outputs.append(out.getvalue())
    assert outputs[0] == outputs[1]
    responses = [json.loads(line) for line in outputs[0].splitlines()]
    assert len(responses) == 5
    assert responses[1]["error"]["code"] == -32700
    assert responses[2]["result"]["tools"] == build_mcp_manifest()["tools"]
    assert responses[3]["result"]["structuredContent"]["auto_post"] is False
    assert responses[4]["error"]["code"] == -32600


def test_module_is_stdlib_only_and_has_no_network_or_lore() -> None:
    source = (ROOT / "fan_agent_mvp" / "mcp_server.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    third_party = {
        name for name in imported if name not in sys.stdlib_module_names and name != "fan_agent_mvp"
    }
    assert third_party == set()
    assert not imported & {"socket", "urllib", "http", "subprocess", "requests"}
    assert "from fan_agent_mvp.catalog_api import" in source
    lowered = source.lower()
    for banned in ("anim" + "pipe", "/work" + "space", "/ho" + "me/"):
        assert banned not in lowered


# ---------------------------------------------------------------------------
# Wave A samwise review regressions
# ---------------------------------------------------------------------------

UNCLEARED = "drop-uncleared-99"


def _add_uncleared(config: FanAgentConfig) -> None:
    assert config.drafts_dir is not None
    folder = config.drafts_dir / UNCLEARED
    folder.mkdir()
    (folder / "x_draft.json").write_text("{}", encoding="utf-8")


def _set_gate4_pending(config: FanAgentConfig, drop_id: str) -> None:
    path = config.workspace_root / "clearance" / f"{drop_id}_four_gate.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["gate4_owner"] = "pending"
    data["overall"] = "pending"
    data["ready_for_leo_publish"] = False
    path.write_text(json.dumps(data), encoding="utf-8")


def _listed(server: FanAgentMcpServer, tool: str) -> list[str]:
    payload = _payload(_call(server, tool))
    return [d["drop_id"] for d in payload["drops"]]


@pytest.mark.parametrize("tool", ["list_approved_drops", "list_drops"])
def test_regression_uncleared_folder_excluded_from_listing(
    config: FanAgentConfig, tool: str
) -> None:
    _add_uncleared(config)
    listed = _listed(FanAgentMcpServer(config), tool)
    assert UNCLEARED not in listed
    assert listed == [APPROVED, APPROVED_B]


@pytest.mark.parametrize("tool", ["list_approved_drops", "list_drops"])
def test_regression_pending_gate4_folder_excluded_from_listing(
    config: FanAgentConfig, tool: str
) -> None:
    _set_gate4_pending(config, APPROVED_B)
    assert _listed(FanAgentMcpServer(config), tool) == [APPROVED]


@pytest.mark.parametrize("tool", ["list_approved_drops", "list_drops"])
def test_regression_missing_four_gate_folder_excluded_from_listing(
    config: FanAgentConfig, tool: str
) -> None:
    (config.workspace_root / "clearance" / f"{APPROVED_B}_four_gate.json").unlink()
    assert _listed(FanAgentMcpServer(config), tool) == [APPROVED]


def test_regression_symlinked_drafts_dir_is_refused(
    config: FanAgentConfig, tmp_path: Path
) -> None:
    assert config.drafts_dir is not None
    real = tmp_path / "drafts-real"
    config.drafts_dir.rename(real)
    config.drafts_dir.symlink_to(real, target_is_directory=True)
    response = _call(FanAgentMcpServer(config), "list_approved_drops")
    assert response["result"]["isError"] is True


def _asset_digest(config: FanAgentConfig, drop_id: str) -> str:
    record = json.loads(
        (config.workspace_root / "clearance" / f"{drop_id}.json").read_text(encoding="utf-8")
    )
    return str(record["assets"][0]["sha256"])


def test_regression_verify_provenance_ignores_digest_in_comment_field(
    server: FanAgentMcpServer, config: FanAgentConfig
) -> None:
    planted = hashlib.sha256(b"planted-in-comment").hexdigest()
    (config.workspace_root / "notes_manifest.json").write_text(
        json.dumps({"comment": f"see {planted} maybe"}), encoding="utf-8"
    )
    (config.workspace_root / "drafts" / APPROVED / "extra_manifest.json").write_text(
        json.dumps({"comment": planted}), encoding="utf-8"
    )
    result = server.verify_provenance(planted)
    assert result["verified"] is False
    assert result["matches"] == []
    assert _payload(_call(server, "verify_provenance", {"sha256": planted}))["verified"] is False


def test_regression_verify_provenance_detects_mutated_asset_bytes(
    server: FanAgentMcpServer, config: FanAgentConfig
) -> None:
    digest = _asset_digest(config, APPROVED)
    assert server.verify_provenance(digest)["verified"] is True
    copies = [
        p for p in config.workspace_root.rglob("keyframe.png")
        if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest
    ]
    assert copies
    Image.new("RGB", (320, 180), (250, 5, 5)).save(copies[0])
    result = server.verify_provenance(digest)
    assert result["verified"] is False
    assert result["verification_status"] == "hash_mismatch"


def test_regression_verify_provenance_excludes_unapproved_drop(
    server: FanAgentMcpServer, config: FanAgentConfig
) -> None:
    digest = _asset_digest(config, APPROVED_B)
    assert server.verify_provenance(digest)["verified"] is True
    _set_gate4_pending(config, APPROVED_B)
    assert server.verify_provenance(digest)["verified"] is False


def _draft_outcome(server: FanAgentMcpServer, drop_id: str) -> tuple[bool, dict[str, Any]]:
    response = _call(server, "prepare_draft_pack", {"drop_id": drop_id, "channel": "x"})
    if "error" in response:
        return response["error"]["code"] == -32602, response
    return response["result"]["isError"] is True, response


def test_regression_prepare_draft_pack_succeeds_for_approved_drop(
    server: FanAgentMcpServer,
) -> None:
    response = _call(server, "prepare_draft_pack", {"drop_id": APPROVED, "channel": "x"})
    assert response["result"]["isError"] is False
    assert _payload(response)["draft"]["drop_id"] == APPROVED


@pytest.mark.parametrize("drop_id", ["never-existed", UNCLEARED, APPROVED_B])
def test_regression_prepare_draft_pack_rejects_unapproved_drop(
    config: FanAgentConfig, drop_id: str
) -> None:
    _add_uncleared(config)
    _set_gate4_pending(config, APPROVED_B)
    rejected, response = _draft_outcome(FanAgentMcpServer(config), drop_id)
    assert rejected, response
    assert "Traceback" not in json.dumps(response)


def test_regression_prepare_draft_pack_rejects_without_config() -> None:
    rejected, response = _draft_outcome(FanAgentMcpServer(), "never-existed")
    assert rejected, response


def _health_line(msg_id: int = 2) -> bytes:
    return json.dumps(
        _req("tools/call", {"name": "kiosk_health"}, msg_id)
    ).encode("utf-8") + b"\n"


def test_regression_stdio_non_utf8_line_returns_parse_error_and_continues(
    server: FanAgentMcpServer,
) -> None:
    out = io.BytesIO()
    server.serve_stdio(io.BytesIO(b"\xff\xfe\n" + _health_line()), out)
    responses = [json.loads(line) for line in out.getvalue().decode("utf-8").splitlines()]
    assert len(responses) == 2
    assert responses[0]["error"]["code"] == -32700
    assert responses[0]["id"] is None
    assert responses[1]["id"] == 2
    assert responses[1]["result"]["structuredContent"]["status"] == "ok"


def test_regression_stdio_non_utf8_text_stream_with_surrogates(
    server: FanAgentMcpServer,
) -> None:
    text = io.TextIOWrapper(
        io.BytesIO(b"\xff\xfe\n" + _health_line()), encoding="utf-8", errors="surrogateescape"
    )
    out = io.StringIO()
    server.serve_stdio(text, out)
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    assert responses[0]["error"]["code"] == -32700
    assert responses[1]["result"]["structuredContent"]["status"] == "ok"


class _CountingReader(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.sizes: list[int | None] = []

    def readline(self, size: int | None = -1) -> bytes:
        self.sizes.append(size)
        return super().readline(-1 if size is None else size)


def test_regression_stdio_oversized_line_is_bounded_and_loop_continues(
    server: FanAgentMcpServer,
) -> None:
    big = b"{" + b"a" * 2_500_000 + b"}\n"
    reader = _CountingReader(big + _health_line())
    out = io.BytesIO()
    server.serve_stdio(reader, out)
    assert reader.sizes and all(
        isinstance(size, int) and 0 < size <= 1_000_001 for size in reader.sizes
    )
    responses = [json.loads(line) for line in out.getvalue().decode("utf-8").splitlines()]
    assert len(responses) == 2
    assert responses[0]["error"]["code"] == -32600
    assert responses[1]["result"]["structuredContent"]["status"] == "ok"


def test_regression_stdio_line_at_limit_boundary(server: FanAgentMcpServer) -> None:
    base = json.dumps(_req("ping", msg_id=7)).encode("utf-8")
    exact = base + b" " * (1_000_000 - len(base)) + b"\n"
    out = io.BytesIO()
    server.serve_stdio(io.BytesIO(exact), out)
    assert json.loads(out.getvalue())["id"] == 7


def test_serve_stdio_recovers_from_strict_text_io_wrapper_non_utf8() -> None:
    raw = io.BytesIO(
        b"\xff\xfe bad line\n"
        + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode("utf-8")
        + b"\n"
    )
    stdin = io.TextIOWrapper(raw, encoding="utf-8", errors="strict")
    stdout = io.StringIO()
    FanAgentMcpServer(demo_mode=True).serve_stdio(stdin, stdout)
    lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["error"]["code"] == -32700
    assert lines[1]["id"] == 7
    assert "result" in lines[1]


@pytest.mark.parametrize("bad_id", [float("nan"), float("inf"), float("-inf"), True, False])
def test_regression_non_finite_and_bool_jsonrpc_ids_rejected(
    server: FanAgentMcpServer, bad_id: Any
) -> None:
    resp = server.handle_jsonrpc_message({"jsonrpc": "2.0", "id": bad_id, "method": "ping"})
    assert resp is not None
    assert resp["error"]["code"] == -32600
    assert resp["id"] is None
    # Must serialize cleanly with allow_nan=False
    serialized = json.dumps(resp, allow_nan=False)
    assert "NaN" not in serialized and "Infinity" not in serialized
