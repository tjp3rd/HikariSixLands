"""adapter/job_scheduler: deterministic local priority queue with retry backoff.

Pure standard library, offline ($0) and deterministic. The scheduler is a pure
state machine over an immutable :class:`SchedulerState`: every operation takes a
state and returns a new state (plus the affected job), never mutating its input.

Time is a logical integer tick owned by the caller. The clock only moves forward
through an explicit `now` argument, so no wall-clock reading or waiting occurs
and every run is reproducible across machines. The scheduler never executes a
job itself: callers enqueue jobs, dequeue the next ready job, run it, and record
the outcome.

Ordering: higher `priority` first; ties go to the earliest enqueue order
(sequence), then to the lexicographically smaller job id. A job waiting on retry
backoff becomes eligible again once the clock reaches its `ready_at` tick.

Retry backoff after failed attempt `n` (1-based) is
`min(max_backoff, base_backoff * multiplier ** (n - 1))` logical ticks, rounded
half-up to an integer. When attempts are exhausted, or a failure is marked
non-retryable, the job moves to `dead_letter`.

Lifecycle::

    queued -> running -> succeeded
    running -> queued          (retryable failure, attempts left, backoff applied)
    running -> dead_letter     (attempts exhausted or non-retryable failure)

State serializes to canonical JSON (sorted keys, compact separators), so a
snapshot is byte-identical for equal states and portable between machines.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

__all__ = [
    "JOB_STATUSES",
    "SCHEDULER_SCHEMA",
    "SCHEDULER_VERSION",
    "JobSchedulerError",
    "ScheduledJob",
    "SchedulerState",
    "dequeue_next_job",
    "enqueue_job",
    "record_job_outcome",
]

SCHEDULER_SCHEMA = "job_scheduler_state"
SCHEDULER_VERSION = "1.0"

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_DEAD_LETTER = "dead_letter"
JOB_STATUSES: tuple[str, ...] = (
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    STATUS_DEAD_LETTER,
)


class JobSchedulerError(ValueError):
    """Raised when a scheduler input, operation or persisted state is invalid."""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_int(value: object, label: str, minimum: int) -> int:
    if not _is_int(value) or value < minimum:
        raise JobSchedulerError(f"{label} must be an integer >= {minimum}")
    return value


def _check_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise JobSchedulerError(f"{label} must be a non-empty string")
    return value


def _check_number(value: object, label: str, minimum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise JobSchedulerError(f"{label} must be a number >= {minimum}")
    if not math.isfinite(float(value)) or float(value) < minimum:
        raise JobSchedulerError(f"{label} must be a finite number >= {minimum}")
    return float(value)


def _check_payload(value: object, label: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise JobSchedulerError(f"{label} must be a mapping or None")
    doc = dict(value)
    for key in doc:
        if not isinstance(key, str):
            raise JobSchedulerError(f"{label} keys must be strings")
    try:
        text = json.dumps(doc, sort_keys=True, allow_nan=False, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise JobSchedulerError(f"{label} is not JSON-serializable: {exc}") from exc
    return json.loads(text)


def _canonical(doc: Any) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


# --------------------------------------------------------------------------- #
# Job
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ScheduledJob:
    """One job tracked by the scheduler."""

    job_id: str
    priority: int = 0
    status: str = STATUS_QUEUED
    attempts: int = 0
    max_attempts: int = 3
    base_backoff: int = 1
    backoff_multiplier: float = 2.0
    max_backoff: int = 0
    sequence: int = 0
    enqueued_at: int = 0
    ready_at: int = 0
    last_error: str | None = None
    payload: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        _check_id(self.job_id, "job_id")
        if not _is_int(self.priority):
            raise JobSchedulerError("priority must be an integer")
        if self.status not in JOB_STATUSES:
            raise JobSchedulerError(f"status must be one of {list(JOB_STATUSES)}")
        _check_int(self.attempts, "attempts", 0)
        _check_int(self.max_attempts, "max_attempts", 1)
        if self.attempts > self.max_attempts:
            raise JobSchedulerError("attempts must not exceed max_attempts")
        _check_int(self.base_backoff, "base_backoff", 0)
        object.__setattr__(
            self, "backoff_multiplier", _check_number(self.backoff_multiplier, "backoff_multiplier", 1.0)
        )
        _check_int(self.max_backoff, "max_backoff", 0)
        if self.max_backoff and self.max_backoff < self.base_backoff:
            raise JobSchedulerError("max_backoff must be 0 (uncapped) or >= base_backoff")
        _check_int(self.sequence, "sequence", 0)
        _check_int(self.enqueued_at, "enqueued_at", 0)
        _check_int(self.ready_at, "ready_at", 0)
        if self.last_error is not None and not isinstance(self.last_error, str):
            raise JobSchedulerError("last_error must be a string or None")
        object.__setattr__(self, "payload", _check_payload(self.payload, "payload"))

    def backoff_ticks(self, failed_attempt: int) -> int:
        """Backoff in ticks after the given 1-based failed attempt."""
        _check_int(failed_attempt, "failed_attempt", 1)
        if self.base_backoff == 0:
            return 0
        try:
            raw = self.base_backoff * (self.backoff_multiplier ** (failed_attempt - 1))
        except OverflowError:
            raw = math.inf
        if not math.isfinite(raw):
            return self.max_backoff or self.base_backoff
        ticks = int(math.floor(raw + 0.5))
        if self.max_backoff:
            ticks = min(ticks, self.max_backoff)
        return max(ticks, 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "priority": self.priority,
            "status": self.status,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "base_backoff": self.base_backoff,
            "backoff_multiplier": self.backoff_multiplier,
            "max_backoff": self.max_backoff,
            "sequence": self.sequence,
            "enqueued_at": self.enqueued_at,
            "ready_at": self.ready_at,
            "last_error": self.last_error,
            "payload": dict(self.payload or {}),
        }

    @classmethod
    def from_dict(cls, doc: Any) -> ScheduledJob:
        if not isinstance(doc, Mapping):
            raise JobSchedulerError("job entry must be a mapping")
        unknown = sorted(set(doc) - set(_JOB_KEYS))
        if unknown:
            raise JobSchedulerError(f"job entry has unknown keys: {unknown}")
        if "job_id" not in doc:
            raise JobSchedulerError("job entry is missing job_id")
        return cls(**{k: doc[k] for k in _JOB_KEYS if k in doc})


_JOB_KEYS = (
    "job_id", "priority", "status", "attempts", "max_attempts", "base_backoff",
    "backoff_multiplier", "max_backoff", "sequence", "enqueued_at", "ready_at",
    "last_error", "payload",
)


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SchedulerState:
    """Immutable snapshot of the scheduler: logical clock, jobs and counters."""

    clock: int = 0
    next_sequence: int = 0
    jobs: tuple[ScheduledJob, ...] = ()

    def __post_init__(self) -> None:
        _check_int(self.clock, "clock", 0)
        _check_int(self.next_sequence, "next_sequence", 0)
        if isinstance(self.jobs, (str, bytes)) or not isinstance(self.jobs, (tuple, list)):
            raise JobSchedulerError("jobs must be a sequence of ScheduledJob")
        jobs = tuple(self.jobs)
        seen: set[str] = set()
        seqs: set[int] = set()
        for job in jobs:
            if not isinstance(job, ScheduledJob):
                raise JobSchedulerError("jobs entries must be ScheduledJob instances")
            if job.job_id in seen:
                raise JobSchedulerError(f"duplicate job_id: {job.job_id}")
            if job.sequence in seqs:
                raise JobSchedulerError(f"duplicate sequence: {job.sequence}")
            if job.sequence >= self.next_sequence:
                raise JobSchedulerError("next_sequence must exceed every job sequence")
            seen.add(job.job_id)
            seqs.add(job.sequence)
        object.__setattr__(self, "jobs", tuple(sorted(jobs, key=lambda j: j.sequence)))

    def get(self, job_id: str) -> ScheduledJob:
        for job in self.jobs:
            if job.job_id == job_id:
                return job
        raise JobSchedulerError(f"unknown job_id: {job_id}")

    def counts(self) -> dict[str, int]:
        out = {status: 0 for status in JOB_STATUSES}
        for job in self.jobs:
            out[job.status] += 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEDULER_SCHEMA,
            "version": SCHEDULER_VERSION,
            "clock": self.clock,
            "next_sequence": self.next_sequence,
            "jobs": [job.to_dict() for job in self.jobs],
        }

    def to_json(self) -> str:
        """Canonical JSON text (sorted keys, compact separators)."""
        return _canonical(self.to_dict())

    @classmethod
    def from_dict(cls, doc: Any) -> SchedulerState:
        if isinstance(doc, str):
            try:
                doc = json.loads(doc)
            except ValueError as exc:
                raise JobSchedulerError(f"state is not valid JSON: {exc}") from exc
        if not isinstance(doc, Mapping):
            raise JobSchedulerError("state must be a mapping or JSON text")
        unknown = sorted(set(doc) - {"schema", "version", "clock", "next_sequence", "jobs"})
        if unknown:
            raise JobSchedulerError(f"state has unknown keys: {unknown}")
        if doc.get("schema") != SCHEDULER_SCHEMA:
            raise JobSchedulerError(f"schema must be {SCHEDULER_SCHEMA!r}")
        if doc.get("version") != SCHEDULER_VERSION:
            raise JobSchedulerError(f"version must be {SCHEDULER_VERSION!r}")
        raw_jobs = doc.get("jobs", [])
        if isinstance(raw_jobs, (str, bytes)) or not isinstance(raw_jobs, (list, tuple)):
            raise JobSchedulerError("jobs must be a list")
        return cls(
            clock=doc.get("clock", 0),
            next_sequence=doc.get("next_sequence", 0),
            jobs=tuple(ScheduledJob.from_dict(j) for j in raw_jobs),
        )

    def _replace_job(self, updated: ScheduledJob, clock: int) -> SchedulerState:
        jobs = tuple(updated if j.job_id == updated.job_id else j for j in self.jobs)
        return SchedulerState(clock=clock, next_sequence=self.next_sequence, jobs=jobs)


def _advance(state: SchedulerState, now: object) -> int:
    if now is None:
        return state.clock
    tick = _check_int(now, "now", 0)
    if tick < state.clock:
        raise JobSchedulerError(f"now ({tick}) must not move the clock backwards from {state.clock}")
    return tick


def _require_state(state: object) -> SchedulerState:
    if not isinstance(state, SchedulerState):
        raise JobSchedulerError("state must be a SchedulerState")
    return state


# --------------------------------------------------------------------------- #
# Operations
# --------------------------------------------------------------------------- #
def enqueue_job(
    state: SchedulerState,
    job_id: str,
    *,
    priority: int = 0,
    payload: Mapping[str, Any] | None = None,
    max_attempts: int = 3,
    base_backoff: int = 1,
    backoff_multiplier: float = 2.0,
    max_backoff: int = 0,
    not_before: int | None = None,
    now: int | None = None,
) -> SchedulerState:
    """Add a new queued job and return the new state.

    `not_before` delays eligibility until that logical tick (default: the
    current clock, i.e. eligible immediately). Re-using an existing job_id is an
    error, which keeps enqueue idempotent-safe against accidental duplicates.
    """
    _require_state(state)
    clock = _advance(state, now)
    _check_id(job_id, "job_id")
    if any(j.job_id == job_id for j in state.jobs):
        raise JobSchedulerError(f"job_id already enqueued: {job_id}")
    ready_at = clock if not_before is None else _check_int(not_before, "not_before", 0)
    job = ScheduledJob(
        job_id=job_id,
        priority=priority,
        status=STATUS_QUEUED,
        attempts=0,
        max_attempts=max_attempts,
        base_backoff=base_backoff,
        backoff_multiplier=backoff_multiplier,
        max_backoff=max_backoff,
        sequence=state.next_sequence,
        enqueued_at=clock,
        ready_at=ready_at,
        last_error=None,
        payload=payload,
    )
    return SchedulerState(
        clock=clock, next_sequence=state.next_sequence + 1, jobs=state.jobs + (job,)
    )


def _order_key(job: ScheduledJob) -> tuple[int, int, str]:
    return (-job.priority, job.sequence, job.job_id)


def dequeue_next_job(
    state: SchedulerState, *, now: int | None = None
) -> tuple[SchedulerState, ScheduledJob | None]:
    """Claim the highest-priority ready job; mark it running and count the attempt.

    Returns `(new_state, job)` where `job` is the claimed job in its running
    form, or `(new_state, None)` when no queued job is ready at the clock.
    """
    _require_state(state)
    clock = _advance(state, now)
    ready = [j for j in state.jobs if j.status == STATUS_QUEUED and j.ready_at <= clock]
    if not ready:
        return replace(state, clock=clock), None
    chosen = min(ready, key=_order_key)
    claimed = replace(chosen, status=STATUS_RUNNING, attempts=chosen.attempts + 1)
    return state._replace_job(claimed, clock), claimed


def record_job_outcome(
    state: SchedulerState,
    job_id: str,
    succeeded: bool,
    *,
    error: str | None = None,
    retryable: bool = True,
    now: int | None = None,
) -> SchedulerState:
    """Record the result of a running job.

    Success moves the job to `succeeded`. A retryable failure with attempts
    left re-queues it with `ready_at = clock + backoff`; otherwise the job
    moves to `dead_letter`.
    """
    _require_state(state)
    clock = _advance(state, now)
    _check_id(job_id, "job_id")
    if not isinstance(succeeded, bool):
        raise JobSchedulerError("succeeded must be a bool")
    if not isinstance(retryable, bool):
        raise JobSchedulerError("retryable must be a bool")
    if error is not None and not isinstance(error, str):
        raise JobSchedulerError("error must be a string or None")
    job = state.get(job_id)
    if job.status != STATUS_RUNNING:
        raise JobSchedulerError(f"job {job_id} is not running (status {job.status})")
    if succeeded:
        if error is not None:
            raise JobSchedulerError("a successful outcome must not carry an error")
        updated = replace(job, status=STATUS_SUCCEEDED, last_error=None)
    elif retryable and job.attempts < job.max_attempts:
        updated = replace(
            job,
            status=STATUS_QUEUED,
            ready_at=clock + job.backoff_ticks(job.attempts),
            last_error=error,
        )
    else:
        updated = replace(job, status=STATUS_DEAD_LETTER, last_error=error)
    return state._replace_job(updated, clock)
