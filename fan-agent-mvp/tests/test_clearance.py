"""Tests for the fail-closed Mamori clearance module (Slice 5)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from fan_agent_mvp.clearance import (
    AI_DISCLOSURE_MUSIC_PROVIDERS,
    BLOCKED_VOICE_PROVIDERS,
    HELD_MUSIC_PROVIDERS,
    ClearanceError,
    build_provenance_record,
    verify_provenance_parity,
    write_clearance_bundle,
)
from fan_agent_mvp.schemas import ClearanceStatus, RightsAssetEntry, RightsClearanceRecord


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def asset(
    path: str = "clip.mp4",
    kind: str = "video",
    provider: str = "local-render",
    license_ref: str = "LIC-001",
    clearance: ClearanceStatus = ClearanceStatus.CLEARED,
    social: bool = True,
    notes: str = "",
    data: bytes | None = None,
) -> RightsAssetEntry:
    return RightsAssetEntry(
        path=path,
        sha256=sha(data if data is not None else path.encode()),
        asset_kind=kind,
        provider=provider,
        model="model-x",
        model_version="1.0",
        license_ref=license_ref,
        clearance=clearance,
        social_cleared=social,
        notes=notes,
    )


def make_package(tmp_path: Path, files: dict[str, bytes], listed: list[str] | None = None) -> Path:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    lines = []
    for rel, data in files.items():
        target = pkg / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for rel in listed if listed is not None else list(files):
        lines.append(f"{sha(files[rel])}  {rel}")
    sums = pkg / "SHA256SUMS"
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sums


def cleared_asset_for(rel: str, data: bytes, **kw: object) -> RightsAssetEntry:
    return replace(asset(path=rel, data=data, **kw), sha256=sha(data))


# ---------------------------------------------------------------------------
# Constants and defaults
# ---------------------------------------------------------------------------


def test_mamori_rule_constants() -> None:
    assert BLOCKED_VOICE_PROVIDERS == ("fish.audio", "fish audio", "fish_audio")
    assert HELD_MUSIC_PROVIDERS == ("fantasy+", "fantasy plus")
    assert AI_DISCLOSURE_MUSIC_PROVIDERS == ("suno",)


def test_clearance_error_is_value_error() -> None:
    assert issubclass(ClearanceError, ValueError)


def test_default_asset_is_pending_and_record_pending() -> None:
    pending = RightsAssetEntry(
        path="a.mp4",
        sha256=sha(b"a"),
        asset_kind="video",
        provider="local-render",
        model="m",
        model_version="1",
        license_ref="LIC",
    )
    assert pending.clearance == ClearanceStatus.PENDING
    record = build_provenance_record("drop-1", [pending])
    assert record.status == ClearanceStatus.PENDING
    assert record.reviewer == "Mamori"
    assert record.reviewed_at_utc.endswith("Z")


def test_empty_asset_list_is_pending() -> None:
    assert build_provenance_record("drop-empty", []).status == ClearanceStatus.PENDING


def test_all_cleared_assets_yield_cleared() -> None:
    record = build_provenance_record("drop-ok", [asset(), asset(path="still.png", kind="still")])
    assert record.status == ClearanceStatus.CLEARED
    assert record.ai_use_toggle is False


def test_social_cleared_false_blocks_overall_cleared() -> None:
    record = build_provenance_record("drop-soc", [asset(social=False)])
    assert record.status == ClearanceStatus.PENDING


# ---------------------------------------------------------------------------
# Mamori provider rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "provider", ["Fish.audio", "FISH AUDIO", "fish_audio v2", "Fish.Audio Pro"]
)
def test_fish_audio_voice_auto_blocked(provider: str) -> None:
    voice = asset(path="voice.wav", kind="voice", provider=provider)
    record = build_provenance_record("drop-fish", [asset(), voice])
    assert record.assets[1].clearance == ClearanceStatus.BLOCKED
    assert record.assets[1].social_cleared is False
    assert record.status == ClearanceStatus.BLOCKED


def test_fish_audio_in_notes_auto_blocked() -> None:
    voice = asset(path="voice.wav", kind="voice", provider="tts", notes="Generated via Fish Audio")
    record = build_provenance_record("drop-fish-notes", [voice])
    assert record.assets[0].clearance == ClearanceStatus.BLOCKED
    assert record.status == ClearanceStatus.BLOCKED


def test_fish_audio_rule_only_applies_to_voice_assets() -> None:
    music = asset(path="bgm.wav", kind="music", provider="fish.audio")
    record = build_provenance_record("drop-fish-music", [music])
    assert record.assets[0].clearance == ClearanceStatus.CLEARED


@pytest.mark.parametrize("provider", ["Fantasy+", "FANTASY PLUS", "fantasy+ premium"])
def test_fantasy_plus_music_auto_held(provider: str) -> None:
    music = asset(path="bgm.wav", kind="music", provider=provider)
    record = build_provenance_record("drop-fantasy", [asset(), music])
    assert record.assets[1].clearance == ClearanceStatus.HELD
    assert record.assets[1].social_cleared is False
    assert record.status == ClearanceStatus.HELD


def test_fantasy_plus_in_notes_auto_held() -> None:
    music = asset(path="bgm.wav", kind="music", provider="unknown", notes="from Fantasy+ library")
    record = build_provenance_record("drop-fantasy-notes", [music])
    assert record.status == ClearanceStatus.HELD


def test_fantasy_plus_with_cleared_pack_license_not_held() -> None:
    music = asset(
        path="bgm.wav", kind="music", provider="Fantasy+", license_ref="CLEARED-PACK:2026-01"
    )
    record = build_provenance_record("drop-fantasy-pack", [music])
    assert record.assets[0].clearance == ClearanceStatus.CLEARED
    assert record.status == ClearanceStatus.CLEARED


def test_fantasy_plus_with_other_license_prefix_still_held() -> None:
    music = asset(path="bgm.wav", kind="music", provider="Fantasy+", license_ref="cleared-pack:x")
    record = build_provenance_record("drop-fantasy-lower", [music])
    assert record.status == ClearanceStatus.HELD


def test_blocked_beats_held_in_overall_status() -> None:
    record = build_provenance_record(
        "drop-mix",
        [
            asset(path="bgm.wav", kind="music", provider="Fantasy+"),
            asset(path="voice.wav", kind="voice", provider="fish.audio"),
        ],
    )
    assert record.status == ClearanceStatus.BLOCKED


def test_held_beats_pending_in_overall_status() -> None:
    record = build_provenance_record(
        "drop-mix2",
        [
            asset(path="bgm.wav", kind="music", provider="Fantasy+"),
            asset(path="x.mp4", clearance=ClearanceStatus.PENDING, social=False),
        ],
    )
    assert record.status == ClearanceStatus.HELD


def test_suno_music_enables_ai_disclosure() -> None:
    music = asset(path="bgm.wav", kind="music", provider="Suno AI", license_ref="SUNO-PRO-1")
    record = build_provenance_record("drop-suno", [asset(), music])
    assert record.assets[1].requires_ai_disclosure is True
    assert record.ai_use_toggle is True
    assert record.status == ClearanceStatus.CLEARED


def test_suno_in_notes_enables_ai_disclosure() -> None:
    music = asset(path="bgm.wav", kind="music", provider="music-gen", notes="made with suno")
    record = build_provenance_record("drop-suno-notes", [music])
    assert record.ai_use_toggle is True


# ---------------------------------------------------------------------------
# Fail-closed missing provider / license
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "license_ref"), [("", "LIC"), ("prov", ""), (" ", " "), ("", "")]
)
def test_cleared_without_provider_or_license_fails_closed(provider: str, license_ref: str) -> None:
    record = build_provenance_record(
        "drop-missing", [asset(provider=provider, license_ref=license_ref)]
    )
    assert record.assets[0].clearance == ClearanceStatus.PENDING
    assert record.assets[0].social_cleared is False
    assert record.status == ClearanceStatus.PENDING


def test_non_cleared_asset_never_social_cleared() -> None:
    record = build_provenance_record(
        "drop-held", [asset(clearance=ClearanceStatus.HELD, social=True)]
    )
    assert record.assets[0].social_cleared is False
    assert record.status == ClearanceStatus.HELD


def test_invalid_inputs_raise_clearance_error() -> None:
    with pytest.raises(ClearanceError):
        build_provenance_record("", [asset()])
    with pytest.raises(ClearanceError):
        build_provenance_record("drop", [{"path": "x"}])
    with pytest.raises(ClearanceError):
        build_provenance_record("drop", "nope")


# ---------------------------------------------------------------------------
# Bundle writing
# ---------------------------------------------------------------------------


def test_bundle_renders_json_and_one_page_md(tmp_path: Path) -> None:
    record = build_provenance_record(
        "drop-bundle",
        [
            asset(),
            asset(path="bgm.wav", kind="music", provider="Suno", license_ref="SUNO-1"),
            asset(path="voice.wav", kind="voice", provider="Fish.audio"),
        ],
        notes="internal review",
    )
    out = tmp_path / "clearance"
    json_path, md_path = write_clearance_bundle(record, out)
    assert json_path == out.resolve() / "drop-bundle.json"
    assert md_path == out.resolve() / "drop-bundle.md"

    data = json.loads(json_path.read_text(encoding="utf-8"))
    restored = RightsClearanceRecord.from_dict(data)
    assert restored.status == ClearanceStatus.BLOCKED
    assert restored.ai_use_toggle is True
    assert len(restored.assets) == 3

    md = md_path.read_text(encoding="utf-8")
    for needle in (
        "Mamori Pre-Upload Clearance Sheet",
        "drop-bundle",
        "clip.mp4",
        "bgm.wav",
        "voice.wav",
        "Suno",
        "Fish.audio",
        "model-x / 1.0",
        "SUNO-1",
        "BLOCKED",
        "AI use disclosure toggle: YES",
        "Overall verdict: BLOCKED",
        "Upload allowed: NO",
    ):
        assert needle in md, needle
    assert md.count("\n") < 60  # stays a 1-page sheet


def test_bundle_reapplies_rules_to_hand_built_record(tmp_path: Path) -> None:
    sneaky = RightsClearanceRecord(
        drop_id="drop-sneaky",
        status=ClearanceStatus.CLEARED,
        assets=(asset(path="voice.wav", kind="voice", provider="fish audio"),),
    )
    json_path, md_path = write_clearance_bundle(sneaky, tmp_path / "clearance")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["status"] == "blocked"
    assert data["assets"][0]["clearance"] == "blocked"
    assert "Overall verdict: BLOCKED" in md_path.read_text(encoding="utf-8")


def test_bundle_refuses_unsafe_output_dir(tmp_path: Path) -> None:
    record = build_provenance_record("drop-x", [asset()])
    with pytest.raises(ClearanceError):
        write_clearance_bundle(record, tmp_path / ".." / "escape")
    with pytest.raises(ClearanceError):
        write_clearance_bundle(record, tmp_path / "build")


@pytest.mark.parametrize("drop_id", ["../evil", "a/b", "..", ".hidden"])
def test_bundle_refuses_unsafe_drop_id(tmp_path: Path, drop_id: str) -> None:
    record = RightsClearanceRecord(drop_id=drop_id, assets=(asset(),))
    with pytest.raises(ClearanceError):
        write_clearance_bundle(record, tmp_path / "clearance")


def test_bundle_refuses_symlink_output(tmp_path: Path) -> None:
    out = tmp_path / "clearance"
    out.mkdir()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text("{}", encoding="utf-8")
    (out / "drop-link.json").symlink_to(elsewhere)
    record = build_provenance_record("drop-link", [asset()])
    with pytest.raises(ClearanceError):
        write_clearance_bundle(record, out)
    assert elsewhere.read_text(encoding="utf-8") == "{}"


# ---------------------------------------------------------------------------
# SHA256SUMS parity
# ---------------------------------------------------------------------------


def test_parity_passes_for_complete_cleared_package(tmp_path: Path) -> None:
    files = {"clip.mp4": b"video-bytes", "stills/card.png": b"png-bytes"}
    sums = make_package(tmp_path, files)
    record = build_provenance_record(
        "drop-parity",
        [
            cleared_asset_for("clip.mp4", b"video-bytes"),
            cleared_asset_for("stills/card.png", b"png-bytes", kind="still"),
        ],
    )
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is True, errors
    assert errors == []


def test_parity_matches_absolute_asset_paths(tmp_path: Path) -> None:
    sums = make_package(tmp_path, {"clip.mp4": b"v"})
    absolute = str(sums.parent / "clip.mp4")
    record = build_provenance_record("drop-abs", [cleared_asset_for(absolute, b"v")])
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is True, errors


def test_parity_catches_file_in_sums_missing_from_record(tmp_path: Path) -> None:
    files = {"clip.mp4": b"v", "bgm.wav": b"music"}
    sums = make_package(tmp_path, files)
    record = build_provenance_record("drop-unlisted", [cleared_asset_for("clip.mp4", b"v")])
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is False
    assert any("bgm.wav" in e and "missing from provenance" in e for e in errors)


def test_parity_catches_record_asset_missing_from_sums(tmp_path: Path) -> None:
    files = {"clip.mp4": b"v", "extra.png": b"p"}
    sums = make_package(tmp_path, files, listed=["clip.mp4"])
    record = build_provenance_record(
        "drop-extra",
        [cleared_asset_for("clip.mp4", b"v"), cleared_asset_for("extra.png", b"p", kind="still")],
    )
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is False
    assert any("extra.png" in e and "not listed in SHA256SUMS" in e for e in errors)


def test_parity_catches_recorded_hash_mismatch(tmp_path: Path) -> None:
    sums = make_package(tmp_path, {"clip.mp4": b"v"})
    bad = replace(cleared_asset_for("clip.mp4", b"v"), sha256=sha(b"other"))
    record = build_provenance_record("drop-hash", [bad])
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is False
    assert any("provenance differs" in e for e in errors)


def test_parity_catches_on_disk_tampering(tmp_path: Path) -> None:
    sums = make_package(tmp_path, {"clip.mp4": b"v"})
    (sums.parent / "clip.mp4").write_bytes(b"tampered")
    record = build_provenance_record("drop-tamper", [cleared_asset_for("clip.mp4", b"v")])
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is False
    assert any("on-disk sha256 differs" in e for e in errors)


def test_parity_catches_missing_file_on_disk(tmp_path: Path) -> None:
    sums = make_package(tmp_path, {"clip.mp4": b"v"})
    (sums.parent / "clip.mp4").unlink()
    record = build_provenance_record("drop-gone", [cleared_asset_for("clip.mp4", b"v")])
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is False
    assert any("missing on disk" in e for e in errors)


def test_parity_fails_when_asset_not_cleared(tmp_path: Path) -> None:
    sums = make_package(tmp_path, {"voice.wav": b"v"})
    voice = cleared_asset_for("voice.wav", b"v", kind="voice", provider="Fish.audio")
    record = build_provenance_record("drop-voice", [voice])
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is False
    assert any("not cleared for social use" in e for e in errors)


def test_parity_fails_for_hand_built_cleared_fish_record(tmp_path: Path) -> None:
    sums = make_package(tmp_path, {"voice.wav": b"v"})
    voice = cleared_asset_for("voice.wav", b"v", kind="voice", provider="fish_audio")
    sneaky = RightsClearanceRecord(
        drop_id="drop-sneaky2", status=ClearanceStatus.CLEARED, assets=(voice,)
    )
    passed, errors = verify_provenance_parity(sneaky, sums)
    assert passed is False
    assert any("blocked" in e for e in errors)


def test_parity_fails_when_social_cleared_false(tmp_path: Path) -> None:
    sums = make_package(tmp_path, {"clip.mp4": b"v"})
    record = build_provenance_record(
        "drop-nosocial", [cleared_asset_for("clip.mp4", b"v", social=False)]
    )
    passed, _ = verify_provenance_parity(record, sums)
    assert passed is False


def test_parity_fails_on_missing_or_malformed_sums(tmp_path: Path) -> None:
    record = build_provenance_record("drop-nosums", [asset()])
    passed, errors = verify_provenance_parity(record, tmp_path / "SHA256SUMS")
    assert passed is False and errors

    bad = tmp_path / "SHA256SUMS"
    bad.write_text("not-a-hash clip.mp4\n", encoding="utf-8")
    passed, errors = verify_provenance_parity(record, bad)
    assert passed is False
    assert any("malformed" in e for e in errors)


def test_parity_rejects_unsafe_and_duplicate_sums_paths(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "clip.mp4").write_bytes(b"v")
    h = sha(b"v")
    sums = pkg / "SHA256SUMS"
    sums.write_text(f"{h}  clip.mp4\n{h}  ./clip.mp4\n{h}  ../clip.mp4\n", encoding="utf-8")
    record = build_provenance_record("drop-dup", [cleared_asset_for("clip.mp4", b"v")])
    passed, errors = verify_provenance_parity(record, sums)
    assert passed is False
    assert any("duplicate" in e for e in errors)
    assert any("unsafe" in e for e in errors)


def test_no_forbidden_terms_in_module() -> None:
    source = Path(__file__).resolve().parents[1] / "fan_agent_mvp" / "clearance.py"
    text = source.read_text(encoding="utf-8").casefold()
    for term in ("n8n", "grant", "kling", "fairground", "private_key", "seed phrase"):
        assert term not in text, term


def test_verify_provenance_parity_refuses_symlinked_parent_dir(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    data = b"escaped-media-bytes"
    (outside / "clip.mp4").write_bytes(data)

    batch = tmp_path / "batch"
    batch.mkdir()
    (batch / "sub").symlink_to(outside, target_is_directory=True)
    digest = sha(data)
    sums = batch / "SHA256SUMS"
    sums.write_text(f"{digest}  sub/clip.mp4\n", encoding="utf-8")

    rec = build_provenance_record(
        "drop-sym-parent",
        [asset(path="sub/clip.mp4", clearance=ClearanceStatus.CLEARED, social=True)],
    )
    rec = replace(
        rec,
        assets=(replace(rec.assets[0], sha256=digest),),
    )
    ok, errs = verify_provenance_parity(rec, sums)
    assert ok is False
    assert any("symlink" in e.lower() for e in errs)
