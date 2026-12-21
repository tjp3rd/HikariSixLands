"""Tests for the Yuna draft queue (Slice 9)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fan_agent_mvp.draft_queue import (
    AI_SLOP_PHRASES,
    DRAFT_STATUS_STAMP,
    DraftQueueError,
    check_unslop,
    create_yuna_draft,
    enqueue_draft,
    list_pending_drafts,
)
from fan_agent_mvp.schemas import DraftPack


def make(**overrides: object) -> DraftPack:
    kwargs: dict[str, object] = {
        "drop_id": "drop-001",
        "channel": "x",
        "title": "Lantern in the fog",
        "body": "The lantern flickers once. What waits past the fog line?",
        "artifact_ids": ["clip-01", "gif-01"],
    }
    kwargs.update(overrides)
    return create_yuna_draft(**kwargs)


# --- check_unslop -----------------------------------------------------------


def test_slop_phrase_tuple_exact() -> None:
    assert AI_SLOP_PHRASES == (
        "delve into",
        "tapestry of",
        "in today's fast-paced",
        "game-changer",
        "buckle up",
        "revolutionize",
        "as an ai language model",
    )


def test_check_unslop_clean_text() -> None:
    assert check_unslop("A quiet frame. One candle. Then the door opens.") == []


@pytest.mark.parametrize("phrase", AI_SLOP_PHRASES)
def test_check_unslop_detects_each_phrase_case_insensitively(phrase: str) -> None:
    assert phrase in check_unslop(f"Intro {phrase.upper()} outro")


def test_check_unslop_returns_multiple_in_declared_order() -> None:
    found = check_unslop("Buckle up, this is a Game-Changer and we delve into it")
    assert found == ["delve into", "game-changer", "buckle up"]


def test_check_unslop_curly_apostrophe() -> None:
    assert check_unslop("In today\u2019s fast-paced world") == ["in today's fast-paced"]


def test_check_unslop_rejects_non_string() -> None:
    with pytest.raises(DraftQueueError):
        check_unslop(None)


# --- create_yuna_draft ------------------------------------------------------


@pytest.mark.parametrize("channel", ["x", "youtube", "discord"])
def test_create_draft_each_channel(channel: str) -> None:
    draft = make(channel=channel)
    assert isinstance(draft, DraftPack)
    assert draft.channel == channel
    assert draft.artifact_ids == ("clip-01", "gif-01")
    assert draft.created_at_utc.endswith("Z")


def test_create_draft_hard_locks_voice_and_auto_post() -> None:
    draft = make(ai_disclosure_required=True)
    assert draft.author_voice == "the 30Tics team"
    assert draft.auto_post is False
    assert draft.ai_disclosure_required is True
    assert make().ai_disclosure_required is False


def test_create_draft_is_keyword_only() -> None:
    with pytest.raises(TypeError):
        create_yuna_draft("drop-001", "x", "t", "b", [])


@pytest.mark.parametrize("channel", ["X", "tiktok", "", "instagram"])
def test_create_draft_rejects_bad_channel(channel: str) -> None:
    with pytest.raises(DraftQueueError, match="channel"):
        make(channel=channel)


@pytest.mark.parametrize("field", ["title", "body"])
@pytest.mark.parametrize("value", ["", "   ", "\n\t"])
def test_create_draft_rejects_empty_title_or_body(field: str, value: str) -> None:
    with pytest.raises(DraftQueueError, match="empty"):
        make(**{field: value})


@pytest.mark.parametrize("field", ["title", "body"])
@pytest.mark.parametrize("phrase", AI_SLOP_PHRASES)
def test_create_draft_rejects_slop(field: str, phrase: str) -> None:
    with pytest.raises(DraftQueueError, match="AI-slop"):
        make(**{field: f"Fresh drop: {phrase.title()} the story"})


@pytest.mark.parametrize("field", ["title", "body"])
@pytest.mark.parametrize(
    "phrase",
    [
        "I'm just a random fan",
        "i'm just a random fan",
        "I\u2019m just a random fan",
        "Not affiliated with 30Tics",
        "NOT AFFILIATED WITH 30TICS",
    ],
)
def test_create_draft_rejects_fake_fan_impersonation(field: str, phrase: str) -> None:
    with pytest.raises(DraftQueueError, match="fake-fan"):
        make(**{field: f"Hey everyone, {phrase}, enjoy!"})


@pytest.mark.parametrize("field", ["title", "body", "drop_id"])
@pytest.mark.parametrize(
    "secret",
    [
        "token sk-abc123XYZ",
        "use xai-secretkey99",
        "ghp_ABCDEFGH1234",
        "my seed phrase is here",
        "-----BEGIN " + "PRIVATE KEY-----",
    ],
)
def test_create_draft_rejects_secrets(field: str, secret: str) -> None:
    overrides = {field: secret if field != "drop_id" else "drop-" + secret.replace(" ", "")}
    if field == "drop_id":
        overrides = {"drop_id": "drop-001", "body": "ok body " + secret}
        with pytest.raises(DraftQueueError):
            make(**overrides)
        return
    with pytest.raises(DraftQueueError):
        make(**overrides)


def test_create_draft_rejects_secret_in_artifact_ids() -> None:
    with pytest.raises(DraftQueueError):
        make(artifact_ids=["clip-01", "ghp_ABCDEFGH1234"])


@pytest.mark.parametrize(
    "drop_id", ["", "../escape", "a/b", "a\\b", ".hidden", "drop..001", "a b", "x" * 129]
)
def test_create_draft_rejects_unsafe_drop_id(drop_id: str) -> None:
    with pytest.raises(DraftQueueError):
        make(drop_id=drop_id)


@pytest.mark.parametrize(
    "artifact_ids", ["clip-01", [1], [""], None],
)
def test_create_draft_rejects_bad_artifact_ids(artifact_ids: object) -> None:
    with pytest.raises(DraftQueueError):
        make(artifact_ids=artifact_ids)


def test_create_draft_rejects_non_bool_disclosure() -> None:
    with pytest.raises(DraftQueueError):
        make(ai_disclosure_required="yes")


def test_create_draft_rejects_non_string_body() -> None:
    with pytest.raises(DraftQueueError):
        make(body=123)


def test_x_length_limits() -> None:
    assert len(make(body="a" * 280).body) == 280
    assert len(make(body="a" * 2000).body) == 2000  # Paid X Premium long post allowed
    assert len(make(body="a" * 4000).body) == 4000
    with pytest.raises(DraftQueueError, match="4000"):
        make(body="a" * 4001)


def test_non_x_channels_not_limited_to_x_cap() -> None:
    assert len(make(channel="youtube", body="b" * 5000).body) == 5000


# --- enqueue_draft ----------------------------------------------------------


def test_enqueue_writes_json_and_md(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    draft = make(channel="discord")
    json_path = enqueue_draft(draft, drafts_dir)
    assert json_path == drafts_dir.resolve() / "drop-001" / "discord_draft.json"
    md_path = json_path.with_suffix(".md")
    assert md_path.exists()
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert DraftPack.from_dict(data) == draft
    assert data["auto_post"] is False
    md = md_path.read_text(encoding="utf-8")
    assert md.count(DRAFT_STATUS_STAMP) >= 2
    assert DRAFT_STATUS_STAMP == (
        "STATUS: DRAFT ONLY — REQUIRES 4-GATE & LEO APPROVAL (NEVER AUTO-POST)"
    )
    assert draft.title in md
    assert draft.body in md
    assert "clip-01" in md
    assert not list(drafts_dir.rglob("*.tmp-*"))


def test_enqueue_round_trip_via_list(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    draft = make()
    enqueue_draft(draft, drafts_dir)
    assert list_pending_drafts(drafts_dir) == [draft]


def test_enqueue_is_idempotent(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    draft = make()
    first = enqueue_draft(draft, drafts_dir)
    second = enqueue_draft(draft, drafts_dir)
    assert first == second
    assert len(list_pending_drafts(drafts_dir)) == 1


def test_enqueue_rejects_non_draft() -> None:
    with pytest.raises(DraftQueueError, match="DraftPack"):
        enqueue_draft({"drop_id": "x"}, Path("/tmp"))


@pytest.mark.parametrize(
    "overrides",
    [
        {"author_voice": "a random fan"},
        {"title": "Buckle up for the premiere"},
        {"body": "I'm just a random fan sharing this"},
        {"drop_id": "../evil"},
    ],
)
def test_enqueue_revalidates_hand_built_drafts(tmp_path: Path, overrides: dict) -> None:
    base = make().to_dict()
    base.update(overrides)
    tampered = DraftPack(**base)
    with pytest.raises(DraftQueueError):
        enqueue_draft(tampered, tmp_path / "drafts")
    assert not (tmp_path / "drafts").exists()


@pytest.mark.parametrize("bad", ["build", "dist", "out", ".cache"])
def test_enqueue_rejects_non_durable_drafts_dir(tmp_path: Path, bad: str) -> None:
    with pytest.raises(DraftQueueError, match="drafts_dir"):
        enqueue_draft(make(), tmp_path / bad / "drafts")


def test_enqueue_rejects_dotdot_and_symlink(tmp_path: Path) -> None:
    with pytest.raises(DraftQueueError):
        enqueue_draft(make(), tmp_path / "a" / ".." / "drafts")
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(DraftQueueError):
        enqueue_draft(make(), link)
    assert list(real.iterdir()) == []


def test_enqueue_refuses_symlinked_drop_dir(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    drafts_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (drafts_dir / "drop-001").symlink_to(outside, target_is_directory=True)
    with pytest.raises(DraftQueueError):
        enqueue_draft(make(), drafts_dir)
    assert list(outside.iterdir()) == []


# --- list_pending_drafts ----------------------------------------------------


def test_list_missing_dir_is_empty(tmp_path: Path) -> None:
    assert list_pending_drafts(tmp_path / "nope") == []


def test_list_sorted_deterministically(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    for drop_id, channel in [
        ("drop-b", "x"),
        ("drop-a", "youtube"),
        ("drop-a", "discord"),
        ("drop-c", "x"),
    ]:
        enqueue_draft(make(drop_id=drop_id, channel=channel), drafts_dir)
    got = [(d.drop_id, d.channel) for d in list_pending_drafts(drafts_dir)]
    assert got == [("drop-a", "discord"), ("drop-a", "youtube"), ("drop-b", "x"), ("drop-c", "x")]
    assert list_pending_drafts(drafts_dir) == list_pending_drafts(drafts_dir)


def test_list_ignores_non_draft_json(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    enqueue_draft(make(), drafts_dir)
    (drafts_dir / "drop-001" / "notes.json").write_text("{}", encoding="utf-8")
    assert len(list_pending_drafts(drafts_dir)) == 1


def test_list_rejects_corrupt_json(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    path = enqueue_draft(make(), drafts_dir)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(DraftQueueError, match="cannot read"):
        list_pending_drafts(drafts_dir)


def test_list_rejects_auto_post_true_on_disk(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    path = enqueue_draft(make(), drafts_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["auto_post"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DraftQueueError, match="invalid draft"):
        list_pending_drafts(drafts_dir)


def test_list_rejects_slop_or_secret_tampered_on_disk(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    path = enqueue_draft(make(), drafts_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["body"] = "Delve into the tapestry of"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DraftQueueError, match="AI-slop"):
        list_pending_drafts(drafts_dir)
    data["body"] = "key ghp_ABCDEFGH1234"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DraftQueueError):
        list_pending_drafts(drafts_dir)


def test_list_rejects_unknown_fields(tmp_path: Path) -> None:
    drafts_dir = tmp_path / "drafts"
    path = enqueue_draft(make(), drafts_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["publish_now"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DraftQueueError, match="invalid draft"):
        list_pending_drafts(drafts_dir)


def test_list_rejects_file_as_drafts_dir(tmp_path: Path) -> None:
    f = tmp_path / "drafts"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(DraftQueueError, match="not a directory"):
        list_pending_drafts(f)


def test_list_rejects_non_durable_dir(tmp_path: Path) -> None:
    with pytest.raises(DraftQueueError):
        list_pending_drafts(tmp_path / "target")
