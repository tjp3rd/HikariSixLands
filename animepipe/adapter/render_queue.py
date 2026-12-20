"""Episode render queue with a deterministic bounded retry policy.

The queue tracks one :class:`QueueJob` per idempotent SHA-256 job key built from
a shot id, a stage name and an input fingerprint. Jobs move through a bounded
retry state machine::

    pending -> running -> succeeded
    running -> retry_wait -> running        (retryable failure, attempts left)
    running -> dead_letter                  (attempts exhausted or non-retryable)
    running -> pending                      (crash recovery on load, no attempt counted)
    dead_letter -> pending                  (explicit operator requeue)

Time is a logical integer tick owned by the queue. Retry backoff is expressed in
ticks and the clock only moves forward through :meth:`RenderQueue.advance_clock`
or :meth:`RenderQueue.run_all`, so no wall-clock waiting occurs and every run is
reproducible. The queue never executes a stage itself: callers claim a job, run
the stage, and report success or failure.

Queue state is persisted as canonical JSON through an atomic temp-file plus
`os.replace` write, and can be reloaded to resume. Standard library only;
offline, deterministic, $0.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

__all__ = [
    "DEAD_LETTER_EXHAUSTED",
    "DEAD_LETTER_NON_RETRYABLE",
    "QUEUE_FORMAT",
    "QUEUE_VERSION",
    "TERMINAL_STATES",
    "DeadLetterRecord",
    "JobState",
    "QueueError",
    "QueueJob",
    "RenderQueue",
    "RetryPolicy",
    "compute_job_key",
]

QUEUE_FORMAT = "animepipe.render_queue"
QUEUE_VERSION = 1

DEAD_LETTER_EXHAUSTED = "attempts_exhausted"
DEAD_LETTER_NON_RETRYABLE = "non_retryable"



class QueueError(ValueError):
    """Invalid queue operation, policy, job key, or persisted queue state."""


class JobState(str, Enum):
    """Lifecycle states of a queued job."""

    PENDING = "pending"
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    SUCCEEDED = "succeeded"
    DEAD_LETTER = "dead_letter"


TERMINAL_STATES = frozenset({JobState.SUCCEEDED, JobState.DEAD_LETTER})


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise QueueError(f"{name} must be a non-empty string")
    return value


def _canonical(payload: Any) -> str:
    try:
        return json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise QueueError(f"payload is not canonical JSON: {exc}") from exc


def compute_job_key(
    shot_id: str,
    stage: str,
    input_fingerprint: str = "",
    payload: Mapping[str, Any] | None = None,
) -> str:
    """Idempotent SHA-256 job key over shot id, stage, input fingerprint and payload.

    The same inputs always give the same key, independent of dict key order.
    """
    _require_str(shot_id, "shot_id")
    _require_str(stage, "stage")
    if not isinstance(input_fingerprint, str):
        raise QueueError("input_fingerprint must be a string")
    if payload is not None and not isinstance(payload, Mapping):
        raise QueueError("payload must be a mapping or None")
    doc = {
        "shot_id": shot_id,
        "stage": stage,
        "input_fingerprint": input_fingerprint,
        "payload": dict(payload) if payload is not None else {},
    }
    return hashlib.sha256(_canonical(doc).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Retry policy
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retry policy with deterministic tick backoff.

    ``max_attempts`` counts every execution, including the first. After failed
    attempt ``n`` the job waits ``min(max_backoff_ticks, base_backoff_ticks *
    backoff_multiplier ** (n - 1))`` logical ticks before it can be claimed
    again. ``retryable_errors`` of `None` means every error class is retryable;
    otherwise only the listed error class names are retried.
    """

    max_attempts: int = 3
    base_backoff_ticks: int = 0
    backoff_multiplier: float = 2.0
    max_backoff_ticks: int = 0
    retryable_errors: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if not _is_int(self.max_attempts) or self.max_attempts < 1:
            raise QueueError("max_attempts must be an integer >= 1")
        if not _is_int(self.base_backoff_ticks) or self.base_backoff_ticks < 0:
            raise QueueError("base_backoff_ticks must be an integer >= 0")
        if not _is_int(self.max_backoff_ticks) or self.max_backoff_ticks < 0:
            raise QueueError("max_backoff_ticks must be an integer >= 0")
        mult = self.backoff_multiplier
        if isinstance(mult, bool) or not isinstance(mult, (int, float)):
            raise QueueError("backoff_multiplier must be a number >= 1")
        if not math.isfinite(float(mult)) or float(mult) < 1.0:
            raise QueueError("backoff_multiplier must be a finite number >= 1")
        object.__setattr__(self, "backoff_multiplier", float(mult))
        if self.max_backoff_ticks and self.max_backoff_ticks < self.base_backoff_ticks:
            raise QueueError("max_backoff_ticks must be 0 (uncapped) or >= base_backoff_ticks")
        if self.retryable_errors is not None:
            if isinstance(self.retryable_errors, str) or not isinstance(
                self.retryable_errors, (tuple, list)
            ):
                raise QueueError("retryable_errors must be a sequence of error class names or None")
            names = tuple(self.retryable_errors)
            for name in names:
                _require_str(name, "retryable_errors entry")
            object.__setattr__(self, "retryable_errors", tuple(sorted(set(names))))

    def backoff_ticks(self, failed_attempt: int) -> int:
        """Ticks to wait after the given (1-based) failed attempt number."""
        if not _is_int(failed_attempt) or failed_attempt < 1:
            raise QueueError("failed_attempt must be an integer >= 1")
        if self.base_backoff_ticks == 0:
            return 0
        try:
            raw = self.base_backoff_ticks * (self.backoff_multiplier ** (failed_attempt - 1))
        except OverflowError:
            raw = math.inf
        if not math.isfinite(raw):
            return self.max_backoff_ticks or self.base_backoff_ticks
        ticks = int(math.floor(raw + 1e-9))
        if self.max_backoff_ticks:
            ticks = min(ticks, self.max_backoff_ticks)
        return max(ticks, 0)

    def is_retryable(self, error_class: str) -> bool:
        if self.retryable_errors is None:
            return True
        return error_class in self.retryable_errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_attempts": self.max_attempts,
            "base_backoff_ticks": self.base_backoff_ticks,
            "backoff_multiplier": self.backoff_multiplier,
            "max_backoff_ticks": self.max_backoff_ticks,
            "retryable_errors": (
                None if self.retryable_errors is None else list(self.retryable_errors)
            ),
        }

    @classmethod
    def from_dict(cls, doc: Any) -> "RetryPolicy":
        if not isinstance(doc, Mapping):
            raise QueueError("retry_policy must be an object")
        allowed = {
            "max_attempts",
            "base_backoff_ticks",
            "backoff_multiplier",
            "max_backoff_ticks",
            "retryable_errors",
        }
        unknown = sorted(set(doc) - allowed)
        if unknown:
            raise QueueError(f"retry_policy has unknown keys: {unknown}")
        kwargs: dict[str, Any] = {k: doc[k] for k in allowed if k in doc}
        if kwargs.get("retryable_errors") is not None:
            if not isinstance(kwargs["retryable_errors"], list):
                raise QueueError("retry_policy.retryable_errors must be a list or null")
            kwargs["retryable_errors"] = tuple(kwargs["retryable_errors"])
        return cls(**kwargs)


# --------------------------------------------------------------------------- #
# Jobs and dead letters
# --------------------------------------------------------------------------- #
@dataclass
class QueueJob:
    """One unit of work in the render queue."""

    job_key: str
    shot_id: str
    stage: str
    input_fingerprint: str
    order: int
    priority: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    state: JobState = JobState.PENDING
    attempts: int = 0
    ready_tick: int = 0
    enqueue_count: int = 1
    last_error: str | None = None
    last_error_class: str | None = None
    result: Any = None
    history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_key": self.job_key,
            "shot_id": self.shot_id,
            "stage": self.stage,
            "input_fingerprint": self.input_fingerprint,
            "order": self.order,
            "priority": self.priority,
            "payload": json.loads(_canonical(self.payload)),
            "state": self.state.value,
            "attempts": self.attempts,
            "ready_tick": self.ready_tick,
            "enqueue_count": self.enqueue_count,
            "last_error": self.last_error,
            "last_error_class": self.last_error_class,
            "result": self.result,
            "history": [dict(h) for h in self.history],
        }

    @classmethod
    def from_dict(cls, doc: Any) -> "QueueJob":
        if not isinstance(doc, Mapping):
            raise QueueError("job entry must be an object")
        try:
            state = JobState(doc["state"])
        except (KeyError, ValueError) as exc:
            raise QueueError(f"job entry has invalid state: {doc.get('state')!r}") from exc
        job = cls(
            job_key=str(doc.get("job_key", "")),
            shot_id=_require_str(doc.get("shot_id"), "job.shot_id"),
            stage=_require_str(doc.get("stage"), "job.stage"),
            input_fingerprint=doc.get("input_fingerprint", ""),
            order=doc.get("order", -1),
            priority=doc.get("priority", 0),
            payload=dict(doc.get("payload") or {}),
            state=state,
            attempts=doc.get("attempts", 0),
            ready_tick=doc.get("ready_tick", 0),
            enqueue_count=doc.get("enqueue_count", 1),
            last_error=doc.get("last_error"),
            last_error_class=doc.get("last_error_class"),
            result=doc.get("result"),
            history=[dict(h) for h in doc.get("history", []) if isinstance(h, Mapping)],
        )
        if not isinstance(job.input_fingerprint, str):
            raise QueueError("job.input_fingerprint must be a string")
        for name in ("order", "attempts", "ready_tick", "enqueue_count"):
            value = getattr(job, name)
            if not _is_int(value) or value < 0:
                raise QueueError(f"job.{name} must be an integer >= 0")
        if not _is_int(job.priority):
            raise QueueError("job.priority must be an integer")
        expected = compute_job_key(job.shot_id, job.stage, job.input_fingerprint, job.payload)
        if job.job_key != expected:
            raise QueueError(f"job_key does not match job contents: {job.job_key!r}")
        return job


@dataclass(frozen=True)
class DeadLetterRecord:
    """A job that left the retry loop without succeeding."""

    job_key: str
    shot_id: str
    stage: str
    attempts: int
    reason: str
    error_class: str | None
    error: str | None
    tick: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_key": self.job_key,
            "shot_id": self.shot_id,
            "stage": self.stage,
            "attempts": self.attempts,
            "reason": self.reason,
            "error_class": self.error_class,
            "error": self.error,
            "tick": self.tick,
        }

    @classmethod
    def from_dict(cls, doc: Any) -> "DeadLetterRecord":
        if not isinstance(doc, Mapping):
            raise QueueError("dead_letter entry must be an object")
        reason = doc.get("reason")
        if reason not in (DEAD_LETTER_EXHAUSTED, DEAD_LETTER_NON_RETRYABLE):
            raise QueueError(f"dead_letter entry has invalid reason: {reason!r}")
        return cls(
            job_key=_require_str(doc.get("job_key"), "dead_letter.job_key"),
            shot_id=_require_str(doc.get("shot_id"), "dead_letter.shot_id"),
            stage=_require_str(doc.get("stage"), "dead_letter.stage"),
            attempts=int(doc.get("attempts", 0)),
            reason=str(reason),
            error_class=doc.get("error_class"),
            error=doc.get("error"),
            tick=int(doc.get("tick", 0)),
        )


# --------------------------------------------------------------------------- #
# Queue
# --------------------------------------------------------------------------- #
class RenderQueue:
    """Deterministic episode render queue with bounded retries and resumable state."""

    def __init__(self, retry_policy: RetryPolicy | None = None) -> None:
        self.retry_policy = retry_policy if retry_policy is not None else RetryPolicy()
        if not isinstance(self.retry_policy, RetryPolicy):
            raise QueueError("retry_policy must be a RetryPolicy")
        self.clock: int = 0
        self._jobs: dict[str, QueueJob] = {}
        self._dead_letters: list[DeadLetterRecord] = []
        self._next_order = 0
        self._duplicates_ignored = 0
        self._recoveries = 0

    # ------------------------------------------------------------- inspection
    @property
    def jobs(self) -> list[QueueJob]:
        """All jobs in enqueue order."""
        return sorted(self._jobs.values(), key=lambda j: (j.order, j.job_key))

    @property
    def dead_letters(self) -> list[DeadLetterRecord]:
        """Dead-letter records in the order the jobs were dead-lettered."""
        return list(self._dead_letters)

    def get(self, job_key: str) -> QueueJob:
        try:
            return self._jobs[job_key]
        except KeyError:
            raise QueueError(f"unknown job_key: {job_key!r}") from None

    def _event(self, job: QueueJob, event: str, **extra: Any) -> None:
        entry: dict[str, Any] = {
            "event": event,
            "tick": self.clock,
            "attempt": job.attempts,
            "state": job.state.value,
        }
        entry.update(extra)
        job.history.append(entry)

    # ---------------------------------------------------------------- enqueue
    def enqueue(
        self,
        shot_id: str,
        stage: str,
        input_fingerprint: str = "",
        payload: Mapping[str, Any] | None = None,
        priority: int = 0,
    ) -> tuple[QueueJob, bool]:
        """Add a job. Returns ``(job, created)``; a repeated key is not duplicated."""
        key = compute_job_key(shot_id, stage, input_fingerprint, payload)
        if not _is_int(priority):
            raise QueueError("priority must be an integer")
        existing = self._jobs.get(key)
        if existing is not None:
            existing.enqueue_count += 1
            self._duplicates_ignored += 1
            self._event(existing, "duplicate_enqueue")
            return existing, False
        clean_payload = json.loads(_canonical(dict(payload) if payload is not None else {}))
        job = QueueJob(
            job_key=key,
            shot_id=shot_id,
            stage=stage,
            input_fingerprint=input_fingerprint,
            order=self._next_order,
            priority=priority,
            payload=clean_payload,
            ready_tick=self.clock,
        )
        self._next_order += 1
        self._jobs[key] = job
        self._event(job, "enqueued")
        return job, True

    def enqueue_many(self, specs: Iterable[Mapping[str, Any]]) -> list[tuple[QueueJob, bool]]:
        """Enqueue job specs (``shot_id``, ``stage``, optional fingerprint/payload/priority)."""
        out: list[tuple[QueueJob, bool]] = []
        for spec in specs:
            if not isinstance(spec, Mapping):
                raise QueueError("job spec must be a mapping")
            out.append(
                self.enqueue(
                    spec.get("shot_id", ""),
                    spec.get("stage", ""),
                    spec.get("input_fingerprint", ""),
                    spec.get("payload"),
                    spec.get("priority", 0),
                )
            )
        return out

    # ------------------------------------------------------------------ clock
    def advance_clock(self, ticks: int = 1) -> int:
        """Move the logical clock forward (never backward) and release due retries."""
        if not _is_int(ticks) or ticks < 0:
            raise QueueError("ticks must be an integer >= 0")
        self.clock += ticks
        return self.clock

    def next_ready_tick(self) -> int | None:
        """Earliest tick at which a waiting job becomes claimable, or None."""
        waits = [
            j.ready_tick
            for j in self._jobs.values()
            if j.state in (JobState.PENDING, JobState.RETRY_WAIT)
        ]
        return min(waits) if waits else None

    # ------------------------------------------------------------------ claim
    def claim_next(self) -> QueueJob | None:
        """Claim the next eligible job: highest priority, then enqueue order."""
        eligible = [
            j
            for j in self._jobs.values()
            if j.state in (JobState.PENDING, JobState.RETRY_WAIT) and j.ready_tick <= self.clock
        ]
        if not eligible:
            return None
        job = min(eligible, key=lambda j: (-j.priority, j.order, j.job_key))
        job.state = JobState.RUNNING
        job.attempts += 1
        self._event(job, "claimed")
        return job

    def _running(self, job_key: str) -> QueueJob:
        job = self.get(job_key)
        if job.state is not JobState.RUNNING:
            raise QueueError(
                f"job {job_key!r} is {job.state.value}, expected {JobState.RUNNING.value}"
            )
        return job

    def mark_succeeded(self, job_key: str, result: Any = None) -> QueueJob:
        job = self._running(job_key)
        if result is not None:
            _canonical(result)
        job.state = JobState.SUCCEEDED
        job.result = result
        self._event(job, "succeeded")
        return job

    def mark_failed(
        self,
        job_key: str,
        error: str = "",
        error_class: str = "error",
        retryable: bool = True,
    ) -> QueueJob:
        """Record a failed attempt and apply the bounded retry policy."""
        job = self._running(job_key)
        if not isinstance(retryable, bool):
            raise QueueError("retryable must be a bool")
        _require_str(error_class, "error_class")
        message = str(error)
        job.last_error = message
        job.last_error_class = error_class
        policy = self.retry_policy
        can_retry = retryable and policy.is_retryable(error_class)
        if can_retry and job.attempts < policy.max_attempts:
            delay = policy.backoff_ticks(job.attempts)
            job.state = JobState.RETRY_WAIT
            job.ready_tick = self.clock + delay
            self._event(job, "retry_scheduled", error=message, error_class=error_class, delay=delay)
            return job
        reason = DEAD_LETTER_EXHAUSTED if can_retry else DEAD_LETTER_NON_RETRYABLE
        job.state = JobState.DEAD_LETTER
        self._event(job, "dead_lettered", error=message, error_class=error_class, reason=reason)
        self._dead_letters.append(
            DeadLetterRecord(
                job_key=job.job_key,
                shot_id=job.shot_id,
                stage=job.stage,
                attempts=job.attempts,
                reason=reason,
                error_class=error_class,
                error=message,
                tick=self.clock,
            )
        )
        return job

    def requeue_dead_letter(self, job_key: str) -> QueueJob:
        """Operator action: move a dead-lettered job back to pending with attempts reset."""
        job = self.get(job_key)
        if job.state is not JobState.DEAD_LETTER:
            raise QueueError(f"job {job_key!r} is {job.state.value}, not dead_letter")
        self._dead_letters = [d for d in self._dead_letters if d.job_key != job_key]
        job.state = JobState.PENDING
        job.attempts = 0
        job.ready_tick = self.clock
        self._event(job, "requeued")
        return job

    # ------------------------------------------------------------------- run
    def run_all(
        self,
        executor: Callable[[QueueJob], Any],
        max_steps: int | None = None,
    ) -> dict[str, Any]:
        """Drive the queue offline with ``executor(job)`` until no job can progress.

        The executor returns a result on success (stored on the job) and signals
        failure by raising. A raised ``QueueError`` from the queue itself is not
        caught. Any other exception is a failed attempt whose error class is the
        exception type name; an exception carrying a truthy ``non_retryable``
        attribute is treated as non-retryable. When only backoff waits remain,
        the clock jumps to the next ready tick (no waiting). ``max_steps``
        bounds the number of executions.
        """
        if max_steps is not None and (not _is_int(max_steps) or max_steps < 0):
            raise QueueError("max_steps must be an integer >= 0 or None")
        steps = 0
        while max_steps is None or steps < max_steps:
            job = self.claim_next()
            if job is None:
                nxt = self.next_ready_tick()
                if nxt is None:
                    break
                if nxt > self.clock:
                    self.clock = nxt
                continue
            steps += 1
            key = job.job_key
            try:
                result = executor(job)
            except Exception as exc:
                self.mark_failed(
                    key,
                    error=f"{type(exc).__name__}: {exc}",
                    error_class=type(exc).__name__,
                    retryable=not bool(getattr(exc, "non_retryable", False)),
                )
            else:
                self.mark_succeeded(key, result)
        summary = self.summary()
        summary["executions"] = steps
        return summary

    # --------------------------------------------------------------- summary
    def summary(self) -> dict[str, Any]:
        """Deterministic summary metrics for the queue."""
        counts = {state.value: 0 for state in JobState}
        attempts_total = 0
        retries = 0
        for job in self._jobs.values():
            counts[job.state.value] += 1
            attempts_total += job.attempts
            retries += max(job.attempts - 1, 0)
        total = len(self._jobs)
        finished = counts[JobState.SUCCEEDED.value] + counts[JobState.DEAD_LETTER.value]
        return {
            "total_jobs": total,
            "counts": counts,
            "attempts_total": attempts_total,
            "retries_total": retries,
            "succeeded": counts[JobState.SUCCEEDED.value],
            "dead_letter": counts[JobState.DEAD_LETTER.value],
            "success_rate": round(counts[JobState.SUCCEEDED.value] / total, 6) if total else 0.0,
            "complete": total == finished,
            "duplicates_ignored": self._duplicates_ignored,
            "crash_recoveries": self._recoveries,
            "clock": self.clock,
            "dead_letter_keys": [d.job_key for d in self._dead_letters],
            "retry_policy": self.retry_policy.to_dict(),
        }

    # ----------------------------------------------------------- persistence
    def to_dict(self) -> dict[str, Any]:
        return {
            "format": QUEUE_FORMAT,
            "version": QUEUE_VERSION,
            "clock": self.clock,
            "next_order": self._next_order,
            "duplicates_ignored": self._duplicates_ignored,
            "crash_recoveries": self._recoveries,
            "retry_policy": self.retry_policy.to_dict(),
            "jobs": [j.to_dict() for j in self.jobs],
            "dead_letters": [d.to_dict() for d in self._dead_letters],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    def save(self, path: str | Path) -> Path:
        """Atomically write the queue state (temp file in the same directory, then replace)."""
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        text = self.to_json()
        fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, dest)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return dest

    @classmethod
    def from_dict(cls, doc: Any, recover_running: bool = True) -> "RenderQueue":
        """Rebuild a queue from persisted state; jobs left running are recovered."""
        if not isinstance(doc, Mapping):
            raise QueueError("queue state must be a JSON object")
        if doc.get("format") != QUEUE_FORMAT:
            raise QueueError(f"not a render queue state file (format {doc.get('format')!r})")
        if doc.get("version") != QUEUE_VERSION:
            raise QueueError(f"unsupported render queue version: {doc.get('version')!r}")
        queue = cls(RetryPolicy.from_dict(doc.get("retry_policy", {})))
        clock = doc.get("clock", 0)
        if not _is_int(clock) or clock < 0:
            raise QueueError("clock must be an integer >= 0")
        queue.clock = clock
        jobs = doc.get("jobs", [])
        if not isinstance(jobs, list):
            raise QueueError("jobs must be a list")
        for entry in jobs:
            job = QueueJob.from_dict(entry)
            if job.job_key in queue._jobs:
                raise QueueError(f"duplicate job_key in queue state: {job.job_key!r}")
            queue._jobs[job.job_key] = job
        dead = doc.get("dead_letters", [])
        if not isinstance(dead, list):
            raise QueueError("dead_letters must be a list")
        queue._dead_letters = [DeadLetterRecord.from_dict(d) for d in dead]
        dead_keys = {d.job_key for d in queue._dead_letters}
        state_dead = {k for k, j in queue._jobs.items() if j.state is JobState.DEAD_LETTER}
        if dead_keys != state_dead or len(dead_keys) != len(queue._dead_letters):
            raise QueueError("dead_letters do not match the dead_letter jobs")
        orders = [j.order for j in queue._jobs.values()]
        if len(set(orders)) != len(orders):
            raise QueueError("duplicate job order values in queue state")
        next_order = doc.get("next_order", (max(orders) + 1) if orders else 0)
        if not _is_int(next_order) or next_order < ((max(orders) + 1) if orders else 0):
            raise QueueError("next_order is invalid")
        queue._next_order = next_order
        for name, attr in (
            ("duplicates_ignored", "_duplicates_ignored"),
            ("crash_recoveries", "_recoveries"),
        ):
            value = doc.get(name, 0)
            if not _is_int(value) or value < 0:
                raise QueueError(f"{name} must be an integer >= 0")
            setattr(queue, attr, value)
        if recover_running:
            for job in queue.jobs:
                if job.state is JobState.RUNNING:
                    job.attempts = max(job.attempts - 1, 0)
                    job.state = JobState.PENDING
                    job.ready_tick = queue.clock
                    queue._recoveries += 1
                    queue._event(job, "recovered_after_interrupt")
        return queue

    @classmethod
    def load(cls, path: str | Path, recover_running: bool = True) -> "RenderQueue":
        """Load queue state from JSON. Raises QueueError on unreadable or invalid state."""
        src = Path(path)
        if not src.is_file():
            raise QueueError(f"render queue state file not found: {src.name}")
        try:
            doc = json.loads(src.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            raise QueueError(f"render queue state is not readable JSON: {src.name}: {exc}") from exc
        return cls.from_dict(doc, recover_running=recover_running)
