"""Offline tests for ops/release_packager.py (Wave 5 Slice 18).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

from typing import Any, cast

import pytest

import animepipe.ops.release_packager as rp
from animepipe.ops.release_packager import (
    PackageResult,
    ReleaseManifest,
    build_release_package,
    safe_release_id,
    verify_release_package,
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


def _artifacts(tmp_path: Path) -> dict[str, Path]:
    src = tmp_path / "src"
    return {
        "video/master.mp4": _mk(src / "master.mp4", b"master-bytes"),
        "audio/mix.wav": _mk(src / "mix.wav", b"mix"),
        "notes.txt": _mk(src / "notes.txt", "caf\u00e9 notes\n".encode("utf-8")),
    }


def _pkg(tmp_path: Path, **kw: object) -> tuple[PackageResult, Path]:
    out = tmp_path / "out"
    res = build_release_package("rel-1", _artifacts(tmp_path), out, **kw)
    return res, out


def test_exports() -> None:
    assert rp.__all__ == [
        "PackageResult",
        "ReleaseManifest",
        "build_release_package",
        "safe_release_id",
        "verify_release_package",
    ]
    for name in rp.__all__:
        assert hasattr(rp, name)


# --------------------------------------------------------------------------- #
# safe_release_id
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("rel-1", "rel-1"),
        ("v1.2.0", "v1.2.0"),
        ("../../etc", "etc"),
        ("..", "release"),
        (".", "release"),
        ("...", "release"),
        ("", "release"),
        (None, "release"),
        ("/abs/path", "abs_path"),
        ("a/b\\c", "a_b_c"),
        ("  spaced id  ", "spaced_id"),
        ("C:\\evil", "C__evil"),
        ("..%2f..", "2f"),
        ("ep\u00e9", "ep"),
        (7, "7"),
    ],
)
def test_safe_release_id(raw: object, expected: str) -> None:
    got = safe_release_id(raw)
    assert got == expected
    assert "/" not in got and "\\" not in got and got not in (".", "..")
    assert Path(got).name == got


def test_safe_release_id_length_cap() -> None:
    got = safe_release_id("x" * 500)
    assert len(got) <= rp.MAX_RELEASE_ID_LENGTH


def test_traversal_id_stays_inside_out_dir(tmp_path: Path) -> None:
    out = tmp_path / "nested" / "out"
    res = build_release_package("../../../escape", _artifacts(tmp_path), out)
    pkg = out / res.safe_release_id
    assert pkg.is_dir()
    assert pkg.resolve().parent == out.resolve()
    assert not (tmp_path / "escape").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["nested", "src"]


# --------------------------------------------------------------------------- #
# Build layout and contents
# --------------------------------------------------------------------------- #
def test_build_layout_manifest_and_sums(tmp_path: Path) -> None:
    arts = _artifacts(tmp_path)
    out = tmp_path / "out"
    res = build_release_package("rel-1", arts, out)
    assert isinstance(res, PackageResult)
    assert res.package_dir == "rel-1"
    assert res.manifest_path == "rel-1/release_manifest.json"
    assert res.sha256sums_path == "rel-1/SHA256SUMS"
    assert res.archive_path is None and res.archive_sha256 is None
    assert res.files == ("audio/mix.wav", "notes.txt", "video/master.mp4")
    assert res.file_count == 3
    assert res.total_bytes == sum(p.stat().st_size for p in arts.values())

    pkg = out / "rel-1"
    assert (pkg / "video/master.mp4").read_bytes() == b"master-bytes"
    manifest_text = (pkg / "release_manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert manifest_text == json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert manifest["release_id"] == "rel-1"
    assert manifest["safe_release_id"] == "rel-1"
    assert manifest["file_count"] == 3
    assert [f["path"] for f in manifest["files"]] == list(res.files)
    assert manifest["files"][2]["sha256"] == _sha(b"master-bytes")
    model = ReleaseManifest("rel-1", "rel-1", tuple(manifest["files"]), res.total_bytes)
    assert model.to_dict() == manifest
    assert model.file_count == 3

    sums = (pkg / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    paths = [line.split("  ", 1)[1] for line in sums]
    assert paths == sorted(paths)
    assert paths == ["audio/mix.wav", "notes.txt", "release_manifest.json", "video/master.mp4"]
    for line in sums:
        digest, rel = line.split("  ", 1)
        assert digest == _sha((pkg / rel).read_bytes())
    assert not (out / "rel-1.tar.gz").exists()
    assert sorted(p.name for p in out.iterdir()) == ["rel-1"]
    assert res.to_dict()["files"] == list(res.files)


def test_verify_passes_on_fresh_package(tmp_path: Path) -> None:
    _, out = _pkg(tmp_path)
    report = verify_release_package(out / "rel-1")
    assert report == {
        "passed": True,
        "release_id": "rel-1",
        "safe_release_id": "rel-1",
        "checked_files": 3,
        "errors": [],
    }


def test_empty_artifacts_package_verifies(tmp_path: Path) -> None:
    out = tmp_path / "out"
    res = build_release_package("empty", [], out, archive=True)
    assert res.files == ()
    assert verify_release_package(out / "empty")["passed"] is True


def test_rebuild_is_byte_identical_and_drops_stale_files(tmp_path: Path) -> None:
    arts = _artifacts(tmp_path)
    out = tmp_path / "out"
    build_release_package("rel-1", arts, out)
    pkg = out / "rel-1"
    before = {p.relative_to(pkg).as_posix(): p.read_bytes() for p in pkg.rglob("*") if p.is_file()}
    _mk(pkg / "stale.tmp", b"stale")
    os.utime(arts["notes.txt"], (1_000_000, 1_000_000))
    build_release_package("rel-1", arts, out)
    after = {p.relative_to(pkg).as_posix(): p.read_bytes() for p in pkg.rglob("*") if p.is_file()}
    assert before == after
    assert sorted(p.name for p in out.iterdir()) == ["rel-1"]


# --------------------------------------------------------------------------- #
# Archive
# --------------------------------------------------------------------------- #
def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_archive_is_bit_identical_across_builds_and_locations(tmp_path: Path) -> None:
    arts = _artifacts(tmp_path)
    a = tmp_path / "a"
    b = tmp_path / "b"
    ra = build_release_package("rel-1", arts, a, archive=True)
    for p in arts.values():
        os.utime(p, (5_000_000, 5_000_000))
    rb = build_release_package("rel-1", dict(reversed(list(arts.items()))), b, archive=True)
    assert ra.archive_path == "rel-1.tar.gz"
    data_a = (a / "rel-1.tar.gz").read_bytes()
    data_b = (b / "rel-1.tar.gz").read_bytes()
    assert data_a == data_b
    assert ra.archive_sha256 == rb.archive_sha256 == _sha(data_a)
    build_release_package("rel-1", arts, a, archive=True)
    assert (a / "rel-1.tar.gz").read_bytes() == data_a
    assert _tree_bytes(a / "rel-1") == _tree_bytes(b / "rel-1")


def test_archive_members_and_fixed_metadata(tmp_path: Path) -> None:
    arts = _artifacts(tmp_path)
    out = tmp_path / "out"
    build_release_package("rel-1", arts, out, archive=True)
    data = (out / "rel-1.tar.gz").read_bytes()
    assert data[:2] == b"\x1f\x8b"
    assert data[3] & 0x08 == 0, "gzip header must not store a file name"
    assert int.from_bytes(data[4:8], "little") == 0, "gzip mtime must be 0"
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(data)), mode="r:") as tar:
        members = tar.getmembers()
        names = [m.name for m in members]
        assert names == sorted(names)
        assert names == [
            "rel-1/SHA256SUMS",
            "rel-1/audio/mix.wav",
            "rel-1/notes.txt",
            "rel-1/release_manifest.json",
            "rel-1/video/master.mp4",
        ]
        for m in members:
            assert m.isfile()
            assert m.mtime == 0
            assert m.uid == 0 and m.gid == 0
            assert m.uname == "" and m.gname == ""
            assert m.mode == 0o644
            fh = tar.extractfile(m)
            assert fh is not None
            assert fh.read() == (out / m.name).read_bytes()


def test_archive_false_leaves_no_archive(tmp_path: Path) -> None:
    out = tmp_path / "out"
    build_release_package("rel-1", _artifacts(tmp_path), out, archive=True)
    res = build_release_package("rel-1", _artifacts(tmp_path), out, archive=False)
    assert res.archive_path is None


def test_archive_flag_must_be_bool(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        build_release_package("rel-1", [], tmp_path / "out", cast(Any, "yes"))


# --------------------------------------------------------------------------- #
# Artifact forms and portability
# --------------------------------------------------------------------------- #
def test_sequence_of_paths_and_pairs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src"
    _mk(src / "rel" / "a.txt", b"a")
    absf = _mk(src / "b.bin", b"b")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out"
    res = build_release_package("seq", ["src/rel/a.txt", absf, ("renamed/c.txt", absf)], out)
    assert res.files == ("b.bin", "renamed/c.txt", "src/rel/a.txt")
    assert verify_release_package(out / "seq")["passed"] is True


def test_directory_artifact_expands_recursively(tmp_path: Path) -> None:
    d = tmp_path / "folder"
    _mk(d / "x.txt", b"x")
    _mk(d / "sub" / "y.txt", b"y")
    out = tmp_path / "out"
    res = build_release_package("dir", {"bundle": d}, out)
    assert res.files == ("bundle/sub/y.txt", "bundle/x.txt")
    res2 = build_release_package("dir2", [d], out)
    assert res2.files == ("folder/sub/y.txt", "folder/x.txt")
    assert verify_release_package(out / "dir2")["passed"] is True


@pytest.mark.parametrize("dest", ["../escape.txt", "/abs.txt", "a/../../b.txt", "C:/x.txt", "a\\b.txt", "", "SHA256SUMS", "release_manifest.json"])
def test_unsafe_destinations_rejected(tmp_path: Path, dest: str) -> None:
    f = _mk(tmp_path / "src" / "f.txt", b"f")
    out = tmp_path / "out"
    with pytest.raises(ValueError):
        build_release_package("rel", {dest: f}, out)
    assert not (tmp_path / "escape.txt").exists()
    assert not out.exists() or sorted(p.name for p in out.iterdir()) == []


def test_relative_source_with_dotdot_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mk(tmp_path / "f.txt", b"f")
    monkeypatch.chdir(tmp_path / "src" if (tmp_path / "src").exists() else tmp_path)
    (tmp_path / "src").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path / "src")
    with pytest.raises(ValueError):
        build_release_package("rel", ["../f.txt"], tmp_path / "out")


def test_missing_and_symlink_artifacts_rejected(tmp_path: Path) -> None:
    f = _mk(tmp_path / "src" / "f.txt", b"f")
    link = tmp_path / "src" / "link.txt"
    link.symlink_to(f)
    with pytest.raises(ValueError):
        build_release_package("rel", [tmp_path / "src" / "missing.txt"], tmp_path / "out")
    with pytest.raises(ValueError):
        build_release_package("rel", [link], tmp_path / "out")
    d = tmp_path / "d"
    _mk(d / "a.txt", b"a")
    (d / "l.txt").symlink_to(f)
    with pytest.raises(ValueError):
        build_release_package("rel", [d], tmp_path / "out")


def test_duplicate_destination_rejected(tmp_path: Path) -> None:
    a = _mk(tmp_path / "src" / "a.txt", b"a")
    b = _mk(tmp_path / "src" / "b.txt", b"b")
    with pytest.raises(ValueError):
        build_release_package("rel", [("same.txt", a), ("same.txt", b)], tmp_path / "out")
    res = build_release_package("rel", [("same.txt", a), ("same.txt", a)], tmp_path / "out")
    assert res.files == ("same.txt",)


def test_symlinked_package_target_rejected(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (out / "rel").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError):
        build_release_package("rel", [], out)
    assert list(elsewhere.iterdir()) == []


# --------------------------------------------------------------------------- #
# Verification failures
# --------------------------------------------------------------------------- #
def _built(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    build_release_package("rel-1", _artifacts(tmp_path), out)
    return out / "rel-1"


def test_verify_detects_modified_file(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    (pkg / "notes.txt").write_bytes(b"tampered!!")
    report = verify_release_package(pkg)
    assert report["passed"] is False
    assert any("sha256 mismatch: notes.txt" in e for e in report["errors"])


def test_verify_detects_missing_file(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    (pkg / "audio/mix.wav").unlink()
    report = verify_release_package(pkg)
    assert report["passed"] is False
    assert "missing file: audio/mix.wav" in report["errors"]


def test_verify_detects_extra_file(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    _mk(pkg / "extra.bin", b"x")
    report = verify_release_package(pkg)
    assert report["passed"] is False
    assert "unexpected file in package: extra.bin" in report["errors"]


def test_verify_detects_unsorted_sums(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    lines = (pkg / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    (pkg / "SHA256SUMS").write_text("\n".join(reversed(lines)) + "\n", encoding="utf-8")
    report = verify_release_package(pkg)
    assert report["passed"] is False
    assert "SHA256SUMS is not sorted by path" in report["errors"]


def test_verify_detects_traversal_in_manifest(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    mp = pkg / "release_manifest.json"
    doc = json.loads(mp.read_text(encoding="utf-8"))
    doc["files"][0]["path"] = "../../outside.txt"
    mp.write_text(json.dumps(doc), encoding="utf-8")
    report = verify_release_package(pkg)
    assert report["passed"] is False
    assert any("'..'" in e for e in report["errors"])


def test_verify_detects_absolute_path_in_sums(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    sp = pkg / "SHA256SUMS"
    text = sp.read_text(encoding="utf-8")
    sp.write_text(text.replace("  notes.txt", "  /notes.txt"), encoding="utf-8")
    report = verify_release_package(pkg)
    assert report["passed"] is False
    assert any("relative path" in e for e in report["errors"])


def test_verify_detects_missing_metadata_and_bad_dir(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    (pkg / "release_manifest.json").unlink()
    report = verify_release_package(pkg)
    assert report["passed"] is False
    assert "missing release_manifest.json" in report["errors"]
    assert verify_release_package(tmp_path / "nope")["passed"] is False
    pkg2 = _built(tmp_path / "second")
    (pkg2 / "SHA256SUMS").unlink()
    assert "missing SHA256SUMS" in verify_release_package(pkg2)["errors"]


def test_verify_detects_symlink_and_bad_json(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    (pkg / "link").symlink_to(pkg / "notes.txt")
    assert any("symlink" in e for e in verify_release_package(pkg)["errors"])
    (pkg / "link").unlink()
    (pkg / "release_manifest.json").write_text("{not json", encoding="utf-8")
    report = verify_release_package(pkg)
    assert report["passed"] is False
    assert "release_manifest.json is not valid UTF-8 JSON" in report["errors"]


def test_verify_detects_unsafe_safe_id_and_counts(tmp_path: Path) -> None:
    pkg = _built(tmp_path)
    mp = pkg / "release_manifest.json"
    doc = json.loads(mp.read_text(encoding="utf-8"))
    doc["safe_release_id"] = "../x"
    doc["file_count"] = 99
    mp.write_text(json.dumps(doc), encoding="utf-8")
    errs = verify_release_package(pkg)["errors"]
    assert "release_manifest.json safe_release_id is not filesystem-safe" in errs
    assert "release_manifest.json file_count does not match files" in errs


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_source_guardrails() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/ops/release_packager.py", "tests/test_release_packager.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        low = text.lower()
        retired = ("anim" + "pipe", "shot" + "manifest", "sheet" + "manifest")
        for term in retired:
            if term == "anim" + "pipe":
                assert term not in low.replace("anime" + "pipe", "")
            else:
                assert term not in low
        assert ("I" "GS") not in text
        for marker in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert marker not in low
    mod = (root / "animepipe/ops/release_packager.py").read_text(encoding="utf-8")
    assert WORKSPACE_TOKEN not in mod and HOME_TOKEN not in mod
    for net in ("urllib", "http.client", "requests", "httpx", "socket", "aiohttp"):
        assert ("import " + net) not in mod and ("from " + net) not in mod


def test_release_package_normalizes_dot_slash_provenance_paths(tmp_path: Path) -> None:
    import hashlib

    src = tmp_path / "src"
    src.mkdir()
    clip = _mk(src / "shot.txt", b"shot-payload")
    sha = hashlib.sha256(b"shot-payload").hexdigest()
    prov = src / "provenance.json"
    prov.write_text(
        json.dumps({
            "schema": "animepipe.provenance_ledger",
            "version": "1.0",
            "entries": [
                {
                    "path": "./shot.txt",
                    "sha256": sha,
                    "size_bytes": len(b"shot-payload"),
                    "origin": "local synthetic",
                    "clearance": "cleared",
                }
            ],
        }),
        encoding="utf-8",
    )
    out_root = tmp_path / "pkg_root"
    res = build_release_package(
        "rel_dotslash",
        {"clips/shot.txt": clip, "provenance.json": prov},
        out_root,
    )
    pkg = out_root / res.package_dir
    rewritten = json.loads((pkg / "provenance.json").read_text(encoding="utf-8"))
    assert rewritten["entries"][0]["path"] == "clips/shot.txt"
    assert verify_release_package(pkg)["passed"] is True
