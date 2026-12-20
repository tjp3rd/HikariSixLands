"""Deterministic local JSONL lifecycle event bus with signed envelopes.

Every lifecycle event is wrapped in an EventEnvelope whose HMAC-SHA256
signature covers the canonical JSON of the event. Envelopes are appended, one
per line, to a local JSONL log. Sequence numbers are logical and monotonic (the
number of envelopes already in the log), so no wall-clock time is recorded and
identical emit sequences produce byte-identical logs.

Canonical JSON means sorted keys, compact separators, UTF-8 text preserved,
and non-finite floats rejected. Signature verification uses the constant-time
hmac.compare_digest. Standard library only; offline, deterministic, $0.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

__all__ = [
    "ENVELOPE_FORMAT",
    "ENVELOPE_VERSION",
    "SIGNATURE_ALGORITHM",
    "EventBus",
    "EventBusError",
    "EventEnvelope",
    "EventFilter",
    "PipelineEvent",
    "canonical_json",
    "compute_event_signature",
    "emit_stage_event",
    "read_event_log",
    "verify_event_signature",
]

ENVELOPE_FORMAT = "animepipe.event_envelope"
ENVELOPE_VERSION = 1
SIGNATURE_ALGORITHM = "hmac-sha256"

_EVENT_FIELDS = ("seq", "event_type", "stage", "shot_id", "sequence_id", "payload")
_ENVELOPE_FIELDS = ("format", "version", "algorithm", "event", "signature")
_FILTER_FIELDS = ("event_type", "stage", "shot_id", "sequence_id")


class EventBusError(ValueError):
    """Invalid event, envelope, filter, secret, or corrupt event log."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EventBusError(f"{name} must be a non-empty string")
    return value


def _optional_str(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _require_str(value, name)


def _secret_bytes(secret: Any) -> bytes:
    if isinstance(secret, str):
        data = secret.encode("utf-8")
    elif isinstance(secret, (bytes, bytearray)):
        data = bytes(secret)
    else:
        raise EventBusError("secret must be str or bytes")
    if not data:
        raise EventBusError("secret must not be empty")
    return data


def _check_json_value(value: Any, where: str) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise EventBusError(f"{where} contains a non-finite number")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise EventBusError(f"{where} object keys must be strings")
            _check_json_value(item, f"{where}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _check_json_value(item, f"{where}[{index}]")
        return
    raise EventBusError(f"{where} contains a non-JSON value of type {type(value).__name__}")


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def canonical_json(payload: Any) -> str:
    """Canonical JSON text: sorted keys, compact separators, no NaN/Infinity."""
    _check_json_value(payload, "payload")
    return json.dumps(
        _plain(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


@dataclass(frozen=True)
class PipelineEvent:
    """One lifecycle event with a logical sequence number."""

    seq: int
    event_type: str
    stage: str
    shot_id: str | None = None
    sequence_id: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _is_int(self.seq) or self.seq < 0:
            raise EventBusError("seq must be a non-negative integer")
        _require_str(self.event_type, "event_type")
        _require_str(self.stage, "stage")
        _optional_str(self.shot_id, "shot_id")
        _optional_str(self.sequence_id, "sequence_id")
        if not isinstance(self.payload, Mapping):
            raise EventBusError("payload must be a mapping")
        _check_json_value(self.payload, "payload")
        object.__setattr__(self, "payload", _plain(self.payload))

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_type": self.event_type,
            "stage": self.stage,
            "shot_id": self.shot_id,
            "sequence_id": self.sequence_id,
            "payload": _plain(self.payload),
        }

    @classmethod
    def from_dict(cls, data: Any) -> PipelineEvent:
        if not isinstance(data, Mapping):
            raise EventBusError("event must be a JSON object")
        missing = [name for name in _EVENT_FIELDS if name not in data]
        if missing:
            raise EventBusError(f"event is missing fields: {', '.join(missing)}")
        extra = sorted(str(key) for key in set(data) - set(_EVENT_FIELDS))
        if extra:
            raise EventBusError(f"event has unknown fields: {', '.join(extra)}")
        return cls(
            seq=data["seq"],
            event_type=data["event_type"],
            stage=data["stage"],
            shot_id=data["shot_id"],
            sequence_id=data["sequence_id"],
            payload=data["payload"],
        )


def _event_of(event: Any) -> PipelineEvent:
    if isinstance(event, PipelineEvent):
        return event
    return PipelineEvent.from_dict(event)


def compute_event_signature(event: PipelineEvent | Mapping[str, Any], secret: Any) -> str:
    """Lowercase hex HMAC-SHA256 of the event's canonical JSON."""
    key = _secret_bytes(secret)
    body = canonical_json(_event_of(event).to_dict()).encode("utf-8")
    return hmac.new(key, body, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class EventEnvelope:
    """A signed pipeline event as stored in the JSONL log."""

    event: PipelineEvent
    signature: str
    algorithm: str = SIGNATURE_ALGORITHM
    format: str = ENVELOPE_FORMAT
    version: int = ENVELOPE_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.event, PipelineEvent):
            raise EventBusError("envelope event must be a PipelineEvent")
        sig = self.signature
        if not isinstance(sig, str) or len(sig) != 64:
            raise EventBusError("signature must be a 64-character hex string")
        if any(ch not in "0123456789abcdef" for ch in sig):
            raise EventBusError("signature must be lowercase hexadecimal")
        if self.algorithm != SIGNATURE_ALGORITHM:
            raise EventBusError(f"algorithm must be {SIGNATURE_ALGORITHM}")
        if self.format != ENVELOPE_FORMAT:
            raise EventBusError(f"format must be {ENVELOPE_FORMAT}")
        if not _is_int(self.version) or self.version != ENVELOPE_VERSION:
            raise EventBusError(f"version must be {ENVELOPE_VERSION}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "version": self.version,
            "algorithm": self.algorithm,
            "event": self.event.to_dict(),
            "signature": self.signature,
        }

    def to_json_line(self) -> str:
        return canonical_json(self.to_dict())

    @classmethod
    def from_dict(cls, data: Any) -> EventEnvelope:
        if not isinstance(data, Mapping):
            raise EventBusError("envelope must be a JSON object")
        missing = [name for name in _ENVELOPE_FIELDS if name not in data]
        if missing:
            raise EventBusError(f"envelope is missing fields: {', '.join(missing)}")
        extra = sorted(str(key) for key in set(data) - set(_ENVELOPE_FIELDS))
        if extra:
            raise EventBusError(f"envelope has unknown fields: {', '.join(extra)}")
        return cls(
            event=PipelineEvent.from_dict(data["event"]),
            signature=data["signature"],
            algorithm=data["algorithm"],
            format=data["format"],
            version=data["version"],
        )


def _sign_event(event: PipelineEvent, key: bytes) -> EventEnvelope:
    body = canonical_json(event.to_dict()).encode("utf-8")
    return EventEnvelope(event=event, signature=hmac.new(key, body, hashlib.sha256).hexdigest())


def verify_event_signature(envelope: Any, secret: Any) -> bool:
    """Constant-time check that an envelope signature matches its event.

    Accepts an EventEnvelope or its dict form. Returns False for a structurally
    invalid envelope or a signature mismatch; raises EventBusError only for an
    invalid secret.
    """
    key = _secret_bytes(secret)
    if isinstance(envelope, Mapping):
        try:
            envelope = EventEnvelope.from_dict(envelope)
        except EventBusError:
            return False
    if not isinstance(envelope, EventEnvelope):
        return False
    body = canonical_json(envelope.event.to_dict()).encode("utf-8")
    expected = hmac.new(key, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode("ascii"), envelope.signature.encode("utf-8"))


def _criteria(value: Any, name: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return (_require_str(value, name),)
    if isinstance(value, (list, tuple, set, frozenset)):
        items = tuple(sorted({_require_str(item, name) for item in value}))
        if not items:
            raise EventBusError(f"{name} filter must not be empty")
        return items
    raise EventBusError(f"{name} filter must be a string, a collection of strings, or None")


@dataclass(frozen=True)
class EventFilter:
    """Select events by event type, stage, shot id, and/or sequence id.

    Each criterion is None (match anything), a string (exact match), or a
    collection of strings (match any). All given criteria must match.
    """

    event_type: Any = None
    stage: Any = None
    shot_id: Any = None
    sequence_id: Any = None

    def __post_init__(self) -> None:
        for name in _FILTER_FIELDS:
            object.__setattr__(self, name, _criteria(getattr(self, name), name))

    def matches(self, event: PipelineEvent) -> bool:
        if not isinstance(event, PipelineEvent):
            raise EventBusError("matches() expects a PipelineEvent")
        for name in _FILTER_FIELDS:
            wanted = getattr(self, name)
            if wanted is not None and getattr(event, name) not in wanted:
                return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            name: (None if getattr(self, name) is None else list(getattr(self, name)))
            for name in _FILTER_FIELDS
        }


def _coerce_filter(flt: Any) -> EventFilter | None:
    if flt is None or isinstance(flt, EventFilter):
        return flt
    if isinstance(flt, Mapping):
        unknown = sorted(str(key) for key in set(flt) - set(_FILTER_FIELDS))
        if unknown:
            raise EventBusError(f"unknown filter keys: {', '.join(unknown)}")
        return EventFilter(**dict(flt))
    raise EventBusError("filter must be an EventFilter, a mapping, or None")


def _parse_log(text: str, source: Path) -> list[EventEnvelope]:
    envelopes: list[EventEnvelope] = []
    for lineno, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EventBusError(f"{source.name}:{lineno}: invalid JSON: {exc.msg}") from exc
        try:
            envelope = EventEnvelope.from_dict(data)
        except EventBusError as exc:
            raise EventBusError(f"{source.name}:{lineno}: {exc}") from exc
        if envelope.event.seq != len(envelopes):
            raise EventBusError(
                f"{source.name}:{lineno}: seq {envelope.event.seq} breaks monotonic order"
            )
        envelopes.append(envelope)
    return envelopes


def _read_envelopes(path: str | os.PathLike[str]) -> list[EventEnvelope]:
    source = Path(path)
    if not source.exists():
        return []
    if not source.is_file():
        raise EventBusError(f"event log is not a file: {source.name}")
    return _parse_log(source.read_text(encoding="utf-8"), source)


def _select(envelopes: list[EventEnvelope], flt: Any) -> tuple[EventEnvelope, ...]:
    chosen = _coerce_filter(flt)
    if chosen is None:
        return tuple(envelopes)
    return tuple(env for env in envelopes if chosen.matches(env.event))


def read_event_log(
    path: str | os.PathLike[str],
    flt: EventFilter | Mapping[str, Any] | None = None,
    *,
    secret: Any = None,
) -> tuple[EventEnvelope, ...]:
    """Read a JSONL event log in order, optionally filtered.

    A missing log reads as empty. Corrupt lines, invalid envelopes, or
    non-monotonic sequence numbers raise EventBusError. When secret is given,
    every envelope signature is verified before filtering.
    """
    envelopes = _read_envelopes(path)
    if secret is not None:
        for env in envelopes:
            if not verify_event_signature(env, secret):
                raise EventBusError(f"signature mismatch at seq {env.event.seq}")
    return _select(envelopes, flt)


class EventBus:
    """Append-only, signed, local JSONL event bus."""

    def __init__(self, path: str | os.PathLike[str], secret: Any) -> None:
        self.path = Path(path)
        self._secret = _secret_bytes(secret)

    def __repr__(self) -> str:
        return f"EventBus(path={self.path.name!r})"

    def emit(
        self,
        event_type: str,
        stage: str,
        *,
        shot_id: str | None = None,
        sequence_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> EventEnvelope:
        """Append one signed event; its seq is the current envelope count."""
        seq = len(_read_envelopes(self.path))
        event = PipelineEvent(
            seq=seq,
            event_type=event_type,
            stage=stage,
            shot_id=shot_id,
            sequence_id=sequence_id,
            payload={} if payload is None else payload,
        )
        envelope = _sign_event(event, self._secret)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(envelope.to_json_line() + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return envelope

    def read(
        self, flt: EventFilter | Mapping[str, Any] | None = None, *, verify: bool = True
    ) -> tuple[EventEnvelope, ...]:
        """Read this bus's log; signatures are verified unless verify is False."""
        return read_event_log(self.path, flt, secret=self._secret if verify else None)

    def verify_all(self) -> bool:
        """True when the log parses and every envelope signature is valid."""
        try:
            self.read(verify=True)
        except EventBusError:
            return False
        return True


def emit_stage_event(
    path: str | os.PathLike[str],
    secret: Any,
    stage: str,
    status: str,
    *,
    shot_id: str | None = None,
    sequence_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> EventEnvelope:
    """Append a stage lifecycle event whose event_type is 'stage.<status>'."""
    _require_str(stage, "stage")
    _require_str(status, "status")
    return EventBus(path, secret).emit(
        f"stage.{status}",
        stage,
        shot_id=shot_id,
        sequence_id=sequence_id,
        payload=payload,
    )
