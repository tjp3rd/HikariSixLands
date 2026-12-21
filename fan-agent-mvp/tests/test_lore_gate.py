"""Tests for the Lore Gate (Slice 6): pre-screen rules, dual-reviewer decision, receipts."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from fan_agent_mvp import lore_gate as lg
from fan_agent_mvp.schemas import (
    GateDecision,
    LoreGateReceipt,
    LoreVerdict,
    VerifierVerdict,
)


def approved_receipt(**overrides: object) -> LoreGateReceipt:
    base = LoreGateReceipt(
        drop_id="drop-001",
        visual_reviewed=True,
        caption_reviewed=True,
        elowen_verdict=LoreVerdict.PASS,
        tashika_verdict=VerifierVerdict.AGREE,
        flagged_issues=(),
        reviewed_at_utc="2026-12-21T06:00:00Z",
    )
    return replace(base, **overrides)


# ---------------------------------------------------------------------------
# scan_text_for_lore_violations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "A quiet lantern glows over the harbor. Episode 1 is out now!",
        "Episode 5 recap and book 1 highlights",
        "We love our fans and the craft behind every frame.",
        "step 6, depth 6, deep 6",
        "agent reviewed the caption",
        "solana foundation community",
        "kling video model",
    ],
)
def test_clean_text_has_no_violations(text: str) -> None:
    assert lg.scan_text_for_lore_violations(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "agent-co-authored",
        "Agent Co-Authored",
        "AGENT_CO_AUTHORED",
        "agent coauthored",
        "This clip was agent  co-authored.",
    ],
)
def test_agent_co_authored_is_caught(text: str) -> None:
    hits = lg.scan_text_for_lore_violations(text)
    assert len(hits) == 1
    assert "agent-co-authored" in hits[0]


@pytest.mark.parametrize(
    "text",
    [
        "episode 6",
        "Episode 6!",
        "EPISODE  7",
        "ep 6",
        "Ep. 6",
        "ep6",
        "EP-8",
        "episode #06",
        "episode 10",
        "sneak peek of ep12",
    ],
)
def test_episode_six_plus_spoilers_are_caught(text: str) -> None:
    hits = lg.scan_text_for_lore_violations(text)
    assert len(hits) == 1
    assert "episode" in hits[0]
    assert "spoiler" in hits[0]


@pytest.mark.parametrize("text", ["book 2", "Book 3", "BOOK-2", "book II", "book iii", "book 4"])
def test_book_two_plus_spoilers_are_caught(text: str) -> None:
    hits = lg.scan_text_for_lore_violations(text)
    assert len(hits) == 1
    assert "book" in hits[0]


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("The trilogy ending revealed", "trilogy ending"),
        ("TRILOGY-ENDING", "trilogy ending"),
        ("Get a free fan-use license today", "free fan-use license"),
        ("Free Fan Use Licence", "free fan-use license"),
        ("story NFT coming soon", "story NFT"),
        ("Story NFTs", "story NFT"),
        ("guaranteed NFT for holders", "guaranteed NFT"),
        ("token drop next week", "token drop"),
        ("Governance Token vote", "governance token"),
        ("Applying for a Solana Foundation Grant", "Solana Foundation grant"),
        ("made with Kling.ai", "Kling.ai"),
        ("KLING.AI partner", "Kling.ai"),
        ("see Fairground.tv", "Fairground.tv"),
        ("Fairgrounds.tv demo", "Fairground.tv"),
    ],
)
def test_policy_and_partner_phrases_are_caught(text: str, needle: str) -> None:
    hits = lg.scan_text_for_lore_violations(text)
    assert len(hits) == 1, hits
    assert needle in hits[0]


def test_multiple_violations_are_all_reported_once_each() -> None:
    text = (
        "Agent co-authored episode 6 and ep6 again, book 2, the trilogy ending, "
        "story NFT, kling.ai and fairground.tv"
    )
    hits = lg.scan_text_for_lore_violations(text)
    assert len(hits) == 7
    assert len(set(hits)) == len(hits)
    assert "agent-co-authored" in hits[0]


def test_scan_rejects_non_string() -> None:
    with pytest.raises(lg.LoreGateError):
        lg.scan_text_for_lore_violations(None)


def test_lore_gate_error_is_value_error() -> None:
    assert issubclass(lg.LoreGateError, ValueError)


# ---------------------------------------------------------------------------
# evaluate_lore_gate
# ---------------------------------------------------------------------------


def test_fully_reviewed_clean_receipt_is_approved() -> None:
    decision, reasons = lg.evaluate_lore_gate(
        approved_receipt(), caption_text="Lanterns over the harbor. #30Tics"
    )
    assert decision is GateDecision.APPROVED
    assert reasons == []


def test_default_caption_text_is_clean() -> None:
    assert lg.evaluate_lore_gate(approved_receipt()) == (GateDecision.APPROVED, [])


@pytest.mark.parametrize(
    "overrides",
    [
        {"visual_reviewed": False},
        {"caption_reviewed": False},
        {"visual_reviewed": False, "caption_reviewed": False},
        {"elowen_verdict": LoreVerdict.PENDING},
        {"tashika_verdict": VerifierVerdict.PENDING},
        {"elowen_verdict": "pending"},
    ],
)
def test_incomplete_reviews_are_pending(overrides: dict[str, object]) -> None:
    decision, reasons = lg.evaluate_lore_gate(approved_receipt(**overrides))
    assert decision is GateDecision.PENDING
    assert reasons


def test_visual_not_reviewed_reason_mentions_visual() -> None:
    _, reasons = lg.evaluate_lore_gate(approved_receipt(visual_reviewed=False))
    assert any("visual not reviewed" in r for r in reasons)


def test_caption_not_reviewed_reason_mentions_caption() -> None:
    _, reasons = lg.evaluate_lore_gate(approved_receipt(caption_reviewed=False))
    assert any("caption not reviewed" in r for r in reasons)


def test_fresh_pending_receipt_is_pending_not_approved() -> None:
    receipt = lg.create_pending_lore_receipt("drop-002")
    decision, reasons = lg.evaluate_lore_gate(receipt)
    assert decision is GateDecision.PENDING
    assert len(reasons) == 4


@pytest.mark.parametrize(
    "overrides",
    [
        {"elowen_verdict": LoreVerdict.FAIL},
        {"tashika_verdict": VerifierVerdict.DISAGREE},
        {"flagged_issues": ("background sign shows a future arc",)},
        {"elowen_verdict": "FAIL", "visual_reviewed": False},
    ],
)
def test_hard_failures_are_blocked(overrides: dict[str, object]) -> None:
    decision, reasons = lg.evaluate_lore_gate(approved_receipt(**overrides))
    assert decision is GateDecision.BLOCKED
    assert reasons


def test_hard_failure_beats_incomplete_reviews() -> None:
    receipt = approved_receipt(
        visual_reviewed=False,
        caption_reviewed=False,
        elowen_verdict=LoreVerdict.PENDING,
        tashika_verdict=VerifierVerdict.DISAGREE,
    )
    decision, reasons = lg.evaluate_lore_gate(receipt)
    assert decision is GateDecision.BLOCKED
    assert any("DISAGREE" in r for r in reasons)
    assert any("visual not reviewed" in r for r in reasons)


@pytest.mark.parametrize(
    "caption",
    [
        "agent-co-authored scene",
        "Episode 6 sneak peek",
        "book 3 spoiler",
        "the trilogy ending",
        "free fan-use license",
        "story NFT",
        "governance token",
        "Solana Foundation grant",
        "Kling.ai",
        "Fairgrounds.tv",
    ],
)
def test_caption_prescreen_violation_blocks_even_fully_approved_receipt(caption: str) -> None:
    decision, reasons = lg.evaluate_lore_gate(approved_receipt(), caption_text=caption)
    assert decision is GateDecision.BLOCKED
    assert any(r.startswith("caption pre-screen:") for r in reasons)


def test_caption_violation_on_unreviewed_receipt_is_blocked_not_pending() -> None:
    receipt = lg.create_pending_lore_receipt("drop-003")
    decision, _ = lg.evaluate_lore_gate(receipt, caption_text="ep6 leak")
    assert decision is GateDecision.BLOCKED


def test_evaluate_rejects_wrong_types() -> None:
    with pytest.raises(lg.LoreGateError):
        lg.evaluate_lore_gate({"drop_id": "x"})
    with pytest.raises(lg.LoreGateError):
        lg.evaluate_lore_gate(approved_receipt(), caption_text=None)


# ---------------------------------------------------------------------------
# create_pending_lore_receipt
# ---------------------------------------------------------------------------


def test_create_pending_receipt_clean_caption() -> None:
    receipt = lg.create_pending_lore_receipt("drop-010", caption_text="Harbor at dawn")
    assert receipt.drop_id == "drop-010"
    assert receipt.visual_reviewed is False
    assert receipt.caption_reviewed is False
    assert receipt.elowen_verdict is LoreVerdict.PENDING
    assert receipt.tashika_verdict is VerifierVerdict.PENDING
    assert receipt.flagged_issues == ()
    assert receipt.reviewed_at_utc == ""


def test_create_pending_receipt_prepopulates_flagged_issues() -> None:
    receipt = lg.create_pending_lore_receipt("drop-011", caption_text="Episode 6 story NFT")
    assert receipt.flagged_issues == tuple(
        lg.scan_text_for_lore_violations("Episode 6 story NFT")
    )
    assert len(receipt.flagged_issues) == 2
    decision, _ = lg.evaluate_lore_gate(receipt)
    assert decision is GateDecision.BLOCKED


@pytest.mark.parametrize("drop_id", ["", "   "])
def test_create_pending_receipt_rejects_empty_drop_id(drop_id: str) -> None:
    with pytest.raises(lg.LoreGateError):
        lg.create_pending_lore_receipt(drop_id)


def test_create_pending_receipt_rejects_non_string_drop_id() -> None:
    with pytest.raises(lg.LoreGateError):
        lg.create_pending_lore_receipt(7)


# ---------------------------------------------------------------------------
# save / load round-trip
# ---------------------------------------------------------------------------


def test_json_round_trip(tmp_path: Path) -> None:
    receipt = approved_receipt(flagged_issues=("note one", "note two"))
    target = tmp_path / "lore" / "drop-001.json"
    saved = lg.save_lore_receipt(receipt, target)
    assert saved == target
    assert target.is_file()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data == receipt.to_dict()
    loaded = lg.load_lore_receipt(target)
    assert loaded == receipt
    assert loaded.elowen_verdict is LoreVerdict.PASS
    assert loaded.tashika_verdict is VerifierVerdict.AGREE
    assert loaded.flagged_issues == ("note one", "note two")


def test_round_trip_preserves_decision(tmp_path: Path) -> None:
    receipt = lg.create_pending_lore_receipt("drop-012", caption_text="token drop")
    path = lg.save_lore_receipt(receipt, tmp_path / "r.json")
    loaded = lg.load_lore_receipt(path)
    assert lg.evaluate_lore_gate(loaded) == lg.evaluate_lore_gate(receipt)
    assert lg.evaluate_lore_gate(loaded)[0] is GateDecision.BLOCKED


def test_save_is_deterministic(tmp_path: Path) -> None:
    receipt = approved_receipt()
    a = lg.save_lore_receipt(receipt, tmp_path / "a.json").read_bytes()
    b = lg.save_lore_receipt(receipt, tmp_path / "b.json").read_bytes()
    assert a == b


def test_save_rejects_non_receipt(tmp_path: Path) -> None:
    with pytest.raises(lg.LoreGateError):
        lg.save_lore_receipt({"drop_id": "x"}, tmp_path / "x.json")


def test_load_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(lg.LoreGateError):
        lg.load_lore_receipt(tmp_path / "missing.json")


def test_load_invalid_json_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(lg.LoreGateError):
        lg.load_lore_receipt(path)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"drop_id": "d", "elowen_verdict": "pass"},
        {"drop_id": "d", "visual_reviewed": 1},
        {"drop_id": "d", "unknown": True},
        {"drop_id": ""},
    ],
)
def test_load_schema_invalid_receipt_raises(tmp_path: Path, payload: object) -> None:
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(lg.LoreGateError):
        lg.load_lore_receipt(path)


def test_save_and_load_lore_receipt_refuse_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    link = tmp_path / "receipt_link.json"
    link.symlink_to(outside)

    receipt = approved_receipt()
    with pytest.raises(lg.LoreGateError, match="unsafe lore receipt path"):
        lg.save_lore_receipt(receipt, link)
    with pytest.raises(lg.LoreGateError, match="unsafe lore receipt path"):
        lg.load_lore_receipt(link)
