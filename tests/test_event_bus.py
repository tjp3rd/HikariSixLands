"""Tests for animepipe.adapter.event_bus (signed local JSONL lifecycle event bus)."""

from __future__ import annotations

import ast
import hashlib
import hmac
import json
from pathlib import Path

import pytest

from animepipe.adapter import event_bus
from animepipe.adapter.event_bus import (
    ENVELOPE_FORMAT,
    ENVELOPE_VERSION,
    SIGNATURE_ALGORITHM,
    EventBus,
    EventBusError,
    EventEnvelope,
    EventFilter,
    PipelineEvent,
    canonical_json,
    compute_event_signature,
    emit_stage_event,
    read_event_log,
    verify_event_signature,
)
from tests.private_term_hashes import contains_private_term

SECRET = "unit-test-secret"
MODULE_PATH = Path(event_bus.__file__)


def _seed(path: Path) -> EventBus:
    bus = EventBus(path, SECRET)
    bus.emit("stage.started", "validate", shot_id="sh010", sequence_id="seqA")
    bus.emit("stage.succeeded", "validate", shot_id="sh010", sequence_id="seqA")
    bus.emit("stage.started", "render", shot_id="sh020", sequence_id="seqA")
    bus.emit("stage.failed", "render", shot_id="sh020", sequence_id="seqB", payload={"n": 2})
    bus.emit("sequence.done", "assemble", sequence_id="seqB")
    return bus


def test_exports_match_all() -> None:
    for name in (
        "PipelineEvent",
        "EventEnvelope",
        "EventFilter",
        "EventBus",
        "emit_stage_event",
        "read_event_log",
        "verify_event_signature",
    ):
        assert name in event_bus.__all__
        assert hasattr(event_bus, name)
    assert len(event_bus.__all__) == len(set(event_bus.__all__))


def test_canonical_json_is_sorted_compact_and_utf8() -> None:
    assert canonical_json({"b": 1, "a": [1, 2], "u": "\u00e9"}) == '{"a":[1,2],"b":1,"u":"\u00e9"}'
    assert canonical_json({"a": (1, {"z": None, "y": True})}) == '{"a":[1,{"y":true,"z":null}]}'


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), {1: "x"}, {"k": {1, 2}}, object()])
def test_canonical_json_rejects_non_json(bad: object) -> None:
    with pytest.raises(EventBusError):
        canonical_json(bad)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"seq": -1},
        {"seq": True},
        {"seq": 1.0},
        {"event_type": ""},
        {"event_type": 3},
        {"stage": "  "},
        {"shot_id": ""},
        {"sequence_id": 5},
        {"payload": []},
        {"payload": {"x": float("nan")}},
    ],
)
def test_pipeline_event_validation(kwargs: dict) -> None:
    base = {"seq": 0, "event_type": "stage.started", "stage": "validate"}
    base.update(kwargs)
    with pytest.raises(EventBusError):
        PipelineEvent(**base)


def test_pipeline_event_round_trip_and_payload_copy() -> None:
    payload = {"nested": {"k": [1, 2]}}
    event = PipelineEvent(0, "stage.started", "validate", "sh010", None, payload)
    payload["nested"]["k"].append(3)
    assert event.payload == {"nested": {"k": [1, 2]}}
    assert PipelineEvent.from_dict(event.to_dict()) == event
    data = json.loads(json.dumps(event.to_dict()))
    assert PipelineEvent.from_dict(data) == event


def test_pipeline_event_from_dict_rejects_bad_shapes() -> None:
    good = PipelineEvent(0, "a", "b").to_dict()
    for bad in ([], {**good, "extra": 1}, {k: v for k, v in good.items() if k != "stage"}):
        with pytest.raises(EventBusError):
            PipelineEvent.from_dict(bad)


def test_signature_matches_reference_hmac() -> None:
    event = PipelineEvent(3, "stage.done", "post", "sh001", "seq1", {"b": 2, "a": 1})
    expected = hmac.new(
        SECRET.encode("utf-8"), canonical_json(event.to_dict()).encode("utf-8"), hashlib.sha256
    ).hexdigest()
    assert compute_event_signature(event, SECRET) == expected
    assert compute_event_signature(event.to_dict(), SECRET.encode("utf-8")) == expected


@pytest.mark.parametrize("secret", ["", b"", None, 5])
def test_invalid_secret_rejected(secret: object) -> None:
    with pytest.raises(EventBusError):
        compute_event_signature(PipelineEvent(0, "a", "b"), secret)
    with pytest.raises(EventBusError):
        EventBus("unused.jsonl", secret)


def test_emit_appends_signed_canonical_lines(tmp_path: Path) -> None:
    path = tmp_path / "events" / "log.jsonl"
    bus = _seed(path)
    raw = path.read_bytes()
    assert raw.endswith(b"\n")
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 5
    for seq, line in enumerate(lines):
        data = json.loads(line)
        assert line == canonical_json(data)
        assert data["format"] == ENVELOPE_FORMAT
        assert data["version"] == ENVELOPE_VERSION
        assert data["algorithm"] == SIGNATURE_ALGORITHM
        assert data["event"]["seq"] == seq
        assert verify_event_signature(data, SECRET)
    assert bus.verify_all() is True
    assert "secret" not in raw.decode("utf-8")
    assert SECRET not in raw.decode("utf-8")


def test_identical_runs_are_byte_identical(tmp_path: Path) -> None:
    a = tmp_path / "a.jsonl"
    b = tmp_path / "b.jsonl"
    _seed(a)
    _seed(b)
    assert a.read_bytes() == b.read_bytes()


def test_separate_bus_instances_continue_sequence(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    EventBus(path, SECRET).emit("a", "s")
    env = EventBus(path, SECRET).emit("b", "s")
    assert env.event.seq == 1


def test_emit_stage_event_names_type(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    env = emit_stage_event(
        path, SECRET, "render", "started", shot_id="sh1", sequence_id="q1", payload={"x": 1}
    )
    assert isinstance(env, EventEnvelope)
    assert env.event.event_type == "stage.started"
    assert env.event.stage == "render"
    assert env.event.shot_id == "sh1"
    assert env.event.sequence_id == "q1"
    assert env.event.payload == {"x": 1}
    assert read_event_log(path) == (env,)
    for bad in ("", None):
        with pytest.raises(EventBusError):
            emit_stage_event(path, SECRET, "render", bad)


def test_verify_detects_tampering_and_wrong_secret(tmp_path: Path) -> None:
    env = EventBus(tmp_path / "log.jsonl", SECRET).emit("a", "s", payload={"v": 1})
    assert verify_event_signature(env, SECRET) is True
    assert verify_event_signature(env.to_dict(), SECRET) is True
    assert verify_event_signature(env, "other-secret") is False
    tampered = env.to_dict()
    tampered["event"]["payload"] = {"v": 2}
    assert verify_event_signature(tampered, SECRET) is False
    flipped = env.to_dict()
    flipped["signature"] = ("0" if env.signature[0] != "0" else "1") + env.signature[1:]
    assert verify_event_signature(flipped, SECRET) is False
    for bad in (None, 3, {}, {"event": {}}):
        assert verify_event_signature(bad, SECRET) is False


def test_verify_uses_compare_digest() -> None:
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "compare_digest" in calls


@pytest.mark.parametrize(
    "changes",
    [
        {"signature": "abc"},
        {"signature": "A" * 64},
        {"signature": 5},
        {"algorithm": "md5"},
        {"format": "other"},
        {"version": 2},
        {"version": True},
    ],
)
def test_envelope_validation(changes: dict) -> None:
    event = PipelineEvent(0, "a", "b")
    base = {"event": event, "signature": compute_event_signature(event, SECRET)}
    base.update(changes)
    with pytest.raises(EventBusError):
        EventEnvelope(**base)
    with pytest.raises(EventBusError):
        EventEnvelope(event="not-an-event", signature="0" * 64)


def test_envelope_from_dict_rejects_missing_and_extra() -> None:
    event = PipelineEvent(0, "a", "b")
    env = EventEnvelope(event, compute_event_signature(event, SECRET))
    assert EventEnvelope.from_dict(env.to_dict()) == env
    assert env.to_json_line() == canonical_json(env.to_dict())
    missing = env.to_dict()
    del missing["signature"]
    for bad in (missing, {**env.to_dict(), "x": 1}, []):
        with pytest.raises(EventBusError):
            EventEnvelope.from_dict(bad)


def test_read_missing_log_is_empty(tmp_path: Path) -> None:
    assert read_event_log(tmp_path / "none.jsonl") == ()
    assert EventBus(tmp_path / "none.jsonl", SECRET).read() == ()


def test_read_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(EventBusError):
        read_event_log(tmp_path)


def test_filters_by_each_field(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    _seed(path)
    def seqs(envs):
        return [e.event.seq for e in envs]

    assert seqs(read_event_log(path, EventFilter(stage="validate"))) == [0, 1]
    assert seqs(read_event_log(path, EventFilter(event_type="stage.started"))) == [0, 2]
    assert seqs(read_event_log(path, EventFilter(shot_id="sh020"))) == [2, 3]
    assert seqs(read_event_log(path, EventFilter(sequence_id="seqB"))) == [3, 4]
    assert seqs(read_event_log(path, EventFilter(stage=["render", "assemble"]))) == [2, 3, 4]
    assert seqs(read_event_log(path, EventFilter(stage="render", shot_id="sh010"))) == []
    assert seqs(read_event_log(path, {"sequence_id": "seqA", "event_type": "stage.succeeded"})) == [1]
    assert seqs(read_event_log(path, EventFilter(shot_id="sh010"))) == [0, 1]
    assert len(read_event_log(path)) == 5


def test_filter_validation_and_serialization() -> None:
    flt = EventFilter(stage={"b", "a"})
    assert flt.to_dict() == {
        "event_type": None,
        "stage": ["a", "b"],
        "shot_id": None,
        "sequence_id": None,
    }
    for bad in ({"stage": []}, {"stage": 3}, {"shot_id": ""}, {"stage": [1]}):
        with pytest.raises(EventBusError):
            EventFilter(**bad)
    with pytest.raises(EventBusError):
        EventFilter().matches("nope")
    for bad in ({"unknown": 1}, "stage", 4):
        with pytest.raises(EventBusError):
            read_event_log("missing.jsonl", bad)


def test_bus_read_verifies_signatures(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    _seed(path)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"stage.failed"', '"stage.passed"'), encoding="utf-8")
    assert len(read_event_log(path)) == 5
    with pytest.raises(EventBusError, match="signature mismatch"):
        read_event_log(path, secret=SECRET)
    other = EventBus(path, SECRET)
    with pytest.raises(EventBusError):
        other.read()
    assert len(other.read(verify=False)) == 5
    assert other.verify_all() is False
    with pytest.raises(EventBusError):
        EventBus(path, "wrong").read()


def test_corrupt_lines_raise(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    _seed(path)
    good = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(good[:2] + ["{not json"]) + "\n", encoding="utf-8")
    with pytest.raises(EventBusError, match="invalid JSON"):
        read_event_log(path)
    path.write_text("\n".join(good[:2] + ['{"a":1}']) + "\n", encoding="utf-8")
    with pytest.raises(EventBusError, match="missing fields"):
        read_event_log(path)
    path.write_text("\n".join([good[0], good[2]]) + "\n", encoding="utf-8")
    with pytest.raises(EventBusError, match="monotonic"):
        read_event_log(path)
    with pytest.raises(EventBusError):
        EventBus(path, SECRET).emit("x", "y")
    assert EventBus(path, SECRET).verify_all() is False


def test_blank_lines_and_missing_trailing_newline_ok(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    _seed(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n\n".join(lines), encoding="utf-8")
    assert len(read_event_log(path, secret=SECRET)) == 5


def test_repr_does_not_leak_secret(tmp_path: Path) -> None:
    bus = EventBus(tmp_path / "log.jsonl", SECRET)
    assert SECRET not in repr(bus)
    assert "log.jsonl" in repr(bus)


def test_unicode_payload_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    env = EventBus(path, SECRET).emit("a", "s", payload={"note": "caf\u00e9 \u2603"})
    assert "caf\u00e9" in path.read_text(encoding="utf-8")
    assert read_event_log(path, secret=SECRET)[0] == env


def test_module_is_stdlib_offline_and_clean() -> None:
    source = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    assert roots <= {"__future__", "hashlib", "hmac", "json", "math", "os", "dataclasses",
                     "pathlib", "typing"}
    test_source = Path(__file__).read_text(encoding="utf-8")
    for text in (source, test_source):
        assert not contains_private_term(text)
        low = text.lower()
        for a, b in (("ani", "mpipe"), ("shot", "manifest"), ("sheet", "manifest")):
            assert a + b not in low
        assert ("/" + "workspace" + "/") not in text
        assert ("/" + "home" + "/box") not in text
