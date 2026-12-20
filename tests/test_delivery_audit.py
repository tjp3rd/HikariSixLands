"""Tests for animepipe.qa.delivery_audit (release-folder readiness auditor)."""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from animepipe.qa import delivery_audit
from animepipe.qa.delivery_audit import (
    DeliveryAuditReport,
    DeliveryCheck,
    audit_delivery_package,
)
from tests.private_term_hashes import contains_private_term

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "animepipe" / "qa" / "delivery_audit.py"
FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None or shutil.which("ffprobe") is None, reason="ffmpeg/ffprobe missing")

SPEC = {"width": 64, "height": 48, "fps": 24, "video_codec": "h264", "pix_fmt": "yuv420p",
        "audio_codec": "aac", "sample_rate_hz": 48000, "channels": 1}


def _run(cmd: list[str]) -> None:
    subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=60)


def _make_clip(path: Path, size: str = "64x48", rate: int = 24) -> None:
    _run([
        str(FFMPEG), "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "1",
        "-shortest", str(path),
    ])


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_sums(pkg: Path, names: list[str]) -> None:
    lines = [f"{_sha(pkg / n)}  {n}" for n in names]
    (pkg / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _ledger(pkg: Path, entries: list[dict], **extra: object) -> None:
    data = {"entries": entries, **extra}
    (pkg / "provenance.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def pkg(tmp_path: Path) -> Path:
    if FFMPEG is None:
        pytest.skip("ffmpeg missing")
    folder = tmp_path / "release"
    (folder / "sub").mkdir(parents=True)
    _make_clip(folder / "master.mp4")
    (folder / "notes.txt").write_text("delivery notes\n", encoding="utf-8")
    (folder / "sub" / "still.txt").write_text("still\n", encoding="utf-8")
    _write_sums(folder, ["master.mp4", "notes.txt", "sub/still.txt"])
    return folder


def _failures(report: DeliveryAuditReport, name: str) -> list[DeliveryCheck]:
    return [c for c in report.failures if c.name == name]


def test_exports() -> None:
    assert delivery_audit.__all__ == ["DeliveryCheck", "DeliveryAuditReport", "audit_delivery_package"]


@needs_ffmpeg
def test_clean_package_passes(pkg: Path) -> None:
    report = audit_delivery_package(pkg, SPEC)
    assert report.passed, [c.to_dict() for c in report.failures]
    assert report.package == "release"
    assert report.media_files == ["master.mp4"]
    assert report.stray_files == []
    assert any(c.name == "provenance" and c.status == "skip" for c in report.checks)
    json.dumps(report.to_dict())


@needs_ffmpeg
def test_accepts_str_path(pkg: Path) -> None:
    assert audit_delivery_package(str(pkg)).passed


def test_missing_package_fails(tmp_path: Path) -> None:
    report = audit_delivery_package(tmp_path / "nope")
    assert not report.passed
    assert _failures(report, "package_dir")


def test_bad_package_type() -> None:
    with pytest.raises(TypeError):
        audit_delivery_package(123)


@needs_ffmpeg
@pytest.mark.parametrize("stray", ["__pycache__", ".pytest_cache", ".DS_Store", "clip.tmp"])
def test_stray_files_flagged(pkg: Path, stray: str) -> None:
    target = pkg / "sub" / stray
    if stray in ("__pycache__", ".pytest_cache"):
        target.mkdir()
        (target / "x.pyc").write_bytes(b"x")
    else:
        target.write_bytes(b"x")
    report = audit_delivery_package(pkg)
    assert not report.passed
    assert f"sub/{stray}" in report.stray_files
    assert _failures(report, "stray_files")


@needs_ffmpeg
def test_checksum_mismatch(pkg: Path) -> None:
    (pkg / "notes.txt").write_text("changed\n", encoding="utf-8")
    report = audit_delivery_package(pkg)
    assert not report.passed
    fails = _failures(report, "checksums")
    assert any(c.path == "notes.txt" and "mismatch" in c.detail for c in fails)


@needs_ffmpeg
def test_unlisted_file_flagged(pkg: Path) -> None:
    (pkg / "extra.txt").write_text("extra\n", encoding="utf-8")
    report = audit_delivery_package(pkg)
    assert any(c.path == "extra.txt" for c in _failures(report, "checksums"))
    ok = audit_delivery_package(pkg, {"checksum_ignore": ["extra.*"]})
    assert ok.passed, [c.to_dict() for c in ok.failures]


@needs_ffmpeg
def test_missing_listed_file(pkg: Path) -> None:
    (pkg / "notes.txt").unlink()
    report = audit_delivery_package(pkg)
    assert any(c.path == "notes.txt" and "missing" in c.detail for c in _failures(report, "checksums"))


@needs_ffmpeg
def test_unsafe_checksum_path(pkg: Path) -> None:
    with (pkg / "SHA256SUMS").open("a", encoding="utf-8") as handle:
        handle.write("0" * 64 + "  ../outside.txt\n")
        handle.write("not-a-hash  notes.txt\n")
    fails = _failures(audit_delivery_package(pkg), "checksums")
    assert any("unsafe" in c.detail for c in fails)
    assert any("malformed" in c.detail for c in fails)


@needs_ffmpeg
def test_missing_checksums(pkg: Path) -> None:
    (pkg / "SHA256SUMS").unlink()
    assert not audit_delivery_package(pkg).passed
    report = audit_delivery_package(pkg, {"require_checksums": False})
    assert report.passed, [c.to_dict() for c in report.failures]
    assert any(c.name == "checksums" and c.status == "skip" for c in report.checks)


@needs_ffmpeg
def test_spec_mismatch(pkg: Path) -> None:
    report = audit_delivery_package(pkg, {"width": 128, "audio_codec": "pcm_s16le"})
    assert not report.passed
    fails = _failures(report, "media_spec")
    assert fails and "width 64 != 128" in fails[0].detail
    assert "audio codec aac != pcm_s16le" in fails[0].detail


@needs_ffmpeg
def test_duration_bounds(pkg: Path) -> None:
    assert audit_delivery_package(pkg, {"min_duration_s": 0.5, "max_duration_s": 2}).passed
    assert _failures(audit_delivery_package(pkg, {"max_duration_s": 0.5}), "media_spec")


@needs_ffmpeg
def test_unreadable_media(pkg: Path) -> None:
    (pkg / "broken.mp4").write_bytes(b"not a video")
    _write_sums(pkg, ["master.mp4", "notes.txt", "sub/still.txt", "broken.mp4"])
    report = audit_delivery_package(pkg)
    assert any(c.path == "broken.mp4" for c in _failures(report, "media_spec"))


@needs_ffmpeg
def test_no_media(tmp_path: Path) -> None:
    folder = tmp_path / "empty"
    folder.mkdir()
    (folder / "a.txt").write_text("a", encoding="utf-8")
    _write_sums(folder, ["a.txt"])
    report = audit_delivery_package(folder)
    assert _failures(report, "media_present")


@needs_ffmpeg
def test_provenance_cleared(pkg: Path) -> None:
    _ledger(pkg, [{"path": "master.mp4", "clearance": "cleared", "sha256": _sha(pkg / "master.mp4")}])
    report = audit_delivery_package(pkg, SPEC)
    assert report.passed, [c.to_dict() for c in report.failures]
    assert any(c.name == "provenance" and c.status == "pass" for c in report.checks)


@needs_ffmpeg
def test_provenance_uncleared(pkg: Path) -> None:
    _ledger(pkg, [{"path": "master.mp4", "clearance": "pending"}])
    report = audit_delivery_package(pkg)
    assert any("not cleared" in c.detail for c in _failures(report, "provenance"))


@needs_ffmpeg
def test_provenance_hash_changed(pkg: Path) -> None:
    _ledger(pkg, [{"path": "master.mp4", "cleared": True, "sha256": "f" * 64}])
    assert any("sha256 differs" in c.detail for c in _failures(audit_delivery_package(pkg), "provenance"))


@needs_ffmpeg
def test_provenance_list_form_and_not_ready(pkg: Path) -> None:
    (pkg / "provenance.json").write_text(json.dumps([{"file": "master.mp4", "status": "approved"}]), encoding="utf-8")
    assert audit_delivery_package(pkg).passed
    _ledger(pkg, [{"path": "master.mp4", "clearance": "cleared"}], clearance_ready=False)
    assert _failures(audit_delivery_package(pkg), "provenance")


@needs_ffmpeg
def test_provenance_required_and_invalid(pkg: Path) -> None:
    assert _failures(audit_delivery_package(pkg, {"require_provenance": True}), "provenance")
    (pkg / "provenance.json").write_text("{bad json", encoding="utf-8")
    assert any("unreadable" in c.detail for c in _failures(audit_delivery_package(pkg), "provenance"))


@pytest.mark.parametrize("spec", [{"bogus": 1}, {"width": -1}, {"require_audio": "yes"}, {"fps": "24"}, []])
def test_invalid_spec(tmp_path: Path, spec: object) -> None:
    report = audit_delivery_package(tmp_path, spec)
    assert _failures(report, "expected_spec")


@needs_ffmpeg
def test_report_paths_are_portable(pkg: Path) -> None:
    (pkg / ".DS_Store").write_bytes(b"x")
    (pkg / "notes.txt").write_text("changed", encoding="utf-8")
    report = audit_delivery_package(pkg, {"require_provenance": True})
    blob = json.dumps(report.to_dict())
    assert str(pkg) not in blob
    assert str(pkg.parent) not in blob
    for check in report.checks:
        assert not Path(check.path).is_absolute()
        assert ".." not in Path(check.path).parts


@needs_ffmpeg
def test_read_only(pkg: Path) -> None:
    before = sorted((p.relative_to(pkg).as_posix(), p.stat().st_mtime_ns) for p in pkg.rglob("*"))
    audit_delivery_package(pkg)
    after = sorted((p.relative_to(pkg).as_posix(), p.stat().st_mtime_ns) for p in pkg.rglob("*"))
    assert before == after


def test_module_guardrails() -> None:
    for path in (MODULE, Path(__file__).resolve()):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        for term in ("ani" + "mpipe", "Shot" + "Manifest", "Sheet" + "Manifest", "I" + "GS"):
            assert term not in text
        for bad in ("/work" + "space/", "/ho" + "me/box/"):
            assert bad not in text
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    banned = {"urllib", "http", "requests", "httpx", "socket", "aiohttp"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(a.name.split(".")[0] in banned for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in banned
            assert "provenance" not in (node.module or "")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "run":
                assert any(k.arg == "timeout" and not (isinstance(k.value, ast.Constant) and k.value.value is None)
                           for k in node.keywords)
