from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from fan_agent_mvp import inbox
from fan_agent_mvp.config import FanAgentConfig
from fan_agent_mvp.inbox import (
    ALLOWED_MEDIA_EXTENSIONS,
    InboxError,
    compute_sha256,
    ingest_drop_batch,
    verify_sha256sums,
    write_sha256sums,
)
from fan_agent_mvp.schemas import DropBatch


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "fan-agent-workspace"
    base.mkdir()
    return base


@pytest.fixture
def config(root: Path) -> FanAgentConfig:
    return FanAgentConfig(workspace_root=root)


@pytest.fixture
def source(root: Path) -> Path:
    src = root / "fixture-drops" / "drop-001"
    src.mkdir(parents=True)
    (src / "shot01.mp4").write_bytes(b"video-one" * 100)
    (src / "shot02.mov").write_bytes(b"video-two" * 50)
    (src / "still.PNG").write_bytes(b"\x89PNG still")
    return src


def _tree_fingerprint(directory: Path) -> dict[str, tuple[int, int, int, str]]:
    out: dict[str, tuple[int, int, int, str]] = {}
    for p in sorted(directory.rglob("*")):
        st = p.lstat()
        digest = ""
        if stat.S_ISREG(st.st_mode):
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
        elif stat.S_ISLNK(st.st_mode):
            digest = os.readlink(p)
        out[p.relative_to(directory).as_posix()] = (st.st_mode, st.st_size, st.st_mtime_ns, digest)
    return out


def _manifest(config: FanAgentConfig, batch_id: str) -> dict:
    path = config.inbox_dir / batch_id / "batch_manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Constants and hashing
# ---------------------------------------------------------------------------


def test_allowed_extensions_constant() -> None:
    assert isinstance(ALLOWED_MEDIA_EXTENSIONS, frozenset)
    assert frozenset({".mp4", ".mov", ".png", ".jpg", ".jpeg", ".webp"}) == ALLOWED_MEDIA_EXTENSIONS


def test_inbox_error_is_value_error() -> None:
    assert issubclass(InboxError, ValueError)


def test_compute_sha256_matches_hashlib_and_is_lowercase(tmp_path: Path) -> None:
    data = os.urandom(200 * 1024 + 17)  # spans several 64 KiB chunks
    f = tmp_path / "big.mp4"
    f.write_bytes(data)
    digest = compute_sha256(f)
    assert digest == hashlib.sha256(data).hexdigest()
    assert len(digest) == 64 and digest == digest.lower()


def test_compute_sha256_empty_file(tmp_path: Path) -> None:
    f = tmp_path / "empty.png"
    f.write_bytes(b"")
    assert compute_sha256(f) == hashlib.sha256(b"").hexdigest()


def test_compute_sha256_refuses_symlink_and_missing(tmp_path: Path) -> None:
    real = tmp_path / "real.mp4"
    real.write_bytes(b"x")
    link = tmp_path / "link.mp4"
    link.symlink_to(real)
    with pytest.raises(InboxError, match="symlink"):
        compute_sha256(link)
    with pytest.raises(InboxError, match="not a regular file"):
        compute_sha256(tmp_path / "missing.mp4")
    with pytest.raises(InboxError, match="not a regular file"):
        compute_sha256(tmp_path)


# ---------------------------------------------------------------------------
# SHA256SUMS write / verify
# ---------------------------------------------------------------------------


def test_write_sha256sums_standard_format_sorted(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    (d / "sub").mkdir(parents=True)
    (d / "b.mp4").write_bytes(b"b")
    (d / "a.png").write_bytes(b"a")
    (d / "sub" / "c.webp").write_bytes(b"c")
    sums = write_sha256sums(d)
    assert sums == d / "SHA256SUMS"
    lines = sums.read_text(encoding="utf-8").splitlines()
    names = [line.split("  ", 1)[1] for line in lines]
    assert names == ["a.png", "b.mp4", "sub/c.webp"]
    for line in lines:
        digest, sep, _ = line.partition("  ")
        assert sep == "  " and len(digest) == 64 and digest == digest.lower()
    assert lines[0].startswith(hashlib.sha256(b"a").hexdigest())
    assert "SHA256SUMS" not in sums.read_text(encoding="utf-8")
    assert verify_sha256sums(sums) == (True, [])


def test_write_sha256sums_explicit_filenames_and_rewrite(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    (d / "a.png").write_bytes(b"a")
    (d / "b.mp4").write_bytes(b"b")
    sums = write_sha256sums(d, ["b.mp4", "SHA256SUMS"])
    assert sums.read_text(encoding="utf-8").splitlines() == [
        f"{hashlib.sha256(b'b').hexdigest()}  b.mp4"
    ]
    # Rewriting replaces content and never lists itself.
    sums = write_sha256sums(d)
    assert len(sums.read_text(encoding="utf-8").splitlines()) == 2
    assert verify_sha256sums(sums) == (True, [])


def test_write_sha256sums_skips_symlinks_when_scanning(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    (d / "a.png").write_bytes(b"a")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    (d / "link.png").symlink_to(outside)
    (d / "linkdir").symlink_to(tmp_path)
    sums = write_sha256sums(d)
    text = sums.read_text(encoding="utf-8")
    assert "link" not in text and "a.png" in text


@pytest.mark.parametrize("bad", ["../outside.png", "/etc/passwd", "sub/../../x", ""])
def test_write_sha256sums_rejects_unsafe_names(tmp_path: Path, bad: str) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    with pytest.raises(InboxError):
        write_sha256sums(d, [bad])


def test_write_sha256sums_rejects_missing_symlink_and_bad_dir(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    with pytest.raises(InboxError, match="missing"):
        write_sha256sums(d, ["nope.mp4"])
    real = d / "real.mp4"
    real.write_bytes(b"r")
    (d / "link.mp4").symlink_to(real)
    with pytest.raises(InboxError, match="symlink"):
        write_sha256sums(d, ["link.mp4"])
    with pytest.raises(InboxError, match="does not exist"):
        write_sha256sums(tmp_path / "absent")
    with pytest.raises(InboxError, match="list of relative paths"):
        write_sha256sums(d, "real.mp4")
    with pytest.raises(InboxError, match="disposable"):
        write_sha256sums(tmp_path / "dist")


def test_write_sha256sums_refuses_symlink_sums_file(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    (d / "a.png").write_bytes(b"a")
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    (d / "SHA256SUMS").symlink_to(victim)
    with pytest.raises(InboxError, match="symlink"):
        write_sha256sums(d)
    assert victim.read_text(encoding="utf-8") == "keep"


def test_verify_detects_tampered_content(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    (d / "a.png").write_bytes(b"original")
    (d / "b.mp4").write_bytes(b"b")
    sums = write_sha256sums(d)
    (d / "a.png").write_bytes(b"tampered")
    ok, errors = verify_sha256sums(sums)
    assert ok is False
    assert len(errors) == 1 and errors[0].startswith("a.png: sha256 mismatch")


def test_verify_detects_missing_file(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    (d / "a.png").write_bytes(b"a")
    sums = write_sha256sums(d)
    (d / "a.png").unlink()
    ok, errors = verify_sha256sums(sums)
    assert ok is False and errors == ["a.png: missing"]


def test_verify_detects_file_replaced_by_symlink(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    (d / "a.png").write_bytes(b"a")
    sums = write_sha256sums(d)
    (d / "a.png").unlink()
    elsewhere = tmp_path / "elsewhere.png"
    elsewhere.write_bytes(b"a")  # same content, but a symlink must still fail
    (d / "a.png").symlink_to(elsewhere)
    ok, errors = verify_sha256sums(sums)
    assert ok is False and "symlink" in errors[0]


def test_verify_detects_symlinked_parent_dir(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "c.png").write_bytes(b"c")
    sums = write_sha256sums(d)
    (d / "sub" / "c.png").unlink()
    (d / "sub").rmdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "c.png").write_bytes(b"c")
    (d / "sub").symlink_to(other)
    ok, errors = verify_sha256sums(sums)
    assert ok is False and "symlink" in errors[0]


def test_verify_rejects_malformed_unsafe_and_duplicate_lines(tmp_path: Path) -> None:
    d = tmp_path / "batch"
    d.mkdir()
    (d / "a.png").write_bytes(b"a")
    digest = hashlib.sha256(b"a").hexdigest()
    sums = d / "SHA256SUMS"
    sums.write_text(
        "\n".join(
            [
                "garbage line",
                f"{digest.upper()}  a.png",
                f"{digest}  ../a.png",
                f"{digest}  a.png",
                f"{digest}  a.png",
                f"{digest}  sub",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (d / "sub").mkdir()
    ok, errors = verify_sha256sums(sums)
    assert ok is False
    joined = "\n".join(errors)
    assert "line 1: malformed" in joined
    assert "line 2: malformed" in joined  # uppercase hex is not standard lowercase
    assert "unsafe path" in joined
    assert "a.png: duplicate entry" in joined
    assert "sub: not a regular file" in joined


def test_verify_missing_or_symlink_sums(tmp_path: Path) -> None:
    ok, errors = verify_sha256sums(tmp_path / "SHA256SUMS")
    assert ok is False and "not found" in errors[0]
    real = tmp_path / "real-sums"
    real.write_text("", encoding="utf-8")
    link = tmp_path / "SHA256SUMS"
    link.symlink_to(real)
    ok, errors = verify_sha256sums(link)
    assert ok is False and "symlink" in errors[0]


def test_verify_empty_sums_is_ok(tmp_path: Path) -> None:
    sums = tmp_path / "SHA256SUMS"
    sums.write_text("", encoding="utf-8")
    assert verify_sha256sums(sums) == (True, [])


# ---------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------


def test_ingest_copies_media_and_writes_manifest_and_sums(
    source: Path, config: FanAgentConfig
) -> None:
    batch = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    assert isinstance(batch, DropBatch)
    assert batch.batch_id == "batch-001"
    assert batch.drop_id == "drop-001"
    assert batch.source_origin == "local_fixture"
    assert batch.created_at_utc.endswith("Z")
    assert batch.dedup_skipped == 0
    assert [f["path"] for f in batch.files] == ["shot01.mp4", "shot02.mov", "still.PNG"]

    batch_dir = config.inbox_dir / "batch-001"
    for name in ("shot01.mp4", "shot02.mov", "still.PNG"):
        assert (batch_dir / name).read_bytes() == (source / name).read_bytes()
    for f in batch.files:
        assert f["sha256"] == compute_sha256(source / f["source_name"])
        assert f["size_bytes"] == (source / f["source_name"]).stat().st_size

    manifest = _manifest(config, "batch-001")
    assert manifest["files"] == [dict(f) for f in batch.files]
    assert manifest["skipped"] == [] and manifest["duplicates"] == []
    assert DropBatch.from_dict({k: manifest[k] for k in batch.to_dict()}) == batch

    sums = batch_dir / "SHA256SUMS"
    listed = sorted(line.split("  ", 1)[1] for line in sums.read_text().splitlines())
    assert listed == ["batch_manifest.json", "shot01.mp4", "shot02.mov", "still.PNG"]
    assert verify_sha256sums(sums) == (True, [])

    index = json.loads((config.inbox_dir / "dedup_index.json").read_text(encoding="utf-8"))
    assert len(index["hashes"]) == 3
    assert not any(p.name.startswith(".") for p in config.inbox_dir.iterdir())


def test_ingest_is_read_only_on_source(source: Path, config: FanAgentConfig) -> None:
    (source / "notes.txt").write_text("n", encoding="utf-8")
    (source / "link.mp4").symlink_to(source / "shot01.mp4")
    (source / "subdir").mkdir()
    before = _tree_fingerprint(source)
    ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-002")
    assert _tree_fingerprint(source) == before


def test_second_pull_is_idempotent_new_batch_id(source: Path, config: FanAgentConfig) -> None:
    first = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    second = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-002")
    assert len(first.files) == 3
    assert second.files == ()
    assert second.dedup_skipped == 3
    batch2 = config.inbox_dir / "batch-002"
    assert sorted(p.name for p in batch2.iterdir()) == ["SHA256SUMS", "batch_manifest.json"]
    assert len(_manifest(config, "batch-002")["duplicates"]) == 3
    assert verify_sha256sums(batch2 / "SHA256SUMS") == (True, [])
    # First batch untouched.
    assert verify_sha256sums(config.inbox_dir / "batch-001" / "SHA256SUMS") == (True, [])


def test_second_pull_same_batch_id_keeps_history(source: Path, config: FanAgentConfig) -> None:
    first = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    again = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    assert again.files == first.files
    assert again.dedup_skipped == 3
    batch_dir = config.inbox_dir / "batch-001"
    assert sorted(p.name for p in batch_dir.iterdir()) == [
        "SHA256SUMS",
        "batch_manifest.json",
        "shot01.mp4",
        "shot02.mov",
        "still.PNG",
    ]
    assert verify_sha256sums(batch_dir / "SHA256SUMS") == (True, [])


def test_partial_new_content_on_repull(source: Path, config: FanAgentConfig) -> None:
    ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    (source / "shot03.mp4").write_bytes(b"brand new shot")
    (source / "copy-of-shot01.jpg").write_bytes((source / "shot01.mp4").read_bytes())
    second = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-002")
    assert [f["path"] for f in second.files] == ["shot03.mp4"]
    assert second.dedup_skipped == 4


def test_duplicate_content_within_one_pull(source: Path, config: FanAgentConfig) -> None:
    (source / "shot01-copy.mp4").write_bytes((source / "shot01.mp4").read_bytes())
    batch = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    assert [f["path"] for f in batch.files] == ["shot01-copy.mp4", "shot02.mov", "still.PNG"]
    assert batch.dedup_skipped == 1


def test_auto_batch_id_when_none(source: Path, config: FanAgentConfig) -> None:
    batch = ingest_drop_batch(source, config, drop_id="drop-001")
    assert batch.batch_id.startswith("drop-001-")
    assert (config.inbox_dir / batch.batch_id / "batch_manifest.json").is_file()


def test_windows_pull_origin_label(source: Path, config: FanAgentConfig) -> None:
    batch = ingest_drop_batch(
        source, config, drop_id="drop-001", batch_id="b1", source_origin="windows_pull"
    )
    assert batch.source_origin == "windows_pull"


def test_symlinks_in_source_are_skipped_not_followed(
    source: Path, config: FanAgentConfig, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"outside content")
    (source / "link-outside.mp4").symlink_to(outside)
    (source / "link-inside.png").symlink_to(source / "still.PNG")
    (source / "broken.mov").symlink_to(source / "nope.mov")
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "hidden.mp4").write_bytes(b"dir symlink target")
    (source / "dirlink").symlink_to(outside_dir)

    batch = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    assert [f["path"] for f in batch.files] == ["shot01.mp4", "shot02.mov", "still.PNG"]
    skipped = _manifest(config, "batch-001")["skipped"]
    assert sorted(s["name"] for s in skipped) == [
        "broken.mov",
        "dirlink",
        "link-inside.png",
        "link-outside.mp4",
    ]
    assert all(s["reason"] == "symlink" for s in skipped)
    names = {p.name for p in (config.inbox_dir / "batch-001").iterdir()}
    assert "link-outside.mp4" not in names and "hidden.mp4" not in names


def test_source_dir_symlink_refused(source: Path, config: FanAgentConfig) -> None:
    link = source.parent / "drop-link"
    link.symlink_to(source)
    with pytest.raises(InboxError, match="symlink"):
        ingest_drop_batch(link, config, drop_id="drop-001", batch_id="batch-001")
    assert not (config.inbox_dir / "batch-001").exists()


def test_disallowed_extensions_filtered(source: Path, config: FanAgentConfig) -> None:
    for name in ("notes.txt", "script.py", "anim.gif", "audio.wav", "noext", "archive.mp4.zip"):
        (source / name).write_bytes(b"x" + name.encode())
    (source / "photo.jpeg").write_bytes(b"jpeg")
    (source / "art.webp").write_bytes(b"webp")
    (source / "nested").mkdir()
    (source / "nested" / "deep.mp4").write_bytes(b"deep")

    batch = ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    assert [f["path"] for f in batch.files] == [
        "art.webp",
        "photo.jpeg",
        "shot01.mp4",
        "shot02.mov",
        "still.PNG",
    ]
    skipped = {s["name"]: s["reason"] for s in _manifest(config, "batch-001")["skipped"]}
    for name in ("notes.txt", "script.py", "anim.gif", "audio.wav", "noext", "archive.mp4.zip"):
        assert skipped[name] == "disallowed_extension"
    assert skipped["nested"] == "directory_not_scanned"
    assert not (config.inbox_dir / "batch-001" / "deep.mp4").exists()


def test_same_name_different_content_in_same_batch_does_not_overwrite(
    source: Path, config: FanAgentConfig, root: Path
) -> None:
    ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    original = (config.inbox_dir / "batch-001" / "shot01.mp4").read_bytes()
    other = root / "fixture-drops" / "drop-002"
    other.mkdir()
    (other / "shot01.mp4").write_bytes(b"different content, same name")
    batch = ingest_drop_batch(other, config, drop_id="drop-002", batch_id="batch-001")
    assert (config.inbox_dir / "batch-001" / "shot01.mp4").read_bytes() == original
    new_paths = [f["path"] for f in batch.files if f["source_name"] == "shot01.mp4"]
    assert len(new_paths) == 2
    assert any(p.startswith("shot01-") for p in new_paths)
    assert verify_sha256sums(config.inbox_dir / "batch-001" / "SHA256SUMS") == (True, [])


def test_empty_source_dir(root: Path, config: FanAgentConfig) -> None:
    empty = root / "empty-drop"
    empty.mkdir()
    batch = ingest_drop_batch(empty, config, drop_id="drop-e", batch_id="batch-e")
    assert batch.files == () and batch.dedup_skipped == 0
    assert verify_sha256sums(config.inbox_dir / "batch-e" / "SHA256SUMS") == (True, [])


def test_tamper_after_ingest_detected(source: Path, config: FanAgentConfig) -> None:
    ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    batch_dir = config.inbox_dir / "batch-001"
    (batch_dir / "shot02.mov").write_bytes(b"tampered")
    ok, errors = verify_sha256sums(batch_dir / "SHA256SUMS")
    assert ok is False and errors[0].startswith("shot02.mov: sha256 mismatch")


# ---------------------------------------------------------------------------
# Ingest validation failures
# ---------------------------------------------------------------------------


def test_missing_or_file_source_refused(root: Path, config: FanAgentConfig) -> None:
    with pytest.raises(InboxError, match="does not exist"):
        ingest_drop_batch(root / "absent", config, drop_id="d")
    f = root / "afile.mp4"
    f.write_bytes(b"x")
    with pytest.raises(InboxError, match="not a directory"):
        ingest_drop_batch(f, config, drop_id="d")


@pytest.mark.parametrize(
    "bad", ["../escape", "a/b", ".hidden", "", "dedup_index.json", "SHA256SUMS", "a..b"]
)
def test_bad_batch_id_refused(source: Path, config: FanAgentConfig, bad: str) -> None:
    with pytest.raises(InboxError):
        ingest_drop_batch(source, config, drop_id="drop-001", batch_id=bad)


def test_bad_drop_id_and_origin_refused(source: Path, config: FanAgentConfig) -> None:
    with pytest.raises(InboxError, match="drop_id"):
        ingest_drop_batch(source, config, drop_id="../x")
    with pytest.raises(InboxError, match="source_origin"):
        ingest_drop_batch(source, config, drop_id="d", source_origin="cloud_drive")
    with pytest.raises(InboxError, match="FanAgentConfig"):
        ingest_drop_batch(source, {"inbox_dir": "x"}, drop_id="d")


def test_destination_inside_source_refused(root: Path) -> None:
    src = root / "story-watch"
    src.mkdir()
    (src / "a.mp4").write_bytes(b"a")
    config = FanAgentConfig(workspace_root=root)
    before = _tree_fingerprint(src)
    with pytest.raises(InboxError, match="read-only"):
        ingest_drop_batch(src, config, drop_id="d", batch_id="batch-001")
    assert _tree_fingerprint(src) == before


def test_corrupt_dedup_index_fails_closed(source: Path, config: FanAgentConfig) -> None:
    config.inbox_dir.mkdir(parents=True)
    (config.inbox_dir / "dedup_index.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(InboxError, match="dedup index"):
        ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    (config.inbox_dir / "dedup_index.json").write_text('{"hashes": []}', encoding="utf-8")
    with pytest.raises(InboxError, match="invalid format"):
        ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    (config.inbox_dir / "dedup_index.json").write_text('{"hashes": {"zz": {}}}', encoding="utf-8")
    with pytest.raises(InboxError, match="invalid entry"):
        ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")


def test_symlink_dedup_index_refused(source: Path, config: FanAgentConfig, tmp_path: Path) -> None:
    config.inbox_dir.mkdir(parents=True)
    victim = tmp_path / "victim.json"
    victim.write_text('{"hashes": {}}', encoding="utf-8")
    (config.inbox_dir / "dedup_index.json").symlink_to(victim)
    with pytest.raises(InboxError, match="symlink"):
        ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    assert victim.read_text(encoding="utf-8") == '{"hashes": {}}'


def test_corrupt_existing_manifest_fails_closed(source: Path, config: FanAgentConfig) -> None:
    ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")
    (config.inbox_dir / "batch-001" / "batch_manifest.json").write_text("nope", encoding="utf-8")
    (source / "new.mp4").write_bytes(b"new")
    with pytest.raises(InboxError, match="corrupt"):
        ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")


def test_batch_destination_is_file_refused(source: Path, config: FanAgentConfig) -> None:
    config.inbox_dir.mkdir(parents=True)
    (config.inbox_dir / "batch-001").write_text("file", encoding="utf-8")
    with pytest.raises(InboxError, match="not a directory"):
        ingest_drop_batch(source, config, drop_id="drop-001", batch_id="batch-001")


def test_module_has_no_forbidden_terms() -> None:
    text = Path(inbox.__file__).read_text(encoding="utf-8").lower()
    for term in ["n8n", "kling", "fairground", "solana foundation", "private key", "seed phrase"]:
        assert term not in text
    for term in ["subprocess", "import socket", "urllib", "requests"]:
        assert term not in text
