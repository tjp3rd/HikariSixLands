from __future__ import annotations

import json
from pathlib import Path

import pytest

from fan_agent_mvp.schemas import SchemaError, TelemetryEvent
from fan_agent_mvp.telemetry import (
    TelemetryError,
    append_event,
    build_weekly_rollup,
    read_events,
    write_weekly_summary_md,
)

FAKE_SEED = "seed phrase: abandon abandon abandon abandon abandon abandon"


def ev(
    drop_id: str = "drop-001",
    event_type: str = "ingest",
    status: str = "pending",
    ts: str = "2026-12-21T05:00:00Z",
    details: dict | None = None,
) -> TelemetryEvent:
    return TelemetryEvent(
        timestamp_utc=ts,
        drop_id=drop_id,
        event_type=event_type,
        status=status,
        details=details if details is not None else {"note": "ok"},
    )


# ---------------------------------------------------------------------------
# append_event
# ---------------------------------------------------------------------------


def test_append_creates_parent_dirs_and_canonical_line(tmp_path: Path) -> None:
    log = tmp_path / "logs" / "nested" / "events.jsonl"
    result = append_event(log, ev(details={"b": 2, "a": "café"}))
    assert result == log.resolve()
    raw = log.read_bytes()
    assert raw.endswith(b"\n")
    assert raw.count(b"\n") == 1
    expected = json.dumps(
        ev(details={"b": 2, "a": "café"}).to_dict(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    assert raw.decode("utf-8") == expected + "\n"
    assert "café" in raw.decode("utf-8")
    assert ": " not in expected


def test_append_is_append_only(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    append_event(log, ev(drop_id="drop-001"))
    first = log.read_bytes()
    append_event(log, ev(drop_id="drop-002", status="approved"))
    append_event(log, ev(drop_id="drop-003", status="blocked"))
    data = log.read_bytes()
    assert data.startswith(first)
    assert data.count(b"\n") == 3
    assert [e.drop_id for e in read_events(log)] == ["drop-001", "drop-002", "drop-003"]


def test_append_after_file_without_trailing_newline(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    append_event(log, ev(drop_id="drop-001"))
    log.write_bytes(log.read_bytes().rstrip(b"\n"))
    append_event(log, ev(drop_id="drop-002"))
    assert [e.drop_id for e in read_events(log)] == ["drop-001", "drop-002"]


def test_append_rejects_non_event(tmp_path: Path) -> None:
    with pytest.raises(TelemetryError):
        append_event(tmp_path / "events.jsonl", {"drop_id": "x"})


def test_append_rejects_directory_target(tmp_path: Path) -> None:
    target = tmp_path / "logs"
    target.mkdir()
    with pytest.raises(TelemetryError):
        append_event(target, ev())


def test_append_rejects_symlink_log(tmp_path: Path) -> None:
    real = tmp_path / "real.jsonl"
    real.write_text("", encoding="utf-8")
    link = tmp_path / "link.jsonl"
    link.symlink_to(real)
    with pytest.raises(TelemetryError):
        append_event(link, ev())
    assert real.read_bytes() == b""


def test_append_rejects_symlinked_parent_dir(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "linked"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(TelemetryError):
        append_event(link_dir / "events.jsonl", ev())
    assert list(real_dir.iterdir()) == []


def test_append_rejects_dangling_symlink(tmp_path: Path) -> None:
    link = tmp_path / "dangling.jsonl"
    link.symlink_to(tmp_path / "missing.jsonl")
    with pytest.raises(TelemetryError):
        append_event(link, ev())
    assert not (tmp_path / "missing.jsonl").exists()


@pytest.mark.parametrize("bad", ["..", "build", "dist", ".cache"])
def test_append_rejects_unsafe_paths(tmp_path: Path, bad: str) -> None:
    with pytest.raises(TelemetryError):
        append_event(tmp_path / bad / "events.jsonl", ev())


def test_append_rejects_secret_smuggled_via_mutated_details(tmp_path: Path) -> None:
    event = ev()
    event.details["note"] = FAKE_SEED
    with pytest.raises(TelemetryError):
        append_event(tmp_path / "events.jsonl", event)
    assert not (tmp_path / "events.jsonl").exists()


def test_event_construction_rejects_secret() -> None:
    with pytest.raises(SchemaError):
        ev(details={"note": FAKE_SEED})


# ---------------------------------------------------------------------------
# read_events
# ---------------------------------------------------------------------------


def test_read_missing_file_returns_empty(tmp_path: Path) -> None:
    assert read_events(tmp_path / "nope.jsonl") == []


def test_read_empty_file_returns_empty(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    log.write_text("", encoding="utf-8")
    assert read_events(log) == []
    log.write_text("\n  \n\n", encoding="utf-8")
    assert read_events(log) == []


def test_read_roundtrip(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    events = [ev(drop_id=f"drop-{i}", details={"i": i, "txt": "日本"}) for i in range(4)]
    for event in events:
        append_event(log, event)
    got = read_events(log)
    assert [g.to_dict() for g in got] == [e.to_dict() for e in events]


def test_read_corrupt_json_reports_line_number(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    good = json.dumps(ev().to_dict())
    log.write_text(f"{good}\n\n{{not json\n{good}\n", encoding="utf-8")
    with pytest.raises(TelemetryError, match="line 3"):
        read_events(log)


def test_read_non_object_line_is_corrupt(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    log.write_text("[1, 2]\n", encoding="utf-8")
    with pytest.raises(TelemetryError, match="line 1"):
        read_events(log)


def test_read_schema_invalid_line_is_corrupt(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    good = json.dumps(ev().to_dict())
    bad = json.dumps({"drop_id": "drop-x"})
    log.write_text(f"{good}\n{bad}\n", encoding="utf-8")
    with pytest.raises(TelemetryError, match="line 2"):
        read_events(log)


def test_read_secret_line_is_corrupt(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    data = ev().to_dict()
    data["details"] = {"note": FAKE_SEED}
    log.write_text(json.dumps(data) + "\n", encoding="utf-8")
    with pytest.raises(TelemetryError, match="line 1"):
        read_events(log)


def test_read_rejects_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real.jsonl"
    append_event(real, ev())
    link = tmp_path / "link.jsonl"
    link.symlink_to(real)
    with pytest.raises(TelemetryError):
        read_events(link)


def test_read_rejects_directory(tmp_path: Path) -> None:
    with pytest.raises(TelemetryError):
        read_events(tmp_path)


# ---------------------------------------------------------------------------
# build_weekly_rollup
# ---------------------------------------------------------------------------


def sample_events() -> list[TelemetryEvent]:
    return [
        ev("drop-001", "ingest", "pending", "2026-12-15T01:00:00Z"),
        ev("drop-001", "lore_gate", "approved", "2026-12-15T02:00:00Z"),
        ev("drop-002", "rights_gate", "blocked", "2026-12-16T02:00:00Z"),
        ev("drop-002", "rights_gate", "Blocked", "2026-12-17T02:00:00Z"),
        ev("drop-003", "draft", "pending", "2026-12-18T02:00:00Z"),
        ev("drop-003", "draft", "approved", "2026-12-19T02:00:00Z"),
    ]


def test_rollup_math() -> None:
    rollup = build_weekly_rollup(sample_events())
    assert rollup["total_events"] == 6
    assert rollup["unique_drops"] == 3
    assert rollup["by_event_type"] == {"draft": 2, "ingest": 1, "lore_gate": 1, "rights_gate": 2}
    assert rollup["by_status"] == {"Blocked": 1, "approved": 2, "blocked": 1, "pending": 2}
    assert rollup["blocked_count"] == 2
    assert rollup["approved_count"] == 2
    assert rollup["pending_count"] == 2
    assert rollup["first_event_utc"] == "2026-12-15T01:00:00Z"
    assert rollup["last_event_utc"] == "2026-12-19T02:00:00Z"


def test_rollup_defaults_to_tbd_actions() -> None:
    assert build_weekly_rollup([])["weekly_actions"] == {
        "keep": "TBD",
        "change": "TBD",
        "test": "TBD",
    }
    rollup = build_weekly_rollup(sample_events(), keep_note="4-gate", change_note="  ")
    assert rollup["weekly_actions"] == {"keep": "4-gate", "change": "TBD", "test": "TBD"}


def test_rollup_empty_events() -> None:
    rollup = build_weekly_rollup([])
    assert rollup["total_events"] == 0
    assert rollup["unique_drops"] == 0
    assert rollup["by_event_type"] == {}
    assert rollup["by_status"] == {}


def test_rollup_is_deterministic() -> None:
    a = build_weekly_rollup(sample_events(), keep_note="k")
    b = build_weekly_rollup(list(reversed(sample_events())), keep_note="k")
    assert a == b
    assert list(a["by_event_type"]) == sorted(a["by_event_type"])


def test_rollup_rejects_non_events() -> None:
    with pytest.raises(TelemetryError):
        build_weekly_rollup([ev(), "nope"])
    with pytest.raises(TelemetryError):
        build_weekly_rollup("nope")


def test_rollup_rejects_secret_note() -> None:
    with pytest.raises(TelemetryError):
        build_weekly_rollup([], keep_note=FAKE_SEED)
    with pytest.raises(TelemetryError):
        build_weekly_rollup([], test_note=123)


# ---------------------------------------------------------------------------
# write_weekly_summary_md
# ---------------------------------------------------------------------------


def test_write_markdown_report(tmp_path: Path) -> None:
    rollup = build_weekly_rollup(
        sample_events(), keep_note="draft-only loop", change_note="faster QA",
        test_note="CJK captions",
    )
    out = tmp_path / "reports" / "weekly.md"
    result = write_weekly_summary_md(rollup, out)
    assert result == out.resolve()
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# Weekly Telemetry Summary")
    assert "- Total events: 6" in text
    assert "- Unique drops: 3" in text
    assert "- Blocked: 2" in text
    assert "| rights_gate | 2 |" in text
    assert "1 Keep / 1 Change / 1 Test" in text
    assert "- **Keep:** draft-only loop" in text
    assert "- **Change:** faster QA" in text
    assert "- **Test:** CJK captions" in text
    assert text.endswith("\n")


def test_write_markdown_empty_rollup_and_overwrite(tmp_path: Path) -> None:
    out = tmp_path / "weekly.md"
    out.write_text("old content that is longer than the new report " * 20, encoding="utf-8")
    write_weekly_summary_md(build_weekly_rollup([]), out)
    text = out.read_text(encoding="utf-8")
    assert "old content" not in text
    assert "| _(none)_ | 0 |" in text
    assert "- **Keep:** TBD" in text


def test_write_markdown_escapes_table_cells(tmp_path: Path) -> None:
    rollup = build_weekly_rollup([ev(event_type="a|b")], keep_note="x <y>")
    out = write_weekly_summary_md(rollup, tmp_path / "weekly.md")
    text = out.read_text(encoding="utf-8")
    assert "a\\|b" in text
    assert "x &lt;y&gt;" in text


def test_write_markdown_rejects_invalid_rollup(tmp_path: Path) -> None:
    with pytest.raises(TelemetryError):
        write_weekly_summary_md({"total_events": 1}, tmp_path / "weekly.md")
    bad = build_weekly_rollup([])
    bad["total_events"] = -1
    with pytest.raises(TelemetryError):
        write_weekly_summary_md(bad, tmp_path / "weekly.md")
    bad = build_weekly_rollup([])
    bad["weekly_actions"]["keep"] = FAKE_SEED
    with pytest.raises(TelemetryError):
        write_weekly_summary_md(bad, tmp_path / "weekly.md")
    assert not (tmp_path / "weekly.md").exists()


def test_write_markdown_rejects_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real.md"
    real.write_text("keep me", encoding="utf-8")
    link = tmp_path / "weekly.md"
    link.symlink_to(real)
    with pytest.raises(TelemetryError):
        write_weekly_summary_md(build_weekly_rollup([]), link)
    assert real.read_text(encoding="utf-8") == "keep me"


def test_write_markdown_rejects_disposable_dir(tmp_path: Path) -> None:
    with pytest.raises(TelemetryError):
        write_weekly_summary_md(build_weekly_rollup([]), tmp_path / "out" / "weekly.md")


def test_module_has_no_network_or_forbidden_tools() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "fan_agent_mvp" / "telemetry.py"
    ).read_text(encoding="utf-8")
    for banned in ("n8n", "socket", "urllib", "requests", "http.client", "grant"):
        assert banned not in source.lower()
