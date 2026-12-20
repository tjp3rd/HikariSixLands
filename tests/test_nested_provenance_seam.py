"""Regression tests for nested-subfolder provenance <-> release_packager <-> delivery_audit seam."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from animepipe.contract.provenance import (
    ProvenanceLedger,
    record_asset_provenance,
    verify_provenance_ledger,
)
from animepipe.ops.release_packager import build_release_package, verify_release_package
from animepipe.qa.delivery_audit import audit_delivery_package

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(
    FFMPEG is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe missing",
)


def _make_tiny_mp4(path: Path, width: int = 160, height: int = 120, fps: int = 24) -> None:
    assert FFMPEG is not None
    cmd = [
        FFMPEG,
        "-v", "error",
        "-y",
        "-f", "lavfi",
        "-i", f"color=c=0x223344:s={width}x{height}:r={fps}:d=0.5",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@needs_ffmpeg
def test_nested_release_package_normalizes_provenance_and_passes_audit(tmp_path: Path) -> None:
    src = tmp_path / "staging_src"
    src.mkdir()
    master = src / "master.mp4"
    social = src / "teaser_9x16.mp4"
    thumb = src / "hero.png"
    subs = src / "captions.srt"
    _make_tiny_mp4(master, 160, 120, 24)
    _make_tiny_mp4(social, 160, 120, 24)
    thumb.write_bytes(b"PNG-SYNTHETIC-THUMB")
    subs.write_text("1\n00:00:00,000 --> 00:00:00,500\nHello\n", encoding="utf-8")

    # Record provenance with flat source-dir relative paths
    ledger = ProvenanceLedger(root=str(src))
    for name in ("master.mp4", "teaser_9x16.mp4", "hero.png", "captions.srt"):
        record_asset_provenance(ledger, name, "local synthetic render", "cleared")
    prov_src = src / "provenance.json"
    ledger.save(prov_src)

    # Package into nested subfolders alongside provenance.json at root
    out_dir = tmp_path / "releases"
    pkg = build_release_package(
        "nested_rel_v13",
        {
            "video/master.mp4": master,
            "social/teaser_9x16.mp4": social,
            "thumbs/hero.png": thumb,
            "subtitles/captions.srt": subs,
            "provenance.json": prov_src,
        },
        out_dir,
    )
    pkg_dir = out_dir / pkg.safe_release_id

    # 1. verify_release_package passes
    pkg_ver = verify_release_package(pkg_dir)
    assert pkg_ver["passed"] is True, pkg_ver

    # 2. Packaged provenance.json now has canonical package-relative paths
    pkg_ledger = ProvenanceLedger.load(pkg_dir / "provenance.json")
    assert sorted(e.path for e in pkg_ledger.entries) == [
        "social/teaser_9x16.mp4",
        "subtitles/captions.srt",
        "thumbs/hero.png",
        "video/master.mp4",
    ]
    prov_ver = verify_provenance_ledger(pkg_ledger, pkg_dir)
    assert prov_ver["ok"] is True, prov_ver

    # 3. audit_delivery_package passes with provenance clearance
    report = audit_delivery_package(
        pkg_dir,
        {"width": 160, "height": 120, "fps": 24.0, "require_provenance": True},
    )
    assert report.passed is True, [c for c in report.checks if c.status == "fail"]
    prov_checks = [c for c in report.checks if c.name == "provenance"]
    assert len(prov_checks) == 4
    assert all(c.status == "pass" for c in prov_checks)


@needs_ffmpeg
def test_unrewritten_flat_provenance_against_nested_package_and_tamper_detection(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "manual_nested_pkg"
    (pkg_dir / "video").mkdir(parents=True)
    (pkg_dir / "thumbs").mkdir(parents=True)
    clip = pkg_dir / "video" / "clip.mp4"
    thumb = pkg_dir / "thumbs" / "hero.png"
    _make_tiny_mp4(clip, 160, 120, 24)
    thumb.write_bytes(b"PNG-HERO-BYTES")

    # Write flat-path provenance.json directly (simulating un-rewritten ledger)
    ledger_doc = {
        "entries": [
            {
                "clearance": "cleared",
                "origin": "synthetic",
                "path": "clip.mp4",
                "sha256": _sha256(clip),
                "size_bytes": clip.stat().st_size,
            },
            {
                "clearance": "cleared",
                "origin": "synthetic",
                "path": "hero.png",
                "sha256": _sha256(thumb),
                "size_bytes": thumb.stat().st_size,
            },
        ],
        "version": "1",
    }
    prov_path = pkg_dir / "provenance.json"
    prov_path.write_text(json.dumps(ledger_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # Write SHA256SUMS for package
    sums_lines = [
        f"{_sha256(prov_path)}  provenance.json",
        f"{_sha256(thumb)}  thumbs/hero.png",
        f"{_sha256(clip)}  video/clip.mp4",
    ]
    (pkg_dir / "SHA256SUMS").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")

    # Both verify_provenance_ledger and audit_delivery_package resolve nested paths
    ledger = ProvenanceLedger.load(prov_path)
    ver = verify_provenance_ledger(ledger, pkg_dir)
    assert ver["ok"] is True, ver

    report = audit_delivery_package(
        pkg_dir,
        {"width": 160, "height": 120, "fps": 24.0, "require_provenance": True},
    )
    assert report.passed is True, [c for c in report.checks if c.status == "fail"]

    # Tamper with nested file: both verify_provenance_ledger and audit_delivery_package MUST fail
    thumb.write_bytes(b"TAMPERED-BYTES")
    ver_bad = verify_provenance_ledger(ledger, pkg_dir)
    assert ver_bad["ok"] is False
    assert any(i["code"] == "hash_mismatch" for i in ver_bad["issues"])

    report_bad = audit_delivery_package(
        pkg_dir,
        {"width": 160, "height": 120, "fps": 24.0, "require_provenance": True},
    )
    assert report_bad.passed is False
    assert any(
        c.name == "provenance" and c.status == "fail" and "sha256 differs" in c.detail
        for c in report_bad.checks
    )
