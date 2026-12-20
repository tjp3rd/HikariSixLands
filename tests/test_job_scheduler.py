"""Tests for animepipe.adapter.job_scheduler (deterministic priority queue + retry backoff)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from animepipe.adapter import job_scheduler as js
from animepipe.adapter.job_scheduler import (
    JobSchedulerError,
    ScheduledJob,
    SchedulerState,
    dequeue_next_job,
    enqueue_job,
    record_job_outcome,
)
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(js.__file__)
TEST_PATH = Path(__file__)

HOST = "/" + "workspace" + "/"
HOME = "/" + "home" + "/"
RETIRED = ("ani" + "mpipe", "Shot" + "Manifest", "Sheet" + "Manifest", "I" + "GS")


def _drain(state: SchedulerState, now: int | None = None) -> list[str]:
    out: list[str] = []
    while True:
        state, job = dequeue_next_job(state, now=now)
        if job is None:
            return out
        out.append(job.job_id)
        state = record_job_outcome(state, job.job_id, True)


# --------------------------------------------------------------------------- #
# Exports and basics
# --------------------------------------------------------------------------- #
def test_required_exports_present() -> None:
    for name in ("ScheduledJob", "SchedulerState", "enqueue_job", "dequeue_next_job", "record_job_outcome"):
        assert name in js.__all__
        assert hasattr(js, name)


def test_empty_state_defaults_and_json() -> None:
    s = SchedulerState()
    assert s.clock == 0 and s.jobs == () and s.next_sequence == 0
    assert s.counts() == {"queued": 0, "running": 0, "succeeded": 0, "dead_letter": 0}
    assert json.loads(s.to_json())["schema"] == js.SCHEDULER_SCHEMA


def test_enqueue_is_pure_and_sets_sequence() -> None:
    s0 = SchedulerState()
    s1 = enqueue_job(s0, "a")
    s2 = enqueue_job(s1, "b")
    assert s0.jobs == ()
    assert [j.job_id for j in s2.jobs] == ["a", "b"]
    assert [j.sequence for j in s2.jobs] == [0, 1]
    assert s2.get("a").status == "queued"
    assert s2.get("a").payload == {}


def test_enqueue_copies_payload_and_rejects_bad_payload() -> None:
    payload = {"k": [1, 2]}
    s = enqueue_job(SchedulerState(), "a", payload=payload)
    payload["k"].append(3)
    assert s.get("a").payload == {"k": [1, 2]}
    with pytest.raises(JobSchedulerError):
        enqueue_job(SchedulerState(), "b", payload={"x": float("nan")})
    with pytest.raises(JobSchedulerError):
        enqueue_job(SchedulerState(), "b", payload=[1])
    with pytest.raises(JobSchedulerError):
        enqueue_job(SchedulerState(), "b", payload={1: "x"})


def test_duplicate_and_bad_job_ids_rejected() -> None:
    s = enqueue_job(SchedulerState(), "a")
    with pytest.raises(JobSchedulerError):
        enqueue_job(s, "a")
    for bad in ("", "   ", 5, None):
        with pytest.raises(JobSchedulerError):
            enqueue_job(SchedulerState(), bad)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"priority": True},
        {"priority": 1.5},
        {"max_attempts": 0},
        {"base_backoff": -1},
        {"backoff_multiplier": 0.5},
        {"backoff_multiplier": float("inf")},
        {"max_backoff": -2},
        {"base_backoff": 5, "max_backoff": 2},
        {"not_before": -1},
    ],
)
def test_enqueue_validates_options(kwargs: dict) -> None:
    with pytest.raises(JobSchedulerError):
        enqueue_job(SchedulerState(), "a", **kwargs)


def test_operations_require_state() -> None:
    with pytest.raises(JobSchedulerError):
        enqueue_job({}, "a")
    with pytest.raises(JobSchedulerError):
        dequeue_next_job(None)
    with pytest.raises(JobSchedulerError):
        record_job_outcome([], "a", True)


# --------------------------------------------------------------------------- #
# Priority ordering
# --------------------------------------------------------------------------- #
def test_priority_order_high_first_then_fifo() -> None:
    s = SchedulerState()
    for jid, pr in (("low", 1), ("hi-first", 9), ("mid", 5), ("hi-second", 9), ("neg", -3)):
        s = enqueue_job(s, jid, priority=pr)
    assert _drain(s) == ["hi-first", "hi-second", "mid", "low", "neg"]


def test_equal_priority_uses_enqueue_order_not_job_id() -> None:
    s = enqueue_job(enqueue_job(SchedulerState(), "z"), "a")
    assert _drain(s) == ["z", "a"]


def test_dequeue_marks_running_and_counts_attempt() -> None:
    s = enqueue_job(SchedulerState(), "a")
    s2, job = dequeue_next_job(s)
    assert job is not None and job.status == "running" and job.attempts == 1
    assert s2.get("a").status == "running"
    assert s.get("a").status == "queued"
    s3, none = dequeue_next_job(s2)
    assert none is None and s3 == s2


def test_dequeue_empty_returns_none() -> None:
    s, job = dequeue_next_job(SchedulerState())
    assert job is None and s.clock == 0


# --------------------------------------------------------------------------- #
# Logical clock
# --------------------------------------------------------------------------- #
def test_now_advances_clock_and_cannot_go_backwards() -> None:
    s = enqueue_job(SchedulerState(), "a", now=5)
    assert s.clock == 5 and s.get("a").enqueued_at == 5
    with pytest.raises(JobSchedulerError):
        dequeue_next_job(s, now=4)
    with pytest.raises(JobSchedulerError):
        enqueue_job(s, "b", now=-1)
    with pytest.raises(JobSchedulerError):
        dequeue_next_job(s, now=True)
    s2, _ = dequeue_next_job(s, now=5)
    assert s2.clock == 5


def test_not_before_delays_eligibility() -> None:
    s = enqueue_job(SchedulerState(), "later", priority=10, not_before=10)
    s = enqueue_job(s, "now", priority=0)
    s, job = dequeue_next_job(s)
    assert job is not None and job.job_id == "now"
    s = record_job_outcome(s, "now", True)
    s, job = dequeue_next_job(s, now=9)
    assert job is None
    s, job = dequeue_next_job(s, now=10)
    assert job is not None and job.job_id == "later"


# --------------------------------------------------------------------------- #
# Outcomes and retry backoff
# --------------------------------------------------------------------------- #
def test_success_is_terminal() -> None:
    s = enqueue_job(SchedulerState(), "a")
    s, _ = dequeue_next_job(s)
    s = record_job_outcome(s, "a", True)
    assert s.get("a").status == "succeeded"
    with pytest.raises(JobSchedulerError):
        record_job_outcome(s, "a", True)
    assert _drain(s) == []


def test_backoff_sequence_exponential_and_capped() -> None:
    job = ScheduledJob("x", base_backoff=2, backoff_multiplier=2.0, max_backoff=10)
    assert [job.backoff_ticks(n) for n in (1, 2, 3, 4, 5)] == [2, 4, 8, 10, 10]
    assert ScheduledJob("y", base_backoff=0).backoff_ticks(3) == 0
    assert ScheduledJob("z", base_backoff=3, backoff_multiplier=1.5).backoff_ticks(2) == 5
    assert ScheduledJob("w", base_backoff=1, backoff_multiplier=1e308).backoff_ticks(3) == 1
    with pytest.raises(JobSchedulerError):
        job.backoff_ticks(0)


def test_retryable_failure_requeues_after_backoff() -> None:
    s = enqueue_job(SchedulerState(), "a", base_backoff=3, backoff_multiplier=2.0, max_attempts=3)
    s, _ = dequeue_next_job(s, now=0)
    s = record_job_outcome(s, "a", False, error="boom", now=1)
    job = s.get("a")
    assert job.status == "queued" and job.ready_at == 4 and job.last_error == "boom"
    s, none = dequeue_next_job(s, now=3)
    assert none is None
    s, again = dequeue_next_job(s, now=4)
    assert again is not None and again.attempts == 2
    s = record_job_outcome(s, "a", False, now=4)
    assert s.get("a").ready_at == 4 + 6


def test_attempts_exhausted_goes_to_dead_letter() -> None:
    s = enqueue_job(SchedulerState(), "a", max_attempts=2, base_backoff=0)
    s, _ = dequeue_next_job(s)
    s = record_job_outcome(s, "a", False, error="e1")
    assert s.get("a").status == "queued"
    s, job = dequeue_next_job(s)
    assert job is not None and job.attempts == 2
    s = record_job_outcome(s, "a", False, error="e2")
    assert s.get("a").status == "dead_letter" and s.get("a").last_error == "e2"
    assert s.counts()["dead_letter"] == 1


def test_non_retryable_failure_goes_straight_to_dead_letter() -> None:
    s = enqueue_job(SchedulerState(), "a", max_attempts=5)
    s, _ = dequeue_next_job(s)
    s = record_job_outcome(s, "a", False, error="fatal", retryable=False)
    assert s.get("a").status == "dead_letter"


def test_max_attempts_one_means_no_retry() -> None:
    s = enqueue_job(SchedulerState(), "a", max_attempts=1)
    s, _ = dequeue_next_job(s)
    s = record_job_outcome(s, "a", False)
    assert s.get("a").status == "dead_letter"


def test_outcome_validation() -> None:
    s = enqueue_job(SchedulerState(), "a")
    with pytest.raises(JobSchedulerError):
        record_job_outcome(s, "a", True)  # not running
    s, _ = dequeue_next_job(s)
    with pytest.raises(JobSchedulerError):
        record_job_outcome(s, "ghost", True)
    with pytest.raises(JobSchedulerError):
        record_job_outcome(s, "a", "yes")
    with pytest.raises(JobSchedulerError):
        record_job_outcome(s, "a", False, retryable=1)
    with pytest.raises(JobSchedulerError):
        record_job_outcome(s, "a", False, error=7)
    with pytest.raises(JobSchedulerError):
        record_job_outcome(s, "a", True, error="nope")
    with pytest.raises(JobSchedulerError):
        record_job_outcome(s, "", True)


def test_retry_respects_priority_against_waiting_jobs() -> None:
    s = enqueue_job(SchedulerState(), "hi", priority=5, base_backoff=5)
    s = enqueue_job(s, "lo", priority=1)
    s, job = dequeue_next_job(s)
    assert job is not None and job.job_id == "hi"
    s = record_job_outcome(s, "hi", False)
    s, job = dequeue_next_job(s, now=1)
    assert job is not None and job.job_id == "lo"
    s = record_job_outcome(s, "lo", True)
    s, job = dequeue_next_job(s, now=5)
    assert job is not None and job.job_id == "hi"


# --------------------------------------------------------------------------- #
# Serialization
# --------------------------------------------------------------------------- #
def _sample() -> SchedulerState:
    s = SchedulerState()
    s = enqueue_job(s, "b", priority=2, payload={"shot": "s1"})
    s = enqueue_job(s, "a", priority=2)
    s = enqueue_job(s, "c", max_attempts=1)
    s, _ = dequeue_next_job(s)
    s = record_job_outcome(s, "b", False, error="x")
    s, _ = dequeue_next_job(s)
    return s


def test_json_roundtrip_is_canonical_and_deterministic() -> None:
    s = _sample()
    text = s.to_json()
    assert text == s.to_json()
    assert ": " not in text and ", " not in text
    restored = SchedulerState.from_dict(text)
    assert restored == s
    assert restored.to_json() == text
    assert SchedulerState.from_dict(json.loads(text)) == s
    parsed = json.loads(text)
    assert list(parsed) == sorted(parsed)


def test_roundtrip_continues_identically() -> None:
    s = _sample()
    r = SchedulerState.from_dict(s.to_json())
    assert _drain(s, now=50) == _drain(r, now=50)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(schema="other"),
        lambda d: d.update(version="9"),
        lambda d: d.update(surprise=1),
        lambda d: d.update(jobs="x"),
        lambda d: d.update(clock=-1),
        lambda d: d["jobs"][0].update(extra=1),
        lambda d: d["jobs"][0].update(status="weird"),
        lambda d: d["jobs"][0].pop("job_id"),
        lambda d: d["jobs"].append(dict(d["jobs"][0])),
    ],
)
def test_from_dict_rejects_malformed(mutate) -> None:
    d = _sample().to_dict()
    mutate(d)
    with pytest.raises(JobSchedulerError):
        SchedulerState.from_dict(d)


def test_from_dict_rejects_bad_top_level() -> None:
    for bad in ("{not json", 42, [], None):
        with pytest.raises(JobSchedulerError):
            SchedulerState.from_dict(bad)
    with pytest.raises(JobSchedulerError):
        ScheduledJob.from_dict("x")


def test_state_validation() -> None:
    with pytest.raises(JobSchedulerError):
        SchedulerState(jobs=(ScheduledJob("a", sequence=0),), next_sequence=0)
    with pytest.raises(JobSchedulerError):
        SchedulerState(jobs=("a",), next_sequence=1)
    with pytest.raises(JobSchedulerError):
        SchedulerState(jobs="a")
    with pytest.raises(JobSchedulerError):
        SchedulerState(clock=-1)
    with pytest.raises(JobSchedulerError):
        SchedulerState().get("missing")
    with pytest.raises(JobSchedulerError):
        ScheduledJob("a", attempts=4, max_attempts=3)
    with pytest.raises(JobSchedulerError):
        ScheduledJob("a", last_error=3)
    with pytest.raises(JobSchedulerError):
        ScheduledJob("a", status="nope")


def test_state_sorts_jobs_by_sequence() -> None:
    a = ScheduledJob("a", sequence=0)
    b = ScheduledJob("b", sequence=1)
    assert [j.job_id for j in SchedulerState(jobs=(b, a), next_sequence=2).jobs] == ["a", "b"]


def test_deterministic_across_runs() -> None:
    def run() -> str:
        s = SchedulerState()
        for i in range(6):
            s = enqueue_job(s, f"j{i}", priority=i % 3, max_attempts=2, base_backoff=2)
        tick = 0
        while True:
            s, job = dequeue_next_job(s, now=tick)
            if job is None:
                if all(j.status in ("succeeded", "dead_letter") for j in s.jobs):
                    break
                tick += 1
                continue
            ok = (int(job.job_id[1:]) + job.attempts) % 2 == 0
            s = record_job_outcome(s, job.job_id, ok, error=None if ok else "e")
        return s.to_json()

    assert run() == run()


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_no_network_imports_suppressions_or_host_paths() -> None:
    banned = {"urllib", "http", "requests", "httpx", "socket", "ftplib", "time", "datetime"}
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
        for term in RETIRED:
            assert term.lower() not in text.lower()


def test_subprocess_python_uses_dash_b_convention() -> None:
    # This slice spawns no subprocesses; the guard documents the rule for future edits.
    for path in (MODULE_PATH, TEST_PATH):
        text = path.read_text(encoding="utf-8")
        assert "subprocess" not in text or '"-B"' in text
