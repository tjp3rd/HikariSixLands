"""Tests for the fan_agent_mvp CLI (Slice 17)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from fan_agent_mvp import __version__
from fan_agent_mvp.cli import COMMANDS, main

ROOT = Path(__file__).resolve().parents[1]
BOT_FILES = {
    "llms.txt",
    "openapi.json",
    "jsonld.json",
    "mcp-manifest.json",
    "agent_brief.json",
    "agent_brief.md",
}
HUMAN_FILES = {"QUICKSTART.md", "HOWTO_60S_SCRIPT.md", "howto_60s.srt"}
ALL_SURFACES = BOT_FILES | HUMAN_FILES


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_json(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any], str]:
    code, out, err = run(capsys, *argv)
    return code, json.loads(out), err


def assert_no_traceback(out: str, err: str) -> None:
    assert "Traceback" not in out
    assert "Traceback" not in err


def write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def candidate(handle: str = "agent_a", **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "handle": handle,
        "venue": "github",
        "is_ai_agent": True,
        "active_days": 60,
        "has_verifiable_artifact": True,
        "artifact_url": "https://example.org/agent_a",
    }
    base.update(kw)
    return base


# ---------------------------------------------------------------------------
# Top level
# ---------------------------------------------------------------------------


def test_help_lists_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "--help")
    assert code == 0
    for command in COMMANDS:
        assert command in out
    assert "--json" in out
    assert "--version" in out


def test_no_args_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys)
    assert code == 0
    assert "usage: fan-agent-mvp" in out


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "--version")
    assert code == 0
    assert out.strip() == f"fan-agent-mvp {__version__}"


def test_top_level_json_lists_commands(capsys: pytest.CaptureFixture[str]) -> None:
    code, data, _ = run_json(capsys, "--json")
    assert code == 0
    assert data["ok"] is True
    assert data["commands"] == list(COMMANDS)
    assert len(COMMANDS) == 8
    assert "build-site" in COMMANDS


def test_unknown_command_is_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "frobnicate")
    assert code == 2
    assert "invalid choice" in err
    assert_no_traceback(out, err)


def test_unknown_command_json_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, data, err = run_json(capsys, "frobnicate", "--json")
    assert code == 2
    assert data["ok"] is False
    assert data["exit_code"] == 2
    assert err == ""


def test_subcommand_help(capsys: pytest.CaptureFixture[str]) -> None:
    for command in COMMANDS:
        code, out, _ = run(capsys, command, "--help")
        assert code == 0
        assert "--json" in out


def test_main_uses_sys_argv(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["fan-agent-mvp", "--version"])
    assert main() == 0
    assert __version__ in capsys.readouterr().out


def test_module_entrypoint_subprocess() -> None:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)}
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "fan_agent_mvp", "--version"],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == f"fan-agent-mvp {__version__}"


def test_pyproject_console_script_points_to_main() -> None:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'fan-agent-mvp = "fan_agent_mvp.cli:main"' in text


# ---------------------------------------------------------------------------
# process-once
# ---------------------------------------------------------------------------


def test_process_once_empty_workspace_exports_surfaces(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "fan-agent-data"
    code, data, err = run_json(capsys, "process-once", "--workspace", str(ws), "--json")
    assert code == 0, err
    assert data["ok"] is True
    assert data["command"] == "process-once"
    assert data["ingested_count"] == 0
    assert set(data["surfaces_exported"]) == ALL_SURFACES
    assert {p.name for p in (ws / "kiosk").iterdir()} >= ALL_SURFACES


def test_process_once_json_before_subcommand(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, data, _ = run_json(capsys, "--json", "process-once", "--workspace", str(tmp_path / "w"))
    assert code == 0
    assert data["command"] == "process-once"


def test_process_once_human_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "process-once", "--workspace", str(tmp_path / "w"))
    assert code == 0
    assert out.startswith("process-once: workspace")
    assert "draft-only" in out


def test_process_once_default_workspace_is_fan_agent_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, data, _ = run_json(capsys, "process-once", "--json")
    assert code == 0
    assert Path(data["workspace_root"]) == (tmp_path / "fan-agent-data").resolve()


def test_process_once_no_export_surfaces(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    code, data, _ = run_json(
        capsys, "process-once", "--workspace", str(ws), "--no-export-surfaces", "--json"
    )
    assert code == 0
    assert data["surfaces_exported"] == {}
    assert not (ws / "kiosk" / "llms.txt").exists()


def test_process_once_inbox_override(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws = tmp_path / "w"
    inbox = tmp_path / "custom-inbox"
    inbox.mkdir()
    code, data, err = run_json(
        capsys, "process-once", "--workspace", str(ws), "--inbox", str(inbox), "--json"
    )
    assert code == 0, err
    assert data["ok"] is True


@pytest.mark.parametrize("bad", ["../escape", "some/../escape", "build/x", ".cache/x", ""])
def test_process_once_rejects_invalid_workspace(
    bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, "process-once", "--workspace", bad)
    assert code != 0
    assert "error" in err
    assert_no_traceback(out, err)


def test_process_once_workspace_is_file_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "afile"
    target.write_text("x", encoding="utf-8")
    code, data, err = run_json(capsys, "process-once", "--workspace", str(target), "--json")
    assert code == 1
    assert data["ok"] is False
    assert "not a directory" in data["error"]
    assert err == ""


def test_process_once_symlink_workspace_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    code, out, err = run(capsys, "process-once", "--workspace", str(link))
    assert code == 1
    assert "symlink" in err
    assert_no_traceback(out, err)


def test_process_once_reads_workspace_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    write_json(ws / "config.json", {"workspace_root": str(ws), "kiosk_port": 3900})
    code, _, err = run_json(
        capsys, "kiosk-serve", "--workspace", str(ws), "--export-only", "--json"
    )
    assert code == 0, err
    _, data, _ = run_json(capsys, "kiosk-serve", "--workspace", str(ws), "--export-only", "--json")
    assert data["port"] == 3900
    assert data["url"] == "http://127.0.0.1:3900"


def test_process_once_invalid_workspace_config_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    write_json(ws / "config.json", {"workspace_root": str(ws), "auto_post": True})
    code, out, err = run(capsys, "process-once", "--workspace", str(ws))
    assert code == 1
    assert "auto" in err.lower() or "invalid" in err.lower()
    assert_no_traceback(out, err)


# ---------------------------------------------------------------------------
# kiosk-serve
# ---------------------------------------------------------------------------


def test_kiosk_export_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ws = tmp_path / "w"
    code, data, err = run_json(
        capsys, "kiosk-serve", "--workspace", str(ws), "--export-only", "--json"
    )
    assert code == 0, err
    assert data["export_only"] is True
    assert data["serving"] is False
    assert data["host"] == "127.0.0.1"
    assert data["port"] == 3847
    assert set(data["surfaces_exported"]) == ALL_SURFACES


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "example.com", ""])
def test_kiosk_refuses_non_loopback(
    host: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    code, out, err = run(
        capsys, "kiosk-serve", "--workspace", str(ws), "--host", host, "--export-only"
    )
    assert code == 1
    assert "error" in err
    assert_no_traceback(out, err)
    assert not (ws / "kiosk").exists()


def test_kiosk_non_loopback_json_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, data, _ = run_json(
        capsys,
        "kiosk-serve",
        "--workspace",
        str(tmp_path / "w"),
        "--host",
        "0.0.0.0",
        "--export-only",
        "--json",
    )
    assert code == 1
    assert data["ok"] is False
    assert "0.0.0.0" in data["error"]


@pytest.mark.parametrize("host", ["localhost", "::1"])
def test_kiosk_allows_loopback_aliases(
    host: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, data, err = run_json(
        capsys,
        "kiosk-serve",
        "--workspace",
        str(tmp_path / "w"),
        "--host",
        host,
        "--export-only",
        "--json",
    )
    assert code == 0, err
    assert data["host"] == host


@pytest.mark.parametrize("port", ["80", "0", "70000", "-1"])
def test_kiosk_refuses_bad_ports(
    port: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(
        capsys, "kiosk-serve", "--workspace", str(tmp_path / "w"), f"--port={port}", "--export-only"
    )
    assert code == 1
    assert_no_traceback(out, err)


def test_kiosk_non_integer_port_is_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(
        capsys, "kiosk-serve", "--workspace", str(tmp_path / "w"), "--port", "abc", "--export-only"
    )
    assert code == 2
    assert_no_traceback(out, err)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_kiosk_serve_binds_loopback_and_stops_on_interrupt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import fan_agent_mvp.cli as cli

    port = _free_port()
    real_create = cli.create_kiosk_server
    started = threading.Event()

    def fake_create(config: Any, **kw: Any) -> Any:
        server = real_create(config, **kw)
        original = server.serve_forever

        def serve(*a: Any, **k: Any) -> None:
            started.set()
            threading.Timer(0.3, server.shutdown).start()
            original(*a, **k)

        server.serve_forever = serve
        return server

    monkeypatch.setattr(cli, "create_kiosk_server", fake_create)
    code, data, err = run_json(
        capsys, "kiosk-serve", "--workspace", str(tmp_path / "w"), "--port", str(port), "--json"
    )
    assert code == 0, err
    assert started.is_set()
    assert data["serving"] is True
    assert data["port"] == port
    with socket.socket() as probe:
        probe.settimeout(1)
        assert probe.connect_ex(("127.0.0.1", port)) != 0  # closed after serving


# ---------------------------------------------------------------------------
# export-surfaces
# ---------------------------------------------------------------------------


def test_export_surfaces_default_kiosk_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    code, data, err = run_json(capsys, "export-surfaces", "--workspace", str(ws), "--json")
    assert code == 0, err
    assert Path(data["output_dir"]) == (ws / "kiosk").resolve()
    assert set(data["surfaces_exported"]) == ALL_SURFACES


def test_export_surfaces_output_dir_and_url(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "elsewhere"
    code, data, err = run_json(
        capsys,
        "export-surfaces",
        "--workspace",
        str(tmp_path / "w"),
        "--output-dir",
        str(out_dir),
        "--kiosk-url",
        "http://localhost:4000",
        "--json",
    )
    assert code == 0, err
    assert data["kiosk_url"] == "http://localhost:4000"
    assert {p.name for p in out_dir.iterdir()} == ALL_SURFACES
    assert "http://localhost:4000" in (out_dir / "llms.txt").read_text(encoding="utf-8")


def test_export_surfaces_bad_url_fails_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(
        capsys,
        "export-surfaces",
        "--workspace",
        str(tmp_path / "w"),
        "--kiosk-url",
        "http://example.com",
    )
    assert code == 1
    assert "surface export failed" in err
    assert_no_traceback(out, err)


def test_export_surfaces_human_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "export-surfaces", "--workspace", str(tmp_path / "w"))
    assert code == 0
    assert "wrote 9 file(s)" in out


# ---------------------------------------------------------------------------
# recruit-score
# ---------------------------------------------------------------------------


def test_recruit_score_single_object(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_json(tmp_path / "c.json", candidate())
    code, data, err = run_json(capsys, "recruit-score", "--input", str(path), "--json")
    assert code == 0, err
    assert data["total"] == 1
    assert data["accepted"] == 1
    assert data["decisions"][0]["priority_tier"] == 1


def test_recruit_score_list_ranked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    items = [
        candidate("spam_bot", venue="moltbook"),
        {
            "handle": "fan_h",
            "venue": "x",
            "is_ai_agent": False,
            "active_days": 3,
            "has_verifiable_artifact": False,
        },
        candidate("agent_b"),
    ]
    path = write_json(tmp_path / "c.json", items)
    code, data, _ = run_json(capsys, "recruit-score", "--input", str(path), "--json")
    assert code == 0
    assert data["total"] == 3
    assert data["accepted"] == 2
    assert data["rejected"] == 1
    assert data["decisions"][-1]["handle"] == "spam_bot"
    assert data["decisions"][-1]["accepted"] is False


def test_recruit_score_human_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_json(tmp_path / "c.json", [candidate()])
    code, out, _ = run(capsys, "recruit-score", "--input", str(path))
    assert code == 0
    assert "1 candidate(s), 1 accepted" in out
    assert "agent_a" in out


def test_recruit_score_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "recruit-score", "--input", str(tmp_path / "nope.json"))
    assert code == 1
    assert "not found" in err
    assert_no_traceback(out, err)


def test_recruit_score_requires_input(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "recruit-score")
    assert code == 2
    assert_no_traceback(out, err)


@pytest.mark.parametrize(
    "payload",
    [
        "{not json",
        "42",
        '"text"',
        json.dumps([{"handle": "x"}]),
        json.dumps([1, 2]),
        json.dumps(
            {
                "handle": "x",
                "venue": "github",
                "is_ai_agent": True,
                "active_days": 1,
                "has_verifiable_artifact": False,
                "extra": 1,
            }
        ),
    ],
)
def test_recruit_score_invalid_input(
    payload: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "c.json"
    path.write_text(payload, encoding="utf-8")
    code, data, err = run_json(capsys, "recruit-score", "--input", str(path), "--json")
    assert code == 1
    assert data["ok"] is False
    assert err == ""


# ---------------------------------------------------------------------------
# telemetry-rollup
# ---------------------------------------------------------------------------


def _event(drop: str, status: str) -> dict[str, Any]:
    return {
        "drop_id": drop,
        "event_type": "drop_processed",
        "status": status,
        "timestamp_utc": "2026-12-21T05:00:00Z",
        "details": {},
    }


def test_telemetry_rollup_missing_log_is_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, data, err = run_json(
        capsys, "telemetry-rollup", "--workspace", str(tmp_path / "w"), "--json"
    )
    assert code == 0, err
    assert data["rollup"]["total_events"] == 0
    assert data["output_md"] is None


def test_telemetry_rollup_reads_events_and_writes_md(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    log = ws / "logs" / "events.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(
        "\n".join(json.dumps(e) for e in [_event("d1", "blocked"), _event("d2", "pending")]) + "\n",
        encoding="utf-8",
    )
    md = tmp_path / "weekly.md"
    code, data, err = run_json(
        capsys, "telemetry-rollup", "--workspace", str(ws), "--output-md", str(md), "--json"
    )
    assert code == 0, err
    assert data["rollup"]["total_events"] == 2
    assert data["rollup"]["unique_drops"] == 2
    assert data["rollup"]["blocked_count"] == 1
    assert Path(data["output_md"]) == md.resolve()
    assert md.read_text(encoding="utf-8").strip()


def test_telemetry_rollup_corrupt_log_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    log = ws / "logs" / "events.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("{broken\n", encoding="utf-8")
    code, out, err = run(capsys, "telemetry-rollup", "--workspace", str(ws))
    assert code == 1
    assert "corrupt" in err
    assert_no_traceback(out, err)


def test_telemetry_rollup_output_md_is_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(
        capsys,
        "telemetry-rollup",
        "--workspace",
        str(tmp_path / "w"),
        "--output-md",
        str(tmp_path),
    )
    assert code == 1
    assert_no_traceback(out, err)


# ---------------------------------------------------------------------------
# tipping-status
# ---------------------------------------------------------------------------


def test_tipping_status_hidden_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, data, err = run_json(
        capsys, "tipping-status", "--workspace", str(tmp_path / "w"), "--json"
    )
    assert code == 0, err
    assert data["visible"] is False
    assert data["status"] == "hidden"
    assert any("Mamori" in r for r in data["reasons"])
    assert any("LEO" in r for r in data["reasons"])
    assert "tipping" not in data


def test_tipping_status_human_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "tipping-status", "--workspace", str(tmp_path / "w"))
    assert code == 0
    assert "HIDDEN" in out


def test_tipping_status_fully_approved_visible(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    write_json(ws / "config.json", {"workspace_root": str(ws), "beta_tipping_visible": True})
    write_json(
        ws / "beta_tipping.json",
        {
            "enabled": True,
            "public_recipient_address": "11111111111111111111111111111111",
            "mamori_approved": True,
            "kotoha_approved": True,
            "leo_approved": True,
            "public_hosting_approved": True,
        },
    )
    code, data, err = run_json(capsys, "tipping-status", "--workspace", str(ws), "--json")
    assert code == 0, err
    assert data["visible"] is True
    assert data["reasons"] == []


def test_tipping_status_approved_but_config_flag_off_stays_hidden(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    write_json(
        ws / "beta_tipping.json",
        {
            "enabled": True,
            "public_recipient_address": "11111111111111111111111111111111",
            "mamori_approved": True,
            "kotoha_approved": True,
            "leo_approved": True,
            "public_hosting_approved": True,
        },
    )
    code, data, _ = run_json(capsys, "tipping-status", "--workspace", str(ws), "--json")
    assert code == 0
    assert data["visible"] is False


def test_tipping_status_invalid_tipping_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "w"
    write_json(ws / "beta_tipping.json", {"enabled": "yes"})
    code, out, err = run(capsys, "tipping-status", "--workspace", str(ws))
    assert code == 1
    assert "invalid" in err
    assert_no_traceback(out, err)


# ---------------------------------------------------------------------------
# hygiene-check
# ---------------------------------------------------------------------------


def test_hygiene_check_clean_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "readme_note.md").write_text("# hello\n", encoding="utf-8")
    code, data, err = run_json(capsys, "hygiene-check", "--root", str(tmp_path), "--json")
    assert code == 0, err
    assert data["passed"] is True
    assert data["ok"] is True


def test_hygiene_check_violation_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy = "anim" + "pipe"
    (tmp_path / "fan_agent_mvp").mkdir()
    (tmp_path / "fan_agent_mvp" / "x.py").write_text(f"NAME = '{legacy}'\n", encoding="utf-8")
    code, out, _ = run(capsys, "hygiene-check", "--root", str(tmp_path))
    assert code == 2
    assert "FAIL" in out
    code, data, _ = run_json(capsys, "hygiene-check", "--root", str(tmp_path), "--json")
    assert code == 2
    assert data["passed"] is False
    assert data["violations"]


def test_hygiene_check_surfaces_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, data, err = run_json(
        capsys, "hygiene-check", "--root", str(tmp_path), "--surfaces-only", "--json"
    )
    assert code == 0, err
    assert data["passed"] is True


def test_hygiene_check_missing_root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "hygiene-check", "--root", str(tmp_path / "missing"))
    assert code == 1
    assert "not a directory" in err
    assert_no_traceback(out, err)


def test_hygiene_check_default_root(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(ROOT)
    code, out, _ = run(capsys, "hygiene-check")
    assert code in (0, 2)
    assert "hygiene-check:" in out


# ---------------------------------------------------------------------------
# Safety
# ---------------------------------------------------------------------------


def test_cli_source_has_no_network_clients_or_paid_paths() -> None:
    text = (ROOT / "fan_agent_mvp" / "cli.py").read_text(encoding="utf-8")
    for forbidden in (
        "import requests",
        "urllib.request",
        "http.client",
        "allow_paid=True",
        "auto_post=True",
    ):
        assert forbidden not in text


def test_load_config_refuses_symlinked_config_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text('{"kiosk_port": 3847}\n', encoding="utf-8")
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "config.json").symlink_to(outside)
    code = main(["tipping-status", "--workspace", str(ws), "--json"])
    assert code != 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
