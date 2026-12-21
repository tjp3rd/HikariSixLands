"""Unit tests for fan_agent_mvp.schemas."""

from __future__ import annotations

import dataclasses
import json
from enum import Enum
from typing import Any

import pytest

from fan_agent_mvp import schemas as s

SHA_A = "a1" * 32
SHA_B = "0123456789abcdef" * 4
PUBKEY = "4Nd1mYQj6y1Rn1mQ8xT3vKq5wZ2pL7sB9cD4eF6gH8jK"

# Synthetic, non-functional secret-shaped fixtures (never real credentials).
FAKE_HEX_KEY = "deadbeef" * 8
FAKE_BASE58_KEY = "5" * 88
FAKE_BASE58_KEY_87 = "3Kz" + "7" * 84
FAKE_BYTE_ARRAY = "[" + ", ".join(str((i * 7) % 256) for i in range(64)) + "]"
FAKE_PEM = "-----BEGIN " + "PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----"
FAKE_WORDS_12 = " ".join(["apple", "river", "stone", "cloud"] * 3)
FAKE_WORDS_24 = " ".join(["apple", "river", "stone", "cloud"] * 6)
FAKE_API_KEYS = [
    "sk-" + "A1b2C3d4E5",
    "xai-" + "Z9y8X7w6",
    "ghp_" + "Q1w2E3r4T5",
    "github_pat_" + "11ABCDEFG",
    "xoxb-" + "1234-5678-abcd",
]


def artifact_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "artifact_id": "art-001",
        "source_path": "drops/drop-001/shot01.mp4",
        "output_path": "out/drop-001/shot01_clip.mp4",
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
    return data


def rights_asset_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "path": "drops/drop-001/shot01.mp4",
        "sha256": SHA_A,
        "asset_kind": "video",
        "provider": "local",
        "model": "render",
        "model_version": "1.0",
        "license_ref": "internal",
        "clearance": "pending",
        "social_cleared": False,
        "requires_ai_disclosure": False,
        "notes": "",
    }
    data.update(overrides)
    return data


SAMPLES: dict[type, dict[str, Any]] = {
    s.MediaArtifact: artifact_dict(),
    s.DropBatch: {
        "batch_id": "batch-001",
        "drop_id": "drop-001",
        "created_at_utc": "2026-12-21T06:45:00Z",
        "source_origin": "local_fixture",
        "files": [{"path": "drops/drop-001/shot01.mp4", "sha256": SHA_A}],
        "dedup_skipped": 1,
    },
    s.RightsAssetEntry: rights_asset_dict(),
    s.RightsClearanceRecord: {
        "drop_id": "drop-001",
        "reviewer": "Mamori",
        "status": "pending",
        "assets": [rights_asset_dict()],
        "ai_use_toggle": False,
        "notes": "",
        "reviewed_at_utc": "",
    },
    s.LoreGateReceipt: {
        "drop_id": "drop-001",
        "visual_reviewed": True,
        "caption_reviewed": True,
        "elowen_verdict": "PASS",
        "tashika_verdict": "AGREE",
        "flagged_issues": [],
        "reviewed_at_utc": "2026-12-21T06:50:00Z",
    },
    s.YunaHandoffManifest: {
        "drop_id": "drop-001",
        "batch_id": "batch-001",
        "created_at_utc": "2026-12-21T06:55:00Z",
        "artifacts": [artifact_dict(), artifact_dict(artifact_id="art-002", kind="gif")],
        "sha256sums_path": "out/drop-001/SHA256SUMS",
        "clearance_sheet_path": "out/drop-001/clearance/drop-001.md",
        "logs_path": "out/drop-001/logs",
        "read_only_boundary": True,
        "can_publish": False,
        "can_spend": False,
        "can_access_windows": False,
        "can_access_lore_raw": False,
    },
    s.DraftPack: {
        "drop_id": "drop-001",
        "channel": "x",
        "title": "Preview clip",
        "body": "A short craft preview from the 30Tics team.",
        "artifact_ids": ["art-001", "art-002"],
        "author_voice": "the 30Tics team",
        "auto_post": False,
        "ai_disclosure_required": True,
        "created_at_utc": "2026-12-21T07:00:00Z",
    },
    s.RecruitCandidate: {
        "handle": "@example_agent",
        "venue": "public-forum",
        "is_ai_agent": True,
        "active_days": 30,
        "has_verifiable_artifact": True,
        "artifact_url": "https://example.invalid/artifact",
        "spam_flags": [],
        "notes": "",
    },
    s.BetaTippingConfig: {
        "enabled": False,
        "public_recipient_address": "",
        "network": "solana-mainnet",
        "sns_name": "",
        "mamori_approved": False,
        "kotoha_approved": False,
        "leo_approved": False,
        "public_hosting_approved": False,
    },
    s.TelemetryEvent: {
        "timestamp_utc": "2026-12-21T07:05:00Z",
        "drop_id": "drop-001",
        "event_type": "artifact_built",
        "status": "ok",
        "details": {"kind": "clip", "count": 2, "nested": {"ok": True}},
    },
}


# ---------------------------------------------------------------------------
# Basics
# ---------------------------------------------------------------------------


def test_schema_error_is_value_error() -> None:
    assert issubclass(s.SchemaError, ValueError)


@pytest.mark.parametrize(
    ("enum_cls", "expected"),
    [
        (s.ClearanceStatus, {"pending", "cleared", "held", "blocked"}),
        (s.AudioMode, {"silent", "cleared_music", "blocked_voice"}),
        (s.LoreVerdict, {"pending", "PASS", "FAIL"}),
        (s.VerifierVerdict, {"pending", "AGREE", "DISAGREE"}),
        (s.GateDecision, {"approved", "blocked", "pending"}),
    ],
)
def test_enum_values(enum_cls: type[Enum], expected: set[str]) -> None:
    assert issubclass(enum_cls, str)
    assert issubclass(enum_cls, Enum)
    assert {member.value for member in enum_cls} == expected


def test_enum_member_names() -> None:
    assert s.ClearanceStatus.PENDING.value == "pending"
    assert s.AudioMode.BLOCKED_VOICE.value == "blocked_voice"
    assert s.LoreVerdict.PASS.value == "PASS"
    assert s.VerifierVerdict.DISAGREE.value == "DISAGREE"
    assert s.GateDecision.APPROVED.value == "approved"


# ---------------------------------------------------------------------------
# Round trips
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda c: c.__name__)
def test_round_trip_through_json(cls: type) -> None:
    obj = cls.from_dict(SAMPLES[cls])
    as_dict = obj.to_dict()
    encoded = json.dumps(as_dict)
    again = cls.from_dict(json.loads(encoded))
    assert again == obj
    assert again.to_dict() == as_dict


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda c: c.__name__)
def test_dataclasses_are_frozen(cls: type) -> None:
    obj = cls.from_dict(SAMPLES[cls])
    assert dataclasses.is_dataclass(obj)
    first = dataclasses.fields(obj)[0].name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(obj, first, "changed")


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda c: c.__name__)
def test_unknown_field_rejected(cls: type) -> None:
    data = dict(SAMPLES[cls])
    data["unexpected_field"] = 1
    with pytest.raises(s.SchemaError, match="unknown field"):
        cls.from_dict(data)


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda c: c.__name__)
def test_non_object_input_rejected(cls: type) -> None:
    with pytest.raises(s.SchemaError):
        cls.from_dict(["not", "an", "object"])


def test_to_dict_is_plain_json_types() -> None:
    manifest = s.YunaHandoffManifest.from_dict(SAMPLES[s.YunaHandoffManifest])
    data = manifest.to_dict()
    assert isinstance(data["artifacts"], list)
    assert isinstance(data["artifacts"][0], dict)
    assert data["artifacts"][0]["audio_mode"] == "silent"
    record = s.RightsClearanceRecord.from_dict(SAMPLES[s.RightsClearanceRecord])
    assert record.to_dict()["status"] == "pending"
    assert record.to_dict()["assets"][0]["clearance"] == "pending"


def test_enums_are_coerced_from_strings() -> None:
    art = s.MediaArtifact.from_dict(artifact_dict(audio_mode="cleared_music"))
    assert art.audio_mode is s.AudioMode.CLEARED_MUSIC
    entry = s.RightsAssetEntry.from_dict(rights_asset_dict(clearance="held"))
    assert entry.clearance is s.ClearanceStatus.HELD


def test_nested_instances_accepted_directly() -> None:
    art = s.MediaArtifact.from_dict(artifact_dict())
    data = dict(SAMPLES[s.YunaHandoffManifest])
    data["artifacts"] = (art,)
    manifest = s.YunaHandoffManifest.from_dict(data)
    assert manifest.artifacts == (art,)


def test_defaults_are_fail_closed() -> None:
    entry = s.RightsAssetEntry.from_dict(
        {k: v for k, v in rights_asset_dict().items() if k in {
            "path", "sha256", "asset_kind", "provider", "model", "model_version", "license_ref"
        }}
    )
    assert entry.clearance is s.ClearanceStatus.PENDING
    assert entry.social_cleared is False
    record = s.RightsClearanceRecord(drop_id="drop-001")
    assert record.reviewer == "Mamori"
    assert record.status is s.ClearanceStatus.PENDING
    assert record.assets == ()
    receipt = s.LoreGateReceipt(drop_id="drop-001")
    assert receipt.elowen_verdict is s.LoreVerdict.PENDING
    assert receipt.tashika_verdict is s.VerifierVerdict.PENDING
    draft = s.DraftPack(drop_id="drop-001", channel="discord", title="t", body="b", artifact_ids=())
    assert draft.author_voice == "the 30Tics team"
    assert draft.auto_post is False
    tip = s.BetaTippingConfig()
    assert tip.enabled is False
    assert tip.public_recipient_address == ""
    assert tip.network == "solana-mainnet"
    batch = s.DropBatch("b", "d", "2026-12-21T00:00:00Z", "windows_pull", [])
    assert batch.dedup_skipped == 0
    assert batch.files == ()


# ---------------------------------------------------------------------------
# Field validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "movie"},
        {"sha256": SHA_A.upper()},
        {"sha256": "abc"},
        {"size_bytes": -1},
        {"size_bytes": True},
        {"size_bytes": 1.5},
        {"audio_mode": "loud"},
        {"audio_streams": -1},
        {"has_c2pa": "no"},
        {"width": 0},
        {"height": -5},
        {"duration_sec": -0.1},
        {"duration_sec": float("nan")},
        {"duration_sec": "3"},
        {"artifact_id": ""},
        {"output_path": 5},
    ],
)
def test_media_artifact_rejects_invalid(overrides: dict[str, Any]) -> None:
    with pytest.raises(s.SchemaError):
        s.MediaArtifact.from_dict(artifact_dict(**overrides))


def test_media_artifact_accepts_all_kinds_and_int_duration() -> None:
    for kind in ("clip", "gif", "thumbnail", "preview"):
        assert s.MediaArtifact.from_dict(artifact_dict(kind=kind)).kind == kind
    art = s.MediaArtifact.from_dict(artifact_dict(duration_sec=4))
    assert art.duration_sec == 4.0
    assert isinstance(art.duration_sec, float)


def test_drop_batch_validation() -> None:
    base = SAMPLES[s.DropBatch]
    with pytest.raises(s.SchemaError, match="source_origin"):
        s.DropBatch.from_dict({**base, "source_origin": "cloud_drive"})
    with pytest.raises(s.SchemaError, match="files"):
        s.DropBatch.from_dict({**base, "files": ["not-an-object"]})
    with pytest.raises(s.SchemaError, match="dedup_skipped"):
        s.DropBatch.from_dict({**base, "dedup_skipped": -1})


def test_rights_validation() -> None:
    with pytest.raises(s.SchemaError, match="asset_kind"):
        s.RightsAssetEntry.from_dict(rights_asset_dict(asset_kind="image"))
    for kind in ("video", "still", "music", "voice", "sfx", "font", "3d"):
        assert s.RightsAssetEntry.from_dict(rights_asset_dict(asset_kind=kind)).asset_kind == kind
    with pytest.raises(s.SchemaError, match="clearance"):
        s.RightsAssetEntry.from_dict(rights_asset_dict(clearance="approved"))
    with pytest.raises(s.SchemaError, match="status"):
        s.RightsClearanceRecord.from_dict({**SAMPLES[s.RightsClearanceRecord], "status": "ok"})
    with pytest.raises(s.SchemaError, match="assets"):
        s.RightsClearanceRecord.from_dict({**SAMPLES[s.RightsClearanceRecord], "assets": [1]})


def test_lore_receipt_validation() -> None:
    base = SAMPLES[s.LoreGateReceipt]
    with pytest.raises(s.SchemaError, match="elowen_verdict"):
        s.LoreGateReceipt.from_dict({**base, "elowen_verdict": "pass"})
    with pytest.raises(s.SchemaError, match="tashika_verdict"):
        s.LoreGateReceipt.from_dict({**base, "tashika_verdict": "PASS"})
    with pytest.raises(s.SchemaError, match="flagged_issues"):
        s.LoreGateReceipt.from_dict({**base, "flagged_issues": "issue"})
    with pytest.raises(s.SchemaError, match="visual_reviewed"):
        s.LoreGateReceipt.from_dict({**base, "visual_reviewed": 1})


def test_draft_pack_channel_validation() -> None:
    base = SAMPLES[s.DraftPack]
    for channel in ("x", "youtube", "discord"):
        assert s.DraftPack.from_dict({**base, "channel": channel}).channel == channel
    with pytest.raises(s.SchemaError, match="channel"):
        s.DraftPack.from_dict({**base, "channel": "tiktok"})
    with pytest.raises(s.SchemaError, match="artifact_ids"):
        s.DraftPack.from_dict({**base, "artifact_ids": [1]})


def test_recruit_candidate_validation() -> None:
    base = SAMPLES[s.RecruitCandidate]
    with pytest.raises(s.SchemaError, match="active_days"):
        s.RecruitCandidate.from_dict({**base, "active_days": -1})
    with pytest.raises(s.SchemaError, match="is_ai_agent"):
        s.RecruitCandidate.from_dict({**base, "is_ai_agent": "yes"})
    with pytest.raises(s.SchemaError, match="handle"):
        s.RecruitCandidate.from_dict({**base, "handle": ""})


def test_telemetry_event_validation() -> None:
    base = SAMPLES[s.TelemetryEvent]
    with pytest.raises(s.SchemaError, match="details"):
        s.TelemetryEvent.from_dict({**base, "details": ["x"]})
    with pytest.raises(s.SchemaError, match="event_type"):
        s.TelemetryEvent.from_dict({**base, "event_type": ""})


def test_draft_pack_field_order_and_required_fields() -> None:
    names = [f.name for f in dataclasses.fields(s.DraftPack)]
    assert names[:2] == ["drop_id", "author_voice"]
    with pytest.raises(s.SchemaError, match="missing or invalid"):
        s.DraftPack.from_dict({"drop_id": "drop-001"})
    draft = s.DraftPack(drop_id="drop-001", channel="x", title="t", body="b", artifact_ids=["a"])
    assert draft.artifact_ids == ("a",)


def test_missing_required_field_raises_schema_error() -> None:
    data = artifact_dict()
    del data["sha256"]
    with pytest.raises(s.SchemaError, match="missing or invalid"):
        s.MediaArtifact.from_dict(data)


# ---------------------------------------------------------------------------
# Secret guard
# ---------------------------------------------------------------------------


def _assert_rejected_without_echo(text: str, field_name: str = "body") -> None:
    with pytest.raises(s.SchemaError) as excinfo:
        s.assert_no_secrets(text, field_name)
    message = str(excinfo.value)
    assert field_name in message
    assert text not in message


def test_secret_guard_allows_clean_text() -> None:
    s.assert_no_secrets("A short craft preview from the 30Tics team.", "body")
    s.assert_no_secrets("", "body")
    s.assert_no_secrets(SHA_A, "sha256")
    s.assert_no_secrets(PUBKEY, "public_recipient_address")
    s.assert_no_secrets("task-list and risk-review notes", "notes")
    s.assert_no_secrets("[1, 2, 3]", "details")


def test_secret_guard_rejects_non_string() -> None:
    with pytest.raises(s.SchemaError, match="must be a string"):
        s.assert_no_secrets(123, "body")


@pytest.mark.parametrize(
    "text",
    [
        FAKE_PEM,
        FAKE_PEM.lower(),
        "-----BEGIN RSA " + "PRIVATE KEY-----",
        "-----BEGIN EC " + "PRIVATE KEY-----",
    ],
)
def test_secret_guard_rejects_pem(text: str) -> None:
    _assert_rejected_without_echo(text)


@pytest.mark.parametrize(
    "text",
    [
        f"private key: {FAKE_HEX_KEY}",
        f"secret={FAKE_HEX_KEY}",
        f"keypair {FAKE_HEX_KEY.upper()}",
    ],
)
def test_secret_guard_rejects_hex_key_with_context(text: str) -> None:
    _assert_rejected_without_echo(text)


def test_secret_guard_rejects_hex_key_when_field_name_is_key_context() -> None:
    _assert_rejected_without_echo(FAKE_HEX_KEY, "private_key")


def test_secret_guard_allows_bare_sha256_digest() -> None:
    s.assert_no_secrets(FAKE_HEX_KEY, "sha256")
    s.assert_no_secrets(f"output sha256 {SHA_B}", "notes")


@pytest.mark.parametrize("text", [FAKE_BASE58_KEY, FAKE_BASE58_KEY_87, f"key {FAKE_BASE58_KEY}."])
def test_secret_guard_rejects_base58_private_key(text: str) -> None:
    _assert_rejected_without_echo(text)


def test_secret_guard_rejects_byte_array_private_key() -> None:
    _assert_rejected_without_echo(FAKE_BYTE_ARRAY)
    _assert_rejected_without_echo(FAKE_BYTE_ARRAY.replace(", ", ","))


def test_secret_guard_allows_short_or_invalid_byte_arrays() -> None:
    s.assert_no_secrets("[" + ", ".join(["1"] * 32) + "]", "details")
    s.assert_no_secrets("[" + ", ".join(["999"] * 64) + "]", "details")


@pytest.mark.parametrize(
    "text",
    [
        "my seed phrase is stored elsewhere",
        "Recovery Phrase",
        "wallet MNEMONIC",
        f"seed: {FAKE_WORDS_12}",
        f"mnemonic = {FAKE_WORDS_24}",
        f"phrase {FAKE_WORDS_12}",
    ],
)
def test_secret_guard_rejects_seed_markers(text: str) -> None:
    _assert_rejected_without_echo(text)


@pytest.mark.parametrize("text", FAKE_API_KEYS)
def test_secret_guard_rejects_api_key_prefixes(text: str) -> None:
    _assert_rejected_without_echo(text)
    _assert_rejected_without_echo(f"token is {text} ok")


@pytest.mark.parametrize(
    "secret",
    [FAKE_PEM, f"private key {FAKE_HEX_KEY}", FAKE_BASE58_KEY, FAKE_BYTE_ARRAY, "seed phrase",
     FAKE_API_KEYS[0]],
)
def test_draft_pack_rejects_secrets_in_title_and_body(secret: str) -> None:
    base = SAMPLES[s.DraftPack]
    with pytest.raises(s.SchemaError, match="title"):
        s.DraftPack.from_dict({**base, "title": f"Preview {secret}"})
    with pytest.raises(s.SchemaError, match="body"):
        s.DraftPack.from_dict({**base, "body": f"Preview {secret}"})


def test_nested_secret_scan_in_batch_files_and_telemetry() -> None:
    with pytest.raises(s.SchemaError, match="files"):
        s.DropBatch.from_dict(
            {**SAMPLES[s.DropBatch], "files": [{"note": f"private key {FAKE_HEX_KEY}"}]}
        )
    with pytest.raises(s.SchemaError, match="details"):
        s.TelemetryEvent.from_dict(
            {**SAMPLES[s.TelemetryEvent], "details": {"outer": [{"v": FAKE_API_KEYS[1]}]}}
        )
    with pytest.raises(s.SchemaError, match="notes"):
        s.RightsAssetEntry.from_dict(rights_asset_dict(notes="mnemonic"))


# ---------------------------------------------------------------------------
# Boundary enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("read_only_boundary", False),
        ("can_publish", True),
        ("can_spend", True),
        ("can_access_windows", True),
        ("can_access_lore_raw", True),
    ],
)
def test_yuna_manifest_boundary_enforced(flag: str, value: bool) -> None:
    with pytest.raises(s.SchemaError, match=flag):
        s.YunaHandoffManifest.from_dict({**SAMPLES[s.YunaHandoffManifest], flag: value})


def test_yuna_manifest_boundary_flags_must_be_bool() -> None:
    with pytest.raises(s.SchemaError, match="can_publish"):
        s.YunaHandoffManifest.from_dict({**SAMPLES[s.YunaHandoffManifest], "can_publish": 0})


def test_yuna_manifest_defaults_are_read_only() -> None:
    data = {
        k: v
        for k, v in SAMPLES[s.YunaHandoffManifest].items()
        if not k.startswith("can_") and k != "read_only_boundary"
    }
    manifest = s.YunaHandoffManifest.from_dict(data)
    assert manifest.read_only_boundary is True
    assert not any(
        (manifest.can_publish, manifest.can_spend, manifest.can_access_windows,
         manifest.can_access_lore_raw)
    )
    assert all(isinstance(a, s.MediaArtifact) for a in manifest.artifacts)


def test_yuna_manifest_rejects_bad_artifact() -> None:
    with pytest.raises(s.SchemaError):
        s.YunaHandoffManifest.from_dict(
            {**SAMPLES[s.YunaHandoffManifest], "artifacts": [artifact_dict(kind="bad")]}
        )


@pytest.mark.parametrize("value", [True, 1, "false", None])
def test_draft_pack_refuses_auto_post(value: Any) -> None:
    with pytest.raises(s.SchemaError):
        s.DraftPack.from_dict({**SAMPLES[s.DraftPack], "auto_post": value})


# ---------------------------------------------------------------------------
# Beta tipping config
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("network", ["solana-devnet", "solana-testnet", "ethereum", ""])
def test_tipping_rejects_other_networks(network: str) -> None:
    with pytest.raises(s.SchemaError, match="network"):
        s.BetaTippingConfig(network=network)


@pytest.mark.parametrize(
    "secret",
    [FAKE_BASE58_KEY, FAKE_BYTE_ARRAY, f"private key {FAKE_HEX_KEY}", FAKE_PEM, "seed phrase"],
)
def test_tipping_rejects_secret_recipient(secret: str) -> None:
    with pytest.raises(s.SchemaError, match="public_recipient_address") as excinfo:
        s.BetaTippingConfig(public_recipient_address=secret)
    assert secret not in str(excinfo.value)


def test_tipping_rejects_non_address_recipient() -> None:
    with pytest.raises(s.SchemaError, match="base58 Solana public address"):
        s.BetaTippingConfig(public_recipient_address="<PLACEHOLDER ADDRESS>")
    with pytest.raises(s.SchemaError):
        s.BetaTippingConfig(public_recipient_address="0OIl" + "1" * 30)


def test_tipping_accepts_public_address_placeholder() -> None:
    cfg = s.BetaTippingConfig(public_recipient_address=PUBKEY)
    assert cfg.public_recipient_address == PUBKEY
    assert cfg.enabled is False


def test_tipping_enabled_requires_address_and_all_approvals() -> None:
    approved = {
        "public_recipient_address": PUBKEY,
        "mamori_approved": True,
        "kotoha_approved": True,
        "leo_approved": True,
        "public_hosting_approved": True,
    }
    assert s.BetaTippingConfig(enabled=True, **approved).enabled is True
    missing_flags = (
        "mamori_approved",
        "kotoha_approved",
        "leo_approved",
        "public_hosting_approved",
    )
    for missing in missing_flags:
        with pytest.raises(s.SchemaError, match="enabled requires"):
            s.BetaTippingConfig(enabled=True, **{**approved, missing: False})
    with pytest.raises(s.SchemaError, match="enabled requires"):
        s.BetaTippingConfig(enabled=True, **{**approved, "public_recipient_address": ""})
    with pytest.raises(s.SchemaError, match="enabled"):
        s.BetaTippingConfig(enabled="yes")


def test_tipping_default_round_trip_json() -> None:
    cfg = s.BetaTippingConfig()
    assert s.BetaTippingConfig.from_dict(json.loads(json.dumps(cfg.to_dict()))) == cfg
