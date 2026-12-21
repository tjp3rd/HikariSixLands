"""Unit tests for the four-gate release check."""

from __future__ import annotations

import dataclasses

import pytest

from fan_agent_mvp.four_gate import (
    AUTHOR_VOICE,
    BANNED_ENGAGEMENT_PHRASES,
    FourGateReport,
    evaluate_four_gates,
)
from fan_agent_mvp.schemas import (
    AudioMode,
    ClearanceStatus,
    DraftPack,
    GateDecision,
    LoreGateReceipt,
    LoreVerdict,
    MediaArtifact,
    RightsAssetEntry,
    RightsClearanceRecord,
    VerifierVerdict,
)

DROP = "drop-001"
SHA_A = "a" * 64
SHA_B = "b" * 64

APPROVED = GateDecision.APPROVED
BLOCKED = GateDecision.BLOCKED
PENDING = GateDecision.PENDING


def make_lore(**overrides):
    data = dict(
        drop_id=DROP,
        visual_reviewed=True,
        caption_reviewed=True,
        elowen_verdict=LoreVerdict.PASS,
        tashika_verdict=VerifierVerdict.AGREE,
        flagged_issues=(),
    )
    data.update(overrides)
    return LoreGateReceipt(**data)


def make_asset(**overrides):
    data = dict(
        path="out/clip.mp4",
        sha256=SHA_A,
        asset_kind="video",
        provider="local",
        model="",
        model_version="",
        license_ref="owner-original",
        clearance=ClearanceStatus.CLEARED,
        social_cleared=True,
    )
    data.update(overrides)
    return RightsAssetEntry(**data)


def make_rights(**overrides):
    data = dict(
        drop_id=DROP,
        status=ClearanceStatus.CLEARED,
        assets=(make_asset(),),
        ai_use_toggle=False,
    )
    data.update(overrides)
    return RightsClearanceRecord(**data)


def make_draft(**overrides):
    data = dict(
        drop_id=DROP,
        channel="x",
        title="New clip",
        body="A new craft clip from the studio.",
        artifact_ids=("clip-1",),
    )
    data.update(overrides)
    return DraftPack(**data)


def make_artifact(**overrides):
    data = dict(
        artifact_id="clip-1",
        source_path="in/clip.mp4",
        output_path="out/clip.mp4",
        kind="clip",
        sha256=SHA_B,
        size_bytes=1024,
        audio_mode=AudioMode.SILENT,
        audio_streams=0,
        has_c2pa=False,
        width=1280,
        height=720,
        duration_sec=3.0,
    )
    data.update(overrides)
    return MediaArtifact(**data)


def run(**overrides):
    kwargs = dict(
        drop_id=DROP,
        lore_receipt=make_lore(),
        rights_record=make_rights(),
        draft=make_draft(),
        artifacts=(make_artifact(),),
        leo_approved=True,
        sha256sums_verified=True,
        allow_paid=False,
    )
    kwargs.update(overrides)
    return evaluate_four_gates(**kwargs)


def force(obj, **attrs):
    """Bypass frozen-schema validation to simulate tampered/hand-built inputs."""
    for key, value in attrs.items():
        object.__setattr__(obj, key, value)
    return obj


# --- happy path -------------------------------------------------------------


def test_all_gates_approved():
    report = run()
    assert report.gate1_lore is APPROVED
    assert report.gate2_rights is APPROVED
    assert report.gate3_platform is APPROVED
    assert report.gate4_owner is APPROVED
    assert report.overall is APPROVED
    assert report.ready_for_leo_publish is True
    assert report.reasons == ()
    assert report.drop_id == DROP


def test_report_is_frozen_and_serializable():
    report = run()
    with pytest.raises(dataclasses.FrozenInstanceError):
        report.overall = BLOCKED
    data = report.to_dict()
    assert data == {
        "drop_id": DROP,
        "gate1_lore": "approved",
        "gate2_rights": "approved",
        "gate3_platform": "approved",
        "gate4_owner": "approved",
        "overall": "approved",
        "reasons": [],
        "ready_for_leo_publish": True,
    }
    assert isinstance(report.reasons, tuple)


def test_report_rejects_ready_without_overall_approval():
    with pytest.raises(ValueError):
        FourGateReport(
            drop_id=DROP,
            gate1_lore=PENDING,
            gate2_rights=APPROVED,
            gate3_platform=APPROVED,
            gate4_owner=PENDING,
            overall=PENDING,
            reasons=(),
            ready_for_leo_publish=True,
        )


# --- Gate 1 lore ------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"visual_reviewed": False},
        {"caption_reviewed": False},
        {"elowen_verdict": LoreVerdict.PENDING},
        {"tashika_verdict": VerifierVerdict.PENDING},
        {"visual_reviewed": False, "caption_reviewed": False},
    ],
)
def test_gate1_pending_when_review_incomplete(overrides):
    report = run(lore_receipt=make_lore(**overrides))
    assert report.gate1_lore is PENDING
    assert report.gate4_owner is PENDING
    assert report.overall is PENDING
    assert report.ready_for_leo_publish is False
    assert any(r.startswith("gate1:") for r in report.reasons)


@pytest.mark.parametrize(
    "overrides",
    [
        {"elowen_verdict": LoreVerdict.FAIL},
        {"tashika_verdict": VerifierVerdict.DISAGREE},
        {"flagged_issues": ("spoiler in caption",)},
        {"elowen_verdict": LoreVerdict.FAIL, "visual_reviewed": False},
    ],
)
def test_gate1_blocked_on_lore_failure(overrides):
    report = run(lore_receipt=make_lore(**overrides))
    assert report.gate1_lore is BLOCKED
    assert report.gate4_owner is BLOCKED
    assert report.overall is BLOCKED
    assert report.ready_for_leo_publish is False


def test_gate1_drop_id_mismatch_blocks():
    report = run(lore_receipt=make_lore(drop_id="other-drop"))
    assert report.gate1_lore is BLOCKED


# --- Gate 2 rights ----------------------------------------------------------


def test_gate2_pending_record_status():
    report = run(rights_record=make_rights(status=ClearanceStatus.PENDING))
    assert report.gate2_rights is PENDING
    assert report.overall is PENDING


@pytest.mark.parametrize("status", [ClearanceStatus.BLOCKED, ClearanceStatus.HELD])
def test_gate2_blocked_record_status(status):
    report = run(rights_record=make_rights(status=status))
    assert report.gate2_rights is BLOCKED
    assert report.gate4_owner is BLOCKED
    assert report.overall is BLOCKED


@pytest.mark.parametrize("clearance", [ClearanceStatus.BLOCKED, ClearanceStatus.HELD])
def test_gate2_blocked_asset_clearance(clearance):
    assets = (make_asset(), make_asset(path="out/music.wav", asset_kind="music",
                                       clearance=clearance))
    report = run(rights_record=make_rights(assets=assets))
    assert report.gate2_rights is BLOCKED
    assert report.overall is BLOCKED


def test_gate2_pending_asset_clearance():
    assets = (make_asset(), make_asset(path="out/font.ttf", asset_kind="font",
                                       clearance=ClearanceStatus.PENDING))
    report = run(rights_record=make_rights(assets=assets))
    assert report.gate2_rights is PENDING


def test_gate2_pending_when_asset_not_social_cleared():
    report = run(rights_record=make_rights(assets=(make_asset(social_cleared=False),)))
    assert report.gate2_rights is PENDING
    assert report.overall is PENDING


def test_gate2_pending_when_no_assets():
    report = run(rights_record=make_rights(assets=()))
    assert report.gate2_rights is PENDING


def test_gate2_pending_when_sha256sums_not_verified():
    report = run(sha256sums_verified=False)
    assert report.gate2_rights is PENDING
    assert report.gate4_owner is PENDING
    assert report.overall is PENDING
    assert report.ready_for_leo_publish is False


def test_gate2_drop_id_mismatch_blocks():
    report = run(rights_record=make_rights(drop_id="other-drop"))
    assert report.gate2_rights is BLOCKED


def test_gate2_defaults_are_fail_closed():
    report = evaluate_four_gates(
        drop_id=DROP,
        lore_receipt=make_lore(),
        rights_record=make_rights(),
        draft=make_draft(),
        artifacts=(make_artifact(),),
    )
    assert report.gate2_rights is PENDING  # sha256sums_verified defaults False
    assert report.gate4_owner is PENDING  # leo_approved defaults False
    assert report.overall is PENDING


# --- Gate 3 platform --------------------------------------------------------


def test_gate3_blocks_paid():
    report = run(allow_paid=True)
    assert report.gate3_platform is BLOCKED
    assert report.overall is BLOCKED


def test_gate3_blocks_auto_post():
    report = run(draft=force(make_draft(), auto_post=True))
    assert report.gate3_platform is BLOCKED
    assert report.overall is BLOCKED


@pytest.mark.parametrize("voice", ["Yuna", "the 30tics team", "LEO", ""])
def test_gate3_blocks_wrong_author_voice(voice):
    report = run(draft=force(make_draft(), author_voice=voice))
    assert report.gate3_platform is BLOCKED


def test_author_voice_constant():
    assert AUTHOR_VOICE == "the 30Tics team"
    assert make_draft().author_voice == AUTHOR_VOICE


@pytest.mark.parametrize("phrase", BANNED_ENGAGEMENT_PHRASES)
def test_gate3_blocks_banned_engagement_phrasing(phrase):
    report = run(draft=make_draft(body=f"Hey fans, {phrase} and share!"))
    assert report.gate3_platform is BLOCKED
    assert report.overall is BLOCKED
    assert any("banned engagement" in r for r in report.reasons)


@pytest.mark.parametrize(
    "body",
    [
        "MASS DM everyone now",
        "follow-for-follow please",
        "Follow For Follow",
        "#F4F",
        "like4like?",
        "join our Engagement_Pod",
    ],
)
def test_gate3_banned_phrasing_variants(body):
    assert run(draft=make_draft(body=body)).gate3_platform is BLOCKED


@pytest.mark.parametrize(
    "body",
    [
        "A calm craft note. Questions welcome in replies.",
        "The f4fx lens test and like4likesomething words are not matches.",
        "Send us feedback any time.",
    ],
)
def test_gate3_allows_clean_body(body):
    assert run(draft=make_draft(body=body)).gate3_platform is APPROVED


def test_gate3_blocks_c2pa():
    report = run(artifacts=(make_artifact(has_c2pa=True),))
    assert report.gate3_platform is BLOCKED
    assert report.overall is BLOCKED
    assert any("C2PA" in r for r in report.reasons)


def test_gate3_blocks_audio_leak_on_silent_artifact():
    report = run(artifacts=(make_artifact(audio_mode=AudioMode.SILENT, audio_streams=1),))
    assert report.gate3_platform is BLOCKED
    assert report.overall is BLOCKED
    assert any("audio stream" in r for r in report.reasons)


def test_gate3_blocks_blocked_voice():
    report = run(artifacts=(make_artifact(audio_mode=AudioMode.BLOCKED_VOICE, audio_streams=1),))
    assert report.gate3_platform is BLOCKED


def test_gate3_blocks_when_one_of_many_artifacts_bad():
    artifacts = (
        make_artifact(),
        make_artifact(artifact_id="gif-1", kind="gif", has_c2pa=True),
    )
    draft = make_draft(artifact_ids=("clip-1", "gif-1"))
    assert run(artifacts=artifacts, draft=draft).gate3_platform is BLOCKED


def test_gate3_allows_cleared_music_with_audio_stream():
    artifact = make_artifact(audio_mode=AudioMode.CLEARED_MUSIC, audio_streams=1)
    rights = make_rights(
        assets=(make_asset(), make_asset(path="out/music.wav", asset_kind="music")),
        ai_use_toggle=True,
    )
    report = run(artifacts=(artifact,), rights_record=rights,
                 draft=make_draft(ai_disclosure_required=True))
    assert report.gate3_platform is APPROVED
    assert report.overall is APPROVED


def test_gate3_ai_disclosure_mismatch_blocks():
    rights = make_rights(ai_use_toggle=True)
    report = run(rights_record=rights, draft=make_draft(ai_disclosure_required=False))
    assert report.gate3_platform is BLOCKED
    assert report.gate4_owner is BLOCKED
    assert report.overall is BLOCKED
    assert any("ai_disclosure_required" in r for r in report.reasons)


def test_gate3_asset_level_ai_disclosure_mismatch_blocks():
    rights = make_rights(assets=(make_asset(requires_ai_disclosure=True),))
    report = run(rights_record=rights, draft=make_draft(ai_disclosure_required=False))
    assert report.gate3_platform is BLOCKED


def test_gate3_ai_disclosure_present_passes():
    rights = make_rights(ai_use_toggle=True)
    report = run(rights_record=rights, draft=make_draft(ai_disclosure_required=True))
    assert report.gate3_platform is APPROVED
    assert report.overall is APPROVED


def test_gate3_disclosure_without_ai_use_is_allowed():
    report = run(draft=make_draft(ai_disclosure_required=True))
    assert report.gate3_platform is APPROVED


def test_gate3_pending_without_artifacts():
    report = run(artifacts=(), draft=make_draft(artifact_ids=()))
    assert report.gate3_platform is PENDING
    assert report.overall is PENDING


def test_gate3_pending_when_draft_references_unknown_artifact():
    report = run(draft=make_draft(artifact_ids=("clip-1", "missing-9")))
    assert report.gate3_platform is PENDING


def test_gate3_drop_id_mismatch_blocks():
    report = run(draft=make_draft(drop_id="other-drop"))
    assert report.gate3_platform is BLOCKED


# --- Gate 4 owner -----------------------------------------------------------


def test_gate4_pending_without_leo_approval():
    report = run(leo_approved=False)
    assert report.gate1_lore is APPROVED
    assert report.gate2_rights is APPROVED
    assert report.gate3_platform is APPROVED
    assert report.gate4_owner is PENDING
    assert report.overall is PENDING
    assert report.ready_for_leo_publish is False
    assert "gate4: LEO has not approved" in report.reasons


def test_gate4_blocked_when_earlier_gate_blocked_even_with_leo_approval():
    report = run(leo_approved=True, allow_paid=True)
    assert report.gate4_owner is BLOCKED
    assert report.overall is BLOCKED


def test_gate4_pending_when_earlier_gate_pending_even_with_leo_approval():
    report = run(leo_approved=True, lore_receipt=make_lore(caption_reviewed=False))
    assert report.gate4_owner is PENDING
    assert report.overall is PENDING


def test_blocked_dominates_pending_in_overall():
    report = run(
        leo_approved=False,
        lore_receipt=make_lore(caption_reviewed=False),
        artifacts=(make_artifact(has_c2pa=True),),
    )
    assert report.gate1_lore is PENDING
    assert report.gate3_platform is BLOCKED
    assert report.overall is BLOCKED


# --- input validation -------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"drop_id": ""},
        {"drop_id": 5},
        {"lore_receipt": {}},
        {"rights_record": None},
        {"draft": "draft"},
        {"artifacts": "clip"},
        {"artifacts": ({"artifact_id": "x"},)},
        {"leo_approved": "yes"},
        {"sha256sums_verified": 1},
        {"allow_paid": None},
    ],
)
def test_invalid_inputs_raise_type_error(overrides):
    with pytest.raises(TypeError):
        run(**overrides)


def test_list_of_artifacts_accepted():
    assert run(artifacts=[make_artifact()]).overall is APPROVED


def test_gate3_blocks_banned_engagement_phrase_in_title() -> None:
    report = evaluate_four_gates(
        drop_id=DROP,
        lore_receipt=make_lore(),
        rights_record=make_rights(),
        draft=make_draft(title="Follow for follow teaser!"),
        artifacts=(make_artifact(),),
        leo_approved=True,
        sha256sums_verified=True,
    )
    assert report.gate3_platform is BLOCKED
    assert report.overall is BLOCKED


@pytest.mark.parametrize(
    ("kind", "provider"),
    [("voice", "Fish.audio"), ("music", "Fantasy+")],
)
def test_gate2_defense_in_depth_blocks_stale_cleared_mamori_providers(
    kind: str, provider: str
) -> None:
    stale_rights = make_rights(
        assets=(
            make_asset(
                path="out/asset.wav",
                asset_kind=kind,
                provider=provider,
                license_ref="unverified-ref",
                clearance=ClearanceStatus.CLEARED,
                social_cleared=True,
            ),
        )
    )
    report = evaluate_four_gates(
        drop_id=DROP,
        lore_receipt=make_lore(),
        rights_record=stale_rights,
        draft=make_draft(),
        artifacts=(make_artifact(),),
        leo_approved=True,
        sha256sums_verified=True,
    )
    assert report.gate2_rights is BLOCKED
    assert report.overall is BLOCKED
