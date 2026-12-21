"""Yuna draft queue for the 30Tics Fan Agent Lean MVP.

Pure standard library. Drafts are local files only: every draft is authored as
"the 30Tics team", is hard-locked to ``auto_post=False`` and is stamped as
requiring the 4-gate review and LEO approval. Nothing here posts anywhere.
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from fan_agent_mvp.config import ConfigError, validate_durable_path
from fan_agent_mvp.schemas import DraftPack, SchemaError, assert_no_secrets

__all__ = [
    "AI_SLOP_PHRASES",
    "ALLOWED_CHANNELS",
    "AUTHOR_VOICE",
    "DRAFT_STATUS_STAMP",
    "FAKE_FAN_PHRASES",
    "X_LONGFORM_SOFT_LIMIT",
    "X_MAX_BODY_CHARS",
    "DraftQueueError",
    "check_unslop",
    "create_yuna_draft",
    "enqueue_draft",
    "list_pending_drafts",
    "render_draft_markdown",
]


class DraftQueueError(ValueError):
    """Raised when a draft is invalid, unsafe, or cannot be stored or loaded."""


AI_SLOP_PHRASES: tuple[str, ...] = (
    "delve into",
    "tapestry of",
    "in today's fast-paced",
    "game-changer",
    "buckle up",
    "revolutionize",
    "as an ai language model",
)

FAKE_FAN_PHRASES: tuple[str, ...] = (
    "i'm just a random fan",
    "not affiliated with 30tics",
)

ALLOWED_CHANNELS: frozenset[str] = frozenset({"x", "youtube", "discord"})
AUTHOR_VOICE = "the 30Tics team"
DRAFT_STATUS_STAMP = "STATUS: DRAFT ONLY — REQUIRES 4-GATE & LEO APPROVAL (NEVER AUTO-POST)"

X_STANDARD_LIMIT = 280
X_LONGFORM_SOFT_LIMIT = 2000  # Paid X Premium long posts; longer than this is allowed but unusual
X_MAX_BODY_CHARS = 4000

# A drop_id becomes a directory name, so it must be one safe path component.
_DROP_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_APOSTROPHES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'", "\u0060": "'"})


def _normalize(text: str) -> str:
    return " ".join(text.translate(_APOSTROPHES).lower().split())


def _require_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise DraftQueueError(f"{name} must be a string, got {type(value).__name__}")
    return value


def check_unslop(text: str) -> list[str]:
    """Return the AI-slop filler phrases found in ``text`` (case-insensitive)."""
    text = _require_text(text, "text")
    lowered = _normalize(text)
    return [phrase for phrase in AI_SLOP_PHRASES if _normalize(phrase) in lowered]


def _check_fake_fan(text: str, name: str) -> None:
    lowered = _normalize(text)
    for phrase in FAKE_FAN_PHRASES:
        if _normalize(phrase) in lowered:
            raise DraftQueueError(
                f"{name} contains deceptive fake-fan impersonation phrasing {phrase!r}; "
                f"drafts must speak transparently as {AUTHOR_VOICE!r}"
            )


def _check_secrets(text: str, name: str) -> None:
    try:
        assert_no_secrets(text, name)
    except SchemaError as exc:
        raise DraftQueueError(str(exc)) from exc


def _validate_drop_id(drop_id: object) -> str:
    drop_id = _require_text(drop_id, "drop_id")
    if not _DROP_ID_RE.fullmatch(drop_id) or ".." in drop_id:
        raise DraftQueueError(
            "drop_id must be a single safe path component "
            "(letters, digits, '.', '_' or '-', no '..', max 128 chars)"
        )
    _check_secrets(drop_id, "drop_id")
    return drop_id


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def create_yuna_draft(
    *,
    drop_id: str,
    channel: str,
    title: str,
    body: str,
    artifact_ids: list[str],
    ai_disclosure_required: bool = False,
) -> DraftPack:
    """Build a validated, draft-only ``DraftPack`` in the voice of the 30Tics team."""
    drop_id = _validate_drop_id(drop_id)
    channel = _require_text(channel, "channel")
    if channel not in ALLOWED_CHANNELS:
        raise DraftQueueError(
            f"channel {channel!r} is not allowed; use one of {sorted(ALLOWED_CHANNELS)}"
        )
    title = _require_text(title, "title")
    body = _require_text(body, "body")
    if not title.strip():
        raise DraftQueueError("title must not be empty")
    if not body.strip():
        raise DraftQueueError("body must not be empty")
    if not isinstance(ai_disclosure_required, bool):
        raise DraftQueueError("ai_disclosure_required must be a boolean")
    if isinstance(artifact_ids, str) or not isinstance(artifact_ids, (list, tuple)):
        raise DraftQueueError("artifact_ids must be a list of strings")
    for index, artifact_id in enumerate(artifact_ids):
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            raise DraftQueueError(f"artifact_ids[{index}] must be a non-empty string")
        _check_secrets(artifact_id, f"artifact_ids[{index}]")

    for name, text in (("title", title), ("body", body)):
        _check_secrets(text, name)
        hits = check_unslop(text)
        if hits:
            raise DraftQueueError(f"{name} contains AI-slop phrasing: {', '.join(hits)}")
        _check_fake_fan(text, name)

    if channel == "x" and len(body) > X_MAX_BODY_CHARS:
        raise DraftQueueError(f"x body is {len(body)} chars; maximum is {X_MAX_BODY_CHARS}")

    try:
        return DraftPack(
            drop_id=drop_id,
            channel=channel,
            title=title,
            body=body,
            artifact_ids=tuple(artifact_ids),
            author_voice=AUTHOR_VOICE,
            auto_post=False,
            ai_disclosure_required=ai_disclosure_required,
            created_at_utc=_utc_now(),
        )
    except SchemaError as exc:
        raise DraftQueueError(str(exc)) from exc


def _validate_draft_for_storage(draft: DraftPack) -> None:
    if not isinstance(draft, DraftPack):
        raise DraftQueueError(f"draft must be a DraftPack, got {type(draft).__name__}")
    _validate_drop_id(draft.drop_id)
    if draft.channel not in ALLOWED_CHANNELS:
        raise DraftQueueError(f"channel {draft.channel!r} is not allowed")
    if draft.author_voice != AUTHOR_VOICE:
        raise DraftQueueError(f"author_voice must be {AUTHOR_VOICE!r}")
    if draft.auto_post is not False:
        raise DraftQueueError("auto_post must be False; drafts are never posted automatically")
    if not draft.title.strip() or not draft.body.strip():
        raise DraftQueueError("title and body must not be empty")
    for name, text in (("title", draft.title), ("body", draft.body)):
        _check_secrets(text, name)
        hits = check_unslop(text)
        if hits:
            raise DraftQueueError(f"{name} contains AI-slop phrasing: {', '.join(hits)}")
        _check_fake_fan(text, name)
    for index, artifact_id in enumerate(draft.artifact_ids):
        _check_secrets(artifact_id, f"artifact_ids[{index}]")
    if draft.channel == "x" and len(draft.body) > X_MAX_BODY_CHARS:
        raise DraftQueueError(f"x body exceeds {X_MAX_BODY_CHARS} chars")


def _durable(path: Path, label: str) -> Path:
    try:
        return validate_durable_path(path)
    except ConfigError as exc:
        raise DraftQueueError(f"{label}: {exc}") from exc


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        if tmp.exists():
            tmp.unlink()
        raise DraftQueueError(f"cannot write {str(path)!r}: {exc.strerror}") from exc


def render_draft_markdown(draft: DraftPack) -> str:
    """Render a human-readable, clearly stamped draft-only Markdown view."""
    lines = [
        f"> **{DRAFT_STATUS_STAMP}**",
        "",
        f"# {draft.title}",
        "",
        f"- Drop: `{draft.drop_id}`",
        f"- Channel: `{draft.channel}`",
        f"- Author voice: {draft.author_voice}",
        f"- Auto-post: {str(draft.auto_post).lower()}",
        f"- AI disclosure required: {str(draft.ai_disclosure_required).lower()}",
        f"- Created (UTC): {draft.created_at_utc or 'unknown'}",
        "",
        "## Artifacts",
        "",
    ]
    lines += [f"- `{a}`" for a in draft.artifact_ids] or ["- (none)"]
    lines += ["", "## Body", "", draft.body, "", "---", "", DRAFT_STATUS_STAMP, ""]
    return "\n".join(lines)


def enqueue_draft(draft: DraftPack, drafts_dir: Path) -> Path:
    """Write the draft JSON and Markdown under ``drafts_dir/<drop_id>/``; return the JSON path."""
    _validate_draft_for_storage(draft)
    root = _durable(drafts_dir, "drafts_dir")
    drop_dir = _durable(root / draft.drop_id, "draft drop directory")
    json_path = _durable(drop_dir / f"{draft.channel}_draft.json", "draft JSON path")
    md_path = _durable(drop_dir / f"{draft.channel}_draft.md", "draft Markdown path")
    try:
        drop_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DraftQueueError(f"cannot create {str(drop_dir)!r}: {exc.strerror}") from exc
    payload = json.dumps(draft.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    _atomic_write(json_path, payload)
    _atomic_write(md_path, render_draft_markdown(draft))
    return json_path


def list_pending_drafts(drafts_dir: Path) -> list[DraftPack]:
    """Load every ``*_draft.json`` under ``drafts_dir`` in sorted path order."""
    root = _durable(drafts_dir, "drafts_dir")
    if not root.exists():
        return []
    if not root.is_dir():
        raise DraftQueueError(f"drafts_dir {str(root)!r} is not a directory")
    drafts: list[DraftPack] = []
    for path in sorted(root.rglob("*_draft.json"), key=lambda p: p.as_posix()):
        _durable(path, "draft JSON path")
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DraftQueueError(f"cannot read draft {str(path)!r}: {exc}") from exc
        try:
            draft = DraftPack.from_dict(data)
        except SchemaError as exc:
            raise DraftQueueError(f"invalid draft {str(path)!r}: {exc}") from exc
        _validate_draft_for_storage(draft)
        drafts.append(draft)
    return drafts
