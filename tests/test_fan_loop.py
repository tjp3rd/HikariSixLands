from __future__ import annotations

import ast
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from animepipe.adapter import fan_loop as fl
from animepipe.adapter.fan_loop import (
    FanPrompt,
    FanResponsePack,
    FanTriageDecision,
    build_fan_response_pack,
    triage_fan_prompt,
)
from animepipe.ops import hygiene
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(fl.__file__)
TEST_PATH = Path(__file__)
HOST = "/" + "workspace" + "/"
HOME = "/" + "home" + "/"
ZERO_BUDGET = {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}


def _prompt(**over: object) -> dict:
    base: dict = {
        "prompt_id": "p_0001",
        "author_id": "viewer_42",
        "text": "show a sunrise over the valley",
        "submitted_at_s": 10_000.0,
    }
    base.update(over)
    return base


def _hist(pid: str, author: str, ts: float, text: str = "") -> dict:
    return {"prompt_id": pid, "author_id": author, "submitted_at_s": ts, "text": text}


def test_exports() -> None:
    assert fl.__all__ == [
        "FanPrompt",
        "FanResponsePack",
        "FanTriageDecision",
        "build_fan_response_pack",
        "triage_fan_prompt",
    ]


def test_accept_clean_prompt() -> None:
    d = triage_fan_prompt(_prompt())
    assert isinstance(d, FanTriageDecision)
    assert d.decision == "accept" and d.accepted
    assert d.reasons == () and d.safety_flags == ()
    assert d.normalized_text == "show a sunrise over the valley"
    assert d.channel == "community" and d.locale == "en"
    assert d.rate_limit["author_count_in_window"] == 0
    assert d.rate_limit["author_remaining"] == 2


def test_accepts_fanprompt_instance_and_normalizes_whitespace() -> None:
    fp = FanPrompt("p2", "a2", "  a   snowy\n  ridge ", 5.0, channel="Forum", locale="en-US")
    d = triage_fan_prompt(fp)
    assert d.decision == "accept"
    assert d.normalized_text == "a snowy ridge"
    assert d.channel == "forum" and d.locale == "en-US"
    rt = FanPrompt.from_dict(fp.to_dict())
    assert rt.channel == "forum" and rt.text == fp.text and rt.prompt_id == fp.prompt_id


def test_from_dict_rejects_invalid() -> None:
    with pytest.raises(fl.FanLoopError):
        FanPrompt.from_dict({"prompt_id": "bad id", "author_id": "a", "text": "x", "submitted_at_s": 1})


@pytest.mark.parametrize("bad", [None, [], "text", 3])
def test_non_object_prompt_rejected(bad: object) -> None:
    d = triage_fan_prompt(bad)
    assert d.decision == "reject"
    assert any(r.startswith("invalid_prompt") for r in d.reasons)


@pytest.mark.parametrize(
    "over",
    [
        {"prompt_id": "../etc"},
        {"prompt_id": ""},
        {"author_id": "a b"},
        {"author_id": 7},
        {"text": None},
        {"submitted_at_s": -1},
        {"submitted_at_s": float("nan")},
        {"submitted_at_s": True},
        {"submitted_at_s": "10"},
        {"channel": "bad channel!"},
        {"locale": "not a locale"},
        {"extra": 1},
    ],
)
def test_structural_errors_reject(over: dict) -> None:
    d = triage_fan_prompt(_prompt(**over))
    assert d.decision == "reject"
    assert any(r.startswith("invalid_prompt") for r in d.reasons)


@pytest.mark.parametrize(
    ("text", "flag"),
    [
        ("", "text_too_short"),
        ("  ", "text_too_short"),
        ("hi", "text_too_short"),
        ("x" * 501, "text_too_long"),
        ("hello\x00world", "control_characters"),
        ("write to fan@example.com please", "contact_details"),
        ("call me on +1 555 123 4567", "contact_details"),
        ("see https://example.com/page", "external_link"),
        ("visit www.example.org now", "external_link"),
    ],
)
def test_safety_gate_rejects(text: str, flag: str) -> None:
    d = triage_fan_prompt(_prompt(text=text))
    assert d.decision == "reject"
    assert flag in d.reasons and flag in d.safety_flags


def test_length_boundaries_inclusive() -> None:
    assert triage_fan_prompt(_prompt(text="abc")).decision == "accept"
    assert triage_fan_prompt(_prompt(text="y" * 500)).decision == "accept"


@pytest.mark.parametrize(
    "over",
    [
        {"allow_paid": True},
        {"budget": {"allow_paid": True}},
        {"budget": {"max_cost_usd": 0.5}},
        {"budget": {"estimated_cost_usd": 2}},
    ],
)
def test_paid_requests_rejected(over: dict) -> None:
    d = triage_fan_prompt(_prompt(**over))
    assert d.decision == "reject" and "paid_requested" in d.safety_flags


def test_zero_budget_is_fine() -> None:
    assert triage_fan_prompt(_prompt(allow_paid=False, budget=ZERO_BUDGET)).decision == "accept"


def test_blocked_and_review_terms_from_policy() -> None:
    pol = {"blocked_terms": ["Forbidden Thing"], "review_terms": ["maybe odd"]}
    d = triage_fan_prompt(_prompt(text="a forbidden thing appears"), policy=pol)
    assert d.decision == "reject" and "blocked_term" in d.reasons
    r = triage_fan_prompt(_prompt(text="Maybe  odd idea"), policy=pol)
    assert r.decision == "review" and r.reasons == ("review_term",)
    assert triage_fan_prompt(_prompt(), policy=pol).decision == "accept"


def test_policy_custom_limits() -> None:
    assert triage_fan_prompt(_prompt(text="abcdef"), policy={"max_text_chars": 5}).decision == "reject"
    assert triage_fan_prompt(_prompt(text="abcd"), policy={"min_text_chars": 5}).decision == "reject"


@pytest.mark.parametrize(
    "pol",
    [
        "x",
        {"unknown": 1},
        {"max_text_chars": 0},
        {"max_per_author": True},
        {"window_s": 0},
        {"window_s": "1"},
        {"blocked_terms": "abc"},
        {"review_terms": [""]},
        {"min_text_chars": 10, "max_text_chars": 5},
    ],
)
def test_invalid_policy_rejects(pol: object) -> None:
    d = triage_fan_prompt(_prompt(), policy=pol)
    assert d.decision == "reject"
    assert any(r.startswith("invalid_policy") for r in d.reasons)


def test_author_rate_limit() -> None:
    hist = [_hist(f"h{i}", "viewer_42", 9_000.0 + i) for i in range(3)]
    d = triage_fan_prompt(_prompt(), history=hist)
    assert d.decision == "reject" and "rate_limit_author" in d.reasons
    assert d.rate_limit["author_count_in_window"] == 3
    assert d.rate_limit["author_remaining"] == 0
    ok = triage_fan_prompt(_prompt(), history=hist[:2])
    assert ok.decision == "accept" and ok.rate_limit["author_remaining"] == 0


def test_rate_limit_window_edges_and_other_authors() -> None:
    # Exactly at window edge counts; older than window does not; future entries do not.
    hist = [
        _hist("h1", "viewer_42", 10_000.0 - 3600.0),
        _hist("h2", "viewer_42", 10_000.0 - 3600.1),
        _hist("h3", "viewer_42", 10_001.0),
        _hist("h4", "other", 9_999.0),
        _hist("h5", "other", 9_998.0),
    ]
    d = triage_fan_prompt(_prompt(), history=hist)
    assert d.rate_limit["author_count_in_window"] == 1
    assert d.rate_limit["global_count_in_window"] == 3
    assert d.decision == "accept"


def test_history_entry_with_same_prompt_id_is_ignored() -> None:
    hist = [_hist("p_0001", "viewer_42", 10_000.0, "show a sunrise over the valley")] * 3
    d = triage_fan_prompt(_prompt(), history=hist)
    assert d.decision == "accept"


def test_global_rate_limit() -> None:
    hist = [_hist(f"g{i}", f"u{i}", 9_500.0) for i in range(4)]
    d = triage_fan_prompt(_prompt(), history=hist, policy={"max_global": 4})
    assert d.decision == "reject" and "rate_limit_global" in d.reasons


def test_duplicate_prompt_goes_to_review() -> None:
    hist = [_hist("h1", "viewer_42", 9_900.0, "Show a  SUNRISE over the valley")]
    d = triage_fan_prompt(_prompt(), history=hist)
    assert d.decision == "review" and d.reasons == ("duplicate_prompt",)
    assert d.rate_limit["duplicate"] is True
    other = [_hist("h1", "someone", 9_900.0, "Show a sunrise over the valley")]
    assert triage_fan_prompt(_prompt(), history=other).decision == "accept"


def test_reject_takes_precedence_over_review() -> None:
    hist = [_hist("h1", "viewer_42", 9_900.0, "show a sunrise over the valley")]
    d = triage_fan_prompt(_prompt(text="show a sunrise over the valley www.example.com"), history=hist)
    assert d.decision == "reject"


def test_history_accepts_fanprompt_entries() -> None:
    hist = [FanPrompt("h1", "viewer_42", "old idea", 9_000.0)]
    d = triage_fan_prompt(_prompt(), history=hist)
    assert d.decision == "accept" and d.rate_limit["author_count_in_window"] == 1


@pytest.mark.parametrize(
    "hist",
    [
        "abc",
        {"prompt_id": "h"},
        [None],
        [{"prompt_id": "h1", "author_id": "a"}],
        [{"prompt_id": "bad id", "author_id": "a", "submitted_at_s": 1}],
        [{"prompt_id": "h1", "author_id": "a", "submitted_at_s": -5}],
        [{"prompt_id": "h1", "author_id": "a", "submitted_at_s": 1, "text": 3}],
        [{"prompt_id": "h1", "author_id": "a", "submitted_at_s": 1, "zzz": 1}],
    ],
)
def test_invalid_history_rejects(hist: object) -> None:
    d = triage_fan_prompt(_prompt(), history=hist)
    assert d.decision == "reject"
    assert any(r.startswith("invalid_history") for r in d.reasons)


def test_inputs_not_mutated_and_deterministic() -> None:
    p = _prompt()
    hist = [_hist("h1", "viewer_42", 9_000.0)]
    pol = {"blocked_terms": ["zzz"]}
    snap = copy.deepcopy((p, hist, pol))
    a = triage_fan_prompt(p, hist, pol)
    b = triage_fan_prompt(p, list(reversed(hist)), pol)
    assert a == b
    assert (p, hist, pol) == snap


def test_decision_to_dict_is_json_portable() -> None:
    d = triage_fan_prompt(_prompt()).to_dict()
    s = json.dumps(d, sort_keys=True)
    assert HOST not in s and HOME not in s
    assert json.loads(s)["decision"] == "accept"


@pytest.mark.parametrize(
    ("text", "status", "decision"),
    [
        ("show a sunrise over the valley", "queued_for_production", "accept"),
        ("a@b.example", "declined", "reject"),
    ],
)
def test_build_response_pack_statuses(text: str, status: str, decision: str) -> None:
    pack = build_fan_response_pack(triage_fan_prompt(_prompt(text=text)))
    assert isinstance(pack, FanResponsePack)
    assert pack.status == status and pack.decision == decision
    assert pack.pack_id == "fan_response_p_0001"
    assert pack.budget == ZERO_BUDGET
    assert pack.reply_text


def test_review_pack_status() -> None:
    d = triage_fan_prompt(_prompt(), policy={"review_terms": ["sunrise"]})
    pack = build_fan_response_pack(d.to_dict())
    assert pack.status == "held_for_review" and pack.reasons == ("review_term",)
    assert pack.request_text == "show a sunrise over the valley"


def test_rejected_pack_drops_request_text() -> None:
    pack = build_fan_response_pack(triage_fan_prompt(_prompt(text="mail fan@example.com")))
    assert pack.request_text == ""


def test_reply_override() -> None:
    d = triage_fan_prompt(_prompt())
    assert build_fan_response_pack(d, "  Custom   reply ").reply_text == "Custom reply"
    for bad in ("", "   ", 5, None):
        with pytest.raises(fl.FanLoopError):
            build_fan_response_pack(d, bad)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"prompt_id": "p", "author_id": "a", "decision": "maybe"},
        {"prompt_id": "bad id", "author_id": "a", "decision": "accept"},
        {"prompt_id": "p", "author_id": "a", "decision": "accept", "reasons": "x"},
        {"prompt_id": "p", "author_id": "a", "decision": "accept", "normalized_text": 1},
    ],
)
def test_build_pack_rejects_bad_decision(bad: object) -> None:
    with pytest.raises(fl.FanLoopError):
        build_fan_response_pack(bad)


def test_pack_json_is_deterministic_and_portable(tmp_path: Path) -> None:
    pack = build_fan_response_pack(triage_fan_prompt(_prompt()))
    text = pack.to_json()
    assert text == pack.to_json() and text.endswith("\n")
    data = json.loads(text)
    assert data["schema"] == "fan_response_pack" and data["version"] == "1.0"
    assert data["budget"] == ZERO_BUDGET
    out = tmp_path / "pack.json"
    out.write_text(text, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import json,sys; print(json.load(open(sys.argv[1], encoding='utf-8'))['pack_id'])",
         str(out)],
        capture_output=True, text=True, timeout=60, check=True, encoding="utf-8",
    )
    assert proc.stdout.strip() == "fan_response_p_0001"


def test_no_network_imports_suppressions_or_host_paths() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "aiohttp"}
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name.split(".")[0] for a in node.names} & banned
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned
        for token in ("# no" + "qa", "# type: ign" + "ore", "# prag" + "ma"):
            assert token not in text.lower()
        assert HOST not in text and HOME not in text


def test_no_private_or_retired_terms() -> None:
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        for term in hygiene.RETIRED_TERMS:
            assert term.lower() not in text.lower()
