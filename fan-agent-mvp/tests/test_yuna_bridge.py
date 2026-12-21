"""Unit tests for fan_agent_mvp.yuna_bridge (Slice 8: read-only Yuna handoff)."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

import pytest

from fan_agent_mvp import yuna_bridge as yb
from fan_agent_mvp.config import FanAgentConfig
from fan_agent_mvp.schemas import AudioMode, MediaArtifact, YunaHandoffManifest

SHA_A = "a1" * 32


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.config = FanAgentConfig(workspace_root=root)
        (root / "drafts" / "drop-001").mkdir(parents=True)
        (root / "clearance").mkdir(parents=True)
        (root / "logs").mkdir(parents=True)
        (root / "story-watch" / "inbox").mkdir(parents=True)
        self.sums = root / "drafts" / "drop-001" / "SHA256SUMS"
        self.sheet = root / "clearance" / "drop-001.md"
        self.logs = root / "logs" / "drop-001.jsonl"
        self.sums.write_text(f"{SHA_A}  clip.mp4\n", encoding="utf-8")
        self.sheet.write_text("status: pending\n", encoding="utf-8")
        self.logs.write_text("", encoding="utf-8")

    def artifact(self, **overrides: Any) -> MediaArtifact:
        data: dict[str, Any] = {
            "artifact_id": "art-001",
            "source_path": str(self.root / "story-watch" / "inbox" / "shot01.mp4"),
            "output_path": str(self.root / "drafts" / "drop-001" / "shot01_clip.mp4"),
            "kind": "clip",
            "sha256": SHA_A,
            "size_bytes": 2048,
            "audio_mode": "silent",
            "audio_streams": 0,
            "has_c2pa": False,
            "width": 1280,
            "height": 720,
            "duration_sec": 3.5,
        }
        data.update(overrides)
        return MediaArtifact.from_dict(data)

    def build(self, artifacts: list[MediaArtifact] | None = None, **overrides: Any):
        kwargs: dict[str, Any] = {
            "drop_id": "drop-001",
            "batch_id": "batch-001",
            "artifacts": [self.artifact()] if artifacts is None else artifacts,
            "sha256sums_path": self.sums,
            "clearance_sheet_path": self.sheet,
            "logs_path": self.logs,
        }
        kwargs.update(overrides)
        return yb.build_yuna_handoff(self.config, **kwargs)


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "fan-workspace")


# ---------------------------------------------------------------------------
# Module surface
# ---------------------------------------------------------------------------


def test_boundary_error_is_permission_error() -> None:
    assert issubclass(yb.YunaBoundaryError, PermissionError)


def test_forbidden_tokens_exact() -> None:
    assert yb.FORBIDDEN_PATH_TOKENS == (
        "lore-raw",
        "private-lore",
        "secrets",
        ".env",
        "wallet",
        "seed",
        "C:\\",
        "c:\\",
    )


# ---------------------------------------------------------------------------
# Valid build + round trip
# ---------------------------------------------------------------------------


def test_valid_handoff_build(ws: Workspace) -> None:
    manifest = ws.build()
    assert isinstance(manifest, YunaHandoffManifest)
    assert manifest.drop_id == "drop-001"
    assert manifest.batch_id == "batch-001"
    assert manifest.created_at_utc.endswith("Z")
    assert len(manifest.artifacts) == 1
    assert manifest.sha256sums_path == str(ws.sums)
    assert manifest.clearance_sheet_path == str(ws.sheet)
    assert manifest.logs_path == str(ws.logs)
    assert manifest.read_only_boundary is True
    assert manifest.can_publish is False
    assert manifest.can_spend is False
    assert manifest.can_access_windows is False
    assert manifest.can_access_lore_raw is False
    yb.assert_yuna_read_only(manifest)


def test_relative_paths_resolve_inside_workspace(ws: Workspace) -> None:
    art = ws.artifact(
        source_path="story-watch/inbox/shot01.mp4",
        output_path="drafts/drop-001/shot01_clip.mp4",
    )
    manifest = ws.build(
        [art],
        sha256sums_path=Path("drafts/drop-001/SHA256SUMS"),
        clearance_sheet_path="clearance/drop-001.md",
        logs_path="logs/drop-001.jsonl",
    )
    root = ws.config.workspace_root
    assert manifest.sha256sums_path == str(root / "drafts" / "drop-001" / "SHA256SUMS")
    assert manifest.artifacts[0].output_path == str(
        root / "drafts" / "drop-001" / "shot01_clip.mp4"
    )
    for text in (
        manifest.sha256sums_path,
        manifest.clearance_sheet_path,
        manifest.logs_path,
        manifest.artifacts[0].output_path,
        manifest.artifacts[0].source_path,
    ):
        assert Path(text).is_relative_to(root)


def test_multiple_artifacts_and_empty_list(ws: Workspace) -> None:
    arts = [
        ws.artifact(),
        ws.artifact(
            artifact_id="art-002",
            kind="gif",
            output_path=str(ws.root / "drafts" / "drop-001" / "shot01.gif"),
            audio_mode="cleared_music",
            audio_streams=1,
        ),
    ]
    assert len(ws.build(arts).artifacts) == 2
    assert ws.build([]).artifacts == ()


def test_round_trip_write_then_load(ws: Workspace) -> None:
    manifest = ws.build()
    target = ws.root / "drafts" / "drop-001" / "yuna_handoff.json"
    written = yb.write_yuna_handoff(manifest, target)
    assert written == target
    assert target.is_file()
    loaded = yb.load_yuna_handoff(target)
    assert loaded == manifest
    assert loaded.to_dict() == manifest.to_dict()
    assert json.loads(target.read_text(encoding="utf-8")) == manifest.to_dict()


def test_write_is_atomic_and_leaves_no_temp_files(ws: Workspace) -> None:
    manifest = ws.build()
    folder = ws.root / "drafts" / "nested" / "deep"
    target = folder / "handoff.json"
    yb.write_yuna_handoff(manifest, target)
    yb.write_yuna_handoff(manifest, target)  # overwrite existing is fine
    names = sorted(p.name for p in folder.iterdir())
    assert names == ["handoff.json"]


def test_write_accepts_str_path(ws: Workspace) -> None:
    target = ws.root / "drafts" / "handoff.json"
    assert yb.write_yuna_handoff(ws.build(), str(target)) == target
    assert yb.load_yuna_handoff(str(target)) == ws.build().__class__.from_dict(
        json.loads(target.read_text(encoding="utf-8"))
    )


# ---------------------------------------------------------------------------
# Paths outside workspace_root / traversal
# ---------------------------------------------------------------------------


def test_reject_artifact_output_outside_workspace(ws: Workspace, tmp_path: Path) -> None:
    art = ws.artifact(output_path=str(tmp_path / "elsewhere" / "clip.mp4"))
    with pytest.raises(yb.YunaBoundaryError, match="outside workspace_root"):
        ws.build([art])


def test_reject_artifact_source_outside_workspace(ws: Workspace) -> None:
    art = ws.artifact(source_path="/etc/hostname")
    with pytest.raises(yb.YunaBoundaryError, match="outside workspace_root"):
        ws.build([art])


@pytest.mark.parametrize("field", ["sha256sums_path", "clearance_sheet_path", "logs_path"])
def test_reject_manifest_paths_outside_workspace(
    ws: Workspace, tmp_path: Path, field: str
) -> None:
    with pytest.raises(yb.YunaBoundaryError, match=field):
        ws.build(**{field: tmp_path / "outside.txt"})


def test_reject_sibling_dir_with_shared_prefix(ws: Workspace) -> None:
    sibling = ws.root.parent / (ws.root.name + "-evil") / "clip.mp4"
    with pytest.raises(yb.YunaBoundaryError):
        ws.build([ws.artifact(output_path=str(sibling))])


def test_reject_workspace_root_itself(ws: Workspace) -> None:
    with pytest.raises(yb.YunaBoundaryError):
        ws.build(logs_path=ws.root)


@pytest.mark.parametrize(
    "rel",
    [
        "../outside/clip.mp4",
        "drafts/../../outside/clip.mp4",
        "drafts/drop-001/../../../x.mp4",
    ],
)
def test_reject_dotdot_traversal(ws: Workspace, rel: str) -> None:
    with pytest.raises(yb.YunaBoundaryError, match="traversal"):
        ws.build([ws.artifact(output_path=rel)])


def test_reject_absolute_dotdot_traversal(ws: Workspace) -> None:
    sneaky = str(ws.root) + "/drafts/../../escape/clip.mp4"
    with pytest.raises(yb.YunaBoundaryError, match="traversal"):
        ws.build(logs_path=Path(sneaky))


def test_reject_symlink_escaping_workspace(ws: Workspace, tmp_path: Path) -> None:
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    link = ws.root / "drafts" / "link"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(yb.YunaBoundaryError, match="symlink"):
        ws.build([ws.artifact(output_path=str(link / "clip.mp4"))])


def test_reject_symlink_file_inside_workspace(ws: Workspace) -> None:
    link = ws.root / "logs" / "alias.jsonl"
    link.symlink_to(ws.logs)
    with pytest.raises(yb.YunaBoundaryError, match="symlink"):
        ws.build(logs_path=link)


@pytest.mark.parametrize("bad", ["", "   ", 5, None])
def test_reject_invalid_path_types(ws: Workspace, bad: Any) -> None:
    with pytest.raises(yb.YunaBoundaryError):
        ws.build(sha256sums_path=bad)


def test_reject_nul_byte(ws: Workspace) -> None:
    with pytest.raises((yb.YunaBoundaryError, ValueError)):
        ws.build(logs_path="logs/a\x00b.jsonl")


def test_reject_bad_config_or_artifacts(ws: Workspace) -> None:
    with pytest.raises(yb.YunaBoundaryError, match="config"):
        yb.build_yuna_handoff(
            {"workspace_root": str(ws.root)},
            drop_id="d",
            batch_id="b",
            artifacts=[],
            sha256sums_path=ws.sums,
            clearance_sheet_path=ws.sheet,
            logs_path=ws.logs,
        )
    with pytest.raises(yb.YunaBoundaryError, match="artifacts"):
        ws.build("not-a-list")
    with pytest.raises(yb.YunaBoundaryError, match="MediaArtifact"):
        ws.build([{"artifact_id": "x"}])


@pytest.mark.parametrize("field", ["drop_id", "batch_id"])
def test_reject_empty_ids(ws: Workspace, field: str) -> None:
    with pytest.raises(yb.YunaBoundaryError, match="invalid Yuna handoff"):
        ws.build(**{field: ""})


# ---------------------------------------------------------------------------
# Windows / raw lore / secret paths
# ---------------------------------------------------------------------------


WINDOWS_PATHS = [
    "C:\\Users\\example\\clip.mp4",
    "c:\\drops\\clip.mp4",
    "D:\\media\\clip.mp4",
    "C:/Users/example/clip.mp4",
    "\\\\server\\share\\clip.mp4",
    "drafts\\drop-001\\clip.mp4",
]

LORE_PATHS = [
    "lore-raw/bible.md",
    "private-lore/characters.md",
    "drafts/LORE-RAW/x.mp4",
    "drafts/Private-Lore/x.mp4",
]

SECRET_PATHS = [
    "secrets/keys.txt",
    ".env",
    "drafts/.env.local",
    "wallet/keypair.json",
    "seed/phrase.txt",
    "drafts/SECRETS/x",
]


@pytest.mark.parametrize("bad", WINDOWS_PATHS + LORE_PATHS + SECRET_PATHS)
def test_reject_forbidden_artifact_output_paths(ws: Workspace, bad: str) -> None:
    with pytest.raises(yb.YunaBoundaryError):
        ws.build([ws.artifact(output_path=bad)])


@pytest.mark.parametrize("bad", WINDOWS_PATHS + LORE_PATHS + SECRET_PATHS)
def test_reject_forbidden_artifact_source_paths(ws: Workspace, bad: str) -> None:
    with pytest.raises(yb.YunaBoundaryError):
        ws.build([ws.artifact(source_path=bad)])


@pytest.mark.parametrize("field", ["sha256sums_path", "clearance_sheet_path", "logs_path"])
@pytest.mark.parametrize(
    "bad",
    ["C:\\drops\\SHA256SUMS", "lore-raw/SHA256SUMS", "private-lore/x", "secrets/x", ".env"],
)
def test_reject_forbidden_manifest_paths(ws: Workspace, field: str, bad: str) -> None:
    with pytest.raises(yb.YunaBoundaryError):
        ws.build(**{field: bad})


def test_reject_absolute_lore_path_inside_workspace(ws: Workspace) -> None:
    lore = ws.root / "lore-raw" / "x.mp4"
    with pytest.raises(yb.YunaBoundaryError, match="forbidden"):
        ws.build([ws.artifact(output_path=str(lore))])


def test_reject_forbidden_write_target(ws: Workspace) -> None:
    manifest = ws.build()
    with pytest.raises(yb.YunaBoundaryError):
        yb.write_yuna_handoff(manifest, ws.root / "secrets" / "handoff.json")
    with pytest.raises(yb.YunaBoundaryError, match="traversal"):
        yb.write_yuna_handoff(manifest, Path("drafts/../handoff.json"))


# ---------------------------------------------------------------------------
# Unsafe artifacts
# ---------------------------------------------------------------------------


def test_reject_blocked_voice_artifact(ws: Workspace) -> None:
    art = ws.artifact(audio_mode="blocked_voice", audio_streams=1)
    with pytest.raises(yb.YunaBoundaryError, match="blocked_voice"):
        ws.build([art])


def test_reject_c2pa_artifact(ws: Workspace) -> None:
    art = ws.artifact(has_c2pa=True)
    with pytest.raises(yb.YunaBoundaryError, match="C2PA"):
        ws.build([art])


def test_reject_unsafe_artifact_among_safe_ones(ws: Workspace) -> None:
    arts = [ws.artifact(), ws.artifact(artifact_id="art-002", has_c2pa=True)]
    with pytest.raises(yb.YunaBoundaryError, match="artifacts\\[1\\]"):
        ws.build(arts)
    arts = [ws.artifact(artifact_id="art-003", audio_mode=AudioMode.BLOCKED_VOICE), ws.artifact()]
    with pytest.raises(yb.YunaBoundaryError, match="artifacts\\[0\\]"):
        ws.build(arts)


def test_silent_and_cleared_music_allowed(ws: Workspace) -> None:
    for mode in ("silent", "cleared_music"):
        assert ws.build([ws.artifact(audio_mode=mode)]).artifacts[0].audio_mode.value == mode


# ---------------------------------------------------------------------------
# Read-only boundary enforcement
# ---------------------------------------------------------------------------


def test_assert_read_only_passes_for_valid(ws: Workspace) -> None:
    assert yb.assert_yuna_read_only(ws.build()) is None


def test_assert_read_only_rejects_non_manifest() -> None:
    with pytest.raises(yb.YunaBoundaryError):
        yb.assert_yuna_read_only({"read_only_boundary": True})


@pytest.mark.parametrize(
    ("flag", "bad"),
    [
        ("read_only_boundary", False),
        ("can_publish", True),
        ("can_spend", True),
        ("can_access_windows", True),
        ("can_access_lore_raw", True),
    ],
)
def test_assert_read_only_detects_each_broken_invariant(
    ws: Workspace, flag: str, bad: bool
) -> None:
    manifest = ws.build()
    # Bypass frozen + schema validation to simulate a tampered in-memory object.
    object.__setattr__(manifest, flag, bad)
    with pytest.raises(yb.YunaBoundaryError, match=flag):
        yb.assert_yuna_read_only(manifest)
    with pytest.raises(yb.YunaBoundaryError, match=flag):
        yb.write_yuna_handoff(manifest, ws.root / "drafts" / "h.json")


def test_schema_itself_refuses_boundary_flags() -> None:
    from fan_agent_mvp.schemas import SchemaError

    base = {
        "drop_id": "d",
        "batch_id": "b",
        "created_at_utc": "2026-12-21T00:00:00Z",
        "artifacts": [],
        "sha256sums_path": "/w/SHA256SUMS",
        "clearance_sheet_path": "/w/c.md",
        "logs_path": "/w/l.jsonl",
    }
    for flag, bad in (("read_only_boundary", False), ("can_publish", True)):
        with pytest.raises(SchemaError):
            YunaHandoffManifest.from_dict({**base, flag: bad})


# ---------------------------------------------------------------------------
# Strict load validation
# ---------------------------------------------------------------------------


def _write_raw(path: Path, data: Any) -> Path:
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_load_rejects_missing_file(ws: Workspace) -> None:
    with pytest.raises(yb.YunaBoundaryError, match="cannot read"):
        yb.load_yuna_handoff(ws.root / "drafts" / "missing.json")


def test_load_rejects_invalid_json(ws: Workspace) -> None:
    target = _write_raw(ws.root / "drafts" / "bad.json", "{not json")
    with pytest.raises(yb.YunaBoundaryError, match="not valid JSON"):
        yb.load_yuna_handoff(target)


def test_load_rejects_non_object_json(ws: Workspace) -> None:
    target = _write_raw(ws.root / "drafts" / "list.json", [1, 2])
    with pytest.raises(yb.YunaBoundaryError, match="object"):
        yb.load_yuna_handoff(target)


def test_load_rejects_unknown_fields(ws: Workspace) -> None:
    data = ws.build().to_dict()
    data["can_post"] = True
    target = _write_raw(ws.root / "drafts" / "extra.json", data)
    with pytest.raises(yb.YunaBoundaryError, match="unknown"):
        yb.load_yuna_handoff(target)


def test_load_rejects_missing_fields(ws: Workspace) -> None:
    data = ws.build().to_dict()
    del data["logs_path"]
    target = _write_raw(ws.root / "drafts" / "missing-field.json", data)
    with pytest.raises(yb.YunaBoundaryError, match="invalid Yuna handoff"):
        yb.load_yuna_handoff(target)


@pytest.mark.parametrize(
    ("flag", "bad"),
    [
        ("read_only_boundary", False),
        ("can_publish", True),
        ("can_spend", True),
        ("can_access_windows", True),
        ("can_access_lore_raw", True),
        ("can_publish", 0),
    ],
)
def test_load_rejects_tampered_boundary_flags(ws: Workspace, flag: str, bad: Any) -> None:
    data = ws.build().to_dict()
    data[flag] = bad
    target = _write_raw(ws.root / "drafts" / "tampered.json", data)
    with pytest.raises(yb.YunaBoundaryError):
        yb.load_yuna_handoff(target)


@pytest.mark.parametrize(
    "overrides",
    [{"audio_mode": "blocked_voice"}, {"has_c2pa": True}],
)
def test_load_rejects_unsafe_artifacts(ws: Workspace, overrides: dict[str, Any]) -> None:
    data = ws.build().to_dict()
    data["artifacts"][0].update(overrides)
    target = _write_raw(ws.root / "drafts" / "unsafe.json", data)
    with pytest.raises(yb.YunaBoundaryError):
        yb.load_yuna_handoff(target)


@pytest.mark.parametrize(
    "bad",
    ["C:\\drops\\clip.mp4", "/srv/lore-raw/clip.mp4", "/srv/secrets/x", "/srv/../clip.mp4"],
)
def test_load_rejects_forbidden_paths(ws: Workspace, bad: str) -> None:
    data = ws.build().to_dict()
    data["artifacts"][0]["output_path"] = bad
    target = _write_raw(ws.root / "drafts" / "badpath.json", data)
    with pytest.raises(yb.YunaBoundaryError):
        yb.load_yuna_handoff(target)


def test_load_rejects_forbidden_manifest_path(ws: Workspace) -> None:
    data = ws.build().to_dict()
    data["clearance_sheet_path"] = str(ws.root / "private-lore" / "c.md")
    target = _write_raw(ws.root / "drafts" / "badsheet.json", data)
    with pytest.raises(yb.YunaBoundaryError):
        yb.load_yuna_handoff(target)


def test_load_rejects_symlink(ws: Workspace) -> None:
    target = ws.root / "drafts" / "real.json"
    yb.write_yuna_handoff(ws.build(), target)
    link = ws.root / "drafts" / "link.json"
    link.symlink_to(target)
    with pytest.raises(yb.YunaBoundaryError, match="symlink"):
        yb.load_yuna_handoff(link)


def test_write_rejects_symlink_target(ws: Workspace) -> None:
    real = ws.root / "drafts" / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = ws.root / "drafts" / "link.json"
    link.symlink_to(real)
    with pytest.raises(yb.YunaBoundaryError, match="symlink"):
        yb.write_yuna_handoff(ws.build(), link)
    assert real.read_text(encoding="utf-8") == "{}"


def test_write_rejects_unsafe_tampered_artifact(ws: Workspace) -> None:
    manifest = ws.build()
    unsafe = dataclasses.replace(manifest.artifacts[0], has_c2pa=True)
    tampered = dataclasses.replace(manifest, artifacts=(unsafe,))
    with pytest.raises(yb.YunaBoundaryError, match="C2PA"):
        yb.write_yuna_handoff(tampered, ws.root / "drafts" / "h.json")


def test_no_temp_files_left_on_failure(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = ws.build()
    folder = ws.root / "drafts"

    def boom(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(yb.YunaBoundaryError, match="cannot write"):
        yb.write_yuna_handoff(manifest, folder / "h.json")
    assert not list(folder.glob(".h.json.tmp-*"))
    assert not (folder / "h.json").exists()


def test_load_yuna_handoff_refuses_symlink_parent_and_dotdot(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "yuna_handoff.json").write_text("{}", encoding="utf-8")

    sym_parent = tmp_path / "sym_parent"
    sym_parent.symlink_to(outside, target_is_directory=True)
    with pytest.raises(yb.YunaBoundaryError, match="symlink"):
        yb.load_yuna_handoff(sym_parent / "yuna_handoff.json")

    traversal = tmp_path / "sub" / ".." / "outside" / "yuna_handoff.json"
    with pytest.raises(yb.YunaBoundaryError, match="traversal"):
        yb.load_yuna_handoff(traversal)
