"""Local append-only telemetry log and weekly rollup for the Fan Agent Lean MVP.

Pure stdlib, local-only: no network calls, no secrets. Events are stored as
canonical single-line JSON (JSONL) under a durable path; the weekly rollup
ends in the explicit 1 Keep / 1 Change / 1 Test action block.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from fan_agent_mvp.config import ConfigError, validate_durable_path
from fan_agent_mvp.schemas import SchemaError, TelemetryEvent, assert_no_secrets

__all__ = [
    "TelemetryError",
    "append_event",
    "build_weekly_rollup",
    "read_events",
    "write_weekly_summary_md",
]

_ROLLUP_INT_KEYS = (
    "total_events",
    "unique_drops",
    "blocked_count",
    "approved_count",
    "pending_count",
)
_ROLLUP_MAP_KEYS = ("by_event_type", "by_status")
_ACTION_KEYS = ("keep", "change", "test")


class TelemetryError(ValueError):
    """Raised when a telemetry log, event or rollup is unsafe or invalid."""


def _safe_path(path: Path, label: str) -> Path:
    try:
        resolved = validate_durable_path(path)
    except (ConfigError, TypeError, OSError) as exc:
        raise TelemetryError(f"{label} refused: {exc}") from exc
    if resolved.is_symlink():
        raise TelemetryError(f"{label} is a symlink: {str(resolved)!r}")
    return resolved


def _check_regular_or_missing(path: Path, label: str) -> None:
    if path.exists() and not path.is_file():
        raise TelemetryError(f"{label} exists and is not a regular file: {str(path)!r}")


def _canonical_line(event: TelemetryEvent) -> str:
    try:
        # Re-validate so a details dict mutated after construction cannot smuggle secrets.
        checked = TelemetryEvent.from_dict(event.to_dict())
        payload = json.dumps(
            checked.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (SchemaError, TypeError, ValueError) as exc:
        raise TelemetryError(f"event refused: {exc}") from exc
    if "\n" in payload or "\r" in payload:
        raise TelemetryError("canonical event line must not contain line breaks")
    return payload + "\n"


def append_event(log_path: Path, event: TelemetryEvent) -> Path:
    """Append exactly one canonical JSON line for ``event`` to ``log_path``."""
    if not isinstance(event, TelemetryEvent):
        raise TelemetryError(f"event must be a TelemetryEvent, got {type(event).__name__}")
    target = _safe_path(log_path, "log_path")
    _check_regular_or_missing(target, "log_path")
    line = _canonical_line(event)

    target.parent.mkdir(parents=True, exist_ok=True)
    prefix = b""
    if target.exists() and target.stat().st_size > 0:
        with open(target, "rb") as handle:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                prefix = b"\n"

    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags, 0o644)
    except OSError as exc:
        raise TelemetryError(f"cannot open log_path for append: {exc.strerror}") from exc
    with os.fdopen(fd, "ab") as handle:
        handle.write(prefix + line.encode("utf-8"))
    return target


def read_events(log_path: Path) -> list[TelemetryEvent]:
    """Read every event from a JSONL log; ``[]`` if the log does not exist."""
    target = _safe_path(log_path, "log_path")
    if not target.exists():
        return []
    _check_regular_or_missing(target, "log_path")
    try:
        text = target.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TelemetryError(f"cannot read log_path: {type(exc).__name__}") from exc

    events: list[TelemetryEvent] = []
    for lineno, raw in enumerate(text.split("\n"), start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise TelemetryError(f"corrupt JSONL at line {lineno}: invalid JSON") from exc
        if not isinstance(data, dict):
            raise TelemetryError(f"corrupt JSONL at line {lineno}: expected a JSON object")
        try:
            events.append(TelemetryEvent.from_dict(data))
        except SchemaError as exc:
            raise TelemetryError(f"corrupt JSONL at line {lineno}: {exc}") from exc
    return events


def _note(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise TelemetryError(f"{label} must be a string, got {type(value).__name__}")
    try:
        assert_no_secrets(value, label)
    except SchemaError as exc:
        raise TelemetryError(str(exc)) from exc
    return " ".join(value.split()) or "TBD"


def build_weekly_rollup(
    events: list[TelemetryEvent],
    *,
    keep_note: str = "",
    change_note: str = "",
    test_note: str = "",
) -> dict[str, Any]:
    """Compute a deterministic weekly summary plus 1 Keep / 1 Change / 1 Test."""
    if isinstance(events, (str, bytes)) or not isinstance(events, Iterable):
        raise TelemetryError("events must be a list of TelemetryEvent")
    items = list(events)
    for index, event in enumerate(items):
        if not isinstance(event, TelemetryEvent):
            raise TelemetryError(f"events[{index}] must be a TelemetryEvent")

    by_event_type = Counter(e.event_type for e in items)
    by_status = Counter(e.status for e in items)
    normalized = Counter(e.status.strip().lower() for e in items)
    timestamps = sorted(e.timestamp_utc for e in items)
    return {
        "total_events": len(items),
        "unique_drops": len({e.drop_id for e in items}),
        "by_event_type": dict(sorted(by_event_type.items())),
        "by_status": dict(sorted(by_status.items())),
        "blocked_count": normalized["blocked"],
        "approved_count": normalized["approved"],
        "pending_count": normalized["pending"],
        "first_event_utc": timestamps[0] if timestamps else "",
        "last_event_utc": timestamps[-1] if timestamps else "",
        "weekly_actions": {
            "keep": _note(keep_note, "keep_note"),
            "change": _note(change_note, "change_note"),
            "test": _note(test_note, "test_note"),
        },
    }


def _validate_rollup(rollup: Any) -> dict[str, Any]:
    if not isinstance(rollup, dict):
        raise TelemetryError("rollup must be a dict")
    for key in _ROLLUP_INT_KEYS:
        value = rollup.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TelemetryError(f"rollup.{key} must be a non-negative integer")
    for key in _ROLLUP_MAP_KEYS:
        value = rollup.get(key)
        if not isinstance(value, dict):
            raise TelemetryError(f"rollup.{key} must be a dict")
        for name, count in value.items():
            if not isinstance(name, str):
                raise TelemetryError(f"rollup.{key} keys must be strings")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise TelemetryError(f"rollup.{key}[{name!r}] must be a non-negative integer")
    actions = rollup.get("weekly_actions")
    if not isinstance(actions, dict):
        raise TelemetryError("rollup.weekly_actions must be a dict")
    for key in _ACTION_KEYS:
        if not isinstance(actions.get(key), str):
            raise TelemetryError(f"rollup.weekly_actions.{key} must be a string")
    for key in ("first_event_utc", "last_event_utc"):
        if key in rollup and not isinstance(rollup[key], str):
            raise TelemetryError(f"rollup.{key} must be a string")
    try:
        for key in _ROLLUP_MAP_KEYS:
            for name in rollup[key]:
                assert_no_secrets(name, f"rollup.{key}")
        for key in _ACTION_KEYS:
            assert_no_secrets(actions[key], f"weekly_actions.{key}")
    except SchemaError as exc:
        raise TelemetryError(str(exc)) from exc
    return rollup


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def _count_table(title: str, counts: dict[str, int]) -> list[str]:
    lines = [f"## {title}", "", "| Name | Count |", "| --- | ---: |"]
    if counts:
        lines.extend(f"| {_cell(name)} | {counts[name]} |" for name in sorted(counts))
    else:
        lines.append("| _(none)_ | 0 |")
    lines.append("")
    return lines


def render_weekly_summary_md(rollup: dict[str, Any]) -> str:
    """Render a validated rollup as markdown."""
    data = _validate_rollup(rollup)
    actions = data["weekly_actions"]
    lines = [
        "# Weekly Telemetry Summary (local)",
        "",
        f"- Generated (local clock): {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"- Total events: {data['total_events']}",
        f"- Unique drops: {data['unique_drops']}",
        f"- Blocked: {data['blocked_count']}",
        f"- Approved: {data['approved_count']}",
        f"- Pending: {data['pending_count']}",
    ]
    if data.get("first_event_utc"):
        lines.append(f"- First event (UTC): {_cell(data['first_event_utc'])}")
    if data.get("last_event_utc"):
        lines.append(f"- Last event (UTC): {_cell(data['last_event_utc'])}")
    lines.append("")
    lines.extend(_count_table("Events by type", data["by_event_type"]))
    lines.extend(_count_table("Events by status", data["by_status"]))
    lines.extend(
        [
            "## Weekly actions (1 Keep / 1 Change / 1 Test)",
            "",
            f"- **Keep:** {_cell(actions['keep']) or 'TBD'}",
            f"- **Change:** {_cell(actions['change']) or 'TBD'}",
            f"- **Test:** {_cell(actions['test']) or 'TBD'}",
            "",
        ]
    )
    return "\n".join(lines)


def write_weekly_summary_md(rollup: dict[str, Any], output_path: Path) -> Path:
    """Write the weekly markdown summary to a durable local ``output_path``."""
    text = render_weekly_summary_md(rollup)
    target = _safe_path(output_path, "output_path")
    _check_regular_or_missing(target, "output_path")
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags, 0o644)
    except OSError as exc:
        raise TelemetryError(f"cannot open output_path for write: {exc.strerror}") from exc
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    return target
