"""Unit and integration tests for fan_agent_mvp.process_once (Slice 16)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from fan_agent_mvp.config import FanAgentConfig
from fan_agent_mvp.draft_queue import list_pending_drafts
from fan_agent_mvp.inbox import compute_sha256
from fan_agent_mvp.process_once import (
    ProcessOnceError,
    ProcessOnceResult,
    run_process_once,
)
from fan_agent_mvp.telemetry import read_events
from fan_agent_mvp.yuna_bridge import assert_yuna_read_only, load_yuna_handoff


def _make_png(path: Path, color: tuple[int, int, int] = (40, 80, 120)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (320, 180), color=color)
    img.save(path, format="PNG")
    return path


def _make_silent_mp4(path: Path, duration_sec: float = 2.0) -> Path:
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
        f"color=c=navy:s=320x180:r=24:d={duration_sec}",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    return path


def _write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _workspace_config(tmp_path: Path) -> FanAgentConfig:
    return FanAgentConfig(workspace_root=tmp_path / "workspace")


def _snapshot_tree(root: Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        snap[rel] = compute_sha256(p) if p.is_file() else "<dir>"
    return snap


# ---------------------------------------------------------------------------
# Result dataclass & config guardrails
# ---------------------------------------------------------------------------


def test_result_is_frozen_and_serializes_to_dict() -> None:
    result = ProcessOnceResult(
        workspace_root="/tmp/ws",
        ingested_count=2,
        skipped_duplicates=1,
        processed_drops=("drop-a",),
        blocked_drops=("drop-b",),
        ready_for_owner_approval=("drop-a",),
        surfaces_exported={"llms.txt": "/tmp/ws/kiosk/llms.txt"},
        events_logged=2,
    )
    with pytest.raises(FrozenInstanceError):
        result.ingested_count = 99

    data = result.to_dict()
    assert data == {
        "workspace_root": "/tmp/ws",
        "ingested_count": 2,
        "skipped_duplicates": 1,
        "processed_drops": ["drop-a"],
        "blocked_drops": ["drop-b"],
        "ready_for_owner_approval": ["drop-a"],
        "surfaces_exported": {"llms.txt": "/tmp/ws/kiosk/llms.txt"},
        "events_logged": 2,
    }
    json.dumps(data)


def test_config_guards_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(ProcessOnceError, match="FanAgentConfig"):
        run_process_once({"workspace_root": str(tmp_path)})

    cfg_paid = _workspace_config(tmp_path)
    object.__setattr__(cfg_paid, "allow_paid", True)
    with pytest.raises(ProcessOnceError, match="Paid spend"):
        run_process_once(cfg_paid)

    cfg_auto = _workspace_config(tmp_path)
    object.__setattr__(cfg_auto, "auto_post", True)
    with pytest.raises(ProcessOnceError, match="Auto-posting"):
        run_process_once(cfg_auto)


# ---------------------------------------------------------------------------
# Empty workspace & kiosk surface export
# ---------------------------------------------------------------------------


def test_empty_inbox_creates_dirs_and_exports_surfaces(tmp_path: Path) -> None:
    cfg = _workspace_config(tmp_path)
    result = run_process_once(cfg, export_surfaces=True)

    assert result.ingested_count == 0
    assert result.skipped_duplicates == 0
    assert result.processed_drops == ()
    assert result.blocked_drops == ()
    assert result.ready_for_owner_approval == ()
    assert result.events_logged == 0

    for d in (
        cfg.inbox_dir,
        cfg.processed_dir,
        cfg.drafts_dir,
        cfg.clearance_dir,
        cfg.logs_dir,
        cfg.kiosk_dir,
    ):
        assert d is not None and d.is_dir()

    expected_surfaces = {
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
    assert expected_surfaces.issubset(result.surfaces_exported.keys())
    for path_str in result.surfaces_exported.values():
        assert Path(path_str).is_file()


def test_export_surfaces_false_skips_kiosk_files(tmp_path: Path) -> None:
    cfg = _workspace_config(tmp_path)
    result = run_process_once(cfg, export_surfaces=False)
    assert result.surfaces_exported == {}
    assert cfg.kiosk_dir is not None
    assert list(cfg.kiosk_dir.iterdir()) == []


def test_custom_kiosk_url_is_used_in_surfaces(tmp_path: Path) -> None:
    cfg = _workspace_config(tmp_path)
    custom = "http://localhost:4999"
    result = run_process_once(cfg, export_surfaces=True, kiosk_url=custom)
    llms_text = Path(result.surfaces_exported["llms.txt"]).read_text(encoding="utf-8")
    assert custom in llms_text


# ---------------------------------------------------------------------------
# End-to-end video + image drop, fail-closed defaults, read-only inbox, idempotency
# ---------------------------------------------------------------------------


def test_video_drop_defaults_pending_readonly_and_idempotent(tmp_path: Path) -> None:
    cfg = _workspace_config(tmp_path)
    assert cfg.inbox_dir is not None
    drop_dir = cfg.inbox_dir / "drop-video-01"
    _make_silent_mp4(drop_dir / "teaser.mp4", duration_sec=2.0)

    before_inbox = _snapshot_tree(cfg.inbox_dir)
    first = run_process_once(cfg, export_surfaces=False)
    after_inbox = _snapshot_tree(cfg.inbox_dir)

    # Inbox must remain strictly read-only.
    assert after_inbox == before_inbox

    assert first.ingested_count == 1
    assert first.skipped_duplicates == 0
    assert first.processed_drops == ("drop-video-01",)
    assert first.blocked_drops == ()
    # Fail-closed defaults: Mamori clearance + Lore gate are pending, so NOT ready yet.
    assert first.ready_for_owner_approval == ()
    assert first.events_logged == 1

    # Draft is draft-only in the 30Tics team voice.
    assert cfg.drafts_dir is not None
    drafts = list_pending_drafts(cfg.drafts_dir)
    assert len(drafts) == 1
    assert drafts[0].drop_id == "drop-video-01"
    assert drafts[0].auto_post is False
    assert drafts[0].author_voice == "the 30Tics team"

    # Yuna handoff must NOT be exported before clearance + lore pass.
    assert not (cfg.drafts_dir / "drop-video-01" / "yuna_handoff.json").exists()

    # Telemetry event recorded.
    assert cfg.logs_dir is not None
    events = read_events(cfg.logs_dir / "events.jsonl")
    assert len(events) == 1
    assert events[0].drop_id == "drop-video-01"
    assert events[0].status == "pending"

    # Second run is strictly idempotent via SHA-256 dedup.
    second = run_process_once(cfg, export_surfaces=False)
    assert second.ingested_count == 0
    assert second.skipped_duplicates == 1
    assert second.processed_drops == ()
    assert second.blocked_drops == ()
    assert second.events_logged == 0


# ---------------------------------------------------------------------------
# Cleared + lore-approved drop -> Yuna handoff exported + ready_for_owner_approval
# ---------------------------------------------------------------------------


def test_cleared_and_lore_approved_drop_exports_yuna_handoff(tmp_path: Path) -> None:
    cfg = _workspace_config(tmp_path)
    assert cfg.inbox_dir is not None
    drop_dir = cfg.inbox_dir / "drop-cleared-01"
    still = _make_png(drop_dir / "keyframe.png", color=(15, 25, 45))
    digest = compute_sha256(still)

    _write_json(
        drop_dir / "drop.json",
        {
            "drop_id": "drop-cleared-01",
            "channel": "x",
            "title": "30Tics visual preview frame",
            "body": "Silent visual frame preview from the 30Tics team. Pending LEO sign-off.",
            "assets": [
                {
                    "path": "keyframe.png",
                    "sha256": digest,
                    "asset_kind": "still",
                    "provider": "in-house",
                    "model": "blender",
                    "model_version": "4.2",
                    "license_ref": "30tics-original",
                    "clearance": "cleared",
                    "social_cleared": True,
                    "requires_ai_disclosure": False,
                }
            ],
            "lore_receipt": {
                "drop_id": "drop-cleared-01",
                "visual_reviewed": True,
                "caption_reviewed": True,
                "elowen_verdict": "PASS",
                "tashika_verdict": "AGREE",
                "flagged_issues": [],
                "reviewed_at_utc": "2026-12-21T06:00:00Z",
            },
        },
    )

    result = run_process_once(cfg, export_surfaces=False)
    assert result.ingested_count == 1
    assert result.processed_drops == ("drop-cleared-01",)
    assert result.blocked_drops == ()
    assert result.ready_for_owner_approval == ("drop-cleared-01",)

    assert cfg.drafts_dir is not None
    handoff_path = cfg.drafts_dir / "drop-cleared-01" / "yuna_handoff.json"
    assert handoff_path.is_file()
    manifest = load_yuna_handoff(handoff_path)
    assert_yuna_read_only(manifest)
    assert manifest.drop_id == "drop-cleared-01"
    assert len(manifest.artifacts) == 1

    # Verify zero raw inbox or Windows path leaks in the exported Yuna manifest.
    raw_manifest_text = handoff_path.read_text(encoding="utf-8")
    assert str(cfg.inbox_dir) not in raw_manifest_text
    assert "C:\\" not in raw_manifest_text


# ---------------------------------------------------------------------------
# Metadata-only drops
# ---------------------------------------------------------------------------


def test_metadata_only_drop_handled_cleanly_and_deduplicated(tmp_path: Path) -> None:
    cfg = _workspace_config(tmp_path)
    assert cfg.inbox_dir is not None
    _write_json(
        cfg.inbox_dir / "drop-meta-01" / "drop.json",
        {
            "drop_id": "drop-meta-01",
            "title": "30Tics announcement draft",
            "body": "Production update draft from the 30Tics team.",
        },
    )

    first = run_process_once(cfg, export_surfaces=False)
    assert first.ingested_count == 1
    assert first.processed_drops == ("drop-meta-01",)
    assert first.blocked_drops == ()
    assert first.ready_for_owner_approval == ()
    assert first.events_logged == 1

    second = run_process_once(cfg, export_surfaces=False)
    assert second.ingested_count == 0
    assert second.skipped_duplicates == 1
    assert second.processed_drops == ()


# ---------------------------------------------------------------------------
# Failure isolation: BLOCKED_VOICE, C2PA, corrupt media, Fish.audio, Fantasy+
# ---------------------------------------------------------------------------


def test_blocked_drops_do_not_crash_batch_and_never_export_yuna_handoff(tmp_path: Path) -> None:
    cfg = _workspace_config(tmp_path)
    assert cfg.inbox_dir is not None

    # 1. BLOCKED_VOICE video drop
    d_voice = cfg.inbox_dir / "drop-blocked-voice"
    _make_silent_mp4(d_voice / "clip.mp4", duration_sec=1.5)
    _write_json(
        d_voice / "drop.json",
        {"drop_id": "drop-blocked-voice", "audio_mode": "blocked_voice"},
    )

    # 2. C2PA-tainted image drop
    d_c2pa = cfg.inbox_dir / "drop-c2pa"
    c2pa_img = _make_png(d_c2pa / "frame.png", color=(90, 20, 20))
    c2pa_img.write_bytes(c2pa_img.read_bytes() + b"jumbc2pa-test-marker")

    # 3. Corrupt MP4 (FFmpeg failure)
    d_corrupt = cfg.inbox_dir / "drop-corrupt"
    d_corrupt.mkdir(parents=True, exist_ok=True)
    (d_corrupt / "broken.mp4").write_bytes(b"not-a-real-mp4-stream")

    # 4. Mamori Fish.audio auto-block
    d_fish = cfg.inbox_dir / "drop-fish-audio"
    fish_img = _make_png(d_fish / "still.png", color=(10, 90, 10))
    _write_json(
        d_fish / "drop.json",
        {
            "drop_id": "drop-fish-audio",
            "assets": [
                {
                    "path": "still.png",
                    "sha256": compute_sha256(fish_img),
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

    # 5. Mamori Fantasy+ auto-hold
    d_fantasy = cfg.inbox_dir / "drop-fantasy-plus"
    fp_img = _make_png(d_fantasy / "cover.png", color=(10, 10, 90))
    _write_json(
        d_fantasy / "drop.json",
        {
            "drop_id": "drop-fantasy-plus",
            "assets": [
                {
                    "path": "cover.png",
                    "sha256": compute_sha256(fp_img),
                    "asset_kind": "music",
                    "provider": "Fantasy+",
                    "model": "ost",
                    "model_version": "1.0",
                    "license_ref": "hold-pending-review",
                    "clearance": "cleared",
                    "social_cleared": True,
                }
            ],
        },
    )

    # 6. Healthy sibling drop in the same batch must still process cleanly.
    d_good = cfg.inbox_dir / "drop-good-sibling"
    _make_png(d_good / "clean.png", color=(120, 120, 120))

    result = run_process_once(cfg, export_surfaces=False)

    assert "drop-good-sibling" in result.processed_drops
    for blocked_id in (
        "drop-blocked-voice",
        "drop-c2pa",
        "drop-corrupt",
        "drop-fish-audio",
        "drop-fantasy-plus",
    ):
        assert blocked_id in result.blocked_drops
        assert cfg.drafts_dir is not None
        assert not (cfg.drafts_dir / blocked_id / "yuna_handoff.json").exists()

    assert result.events_logged >= 6
    assert cfg.logs_dir is not None
    events = read_events(cfg.logs_dir / "events.jsonl")
    assert len(events) == result.events_logged
    assert any(e.event_type == "media_processing" and e.status == "blocked" for e in events)


def test_source_contains_zero_forbidden_terms() -> None:
    src = (Path(__file__).resolve().parents[1] / "fan_agent_mvp" / "process_once.py").read_text(
        encoding="utf-8"
    ).lower()
    for term in ("grant", "partner", "n8n", "anim" + "pipe"):
        assert term not in src, f"forbidden term {term!r} found in process_once.py"


def test_loose_media_in_inbox_root_and_lore_fail_blocking(tmp_path: Path) -> None:
    cfg = _workspace_config(tmp_path)
    assert cfg.inbox_dir is not None

    # Loose image directly in inbox_dir
    _make_png(cfg.inbox_dir / "solo_frame.png", color=(55, 65, 75))

    # Drop with explicit Elowen FAIL lore receipt -> must be blocked and have no Yuna handoff
    d_lore = cfg.inbox_dir / "drop-lore-fail"
    img = _make_png(d_lore / "scene.png", color=(75, 65, 55))
    _write_json(
        d_lore / "drop.json",
        {
            "drop_id": "drop-lore-fail",
            "assets": [
                {
                    "path": "scene.png",
                    "sha256": compute_sha256(img),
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
                "drop_id": "drop-lore-fail",
                "visual_reviewed": True,
                "caption_reviewed": True,
                "elowen_verdict": "FAIL",
                "tashika_verdict": "DISAGREE",
                "flagged_issues": ["spoiler frame detected"],
                "reviewed_at_utc": "2026-12-21T06:00:00Z",
            },
        },
    )

    result = run_process_once(cfg, export_surfaces=False)
    assert "solo_frame" in result.processed_drops
    assert "drop-lore-fail" in result.blocked_drops
    assert cfg.drafts_dir is not None
    assert not (cfg.drafts_dir / "drop-lore-fail" / "yuna_handoff.json").exists()
