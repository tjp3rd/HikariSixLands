"""End-to-end integration test suite for the 30Tics Fan Agent Lean MVP (Slice 20).

Strictly local, zero network (loopback 127.0.0.1 only for the Demo Kiosk),
zero Windows PC dependencies, and zero paid APIs. Uses synthetic local FFmpeg
fixtures generated in tmp_path.
"""

from __future__ import annotations

import http.client
import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from fan_agent_mvp import cli
from fan_agent_mvp.config import FanAgentConfig
from fan_agent_mvp.draft_queue import list_pending_drafts
from fan_agent_mvp.inbox import compute_sha256, verify_sha256sums
from fan_agent_mvp.kiosk_server import create_kiosk_server
from fan_agent_mvp.telemetry import read_events

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_KIOSK_SURFACES = frozenset(
    {
        "llms.txt",
        "openapi.json",
        "mcp-manifest.json",
        "jsonld.json",
        "agent_brief.json",
        "agent_brief.md",
        "QUICKSTART.md",
        "HOWTO_60S_SCRIPT.md",
        "howto_60s.srt",
    }
)


def _make_bt709_silent_mp4(path: Path, duration_sec: float = 2.0) -> Path:
    """Create a small synthetic silent BT.709 H.264 MP4 locally via ffmpeg."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c=0x16243d:s=640x360:r=24:d={duration_sec}",
        "-vf",
        "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    return path


def _make_png(path: Path, color: tuple[int, int, int] = (32, 64, 96)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (320, 180), color=color)
    img.save(path, format="PNG")
    return path


def _write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _run_cli_json(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> tuple[int, dict[str, Any]]:
    """Invoke cli.main and parse the JSON payload printed to stdout."""
    exit_code = cli.main(argv)
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert isinstance(payload, dict)
    return exit_code, payload


def _http_request(
    port: int, method: str, target: str
) -> tuple[int, dict[str, str], bytes]:
    """Send one loopback-only HTTP request without client-side path normalization."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest(method, target, skip_accept_encoding=True)
        conn.endheaders()
        resp = conn.getresponse()
        body = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, body
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. Happy-path full MVP flow + idempotency
# ---------------------------------------------------------------------------


def test_e2e_happy_path_process_once_and_idempotency(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "mvp-workspace"
    cfg = FanAgentConfig(workspace_root=ws)
    assert cfg.inbox_dir is not None
    assert cfg.processed_dir is not None
    assert cfg.clearance_dir is not None
    assert cfg.drafts_dir is not None
    assert cfg.logs_dir is not None
    assert cfg.kiosk_dir is not None

    drop_id = "drop-e2e-happy"
    drop_dir = cfg.inbox_dir / drop_id
    video_path = _make_bt709_silent_mp4(drop_dir / "teaser_bt709.mp4", duration_sec=2.0)
    _write_json(
        drop_dir / "drop.json",
        {
            "drop_id": drop_id,
            "audio_mode": "silent",
            "channel": "x",
            "title": "30Tics silent BT.709 preview",
            "body": (
                "Silent visual teaser preview from the 30Tics team. "
                "Pending Mamori clearance, Elowen and Tashika lore check, and LEO approval."
            ),
        },
    )
    assert video_path.is_file()

    # First pass: full pipeline via CLI
    code1, out1 = _run_cli_json(
        capsys, ["process-once", "--workspace", str(ws), "--json"]
    )
    assert code1 == cli.EXIT_OK
    assert out1["ok"] is True
    assert out1["command"] == "process-once"
    assert out1["ingested_count"] == 1
    assert out1["skipped_duplicates"] == 0
    assert out1["processed_drops"] == [drop_id]
    assert out1["blocked_drops"] == []
    # Fail-closed: default clearance + lore are pending, so never ready for owner approval
    assert out1["ready_for_owner_approval"] == []
    assert out1["events_logged"] >= 1

    # Verify media artifacts: clip (.mp4), preview GIF (.gif), thumbnail (.jpg/.png < 2MB, 1280x720)
    processed_drop_dir = cfg.processed_dir / drop_id
    assert processed_drop_dir.is_dir()
    mp4s = list(processed_drop_dir.glob("*.mp4"))
    gifs = list(processed_drop_dir.glob("*.gif"))
    thumbs = [
        p
        for p in processed_drop_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png"} and "thumb" in p.name
    ]
    assert len(mp4s) >= 1
    assert len(gifs) >= 1
    assert len(thumbs) >= 1
    thumb = thumbs[0]
    assert thumb.stat().st_size < 2 * 1024 * 1024
    with Image.open(thumb) as img:
        assert img.size == (1280, 720)

    # Verify SHA256SUMS recorded and valid
    sums_path = cfg.processed_dir / "ingested" / f"{drop_id}-batch" / "SHA256SUMS"
    assert sums_path.is_file()
    sums_ok, sums_errs = verify_sha256sums(sums_path)
    assert sums_ok is True
    assert sums_errs == []

    # Verify Mamori clearance bundle generated with fail-closed pending default
    clearance_json = cfg.clearance_dir / f"{drop_id}.json"
    clearance_md = cfg.clearance_dir / f"{drop_id}.md"
    assert clearance_json.is_file()
    assert clearance_md.is_file()
    clearance_data = json.loads(clearance_json.read_text(encoding="utf-8"))
    assert clearance_data["drop_id"] == drop_id
    assert clearance_data["status"] == "pending"

    # Verify Elowen -> Tashika lore receipt + four-gate report evaluated
    lore_receipt_path = cfg.clearance_dir / f"{drop_id}_lore_receipt.json"
    four_gate_path = cfg.clearance_dir / f"{drop_id}_four_gate.json"
    assert lore_receipt_path.is_file()
    assert four_gate_path.is_file()
    four_gate_data = json.loads(four_gate_path.read_text(encoding="utf-8"))
    assert four_gate_data["drop_id"] == drop_id
    assert four_gate_data["overall"] == "pending"
    assert four_gate_data["gate4_owner"] == "pending"

    # Verify DraftPack created with auto_post=False and "the 30Tics team"
    drafts = list_pending_drafts(cfg.drafts_dir)
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft.drop_id == drop_id
    assert draft.auto_post is False
    assert "the 30Tics team" in draft.body
    # Fail-closed pending drop must NOT export a Yuna handoff yet
    assert not (cfg.drafts_dir / drop_id / "yuna_handoff.json").exists()

    # Verify TelemetryEvent logged to JSONL
    events = read_events(cfg.logs_dir / "events.jsonl")
    assert len(events) >= 1
    assert any(ev.drop_id == drop_id for ev in events)

    # Verify all 9 Bot + Human surfaces exported to kiosk_dir (including mcp-manifest.json)
    exported_names = {p.name for p in cfg.kiosk_dir.iterdir() if p.is_file()}
    assert EXPECTED_KIOSK_SURFACES.issubset(exported_names)
    assert "mcp_manifest.json" not in exported_names
    assert set(out1["surfaces_exported"].keys()) >= EXPECTED_KIOSK_SURFACES

    # Second pass: idempotency check
    code2, out2 = _run_cli_json(
        capsys, ["process-once", "--workspace", str(ws), "--json"]
    )
    assert code2 == cli.EXIT_OK
    assert out2["ok"] is True
    assert out2["ingested_count"] == 0
    assert out2["skipped_duplicates"] >= 1
    assert out2["processed_drops"] == []
    assert out2["blocked_drops"] == []
    # Zero duplicate drafts created on second run
    assert len(list_pending_drafts(cfg.drafts_dir)) == 1


# ---------------------------------------------------------------------------
# 2. Live Localhost Kiosk E2E
# ---------------------------------------------------------------------------


def test_e2e_live_localhost_kiosk_serves_surfaces_and_enforces_safety(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "kiosk-workspace"
    cfg = FanAgentConfig(workspace_root=ws)
    assert cfg.inbox_dir is not None

    drop_id = "drop-kiosk-e2e"
    _make_bt709_silent_mp4(cfg.inbox_dir / drop_id / "clip.mp4", duration_sec=1.5)
    _write_json(
        cfg.inbox_dir / drop_id / "drop.json",
        {
            "drop_id": drop_id,
            "audio_mode": "silent",
            "title": "30Tics kiosk preview",
            "body": "Local preview from the 30Tics team.",
        },
    )

    code, _ = _run_cli_json(capsys, ["process-once", "--workspace", str(ws), "--json"])
    assert code == cli.EXIT_OK

    server = create_kiosk_server(cfg, port=0, allow_ephemeral_port=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.daemon = True
    thread.start()
    try:
        # GET /
        status, _, body = _http_request(port, "GET", "/")
        assert status == 200
        assert b"LOCALHOST PREVIEW ONLY" in body

        # GET /api/health
        status, _, body = _http_request(port, "GET", "/api/health")
        assert status == 200
        health = json.loads(body.decode("utf-8"))
        assert health["status"] == "ok"
        assert health["auto_post"] is False
        assert health["allow_paid"] is False
        assert health["tipping_visible"] is False

        # GET /api/drops
        status, _, body = _http_request(port, "GET", "/api/drops")
        assert status == 200
        drops_payload = json.loads(body.decode("utf-8"))
        assert drops_payload["count"] >= 1
        assert any(d["drop_id"] == drop_id for d in drops_payload["drops"])

        # GET /api/tipping -> 403 hidden by default
        status, _, body = _http_request(port, "GET", "/api/tipping")
        assert status == 403
        tipping_payload = json.loads(body.decode("utf-8"))
        assert tipping_payload["visible"] is False

        # All 9 static bot + human surfaces served with 200
        json_routes = (
            "/openapi.json",
            "/mcp-manifest.json",
            "/jsonld.json",
            "/agent-brief.json",
        )
        for route in json_routes:
            status, _, body = _http_request(port, "GET", route)
            assert status == 200, f"expected 200 for {route}, got {status}"
            parsed = json.loads(body.decode("utf-8"))
            assert isinstance(parsed, dict)

        text_routes = (
            "/llms.txt",
            "/agent-brief.md",
            "/QUICKSTART.md",
            "/HOWTO_60S_SCRIPT.md",
            "/howto_60s.srt",
        )
        for route in text_routes:
            status, _, body = _http_request(port, "GET", route)
            assert status == 200, f"expected 200 for {route}, got {status}"
            assert len(body.strip()) > 0

        # Read-only enforcement: POST /api/drops -> 405
        status, _, _ = _http_request(port, "POST", "/api/drops")
        assert status == 405

        # Path traversal enforcement: GET /../etc/passwd -> 400
        status, _, _ = _http_request(port, "GET", "/../etc/passwd")
        assert status == 400
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


# ---------------------------------------------------------------------------
# 3. Fail-closed blocked drops
# ---------------------------------------------------------------------------


def test_e2e_fail_closed_blocked_drops(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "blocked-workspace"
    cfg = FanAgentConfig(workspace_root=ws)
    assert cfg.inbox_dir is not None
    assert cfg.clearance_dir is not None
    assert cfg.drafts_dir is not None
    assert cfg.logs_dir is not None
    inbox = cfg.inbox_dir

    # (a) Fish.audio voice drop -> BLOCKED_VOICE refused, never reaches Yuna handoff
    d_voice = inbox / "drop-fish-voice"
    voice_mp4 = _make_bt709_silent_mp4(d_voice / "voice_line.mp4", duration_sec=1.5)
    _write_json(
        d_voice / "drop.json",
        {
            "drop_id": "drop-fish-voice",
            "audio_mode": "blocked_voice",
            "title": "30Tics voice test",
            "body": "Internal test from the 30Tics team.",
            "assets": [
                {
                    "path": "voice_line.mp4",
                    "sha256": compute_sha256(voice_mp4),
                    "asset_kind": "voice",
                    "provider": "Fish.audio",
                    "model": "fish-speech",
                    "model_version": "1.5",
                    "license_ref": "non-commercial",
                    "clearance": "cleared",
                    "social_cleared": True,
                }
            ],
        },
    )

    # (b) Fantasy+ music drop -> Mamori HELD, never approved, never reaches Yuna handoff
    d_music = inbox / "drop-fantasy-music"
    music_png = _make_png(d_music / "ost_cover.png", color=(45, 25, 85))
    _write_json(
        d_music / "drop.json",
        {
            "drop_id": "drop-fantasy-music",
            "title": "30Tics OST preview",
            "body": "Music preview from the 30Tics team.",
            "assets": [
                {
                    "path": "ost_cover.png",
                    "sha256": compute_sha256(music_png),
                    "asset_kind": "music",
                    "provider": "Fantasy+",
                    "model": "ost",
                    "model_version": "1.0",
                    "license_ref": "pending-review",
                    "clearance": "cleared",
                    "social_cleared": True,
                }
            ],
        },
    )

    # (c) Spoiler + forbidden grant phrase in caption -> lore_gate fails closed
    d_lore = inbox / "drop-spoiler-caption"
    lore_png = _make_png(d_lore / "frame.png", color=(85, 45, 25))
    _write_json(
        d_lore / "drop.json",
        {
            "drop_id": "drop-spoiler-caption",
            "title": "30Tics trilogy ending leak",
            "body": (
                "Revealing the trilogy ending with a Solana Foundation grant "
                "from the 30Tics team."
            ),
            "assets": [
                {
                    "path": "frame.png",
                    "sha256": compute_sha256(lore_png),
                    "asset_kind": "still",
                    "provider": "in-house",
                    "model": "blender",
                    "model_version": "4.2",
                    "license_ref": "30tics-original",
                    "clearance": "cleared",
                    "social_cleared": True,
                }
            ],
            "lore_receipt": {
                "drop_id": "drop-spoiler-caption",
                "visual_reviewed": True,
                "caption_reviewed": True,
                "elowen_verdict": "PASS",
                "tashika_verdict": "AGREE",
                "flagged_issues": [],
                "reviewed_at_utc": "2026-12-21T06:00:00Z",
            },
        },
    )

    code, out = _run_cli_json(
        capsys, ["process-once", "--workspace", str(ws), "--no-export-surfaces", "--json"]
    )
    assert code == cli.EXIT_OK
    assert out["ok"] is True
    assert out["ready_for_owner_approval"] == []

    for blocked_id in ("drop-fish-voice", "drop-fantasy-music", "drop-spoiler-caption"):
        assert blocked_id in out["blocked_drops"]
        assert not (cfg.drafts_dir / blocked_id / "yuna_handoff.json").exists()

    # Fish.audio clearance must be blocked, and media_processing blocked event logged
    fish_clearance = json.loads(
        (cfg.clearance_dir / "drop-fish-voice.json").read_text("utf-8")
    )
    assert fish_clearance["status"] == "blocked"
    events = read_events(cfg.logs_dir / "events.jsonl")
    assert any(
        ev.drop_id == "drop-fish-voice"
        and ev.event_type == "media_processing"
        and ev.status == "blocked"
        for ev in events
    )

    # Fantasy+ clearance must be held (never approved)
    fantasy_clearance = json.loads(
        (cfg.clearance_dir / "drop-fantasy-music.json").read_text("utf-8")
    )
    assert fantasy_clearance["status"] == "held"

    # Spoiler / forbidden grant phrase must fail closed in Gate 1 (lore)
    lore_four_gate = json.loads(
        (cfg.clearance_dir / "drop-spoiler-caption_four_gate.json").read_text("utf-8")
    )
    assert lore_four_gate["gate1_lore"] == "blocked"
    assert lore_four_gate["overall"] == "blocked"


# ---------------------------------------------------------------------------
# 4. CLI telemetry-rollup + hygiene-check + tipping-status E2E
# ---------------------------------------------------------------------------


def test_e2e_cli_telemetry_rollup_tipping_status_and_hygiene_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "cli-e2e-workspace"
    cfg = FanAgentConfig(workspace_root=ws)
    assert cfg.inbox_dir is not None
    _make_png(cfg.inbox_dir / "drop-cli-01" / "still.png")

    code, _ = _run_cli_json(
        capsys, ["process-once", "--workspace", str(ws), "--no-export-surfaces", "--json"]
    )
    assert code == cli.EXIT_OK

    # telemetry-rollup
    weekly_md = tmp_path / "weekly.md"
    t_code, t_out = _run_cli_json(
        capsys,
        [
            "telemetry-rollup",
            "--workspace",
            str(ws),
            "--output-md",
            str(weekly_md),
            "--json",
        ],
    )
    assert t_code == cli.EXIT_OK
    assert t_out["ok"] is True
    assert t_out["command"] == "telemetry-rollup"
    assert t_out["rollup"]["total_events"] >= 1
    assert t_out["rollup"]["unique_drops"] == 1
    assert weekly_md.is_file()
    md_text = weekly_md.read_text(encoding="utf-8")
    assert len(md_text.strip()) > 0
    assert "Weekly" in md_text or "Telemetry" in md_text

    # tipping-status
    tip_code, tip_out = _run_cli_json(
        capsys, ["tipping-status", "--workspace", str(ws), "--json"]
    )
    assert tip_code == cli.EXIT_OK
    assert tip_out["ok"] is True
    assert tip_out["command"] == "tipping-status"
    assert tip_out["visible"] is False
    assert tip_out["status"] == "hidden"

    # hygiene-check on the live repository
    h_code, h_out = _run_cli_json(
        capsys, ["hygiene-check", "--root", str(REPO_ROOT), "--json"]
    )
    assert h_code == cli.EXIT_OK
    assert h_out["ok"] is True
    assert h_out["command"] == "hygiene-check"
    assert h_out["passed"] is True
    assert h_out["violations"] == []
