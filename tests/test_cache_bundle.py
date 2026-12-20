"""Offline tests for cache integrity verification and cache bundle export/import."""

from __future__ import annotations

import gzip
import io
import json
import shutil
import tarfile
from pathlib import Path

import pytest

from animepipe.cache.bundle import (
    MANIFEST_NAME,
    PARENT_PREFIX,
    CacheBundleError,
    CacheVerifyReport,
    export_cache_bundle,
    import_cache_bundle,
    verify_cache_integrity,
)
from animepipe.cache.dag_cache import build_receipt, hash_bytes, write_receipt

TS = "2026-12-20T00:00:00Z"


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _receipt(runs: Path, shot: str, stage: str, outputs: list[Path], absolute: bool = False) -> Path:
    receipt = build_receipt(
        shot,
        stage,
        hash_bytes(f"{shot}/{stage}".encode()),
        outputs,
        stochastic=False,
        passed=True,
        timestamp_utc=TS,
        base_dir=runs,
    )
    receipt["output_paths"] = [
        p.resolve().as_posix() if absolute else p.resolve().relative_to(runs.resolve()).as_posix() for p in outputs
    ]
    rp = runs / "receipts" / shot / f"{stage}.receipt.json"
    write_receipt(rp, receipt)
    return rp


def _make_runs(root: Path) -> Path:
    """Synthetic runs dir: two shots with run-stage receipts relative to the runs dir."""
    runs = root / "runs"
    a1 = _write(runs / "shot_a" / "puppet_2d" / "shot_a_puppet.mp4", b"puppet-a-bytes")
    a2 = _write(runs / "shot_a" / "post" / "shot_a_post.mp4", b"post-a-bytes")
    b1 = _write(runs / "shot_b" / "post" / "shot_b_post.mp4", b"post-b-bytes")
    _receipt(runs, "shot_a", "puppet_2d", [a1])
    _receipt(runs, "shot_a", "post", [a2])
    _receipt(runs, "shot_b", "post", [b1])
    return runs


def _make_dailies(root: Path) -> Path:
    d = root / "dailies"
    reel = _write(d / "dailies_reel.mp4", b"reel-bytes")
    seq = _write(d / "sequence.json", b'{"sequence": []}\n')
    receipt = build_receipt(
        "dailies_reel", "dailies", hash_bytes(b"dailies"), [reel, seq], False, True, timestamp_utc=TS
    )
    write_receipt(d / "dailies.receipt.json", receipt)
    return d


def _members(bundle: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(bundle, "r:gz") as tar:
        for m in tar:
            fh = tar.extractfile(m)
            out[m.name] = fh.read() if fh else b""
    return out


def _rewrite_bundle(bundle: Path, files: dict[str, bytes], order: list[str] | None = None) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in order or list(files):
            data = files[name]
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    with bundle.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
        gz.write(buf.getvalue())


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #


def test_verify_passes_on_intact_runs_cache(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path)
    report = verify_cache_integrity(runs)
    assert isinstance(report, CacheVerifyReport)
    assert report.checked_entries == 3
    assert report.valid_entries == 3
    assert report.corrupt_entries == []
    assert report.missing_blobs == []
    assert report.passed is True


def test_verify_accepts_receipts_store_as_cache_dir(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path)
    report = verify_cache_integrity(runs / "receipts")
    assert report.passed and report.checked_entries == 3


def test_verify_report_to_dict_is_json_serializable(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path)
    data = verify_cache_integrity(runs).to_dict()
    assert set(data) == {"checked_entries", "valid_entries", "corrupt_entries", "missing_blobs", "passed"}
    assert json.loads(json.dumps(data)) == data


def test_verify_detects_corrupt_output_blob(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path)
    (runs / "shot_a" / "post" / "shot_a_post.mp4").write_bytes(b"tampered")
    report = verify_cache_integrity(runs)
    assert report.passed is False
    assert report.checked_entries == 3
    assert report.valid_entries == 2
    assert len(report.corrupt_entries) == 1
    assert report.corrupt_entries[0]["path"] == "shot_a/post/shot_a_post.mp4"
    assert "sha256 mismatch" in report.corrupt_entries[0]["reason"]
    assert report.missing_blobs == []


def test_verify_detects_missing_output_blob(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path)
    (runs / "shot_b" / "post" / "shot_b_post.mp4").unlink()
    report = verify_cache_integrity(runs)
    assert report.passed is False
    assert report.valid_entries == 2
    assert report.corrupt_entries == []
    assert [m["path"] for m in report.missing_blobs] == ["shot_b/post/shot_b_post.mp4"]


@pytest.mark.parametrize(
    "payload",
    [b"{not json", b"[]", json.dumps({"shot_id": "shot_a"}).encode(), b"\xff\xfe"],
)
def test_verify_detects_corrupt_receipt_metadata(tmp_path: Path, payload: bytes) -> None:
    runs = _make_runs(tmp_path)
    (runs / "receipts" / "shot_a" / "post.receipt.json").write_bytes(payload)
    report = verify_cache_integrity(runs)
    assert report.passed is False
    assert report.valid_entries == 2
    assert len(report.corrupt_entries) == 1
    assert report.corrupt_entries[0]["path"] == "receipts/shot_a/post.receipt.json"
    assert report.corrupt_entries[0]["reason"].startswith("invalid receipt")


def test_verify_missing_cache_dir_fails(tmp_path: Path) -> None:
    report = verify_cache_integrity(tmp_path / "nope")
    assert report.passed is False
    assert report.checked_entries == 0


def test_verify_empty_cache_dir_passes_with_zero_entries(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    report = verify_cache_integrity(empty)
    assert report.passed is True and report.checked_entries == 0


def test_verify_dailies_receipt_with_absolute_outputs(tmp_path: Path) -> None:
    d = _make_dailies(tmp_path)
    assert verify_cache_integrity(d).passed
    (d / "dailies_reel.mp4").write_bytes(b"changed")
    report = verify_cache_integrity(d)
    assert not report.passed and len(report.corrupt_entries) == 1


def test_verify_dailies_after_move_relocates_absolute_outputs(tmp_path: Path) -> None:
    d = _make_dailies(tmp_path / "orig")
    moved = tmp_path / "moved" / "dailies"
    shutil.copytree(d, moved)
    report = verify_cache_integrity(moved)
    assert report.passed and report.valid_entries == 1


def test_verify_receipt_path_for_layout_resolves_beside_receipt(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    out = _write(cache / "shot_c" / "out.bin", b"c-bytes")
    receipt = build_receipt("shot_c", "post", hash_bytes(b"c"), ["out.bin"], False, True, timestamp_utc=TS,
                            base_dir=cache / "shot_c")
    write_receipt(cache / "shot_c" / "post.receipt.json", receipt)
    assert out.is_file()
    report = verify_cache_integrity(cache)
    assert report.passed and report.checked_entries == 1


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #


def test_export_is_deterministic_and_byte_identical(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "one")
    b1 = tmp_path / "b1.tar.gz"
    b2 = tmp_path / "b2.tar.gz"
    r1 = export_cache_bundle(runs, b1)
    r2 = export_cache_bundle(runs, b2)
    assert b1.read_bytes() == b2.read_bytes()
    assert r1["bundle_sha256"] == r2["bundle_sha256"] == hash_bytes(b1.read_bytes())

    copy = tmp_path / "elsewhere" / "runs"
    shutil.copytree(runs, copy)
    for p in copy.rglob("*"):
        if p.is_file():
            import os

            os.utime(p, (1_000_000, 1_000_000))
    b3 = tmp_path / "b3.tar.gz"
    export_cache_bundle(copy, b3)
    assert b3.read_bytes() == b1.read_bytes()


def test_export_members_sorted_fixed_metadata_and_manifest(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path)
    bundle = tmp_path / "cache.tar.gz"
    export_cache_bundle(runs, bundle)
    raw = bundle.read_bytes()
    assert raw[:2] == b"\x1f\x8b"
    assert int.from_bytes(raw[4:8], "little") == 0  # gzip header mtime
    with tarfile.open(bundle, "r:gz") as tar:
        infos = tar.getmembers()
    names = [m.name for m in infos]
    assert names == sorted(names)
    assert MANIFEST_NAME in names
    for m in infos:
        assert m.isfile()
        assert (m.mtime, m.uid, m.gid, m.uname, m.gname, m.mode) == (0, 0, 0, "", "", 0o644)
        assert not m.name.startswith("/") and ".." not in Path(m.name).parts
    manifest = json.loads(_members(bundle)[MANIFEST_NAME])
    assert [e["path"] for e in manifest["members"]] == sorted(n for n in names if n != MANIFEST_NAME)
    assert len(manifest["receipts"]) == 3


def test_export_contains_no_workspace_paths_and_rewrites_absolute_outputs(tmp_path: Path) -> None:
    d = _make_dailies(tmp_path)
    bundle = tmp_path / "d.tar.gz"
    export_cache_bundle(d, bundle)
    members = _members(bundle)
    assert sorted(members) == [MANIFEST_NAME, "dailies.receipt.json", "dailies_reel.mp4", "sequence.json"]
    for name, data in members.items():
        assert "/workspace/" not in name
        assert b"/workspace/" not in data
    receipt = json.loads(members["dailies.receipt.json"])
    assert receipt["output_paths"] == ["dailies_reel.mp4", "sequence.json"]


def test_export_receipts_store_places_outputs_under_parent_prefix(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path)
    bundle = tmp_path / "r.tar.gz"
    export_cache_bundle(runs / "receipts", bundle)
    names = sorted(_members(bundle))
    assert f"{PARENT_PREFIX}/shot_a/post/shot_a_post.mp4" in names
    assert "shot_a/post.receipt.json" in names
    assert all(".." not in n.split("/") for n in names)


def test_export_refuses_corrupt_or_missing_cache(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path)
    (runs / "shot_a" / "post" / "shot_a_post.mp4").write_bytes(b"tampered")
    with pytest.raises(CacheBundleError, match="integrity"):
        export_cache_bundle(runs, tmp_path / "bad.tar.gz")
    assert not (tmp_path / "bad.tar.gz").exists()
    with pytest.raises(CacheBundleError):
        export_cache_bundle(tmp_path / "missing", tmp_path / "x.tar.gz")


# --------------------------------------------------------------------------- #
# Import / round trip
# --------------------------------------------------------------------------- #


def test_round_trip_runs_cache(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    target = tmp_path / "dst" / "runs"
    result = import_cache_bundle(bundle, target)
    assert result["verified"] is True
    assert result["receipt_count"] == 3
    assert result["imported_files"] == 6
    assert _tree(target) == _tree(runs)
    assert verify_cache_integrity(target).passed


def test_round_trip_receipts_store_restores_parent_outputs(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs / "receipts", bundle)
    target = tmp_path / "dst" / "runs" / "receipts"
    result = import_cache_bundle(bundle, target)
    assert result["verified"] is True
    assert _tree(target.parent) == _tree(runs)
    assert not (target / PARENT_PREFIX).exists()


def test_round_trip_dailies_with_absolute_outputs(tmp_path: Path) -> None:
    d = _make_dailies(tmp_path / "src")
    bundle = tmp_path / "d.tar.gz"
    export_cache_bundle(d, bundle)
    target = tmp_path / "dst" / "dailies"
    import_cache_bundle(bundle, target)
    report = verify_cache_integrity(target)
    assert report.passed and report.valid_entries == 1
    assert (target / "dailies_reel.mp4").read_bytes() == b"reel-bytes"


def test_import_is_idempotent_and_merges_with_existing_entries(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    target = tmp_path / "dst" / "runs"
    import_cache_bundle(bundle, target)
    again = import_cache_bundle(bundle, target)
    assert again["imported_files"] == 0 and again["unchanged_files"] == 6

    other = tmp_path / "other"
    extra = _write(other / "shot_z" / "post" / "shot_z_post.mp4", b"z-bytes")
    _receipt(other, "shot_z", "post", [extra])
    zb = tmp_path / "z.tar.gz"
    export_cache_bundle(other, zb)
    merged = import_cache_bundle(zb, target)
    assert merged["imported_files"] == 2
    report = verify_cache_integrity(target)
    assert report.passed and report.checked_entries == 4


def test_import_conflict_with_different_existing_content_writes_nothing(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    target = tmp_path / "dst" / "runs"
    clash = _write(target / "shot_b" / "post" / "shot_b_post.mp4", b"different")
    before = _tree(target)
    with pytest.raises(CacheBundleError, match="conflict"):
        import_cache_bundle(bundle, target)
    assert clash.read_bytes() == b"different"
    assert _tree(target) == before


@pytest.mark.parametrize("evil", ["../escape.txt", "a/../../escape.txt", "..", "sub/.."])
def test_import_rejects_path_traversal(tmp_path: Path, evil: str) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    files = _members(bundle)
    files[evil] = b"evil"
    _rewrite_bundle(bundle, files)
    target = tmp_path / "dst" / "runs"
    with pytest.raises(CacheBundleError, match="traversal"):
        import_cache_bundle(bundle, target)
    assert not (tmp_path / "escape.txt").exists()
    assert not (tmp_path / "dst" / "escape.txt").exists()
    assert not target.exists()


@pytest.mark.parametrize("evil", ["/tmp/abs_escape.txt", "/abs.txt"])
def test_import_rejects_absolute_member_paths(tmp_path: Path, evil: str) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    files = _members(bundle)
    files[evil] = b"evil"
    _rewrite_bundle(bundle, files)
    target = tmp_path / "dst" / "runs"
    with pytest.raises(CacheBundleError, match="absolute"):
        import_cache_bundle(bundle, target)
    assert not Path("/tmp/abs_escape.txt").exists()
    assert not target.exists()


def test_import_rejects_symlink_members(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    files = _members(bundle)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/hostname"
        tar.addfile(link)
    bundle.write_bytes(gzip.compress(buf.getvalue(), mtime=0))
    with pytest.raises(CacheBundleError, match="non-regular"):
        import_cache_bundle(bundle, tmp_path / "dst" / "runs")


def test_import_detects_tampered_member(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    files = _members(bundle)
    files["shot_a/post/shot_a_post.mp4"] = b"tampered-bytes"
    _rewrite_bundle(bundle, files)
    target = tmp_path / "dst" / "runs"
    with pytest.raises(CacheBundleError, match="sha256 mismatch"):
        import_cache_bundle(bundle, target)
    assert not target.exists()


def test_import_detects_tampered_receipt_output_hash(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    files = _members(bundle)
    name = "receipts/shot_a/post.receipt.json"
    receipt = json.loads(files[name])
    receipt["output_hashes"] = ["0" * 64]
    files[name] = json.dumps(receipt, indent=2, sort_keys=True).encode()
    manifest = json.loads(files[MANIFEST_NAME])
    for entry in manifest["members"]:
        if entry["path"] == name:
            entry["sha256"] = hash_bytes(files[name])
    files[MANIFEST_NAME] = json.dumps(manifest).encode()
    _rewrite_bundle(bundle, files)
    with pytest.raises(CacheBundleError, match="sha256 mismatch"):
        import_cache_bundle(bundle, tmp_path / "dst" / "runs")


def test_import_rejects_missing_manifest_and_unlisted_members(tmp_path: Path) -> None:
    runs = _make_runs(tmp_path / "src")
    bundle = tmp_path / "c.tar.gz"
    export_cache_bundle(runs, bundle)
    files = _members(bundle)
    no_manifest = {k: v for k, v in files.items() if k != MANIFEST_NAME}
    _rewrite_bundle(bundle, no_manifest)
    with pytest.raises(CacheBundleError, match="no bundle_manifest"):
        import_cache_bundle(bundle, tmp_path / "d1" / "runs")
    files["extra.bin"] = b"extra"
    _rewrite_bundle(bundle, files)
    with pytest.raises(CacheBundleError, match="do not match manifest"):
        import_cache_bundle(bundle, tmp_path / "d2" / "runs")


def test_import_rejects_non_archive(tmp_path: Path) -> None:
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not a tarball")
    with pytest.raises(CacheBundleError):
        import_cache_bundle(bad, tmp_path / "dst")
    with pytest.raises(CacheBundleError, match="not found"):
        import_cache_bundle(tmp_path / "absent.tar.gz", tmp_path / "dst")


def test_export_normalizes_workspace_paths_inside_json_outputs(tmp_path):
    cache = tmp_path / "cache"
    dailies = cache / "dailies"
    dailies.mkdir(parents=True)
    seq_file = dailies / "sequence.json"
    ws_path = "/workspace" "/fake-proj/runs/s01/post/s01_post.mp4"
    seq_file.write_text(
        json.dumps({"entries": [{"shot_id": "s01", "path": ws_path}]}, indent=2) + "\n",
        encoding="utf-8",
    )
    receipt = build_receipt(
        "dailies",
        "dailies",
        hash_bytes(b"seq-in"),
        [str(seq_file)],
        stochastic=False,
        passed=True,
        cost_usd=0.0,
    )
    write_receipt(dailies / "dailies.receipt.json", receipt)

    bundle = tmp_path / "portable.tar.gz"
    info = export_cache_bundle(cache, bundle)
    assert info["receipt_count"] == 1
    with tarfile.open(bundle, "r:gz") as tf:
        for member in tf.getmembers():
            if member.isfile():
                data = tf.extractfile(member).read()
                assert (b"/workspace" b"/") not in data, member.name

    dest = tmp_path / "imported"
    imp = import_cache_bundle(bundle, dest)
    assert imp["verified"] is True
    assert verify_cache_integrity(dest).passed is True
