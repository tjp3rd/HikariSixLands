"""Offline tests for contract/asset_index.py (Wave 7 Slice 8).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import animepipe.contract.asset_index as ai
from animepipe.contract.asset_index import (
    AssetIndexError,
    AssetLibraryIndex,
    AssetRecord,
    DuplicateAssetReport,
    find_duplicate_assets,
    index_asset_directory,
    lookup_asset_by_hash,
)
from tests.private_term_hashes import private_term_hit_count

WORKSPACE_TOKEN = "/work" "space/"
HOME_TOKEN = "/home/" "box/"


def _mk(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tree(root: Path) -> Path:
    _mk(root / "b.png", b"bravo-image")
    _mk(root / "a.txt", "caf\u00e9\n".encode("utf-8"))
    _mk(root / "audio" / "c.wav", b"RIFF-audio")
    _mk(root / "audio" / "deep" / "d.WAV", b"RIFF-audio")
    _mk(root / "copies" / "b_copy.PNG", b"bravo-image")
    _mk(root / "notes.md", b"notes")
    return root


def _symlinks_supported(tmp_path: Path) -> bool:
    target = _mk(tmp_path / "_sym_target", b"x")
    link = tmp_path / "_sym_link"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        return False
    link.unlink()
    target.unlink()
    return True


# --------------------------------------------------------------------------- #
# Exports / indexing
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    for name in (
        "AssetRecord",
        "AssetLibraryIndex",
        "index_asset_directory",
        "find_duplicate_assets",
        "lookup_asset_by_hash",
    ):
        assert name in ai.__all__
        assert hasattr(ai, name)
    assert issubclass(AssetIndexError, ValueError)


def test_index_sorted_portable_records(tmp_path: Path) -> None:
    root = _tree(tmp_path / "library")
    idx = index_asset_directory(root)
    assert isinstance(idx, AssetLibraryIndex)
    assert idx.root_label == "library"
    paths = [r.rel_path for r in idx.records]
    assert paths == sorted(paths)
    assert paths == [
        "a.txt",
        "audio/c.wav",
        "audio/deep/d.WAV",
        "b.png",
        "copies/b_copy.PNG",
        "notes.md",
    ]
    for p in paths:
        assert "\\" not in p and not p.startswith("/") and ".." not in p.split("/")
    by_path = {r.rel_path: r for r in idx.records}
    assert by_path["b.png"].sha256 == _sha(b"bravo-image")
    assert by_path["b.png"].size_bytes == len(b"bravo-image")
    assert by_path["b.png"].media_type == "image/png"
    assert by_path["copies/b_copy.PNG"].media_type == "image/png"
    assert by_path["audio/deep/d.WAV"].media_type == "audio/wav"
    assert by_path["a.txt"].media_type == "text/plain"
    assert by_path["b.png"].tags == ("image",)
    assert by_path["audio/deep/d.WAV"].tags == ("audio", "deep")
    text = json.dumps(idx.to_dict())
    assert str(tmp_path) not in text


def test_index_is_reproducible_across_locations(tmp_path: Path) -> None:
    a = _tree(tmp_path / "one" / "lib")
    b = tmp_path / "elsewhere" / "two" / "lib"
    shutil.copytree(a, b)
    assert index_asset_directory(a) == index_asset_directory(b)
    assert index_asset_directory(a).to_dict() == index_asset_directory(a).to_dict()


def test_byte_totals(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    total = sum(r.size_bytes for r in idx.records)
    assert idx.total_bytes == total
    assert idx.duplicate_bytes == len(b"bravo-image") + len(b"RIFF-audio")
    assert idx.unique_bytes == total - idx.duplicate_bytes
    assert idx.record_count == 6
    assert idx.unique_hash_count == 4


def test_by_hash_table(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    table = idx.hash_map()
    assert table[_sha(b"bravo-image")] == ("b.png", "copies/b_copy.PNG")
    assert table[_sha(b"RIFF-audio")] == ("audio/c.wav", "audio/deep/d.WAV")
    keys = [h for h, _ in idx.by_hash]
    assert keys == sorted(keys)


def test_empty_directory(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    idx = index_asset_directory(root)
    assert idx.records == ()
    assert idx.by_hash == ()
    assert idx.total_bytes == idx.unique_bytes == idx.duplicate_bytes == 0


def test_large_file_streamed(tmp_path: Path) -> None:
    data = os.urandom(3 * (1 << 20) + 17)
    _mk(tmp_path / "big" / "blob.bin", data)
    idx = index_asset_directory(tmp_path / "big")
    assert idx.records[0].sha256 == _sha(data)
    assert idx.records[0].media_type == "application/octet-stream"


def test_root_label_override(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"), root_label="shared_assets")
    assert idx.root_label == "shared_assets"
    for bad in ("", "a/b", "..", "a\\b"):
        with pytest.raises(AssetIndexError):
            index_asset_directory(tmp_path / "lib", root_label=bad)


# --------------------------------------------------------------------------- #
# Extension filtering / hidden files
# --------------------------------------------------------------------------- #
def test_extension_filtering(tmp_path: Path) -> None:
    root = _tree(tmp_path / "lib")
    idx = index_asset_directory(root, extensions=[".png"])
    assert [r.rel_path for r in idx.records] == ["b.png", "copies/b_copy.PNG"]
    idx2 = index_asset_directory(root, extensions=["PNG", "wav"])
    assert [r.rel_path for r in idx2.records] == [
        "audio/c.wav",
        "audio/deep/d.WAV",
        "b.png",
        "copies/b_copy.PNG",
    ]
    assert idx2 == index_asset_directory(root, extensions=(".WAV", ".png"))


@pytest.mark.parametrize("bad", ["png", [], [""], [".p/ng"], [3], ".png"])
def test_bad_extensions(tmp_path: Path, bad: Any) -> None:
    root = _tree(tmp_path / "lib")
    with pytest.raises(AssetIndexError):
        index_asset_directory(root, extensions=bad)


def test_hidden_files(tmp_path: Path) -> None:
    root = _tree(tmp_path / "lib")
    _mk(root / ".secret", b"hidden")
    _mk(root / ".cache_dir" / "x.png", b"hidden2")
    idx = index_asset_directory(root)
    assert idx.record_count == 6
    idx_all = index_asset_directory(root, ignore_hidden=False)
    assert ".secret" in [r.rel_path for r in idx_all.records]
    assert ".cache_dir/x.png" in [r.rel_path for r in idx_all.records]
    with pytest.raises(AssetIndexError):
        index_asset_directory(root, ignore_hidden="yes")


# --------------------------------------------------------------------------- #
# Symlink refusal / bad roots
# --------------------------------------------------------------------------- #
def test_refuses_symlink_root(tmp_path: Path) -> None:
    if not _symlinks_supported(tmp_path):
        pytest.skip("symlinks not supported")
    root = _tree(tmp_path / "lib")
    link = tmp_path / "lib_link"
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(AssetIndexError, match="symlink"):
        index_asset_directory(link)


def test_refuses_symlink_file(tmp_path: Path) -> None:
    if not _symlinks_supported(tmp_path):
        pytest.skip("symlinks not supported")
    root = _tree(tmp_path / "lib")
    (root / "link.png").symlink_to(root / "b.png")
    with pytest.raises(AssetIndexError, match="symlink"):
        index_asset_directory(root)


def test_refuses_symlink_directory(tmp_path: Path) -> None:
    if not _symlinks_supported(tmp_path):
        pytest.skip("symlinks not supported")
    root = _tree(tmp_path / "lib")
    other = tmp_path / "other"
    _mk(other / "z.png", b"z")
    (root / "linked_dir").symlink_to(other, target_is_directory=True)
    with pytest.raises(AssetIndexError, match="symlink"):
        index_asset_directory(root)


def test_refuses_hidden_symlink(tmp_path: Path) -> None:
    if not _symlinks_supported(tmp_path):
        pytest.skip("symlinks not supported")
    root = _tree(tmp_path / "lib")
    (root / ".hidden_link").symlink_to(root / "b.png")
    with pytest.raises(AssetIndexError, match="symlink"):
        index_asset_directory(root)


def test_refuses_broken_symlink(tmp_path: Path) -> None:
    if not _symlinks_supported(tmp_path):
        pytest.skip("symlinks not supported")
    root = _tree(tmp_path / "lib")
    (root / "broken").symlink_to(root / "does_not_exist")
    with pytest.raises(AssetIndexError, match="symlink"):
        index_asset_directory(root)


def test_missing_and_bad_roots(tmp_path: Path) -> None:
    with pytest.raises(AssetIndexError):
        index_asset_directory(tmp_path / "nope")
    f = _mk(tmp_path / "file.txt", b"x")
    with pytest.raises(AssetIndexError):
        index_asset_directory(f)


def test_refuses_non_regular_file(tmp_path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("mkfifo unavailable")
    root = tmp_path / "lib"
    root.mkdir()
    os.mkfifo(root / "pipe")
    with pytest.raises(AssetIndexError, match="regular"):
        index_asset_directory(root)


# --------------------------------------------------------------------------- #
# Duplicates
# --------------------------------------------------------------------------- #
def test_find_duplicates(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    rep = find_duplicate_assets(idx)
    assert isinstance(rep, DuplicateAssetReport)
    assert rep.has_duplicates
    assert [g.sha256 for g in rep.groups] == sorted(g.sha256 for g in rep.groups)
    groups = {g.sha256: g for g in rep.groups}
    assert set(groups) == {_sha(b"bravo-image"), _sha(b"RIFF-audio")}
    g = groups[_sha(b"bravo-image")]
    assert [r.rel_path for r in g.records] == ["b.png", "copies/b_copy.PNG"]
    assert g.reclaimable_bytes == len(b"bravo-image")
    assert rep.duplicate_file_count == 4
    assert rep.reclaimable_bytes == idx.duplicate_bytes
    assert find_duplicate_assets(idx.to_dict()) == rep


def test_find_duplicates_triple_copy(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    for name in ("z.bin", "a.bin", "m.bin"):
        _mk(root / name, b"same")
    _mk(root / "u.bin", b"unique")
    rep = find_duplicate_assets(index_asset_directory(root))
    assert len(rep.groups) == 1
    assert [r.rel_path for r in rep.groups[0].records] == ["a.bin", "m.bin", "z.bin"]
    assert rep.reclaimable_bytes == 8
    assert rep.to_dict()["duplicate_group_count"] == 1


def test_no_duplicates(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    _mk(root / "a", b"1")
    _mk(root / "b", b"2")
    rep = find_duplicate_assets(index_asset_directory(root))
    assert rep.groups == ()
    assert not rep.has_duplicates
    assert rep.reclaimable_bytes == 0


# --------------------------------------------------------------------------- #
# Lookup
# --------------------------------------------------------------------------- #
def test_lookup_exact(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    h = _sha(b"bravo-image")
    recs = lookup_asset_by_hash(idx, h)
    assert [r.rel_path for r in recs] == ["b.png", "copies/b_copy.PNG"]
    assert all(isinstance(r, AssetRecord) for r in recs)
    assert lookup_asset_by_hash(idx, h.upper()) == recs
    assert lookup_asset_by_hash(idx.to_dict(), h) == recs


def test_lookup_prefix(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    h = _sha(b"notes")
    assert [r.rel_path for r in lookup_asset_by_hash(idx, h[:6])] == ["notes.md"]
    assert [r.rel_path for r in lookup_asset_by_hash(idx, h[: ai.MIN_PREFIX_LENGTH])] == ["notes.md"]


def _ambiguous_prefix_index() -> tuple[AssetLibraryIndex, str]:
    # Construct two hashes sharing a prefix directly (deterministic, no brute force).
    h1 = "abcd" + "1" * 60
    h2 = "abcd" + "2" * 60
    recs = (
        AssetRecord("one.bin", h1, 3, "application/octet-stream", ("binary",)),
        AssetRecord("two.bin", h2, 4, "application/octet-stream", ("binary",)),
    )
    doc = {
        "root_label": "lib",
        "records": [r.to_dict() for r in recs],
    }
    return AssetLibraryIndex.from_dict(doc), "abcd"


def test_lookup_ambiguous_prefix() -> None:
    idx, prefix = _ambiguous_prefix_index()
    with pytest.raises(AssetIndexError, match="ambiguous"):
        lookup_asset_by_hash(idx, prefix)
    with pytest.raises(ValueError):
        lookup_asset_by_hash(idx, prefix)
    assert lookup_asset_by_hash(idx, "abcd1")[0].rel_path == "one.bin"


@pytest.mark.parametrize("bad", ["", "abc", "xyz1", "g" * 64, "0" * 65, "ab cd", 1234, None])
def test_lookup_invalid(tmp_path: Path, bad: Any) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    with pytest.raises(AssetIndexError):
        lookup_asset_by_hash(idx, bad)


def test_lookup_no_match(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    with pytest.raises(AssetIndexError, match="no asset"):
        lookup_asset_by_hash(idx, "f" * 64)
    with pytest.raises(AssetIndexError, match="no asset"):
        lookup_asset_by_hash(idx, "ffff")


# --------------------------------------------------------------------------- #
# JSON round-trip / validation
# --------------------------------------------------------------------------- #
def test_json_round_trip(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    text = json.dumps(idx.to_dict(), sort_keys=True, indent=2, ensure_ascii=False)
    back = AssetLibraryIndex.from_dict(json.loads(text))
    assert back == idx
    assert back.to_dict() == idx.to_dict()
    out = tmp_path / "index.json"
    out.write_text(text, encoding="utf-8")
    assert AssetLibraryIndex.from_dict(json.loads(out.read_text(encoding="utf-8"))) == idx


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(format="other"),
        lambda d: d.update(version=99),
        lambda d: d.update(root_label="a/b"),
        lambda d: d.update(records={}),
        lambda d: d.update(total_bytes=d["total_bytes"] + 1),
        lambda d: d.update(duplicate_bytes=999),
        lambda d: d.update(unique_bytes=-1),
        lambda d: d.update(record_count=0),
        lambda d: d["records"].reverse(),
        lambda d: d["records"].append(copy.deepcopy(d["records"][0])),
        lambda d: d["records"][0].update(rel_path="../x"),
        lambda d: d["records"][0].update(rel_path="/abs/x"),
        lambda d: d["records"][0].update(rel_path="a\\b"),
        lambda d: d["records"][0].update(sha256="zz"),
        lambda d: d["records"][0].update(sha256=d["records"][0]["sha256"].upper()),
        lambda d: d["records"][0].update(size_bytes=-1),
        lambda d: d["records"][0].update(size_bytes=True),
        lambda d: d["records"][0].update(media_type=""),
        lambda d: d["records"][0].update(tags="image"),
        lambda d: d["by_hash"].clear(),
    ],
)
def test_from_dict_rejects_tampering(tmp_path: Path, mutate: Any) -> None:
    doc = index_asset_directory(_tree(tmp_path / "lib")).to_dict()
    mutate(doc)
    with pytest.raises(AssetIndexError):
        AssetLibraryIndex.from_dict(doc)


def test_from_dict_rejects_size_disagreement() -> None:
    h = "a" * 64
    doc = {
        "root_label": "lib",
        "records": [
            AssetRecord("a.bin", h, 3, "application/octet-stream").to_dict(),
            AssetRecord("b.bin", h, 4, "application/octet-stream").to_dict(),
        ],
    }
    with pytest.raises(AssetIndexError, match="disagree"):
        AssetLibraryIndex.from_dict(doc)


def test_queries_reject_bad_index() -> None:
    for bad in (42, ["a"], "text"):
        with pytest.raises(AssetIndexError):
            find_duplicate_assets(bad)
        with pytest.raises(AssetIndexError):
            lookup_asset_by_hash(bad, "a" * 64)


def test_records_are_frozen(tmp_path: Path) -> None:
    idx = index_asset_directory(_tree(tmp_path / "lib"))
    with pytest.raises(Exception):
        idx.records[0].rel_path = "x"
    with pytest.raises(Exception):
        idx.root_label = "x"


# --------------------------------------------------------------------------- #
# Import isolation / guardrails
# --------------------------------------------------------------------------- #
def test_module_import_subprocess() -> None:
    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.contract.asset_index as m; print(len(m.__all__))"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(len(ai.__all__))


def test_source_guardrails() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/contract/asset_index.py", "tests/test_asset_index.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        low = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in low
        assert ("I" "GS") not in text
        for marker in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert marker not in low
        assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text
    mod = (root / "animepipe/contract/asset_index.py").read_text(encoding="utf-8")
    for net in ("urllib", "http", "requests", "httpx", "socket", "aiohttp", "ssl", "subprocess"):
        assert ("import " + net) not in mod and ("from " + net) not in mod
    assert "allow_paid=True" not in mod
