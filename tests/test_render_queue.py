"""Tests for the episode render queue and bounded retry policy."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest

from animepipe.adapter import render_queue as rq_mod
from animepipe.adapter.render_queue import (
    DEAD_LETTER_EXHAUSTED,
    DEAD_LETTER_NON_RETRYABLE,
    QUEUE_FORMAT,
    DeadLetterRecord,
    JobState,
    QueueError,
    QueueJob,
    RenderQueue,
    RetryPolicy,
    compute_job_key,
)

MODULE_PATH = Path(rq_mod.__file__)


def _three(q: RenderQueue) -> list[QueueJob]:
    return [q.enqueue(s, "post", "fp0")[0] for s in ("shot_a", "shot_b", "shot_c")]


# ------------------------------------------------------------------ job keys
def test_job_key_is_sha256_and_deterministic():
    k1 = compute_job_key("shot_a", "post", "abc", {"b": 2, "a": 1})
    k2 = compute_job_key("shot_a", "post", "abc", {"a": 1, "b": 2})
    assert k1 == k2
    assert len(k1) == 64 and int(k1, 16) >= 0
    doc = {"shot_id": "shot_a", "stage": "post", "input_fingerprint": "abc", "payload": {"a": 1, "b": 2}}
    blob = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert k1 == hashlib.sha256(blob.encode("utf-8")).hexdigest()


def test_job_key_changes_with_each_input():
    base = compute_job_key("shot_a", "post", "abc")
    assert base != compute_job_key("shot_b", "post", "abc")
    assert base != compute_job_key("shot_a", "skinning", "abc")
    assert base != compute_job_key("shot_a", "post", "abd")
    assert base != compute_job_key("shot_a", "post", "abc", {"x": 1})


@pytest.mark.parametrize(
    "args",
    [("", "post"), ("shot", ""), ("  ", "post"), ("shot", "post", 5), ("shot", "post", "", ["x"])],
)
def test_job_key_rejects_invalid_inputs(args):
    with pytest.raises(QueueError):
        compute_job_key(*args)


def test_job_key_rejects_non_json_payload():
    with pytest.raises(QueueError):
        compute_job_key("shot", "post", "", {"bad": float("nan")})
    with pytest.raises(QueueError):
        compute_job_key("shot", "post", "", {"bad": object()})


# --------------------------------------------------------------- retry policy
def test_retry_policy_defaults_and_dict_roundtrip():
    p = RetryPolicy()
    assert p.max_attempts == 3
    assert p.retryable_errors is None
    p2 = RetryPolicy(max_attempts=4, base_backoff_ticks=1, backoff_multiplier=3, retryable_errors=["B", "A", "A"])
    assert p2.retryable_errors == ("A", "B")
    assert p2.backoff_multiplier == 3.0
    assert RetryPolicy.from_dict(json.loads(json.dumps(p2.to_dict()))) == p2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"max_attempts": True},
        {"max_attempts": 1.5},
        {"base_backoff_ticks": -1},
        {"max_backoff_ticks": -1},
        {"backoff_multiplier": 0.5},
        {"backoff_multiplier": float("inf")},
        {"backoff_multiplier": "2"},
        {"base_backoff_ticks": 5, "max_backoff_ticks": 2},
        {"retryable_errors": "Timeout"},
        {"retryable_errors": [""]},
    ],
)
def test_retry_policy_validation(kwargs):
    with pytest.raises(QueueError):
        RetryPolicy(**kwargs)


def test_retry_policy_from_dict_validation():
    with pytest.raises(QueueError):
        RetryPolicy.from_dict([])
    with pytest.raises(QueueError):
        RetryPolicy.from_dict({"unknown": 1})
    with pytest.raises(QueueError):
        RetryPolicy.from_dict({"retryable_errors": "Timeout"})


def test_backoff_schedule_is_exponential_and_capped():
    p = RetryPolicy(base_backoff_ticks=2, backoff_multiplier=2)
    assert [p.backoff_ticks(n) for n in (1, 2, 3, 4)] == [2, 4, 8, 16]
    capped = RetryPolicy(base_backoff_ticks=2, backoff_multiplier=3, max_backoff_ticks=10)
    assert [capped.backoff_ticks(n) for n in (1, 2, 3)] == [2, 6, 10]
    frac = RetryPolicy(base_backoff_ticks=3, backoff_multiplier=1.5)
    assert [frac.backoff_ticks(n) for n in (1, 2, 3)] == [3, 4, 6]
    assert RetryPolicy().backoff_ticks(5) == 0
    huge = RetryPolicy(base_backoff_ticks=10**6, backoff_multiplier=10.0, max_backoff_ticks=10**7)
    assert huge.backoff_ticks(1000) == 10**7
    with pytest.raises(QueueError):
        p.backoff_ticks(0)


def test_retryable_error_classes():
    p = RetryPolicy(retryable_errors=("Timeout",))
    assert p.is_retryable("Timeout")
    assert not p.is_retryable("ValueError")
    assert RetryPolicy().is_retryable("Anything")


# -------------------------------------------------------------------- enqueue
def test_enqueue_is_idempotent_by_job_key():
    q = RenderQueue()
    job, created = q.enqueue("shot_a", "post", "fp")
    assert created and job.state is JobState.PENDING and job.order == 0
    again, created2 = q.enqueue("shot_a", "post", "fp")
    assert not created2 and again is job
    assert job.enqueue_count == 2
    assert len(q.jobs) == 1
    assert q.summary()["duplicates_ignored"] == 1
    other, created3 = q.enqueue("shot_a", "post", "fp2")
    assert created3 and other.order == 1


def test_enqueue_many_and_priority_validation():
    q = RenderQueue()
    res = q.enqueue_many([
        {"shot_id": "s1", "stage": "post"},
        {"shot_id": "s2", "stage": "skinning", "input_fingerprint": "x", "priority": 5},
        {"shot_id": "s1", "stage": "post"},
    ])
    assert [c for _, c in res] == [True, True, False]
    with pytest.raises(QueueError):
        q.enqueue("s3", "post", priority=True)
    with pytest.raises(QueueError):
        q.enqueue_many(["not a mapping"])
    with pytest.raises(QueueError):
        RenderQueue(retry_policy="bad")


def test_claim_order_priority_then_enqueue_order():
    q = RenderQueue()
    a, b, c = _three(q)
    d, _ = q.enqueue("shot_d", "post", priority=10)
    order = []
    while (job := q.claim_next()) is not None:
        order.append(job.shot_id)
        q.mark_succeeded(job.job_key)
    assert order == ["shot_d", "shot_a", "shot_b", "shot_c"]
    assert d.attempts == 1 and a.state is JobState.SUCCEEDED
    assert b.attempts == 1 and c.attempts == 1


def test_get_unknown_key():
    with pytest.raises(QueueError):
        RenderQueue().get("missing")


# ------------------------------------------------------- retry state machine
def test_bounded_retry_then_dead_letter():
    q = RenderQueue(RetryPolicy(max_attempts=3))
    (job,) = [q.enqueue("shot_a", "post")[0]]
    for expected in (1, 2):
        claimed = q.claim_next()
        assert claimed is job and job.attempts == expected
        q.mark_failed(job.job_key, "transient", "Timeout")
        assert job.state is JobState.RETRY_WAIT  # zero backoff: immediately claimable
        assert job.ready_tick <= q.clock
    assert q.claim_next() is job and job.attempts == 3
    q.mark_failed(job.job_key, "transient", "Timeout")
    assert job.state is JobState.DEAD_LETTER
    assert job.attempts == 3
    assert q.claim_next() is None
    (record,) = q.dead_letters
    assert isinstance(record, DeadLetterRecord)
    assert record.reason == DEAD_LETTER_EXHAUSTED
    assert record.attempts == 3 and record.error_class == "Timeout"
    with pytest.raises(QueueError):
        q.mark_succeeded(job.job_key)


def test_single_attempt_policy_dead_letters_immediately():
    q = RenderQueue(RetryPolicy(max_attempts=1))
    job, _ = q.enqueue("shot_a", "post")
    q.claim_next()
    q.mark_failed(job.job_key, "x")
    assert job.state is JobState.DEAD_LETTER
    assert q.dead_letters[0].reason == DEAD_LETTER_EXHAUSTED


def test_non_retryable_failure_goes_straight_to_dead_letter():
    q = RenderQueue(RetryPolicy(max_attempts=5))
    job, _ = q.enqueue("shot_a", "post")
    q.claim_next()
    q.mark_failed(job.job_key, "bad contract", "ContractError", retryable=False)
    assert job.state is JobState.DEAD_LETTER and job.attempts == 1
    assert q.dead_letters[0].reason == DEAD_LETTER_NON_RETRYABLE


def test_policy_retryable_error_classes_filter():
    q = RenderQueue(RetryPolicy(max_attempts=5, retryable_errors=("Timeout",)))
    job, _ = q.enqueue("shot_a", "post")
    q.claim_next()
    q.mark_failed(job.job_key, "slow", "Timeout")
    assert job.state is JobState.RETRY_WAIT
    q.claim_next()
    q.mark_failed(job.job_key, "bad", "ValueError")
    assert job.state is JobState.DEAD_LETTER
    assert q.dead_letters[0].reason == DEAD_LETTER_NON_RETRYABLE


def test_mark_requires_running_state_and_valid_args():
    q = RenderQueue()
    job, _ = q.enqueue("shot_a", "post")
    with pytest.raises(QueueError):
        q.mark_succeeded(job.job_key)
    with pytest.raises(QueueError):
        q.mark_failed(job.job_key)
    q.claim_next()
    with pytest.raises(QueueError):
        q.mark_failed(job.job_key, "x", retryable="yes")
    with pytest.raises(QueueError):
        q.mark_failed(job.job_key, "x", error_class="")
    with pytest.raises(QueueError):
        q.mark_succeeded(job.job_key, {"v": float("nan")})
    assert job.state is JobState.RUNNING


def test_backoff_uses_logical_clock_without_sleeping():
    q = RenderQueue(RetryPolicy(max_attempts=4, base_backoff_ticks=2, backoff_multiplier=2))
    job, _ = q.enqueue("shot_a", "post")
    q.claim_next()
    q.mark_failed(job.job_key, "x")
    assert job.ready_tick == 2
    assert q.claim_next() is None
    assert q.next_ready_tick() == 2
    q.advance_clock(1)
    assert q.claim_next() is None
    q.advance_clock(1)
    assert q.claim_next() is job and job.attempts == 2
    q.mark_failed(job.job_key, "x")
    assert job.ready_tick == q.clock + 4
    for bad in (-1, True, 1.5):
        with pytest.raises(QueueError):
            q.advance_clock(bad)


def test_next_ready_tick_none_when_nothing_waiting():
    q = RenderQueue()
    assert q.next_ready_tick() is None
    job, _ = q.enqueue("shot_a", "post")
    q.claim_next()
    q.mark_succeeded(job.job_key)
    assert q.next_ready_tick() is None


def test_requeue_dead_letter():
    q = RenderQueue(RetryPolicy(max_attempts=1))
    job, _ = q.enqueue("shot_a", "post")
    other, _ = q.enqueue("shot_b", "post")
    with pytest.raises(QueueError):
        q.requeue_dead_letter(other.job_key)
    q.claim_next()
    q.mark_failed(job.job_key, "x")
    q.advance_clock(3)
    q.requeue_dead_letter(job.job_key)
    assert job.state is JobState.PENDING and job.attempts == 0 and job.ready_tick == 3
    assert q.dead_letters == []
    q.claim_next()
    q.mark_succeeded(job.job_key, {"out": "clip"})
    assert job.result == {"out": "clip"}


# -------------------------------------------------------------------- run_all
class _Fatal(RuntimeError):
    non_retryable = True


def test_run_all_mixed_outcomes_and_determinism():
    def build() -> RenderQueue:
        q = RenderQueue(RetryPolicy(max_attempts=3, base_backoff_ticks=2))
        _three(q)
        return q

    calls: list[tuple[str, int]] = []

    def executor(job: QueueJob):
        calls.append((job.shot_id, job.attempts))
        if job.shot_id == "shot_b":
            if job.attempts < 3:
                raise TimeoutError("slow")
            return "late"
        if job.shot_id == "shot_c":
            raise _Fatal("never")
        return {"ok": job.shot_id}

    q = build()
    summary = q.run_all(executor)
    assert summary["executions"] == 5
    assert summary["succeeded"] == 2 and summary["dead_letter"] == 1
    assert summary["complete"] is True
    assert summary["clock"] == 6
    assert calls == [
        ("shot_a", 1),
        ("shot_b", 1),
        ("shot_c", 1),
        ("shot_b", 2),
        ("shot_b", 3),
    ]
    q2 = build()
    q2.run_all(executor)
    assert q2.to_json() == q.to_json()


def test_run_all_exhausts_retries_and_respects_max_steps():
    q = RenderQueue(RetryPolicy(max_attempts=2))
    _three(q)

    def always_fail(job: QueueJob):
        raise RuntimeError("nope")

    s = q.run_all(always_fail, max_steps=1)
    assert s["executions"] == 1 and s["complete"] is False
    s = q.run_all(always_fail)
    assert s["dead_letter"] == 3 and s["complete"] is True
    assert all(d.reason == DEAD_LETTER_EXHAUSTED for d in q.dead_letters)
    for bad in (-1, 1.5, True):
        with pytest.raises(QueueError):
            q.run_all(always_fail, max_steps=bad)


def test_run_all_empty_queue():
    s = RenderQueue().run_all(lambda job: None)
    assert s["executions"] == 0 and s["total_jobs"] == 0 and s["success_rate"] == 0.0


# -------------------------------------------------------------------- summary
def test_summary_metrics():
    q = RenderQueue(RetryPolicy(max_attempts=1))
    a, b, c = _three(q)
    q.enqueue("shot_a", "post", "fp0")
    q.claim_next()
    q.mark_succeeded(a.job_key)
    q.claim_next()
    q.mark_failed(b.job_key, "x")
    s = q.summary()
    assert s["total_jobs"] == 3
    assert s["counts"] == {"pending": 1, "running": 0, "retry_wait": 0, "succeeded": 1, "dead_letter": 1}
    assert s["attempts_total"] == 2 and s["retries_total"] == 0
    assert s["success_rate"] == round(1 / 3, 6)
    assert s["complete"] is False
    assert s["duplicates_ignored"] == 1
    assert s["dead_letter_keys"] == [b.job_key]
    assert c.state is JobState.PENDING
    json.dumps(s, allow_nan=False)


# ---------------------------------------------------------------- persistence
def test_save_and_load_roundtrip_is_byte_identical(tmp_path):
    q = RenderQueue(RetryPolicy(max_attempts=3, base_backoff_ticks=1))
    a, b, c = _three(q)
    q.claim_next()
    q.mark_succeeded(a.job_key, {"frames": 48})
    q.claim_next()
    q.mark_failed(b.job_key, "slow", "Timeout")
    path = q.save(tmp_path / "state" / "queue.json")
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert text == q.to_json()
    doc = json.loads(text)
    assert doc["format"] == QUEUE_FORMAT
    loaded = RenderQueue.load(path)
    assert loaded.to_json() == text
    assert loaded.summary()["counts"]["retry_wait"] == 1
    assert c.state is JobState.PENDING
    assert sorted(p.name for p in path.parent.iterdir()) == ["queue.json"]


def test_load_recovers_running_jobs_without_counting_attempt(tmp_path):
    q = RenderQueue()
    a, b, _ = _three(q)
    q.claim_next()
    assert a.state is JobState.RUNNING and a.attempts == 1
    path = q.save(tmp_path / "queue.json")
    kept = RenderQueue.load(path, recover_running=False)
    assert kept.get(a.job_key).state is JobState.RUNNING
    resumed = RenderQueue.load(path)
    job = resumed.get(a.job_key)
    assert job.state is JobState.PENDING and job.attempts == 0
    assert job.history[-1]["event"] == "recovered_after_interrupt"
    assert resumed.summary()["crash_recoveries"] == 1
    nxt = resumed.claim_next()
    assert nxt is not None and nxt.job_key == a.job_key and nxt.attempts == 1
    assert resumed.get(b.job_key).state is JobState.PENDING


def test_resume_after_save_continues_identically(tmp_path):
    def executor(job: QueueJob):
        if job.shot_id == "shot_b" and job.attempts == 1:
            raise TimeoutError("slow")
        return job.shot_id

    full = RenderQueue(RetryPolicy(max_attempts=3, base_backoff_ticks=2))
    _three(full)
    full.run_all(executor)

    part = RenderQueue(RetryPolicy(max_attempts=3, base_backoff_ticks=2))
    _three(part)
    part.run_all(executor, max_steps=2)
    path = part.save(tmp_path / "q.json")
    resumed = RenderQueue.load(path)
    resumed.run_all(executor)
    assert resumed.to_json() == full.to_json()


def test_save_failure_leaves_no_temp_files(tmp_path, monkeypatch):
    q = RenderQueue()
    _three(q)
    path = q.save(tmp_path / "q.json")
    before = path.read_text(encoding="utf-8")

    def boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(rq_mod.os, "replace", boom)
    q.claim_next()
    with pytest.raises(OSError):
        q.save(path)
    assert path.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["q.json"]


def test_load_rejects_missing_and_corrupt_files(tmp_path):
    with pytest.raises(QueueError):
        RenderQueue.load(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(QueueError):
        RenderQueue.load(bad)
    bad.write_bytes(b"\xff\xfe")
    with pytest.raises(QueueError):
        RenderQueue.load(bad)


def _saved_doc(tmp_path) -> dict:
    q = RenderQueue(RetryPolicy(max_attempts=1))
    a, b, _ = _three(q)
    q.claim_next()
    q.mark_failed(a.job_key, "x")
    return q.to_dict()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(format="other"),
        lambda d: d.update(version=99),
        lambda d: d.update(clock=-1),
        lambda d: d.update(jobs={}),
        lambda d: d.update(dead_letters={}),
        lambda d: d.update(dead_letters=[]),
        lambda d: d["jobs"].append(dict(d["jobs"][0])),
        lambda d: d["jobs"][0].update(state="bogus"),
        lambda d: d["jobs"][0].update(job_key="0" * 64),
        lambda d: d["jobs"][1].update(order=d["jobs"][0]["order"]) or d["jobs"][1].update(
            shot_id=d["jobs"][1]["shot_id"]
        ),
        lambda d: d["jobs"][1].update(attempts=-1),
        lambda d: d["jobs"][1].update(priority="x"),
        lambda d: d["jobs"][1].update(input_fingerprint=3),
        lambda d: d["jobs"][1].update(shot_id=""),
        lambda d: d.update(next_order=0),
        lambda d: d.update(duplicates_ignored=-1),
        lambda d: d["dead_letters"][0].update(reason="other"),
        lambda d: d["dead_letters"][0].update(job_key=""),
        lambda d: d.update(retry_policy={"max_attempts": 0}),
    ],
)
def test_from_dict_rejects_invalid_state(tmp_path, mutate):
    doc = _saved_doc(tmp_path)
    mutate(doc)
    with pytest.raises(QueueError):
        RenderQueue.from_dict(doc)


def test_from_dict_rejects_non_object_and_bad_entries():
    with pytest.raises(QueueError):
        RenderQueue.from_dict([])
    with pytest.raises(QueueError):
        QueueJob.from_dict("x")
    with pytest.raises(QueueError):
        DeadLetterRecord.from_dict(None)


def test_duplicate_order_rejected(tmp_path):
    doc = _saved_doc(tmp_path)
    j0, j1 = doc["jobs"][0], doc["jobs"][1]
    j1["order"] = j0["order"]
    with pytest.raises(QueueError):
        RenderQueue.from_dict(doc)


# -------------------------------------------------------------------- hygiene
def test_module_has_no_network_sleep_or_forbidden_tokens():
    src = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {
        "__future__", "hashlib", "json", "math", "os", "tempfile", "dataclasses", "enum",
        "pathlib", "typing",
    }
    assert "sleep" not in src
    for token in ("/" + "workspace/", "ani" + "mpipe", "I" + "GS"):
        assert token not in src
        assert token not in Path(__file__).read_text(encoding="utf-8")


def test_state_file_contains_no_absolute_paths(tmp_path):
    q = RenderQueue()
    _three(q)
    path = q.save(tmp_path / "q.json")
    text = path.read_text(encoding="utf-8")
    assert str(tmp_path) not in text
    assert "/" + "workspace" not in text
