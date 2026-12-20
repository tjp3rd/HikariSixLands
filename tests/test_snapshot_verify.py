"""Offline tests for ops/snapshot_verify.py (Wave 6 Slice 19).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import animepipe.ops.snapshot_verify as sv
from animepipe.ops.snapshot_verify import (
    SnapshotDiffReport,
    SnapshotInventory,
    SnapshotVerifyError,
    build_snapshot_inventory,
    compare_snapshot_inventories,
    load_snapshot_inventory,
    write_snapshot_inventory,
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
    _mk(root / "b.txt", b"bravo")
    _mk(root / "a.txt", "caf\u00e9\n".encode("utf-8"))
    _mk(root / "sub" / "c.bin", b"\x00\x01\x02")
    _mk(root / "sub" / "deep" / "d.txt", b"delta")
    (root / "empty_dir").mkdir(parents=True, exist_ok=True)
    return root


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    for name in (
        "SnapshotInventory",
        "SnapshotDiffReport",
        "build_snapshot_inventory",
        "compare_snapshot_inventories",
    ):
        assert name in sv.__all__
        assert hasattr(sv, name)


def test_build_sorted_portable_entries(tmp_path: Path) -> None:
    root = _tree(tmp_path / "tree")
    inv = build_snapshot_inventory(root)
    assert isinstance(inv, SnapshotInventory)
    assert inv.paths() == ("a.txt", "b.txt", "sub/c.bin", "sub/deep/d.txt")
    assert inv.file_count == 4
    by_path = {f["path"]: f for f in inv.files}
    assert by_path["b.txt"] == {"path": "b.txt", "sha256": _sha(b"bravo"), "size_bytes": 5}
    assert by_path["sub/c.bin"]["size_bytes"] == 3
    assert inv.total_bytes == len("caf\u00e9\n".encode("utf-8")) + 5 + 3 + 5
    doc = inv.to_dict()
    text = json.dumps(doc)
    assert str(tmp_path) not in text
    assert WORKSPACE_TOKEN not in text
    for f in doc["files"]:
        assert not f["path"].startswith("/")
        assert "\\" not in f["path"]


def test_build_is_reproducible_across_locations(tmp_path: Path) -> None:
    a = _tree(tmp_path / "one")
    b = tmp_path / "elsewhere" / "two"
    shutil.copytree(a, b)
    os.utime(b / "a.txt", (0, 0))
    ia = build_snapshot_inventory(a)
    ib = build_snapshot_inventory(str(b))
    assert ia == ib
    assert ia.inventory_sha256 == ib.inventory_sha256
    assert build_snapshot_inventory(a).inventory_sha256 == ia.inventory_sha256


def test_inventory_digest_tracks_content(tmp_path: Path) -> None:
    root = _tree(tmp_path / "t")
    before = build_snapshot_inventory(root).inventory_sha256
    (root / "b.txt").write_bytes(b"BRAVO")
    assert build_snapshot_inventory(root).inventory_sha256 != before


def test_empty_directory(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    inv = build_snapshot_inventory(root)
    assert inv.files == ()
    assert inv.file_count == 0
    assert inv.total_bytes == 0
    assert not compare_snapshot_inventories(inv, inv).drifted


def test_single_file_root(tmp_path: Path) -> None:
    f = _mk(tmp_path / "solo.bin", b"xyz")
    inv = build_snapshot_inventory(f)
    assert inv.files == ({"path": "solo.bin", "sha256": _sha(b"xyz"), "size_bytes": 3},)
    assert build_snapshot_inventory(f, exclude_suffixes=[".bin"]).files == ()


def test_excludes(tmp_path: Path) -> None:
    root = _tree(tmp_path / "t")
    _mk(root / "cache_dir" / "x.dat", b"x")
    _mk(root / "sub" / "skip.tmp", b"tmp")
    inv = build_snapshot_inventory(root, exclude_dir_names=["cache_dir"], exclude_suffixes=(".tmp",))
    assert inv.paths() == ("a.txt", "b.txt", "sub/c.bin", "sub/deep/d.txt")
    assert "cache_dir/x.dat" in build_snapshot_inventory(root).paths()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"exclude_dir_names": "cache"},
        {"exclude_dir_names": ["a/b"]},
        {"exclude_dir_names": [""]},
        {"exclude_suffixes": "tmp"},
        {"exclude_suffixes": ["tmp"]},
        {"exclude_suffixes": ["."]},
    ],
)
def test_bad_exclude_args(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    root = _tree(tmp_path / "t")
    with pytest.raises(SnapshotVerifyError):
        build_snapshot_inventory(root, **kwargs)


def test_missing_and_bad_roots(tmp_path: Path) -> None:
    with pytest.raises(SnapshotVerifyError):
        build_snapshot_inventory(tmp_path / "nope")
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "pipe"
        os.mkfifo(fifo)
        with pytest.raises(SnapshotVerifyError):
            build_snapshot_inventory(fifo)


def test_symlinks_refused(tmp_path: Path) -> None:
    root = _tree(tmp_path / "t")
    link = root / "link.txt"
    link.symlink_to(root / "a.txt")
    with pytest.raises(SnapshotVerifyError, match="symlink"):
        build_snapshot_inventory(root)
    link.unlink()
    dlink = root / "dlink"
    dlink.symlink_to(root / "sub", target_is_directory=True)
    with pytest.raises(SnapshotVerifyError, match="symlink"):
        build_snapshot_inventory(root)
    dlink.unlink()
    rlink = tmp_path / "rootlink"
    rlink.symlink_to(root, target_is_directory=True)
    with pytest.raises(SnapshotVerifyError, match="symlink"):
        build_snapshot_inventory(rlink)


# --------------------------------------------------------------------------- #
# Serialize / load
# --------------------------------------------------------------------------- #
def test_write_and_load_roundtrip(tmp_path: Path) -> None:
    inv = build_snapshot_inventory(_tree(tmp_path / "t"))
    out = write_snapshot_inventory(inv, tmp_path / "inv" / "snap.json")
    raw = out.read_bytes()
    assert raw.endswith(b"\n")
    assert b"\r" not in raw
    assert load_snapshot_inventory(out) == inv
    again = write_snapshot_inventory(inv.to_dict(), tmp_path / "again.json")
    assert again.read_bytes() == raw
    doc = json.loads(raw.decode("utf-8"))
    assert doc["format"] == sv.INVENTORY_FORMAT
    assert doc["file_count"] == 4


def _doc(tmp_path: Path) -> dict[str, Any]:
    return build_snapshot_inventory(_tree(tmp_path / "t")).to_dict()


def _write(path: Path, doc: Any) -> Path:
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(format="other"),
        lambda d: d.update(version=99),
        lambda d: d.update(files={}),
        lambda d: d["files"].__setitem__(0, "x"),
        lambda d: d["files"][0].update(path="/abs/a.txt"),
        lambda d: d["files"][0].update(path="../a.txt"),
        lambda d: d["files"][0].update(path="a\\b.txt"),
        lambda d: d["files"][0].update(path="./a.txt"),
        lambda d: d["files"][0].update(path=""),
        lambda d: d["files"][0].update(sha256="XYZ"),
        lambda d: d["files"][0].update(size_bytes=-1),
        lambda d: d["files"][0].update(size_bytes=True),
        lambda d: d["files"].append(dict(d["files"][0])),
        lambda d: d["files"].reverse(),
        lambda d: d.update(inventory_sha256="0" * 64),
        lambda d: d.update(file_count=99),
        lambda d: d.update(total_bytes=99),
    ],
)
def test_load_rejects_invalid_documents(tmp_path: Path, mutate: Any) -> None:
    doc = _doc(tmp_path)
    mutate(doc)
    with pytest.raises(SnapshotVerifyError):
        load_snapshot_inventory(_write(tmp_path / "bad.json", doc))


def test_load_rejects_non_json_and_missing(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_bytes(b"{not json")
    with pytest.raises(SnapshotVerifyError):
        load_snapshot_inventory(bad)
    _write(tmp_path / "list.json", [1, 2])
    with pytest.raises(SnapshotVerifyError):
        load_snapshot_inventory(tmp_path / "list.json")
    with pytest.raises(SnapshotVerifyError):
        load_snapshot_inventory(tmp_path / "missing.json")
    link = tmp_path / "link.json"
    link.symlink_to(bad)
    with pytest.raises(SnapshotVerifyError):
        load_snapshot_inventory(link)
    with pytest.raises(SnapshotVerifyError):
        write_snapshot_inventory(build_snapshot_inventory(tmp_path), link)


def test_minimal_document_without_declared_totals(tmp_path: Path) -> None:
    doc = _doc(tmp_path)
    for key in ("inventory_sha256", "file_count", "total_bytes", "format", "version"):
        doc.pop(key)
    inv = build_snapshot_inventory(tmp_path / "t")
    assert compare_snapshot_inventories(doc, inv).drifted is False


# --------------------------------------------------------------------------- #
# Compare
# --------------------------------------------------------------------------- #
def test_compare_identical(tmp_path: Path) -> None:
    inv = build_snapshot_inventory(_tree(tmp_path / "t"))
    rep = compare_snapshot_inventories(inv, inv)
    assert isinstance(rep, SnapshotDiffReport)
    assert not rep.drifted
    assert rep.added == () and rep.removed == () and rep.changed == ()
    assert rep.unchanged == inv.paths()
    assert rep.baseline_inventory_sha256 == rep.current_inventory_sha256


def test_compare_detects_all_drift_kinds(tmp_path: Path) -> None:
    base_root = _tree(tmp_path / "base")
    cur_root = tmp_path / "cur"
    shutil.copytree(base_root, cur_root)
    (cur_root / "b.txt").write_bytes(b"changed!")
    (cur_root / "a.txt").unlink()
    _mk(cur_root / "new" / "z.txt", b"zeta")
    base = build_snapshot_inventory(base_root)
    cur = build_snapshot_inventory(cur_root)
    rep = compare_snapshot_inventories(base, cur)
    assert rep.drifted
    assert rep.added == ("new/z.txt",)
    assert rep.removed == ("a.txt",)
    assert rep.unchanged == ("sub/c.bin", "sub/deep/d.txt")
    assert rep.changed == (
        {
            "path": "b.txt",
            "baseline_sha256": _sha(b"bravo"),
            "current_sha256": _sha(b"changed!"),
            "baseline_size_bytes": 5,
            "current_size_bytes": 8,
        },
    )
    d = rep.to_dict()
    assert d["drifted"] is True
    assert d["changed_count"] == 1
    assert d["unchanged_count"] == 2
    reverse = compare_snapshot_inventories(cur, base)
    assert reverse.added == ("a.txt",)
    assert reverse.removed == ("new/z.txt",)


def test_compare_accepts_dicts_and_files(tmp_path: Path) -> None:
    base = build_snapshot_inventory(_tree(tmp_path / "base"))
    cur_root = tmp_path / "cur"
    shutil.copytree(tmp_path / "base", cur_root)
    _mk(cur_root / "extra.txt", b"e")
    cur = build_snapshot_inventory(cur_root)
    base_file = write_snapshot_inventory(base, tmp_path / "base.json")
    cur_file = write_snapshot_inventory(cur, tmp_path / "cur.json")
    expected = compare_snapshot_inventories(base, cur)
    assert expected.added == ("extra.txt",)
    assert compare_snapshot_inventories(base_file, str(cur_file)) == expected
    assert compare_snapshot_inventories(base.to_dict(), cur_file) == expected


def test_compare_rejects_bad_inputs(tmp_path: Path) -> None:
    inv = build_snapshot_inventory(_tree(tmp_path / "t"))
    with pytest.raises(SnapshotVerifyError):
        compare_snapshot_inventories(inv, 42)
    with pytest.raises(SnapshotVerifyError):
        compare_snapshot_inventories(["a"], inv)


def test_cli_free_module_import_subprocess() -> None:
    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.ops.snapshot_verify as m; print(len(m.__all__))"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "6"


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_source_guardrails() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/ops/snapshot_verify.py", "tests/test_snapshot_verify.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        low = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in low
        assert ("I" "GS") not in text
        for marker in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert marker not in low
        assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text
    mod = (root / "animepipe/ops/snapshot_verify.py").read_text(encoding="utf-8")
    for net in ("urllib", "http", "requests", "httpx", "socket", "aiohttp", "ssl", "subprocess"):
        assert ("import " + net) not in mod and ("from " + net) not in mod
    assert "allow_paid" not in mod or "allow_paid=True" not in mod
