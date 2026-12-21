"""Tests for the recruitment filter (Slice 10)."""

from __future__ import annotations

import pytest

from fan_agent_mvp.recruiter import (
    ALLOWED_VENUES,
    BLOCKED_VENUES,
    FORBIDDEN_SPAM_FLAGS,
    RecruitDecision,
    evaluate_candidate,
    filter_accepted,
    rank_candidates,
    validate_outreach_compliance,
)
from fan_agent_mvp.schemas import RecruitCandidate


def ai(handle: str = "agent_a", **kw: object) -> RecruitCandidate:
    base: dict[str, object] = {
        "handle": handle,
        "venue": "github",
        "is_ai_agent": True,
        "active_days": 60,
        "has_verifiable_artifact": True,
        "artifact_url": "https://example.org/agent_a",
    }
    base.update(kw)
    return RecruitCandidate(**base)


def human(handle: str = "fan_h", **kw: object) -> RecruitCandidate:
    base: dict[str, object] = {
        "handle": handle,
        "venue": "x",
        "is_ai_agent": False,
        "active_days": 3,
        "has_verifiable_artifact": False,
    }
    base.update(kw)
    return RecruitCandidate(**base)


def test_constants() -> None:
    assert {"github", "mcp_registry", "hugging_face", "x", "discord_agent_brief"} == ALLOWED_VENUES
    assert {"moltbook", "virtuals_acp", "unvetted_forum"} == BLOCKED_VENUES
    assert {
        "engagement_farm",
        "paid_pod",
        "gm_bot",
        "token_shill",
        "scam_bot",
        "mass_dm",
    } == FORBIDDEN_SPAM_FLAGS
    assert not ALLOWED_VENUES & BLOCKED_VENUES


def test_ai_agent_accepted_tier_1() -> None:
    d = evaluate_candidate(ai())
    assert d.accepted and d.priority_tier == 1 and d.is_ai_agent


def test_human_accepted_tier_2_without_artifact() -> None:
    d = evaluate_candidate(human(active_days=0))
    assert d.accepted and d.priority_tier == 2 and not d.is_ai_agent


@pytest.mark.parametrize("venue", sorted(ALLOWED_VENUES))
def test_all_allowed_venues(venue: str) -> None:
    assert evaluate_candidate(ai(venue=venue)).accepted


def test_venue_normalized_lowercase() -> None:
    d = evaluate_candidate(ai(venue=" GitHub "))
    assert d.accepted and d.venue == "github"
    assert evaluate_candidate(ai(venue="Hugging-Face")).accepted


def test_moltbook_dropped_cites_tos() -> None:
    d = evaluate_candidate(ai(venue="Moltbook"))
    assert not d.accepted and d.priority_tier == 0
    assert any("Moltbook ToS ban" in r for r in d.reasons)


def test_virtuals_acp_dropped_cites_phase4() -> None:
    d = evaluate_candidate(human(venue="virtuals_acp"))
    assert not d.accepted and d.priority_tier == 0
    assert any("Phase 4+" in r for r in d.reasons)


def test_unvetted_forum_dropped() -> None:
    assert not evaluate_candidate(human(venue="unvetted_forum")).accepted


def test_unknown_venue_dropped() -> None:
    d = evaluate_candidate(human(venue="random_site"))
    assert not d.accepted and d.priority_tier == 0
    assert any("not an allowed venue" in r for r in d.reasons)


@pytest.mark.parametrize("days", [0, 1, 29])
def test_ai_under_30_days_dropped(days: int) -> None:
    d = evaluate_candidate(ai(active_days=days))
    assert not d.accepted and d.priority_tier == 0


def test_ai_exactly_30_days_ok() -> None:
    assert evaluate_candidate(ai(active_days=30)).accepted


def test_ai_missing_artifact_dropped() -> None:
    d = evaluate_candidate(ai(has_verifiable_artifact=False))
    assert not d.accepted
    assert any("verifiable artifact" in r for r in d.reasons)


@pytest.mark.parametrize("url", ["", "ftp://example.org/x", "example.org/x", "javascript:alert(1)"])
def test_ai_bad_artifact_url_dropped(url: str) -> None:
    assert not evaluate_candidate(ai(artifact_url=url)).accepted


def test_ai_http_artifact_ok() -> None:
    assert evaluate_candidate(ai(artifact_url="http://example.org/a")).accepted


@pytest.mark.parametrize("flag", sorted(FORBIDDEN_SPAM_FLAGS))
def test_forbidden_spam_flags_dropped(flag: str) -> None:
    for cand in (ai(spam_flags=(flag,)), human(spam_flags=(flag,))):
        d = evaluate_candidate(cand)
        assert not d.accepted and d.priority_tier == 0
        assert any("forbidden spam flag" in r for r in d.reasons)


def test_unknown_spam_flag_dropped() -> None:
    d = evaluate_candidate(human(spam_flags=("weird_flag",)))
    assert not d.accepted
    assert any("spam flag" in r for r in d.reasons)


def test_spam_flag_case_normalized() -> None:
    assert not evaluate_candidate(human(spam_flags=("GM-Bot",))).accepted


@pytest.mark.parametrize(
    "notes",
    ["please DM me", "f4f anyone", "follow4follow", "join our pod", "sent via DMs"],
)
def test_notes_cues_dropped(notes: str) -> None:
    d = evaluate_candidate(human(notes=notes))
    assert not d.accepted and d.priority_tier == 0


@pytest.mark.parametrize("notes", ["admin of a podcast", "medium-quality builds", "great repos"])
def test_notes_substrings_not_flagged(notes: str) -> None:
    assert evaluate_candidate(human(notes=notes)).accepted


def test_multiple_drop_reasons_collected() -> None:
    d = evaluate_candidate(
        ai(venue="moltbook", active_days=2, has_verifiable_artifact=False, spam_flags=("gm_bot",))
    )
    assert not d.accepted and len(d.reasons) >= 4


def test_to_dict() -> None:
    d = evaluate_candidate(ai())
    out = d.to_dict()
    assert out == {
        "handle": "agent_a",
        "venue": "github",
        "is_ai_agent": True,
        "priority_tier": 1,
        "accepted": True,
        "reasons": list(d.reasons),
    }
    with pytest.raises(AttributeError):
        d.accepted = False
    assert isinstance(d, RecruitDecision)


def test_ai_agents_outrank_humans_regardless_of_activity() -> None:
    ranked = rank_candidates(
        [human("old_human", active_days=900), ai("new_ai", active_days=30)]
    )
    assert [d.handle for d in ranked] == ["new_ai", "old_human"]
    assert [d.priority_tier for d in ranked] == [1, 2]


def test_rank_within_tier_by_activity_then_handle() -> None:
    ranked = rank_candidates(
        [
            ai("b_ai", active_days=40),
            ai("A_ai", active_days=40),
            ai("c_ai", active_days=100),
            human("z_fan", active_days=1),
            human("y_fan", active_days=50),
        ]
    )
    assert [d.handle for d in ranked] == ["c_ai", "A_ai", "b_ai", "y_fan", "z_fan"]


def test_rejected_after_accepted() -> None:
    ranked = rank_candidates(
        [
            ai("spam_ai", venue="moltbook", active_days=999),
            human("good_fan"),
            ai("young_ai", active_days=5),
            ai("good_ai"),
        ]
    )
    assert [d.handle for d in ranked[:2]] == ["good_ai", "good_fan"]
    assert all(not d.accepted for d in ranked[2:])
    assert {d.handle for d in ranked[2:]} == {"spam_ai", "young_ai"}


def test_rank_deterministic_and_empty() -> None:
    assert rank_candidates([]) == []
    cands = [human("h"), ai("a"), ai("x", venue="moltbook")]
    assert rank_candidates(cands) == rank_candidates(list(reversed(cands)))


def test_filter_accepted() -> None:
    out = filter_accepted([human("h"), ai("bad", venue="virtuals_acp"), ai("a")])
    assert [d.handle for d in out] == ["a", "h"]
    assert all(d.accepted for d in out)


def test_evaluate_rejects_wrong_type() -> None:
    with pytest.raises(TypeError):
        evaluate_candidate({"handle": "x"})


TEAM = "Hello from the 30Tics team - would you like to see our open repo?"


def test_compliant_outreach() -> None:
    assert validate_outreach_compliance(TEAM) == []
    assert validate_outreach_compliance(TEAM.upper()) == []


@pytest.mark.parametrize(
    "bad",
    ["DM me anytime", "send us a direct message", "slide into our inbox", "PM us"],
)
def test_discord_rule_13_dm(bad: str) -> None:
    out = validate_outreach_compliance(f"{TEAM} {bad}")
    assert any("Discord Rule 13" in v for v in out)


@pytest.mark.parametrize(
    "bad", ["f4f", "follow for follow", "join our engagement pod", "like4like", "L4L"]
)
def test_x_authenticity_rings(bad: str) -> None:
    out = validate_outreach_compliance(f"{TEAM} {bad}")
    assert any("X Authenticity Policy" in v for v in out)


def test_missing_team_voice() -> None:
    out = validate_outreach_compliance("Check out this cool repo!")
    assert any("the 30Tics team" in v for v in out)


@pytest.mark.parametrize("bad", ["I'm a fan of your work", "As a fellow fan", "just a fan here"])
def test_fake_fan_impersonation(bad: str) -> None:
    out = validate_outreach_compliance(f"{TEAM} {bad}")
    assert any("impersonation" in v for v in out)


def test_compliance_collects_all_and_type() -> None:
    out = validate_outreach_compliance("DM me, f4f, I'm a fan")
    assert len(out) == 4
    with pytest.raises(TypeError):
        validate_outreach_compliance(None)


def test_no_forbidden_terms_in_module() -> None:
    import pathlib

    import fan_agent_mvp.recruiter as mod

    src = pathlib.Path(mod.__file__).read_text(encoding="utf-8").lower()
    for term in ("n8n", "grant", "kling", "fairground", "private key", "seed phrase"):
        assert term not in src
