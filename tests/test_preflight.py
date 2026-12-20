"""Offline tests for ops/preflight.py (Wave 7 Slice 3).

All fixtures are synthetic and written under tmp_path; 100% offline, deterministic.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

import animepipe.ops.preflight as pf
from animepipe.ops.preflight import (
    PreflightCheck,
    PreflightError,
    PreflightReport,
    run_preflight,
    serialize_preflight_report,
)
from tests.private_term_hashes import private_term_hit_count

WORKSPACE_TOKEN = "/work" "space/"
HOME_TOKEN = "/home/" "box/"


class _Usage:
    def __init__(self, free: int) -> None:
        self.total = free * 2
        self.used = free
        self.free = free


def _fake_disk(monkeypatch: pytest.MonkeyPatch, free_mb: float) -> None:
    monkeypatch.setattr(pf.shutil, "disk_usage", lambda _p: _Usage(int(free_mb * 1024 * 1024)))


def _names(report: PreflightReport) -> list[str]:
    return [c.name for c in report.checks]


# --------------------------------------------------------------------------- #
# Happy path and shape
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    for name in ("PreflightCheck", "PreflightReport", "run_preflight", "serialize_preflight_report"):
        assert name in pf.__all__


def test_all_pass(tmp_path: Path) -> None:
    report = run_preflight(tmp_path)
    assert isinstance(report, PreflightReport)
    assert report.ready is True
    assert report.blocking_failures == ()
    assert report.warnings == ()
    assert _names(report) == ["workspace", "writable", "python", "tool:ffmpeg", "tool:ffprobe", "disk_space", "allow_paid"]
    assert all(isinstance(c, PreflightCheck) for c in report.checks)
    assert all(c.status == "pass" for c in report.checks)
    assert report.summary.startswith("preflight ready: 7 checks, 7 passed, 0 blocking failures")
    assert report.check("python").status == "pass"
    with pytest.raises(KeyError):
        report.check("missing")


def test_accepts_str_path(tmp_path: Path) -> None:
    assert run_preflight(str(tmp_path)).ready is True


def test_frozen_dataclasses(tmp_path: Path) -> None:
    report = run_preflight(tmp_path)
    with pytest.raises(AttributeError):
        report.ready = False
    with pytest.raises(AttributeError):
        report.checks[0].status = "fail"


def test_check_validation() -> None:
    with pytest.raises(PreflightError):
        PreflightCheck("", "pass", "m", "", True)
    with pytest.raises(PreflightError):
        PreflightCheck("x", "okay", "m", "", True)
    with pytest.raises(PreflightError):
        PreflightCheck("x", "pass", "m", "", "yes")


# --------------------------------------------------------------------------- #
# Workspace existence and symlink safety
# --------------------------------------------------------------------------- #
def test_missing_workspace(tmp_path: Path) -> None:
    report = run_preflight(tmp_path / "nope")
    assert report.ready is False
    assert "workspace" in report.blocking_failures
    assert report.check("workspace").status == "fail"
    assert "does not exist" in report.check("workspace").message
    assert report.check("writable").status == "fail"
    assert report.check("disk_space").status == "fail"


def test_workspace_is_file(tmp_path: Path) -> None:
    f = tmp_path / "file.txt"
    f.write_text("x", encoding="utf-8")
    report = run_preflight(f)
    assert report.ready is False
    assert report.check("workspace").status == "fail"
    assert "not a directory" in report.check("workspace").message


def test_workspace_symlink_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    report = run_preflight(link)
    assert report.ready is False
    assert report.blocking_failures[0] == "workspace"
    assert "symlink" in report.check("workspace").message


def test_dangling_workspace_symlink_refused(tmp_path: Path) -> None:
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "gone", target_is_directory=True)
    report = run_preflight(link)
    assert report.check("workspace").status == "fail"
    assert "symlink" in report.check("workspace").message


def test_ancestor_symlink_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "ws").mkdir(parents=True)
    link = tmp_path / "alias"
    link.symlink_to(real, target_is_directory=True)
    report = run_preflight(link / "ws")
    assert report.ready is False
    assert "ancestor" in report.check("workspace").message


# --------------------------------------------------------------------------- #
# Writable output
# --------------------------------------------------------------------------- #
def test_non_writable_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ro"
    ws.mkdir()
    ws.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        report = run_preflight(ws)
    finally:
        ws.chmod(stat.S_IRWXU)
    assert report.ready is False
    assert "writable" in report.blocking_failures
    assert "not writable" in report.check("writable").message
    assert list(ws.iterdir()) == []


def test_writable_skipped(tmp_path: Path) -> None:
    ws = tmp_path / "ro"
    ws.mkdir()
    ws.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        report = run_preflight(ws, check_writable=False)
    finally:
        ws.chmod(stat.S_IRWXU)
    assert report.ready is True
    assert report.check("writable").blocking is False
    assert "skipped" in report.check("writable").message


def test_output_dir_relative(tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    report = run_preflight(tmp_path, output_dir="out")
    assert report.ready is True
    assert "'out'" in report.check("writable").message
    (tmp_path / "sub").mkdir()
    assert run_preflight(tmp_path, output_dir=Path("sub")).ready is True


def test_output_dir_missing(tmp_path: Path) -> None:
    report = run_preflight(tmp_path, output_dir="missing")
    assert report.ready is False
    assert "writable" in report.blocking_failures


def test_output_dir_symlink_refused(tmp_path: Path) -> None:
    real = tmp_path / "real_out"
    real.mkdir()
    (tmp_path / "out").symlink_to(real, target_is_directory=True)
    report = run_preflight(tmp_path, output_dir="out")
    assert report.ready is False
    assert "symlink" in report.check("writable").message


def test_writable_probe_leaves_nothing(tmp_path: Path) -> None:
    run_preflight(tmp_path)
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------- #
# Python runtime
# --------------------------------------------------------------------------- #
def test_python_too_old(tmp_path: Path) -> None:
    report = run_preflight(tmp_path, min_python=(99, 0))
    assert report.ready is False
    assert report.check("python").status == "fail"
    assert "older" in report.check("python").message


# --------------------------------------------------------------------------- #
# Required tools
# --------------------------------------------------------------------------- #
def test_missing_binary(tmp_path: Path) -> None:
    report = run_preflight(tmp_path, required_tools=("ffmpeg", "animepipe-no-such-tool-xyz"))
    assert report.ready is False
    assert report.blocking_failures == ("tool:animepipe-no-such-tool-xyz",)
    bad = report.check("tool:animepipe-no-such-tool-xyz")
    assert bad.status == "fail" and bad.blocking is True
    assert "not found" in bad.message
    assert report.check("tool:ffmpeg").status == "pass"


def test_no_required_tools(tmp_path: Path) -> None:
    report = run_preflight(tmp_path, required_tools=())
    assert report.ready is True
    assert not any(n.startswith("tool:") for n in _names(report))


def test_duplicate_tools_deduped(tmp_path: Path) -> None:
    report = run_preflight(tmp_path, required_tools=["ffmpeg", "ffmpeg"])
    assert _names(report).count("tool:ffmpeg") == 1


def _write_script(path: Path, body: str) -> Path:
    path.write_text("#!" + "/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_probe_versions_pass(tmp_path: Path) -> None:
    report = run_preflight(tmp_path, probe_versions=True)
    assert report.ready is True
    assert "version" in report.check("tool:ffmpeg").message


def test_probe_version_failure_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _write_script(bindir / "brokentool", "import sys\nsys.exit(3)\n")
    monkeypatch.setenv("PATH", str(bindir))
    ws = tmp_path / "ws"
    ws.mkdir()
    report = run_preflight(ws, required_tools=("brokentool",), probe_versions=True)
    warn = report.check("tool:brokentool")
    assert warn.status == "warn" and warn.blocking is False
    assert report.warnings == ("tool:brokentool",)
    assert report.ready is True


def test_probe_version_timeout_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _write_script(bindir / "slowtool", "import time\ntime.sleep(30)\n")
    monkeypatch.setenv("PATH", str(bindir))
    ws = tmp_path / "ws"
    ws.mkdir()
    before = threading.active_count()
    report = run_preflight(ws, required_tools=("slowtool",), probe_versions=True, probe_timeout_s=0.5)
    assert report.check("tool:slowtool").status == "warn"
    assert not any(t.name.startswith("Timer") and t.is_alive() for t in threading.enumerate())
    assert threading.active_count() <= before + 1


def test_probe_uses_watchdog_and_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    real_comm = subprocess.Popen.communicate

    def spy(self: subprocess.Popen[bytes], *args: Any, **kwargs: Any) -> Any:
        seen["timeout"] = kwargs.get("timeout", args[1] if len(args) > 1 else None)
        seen["timers"] = [t for t in threading.enumerate() if isinstance(t, threading.Timer)]
        return real_comm(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", spy)
    run_preflight(tmp_path, required_tools=("ffmpeg",), probe_versions=True, probe_timeout_s=7)
    assert seen["timeout"] == 7
    assert seen["timers"] and all(t.daemon for t in seen["timers"])


# --------------------------------------------------------------------------- #
# Disk space
# --------------------------------------------------------------------------- #
def test_low_disk_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_disk(monkeypatch, 10)
    report = run_preflight(tmp_path, min_free_mb=100)
    assert report.ready is False
    assert report.blocking_failures == ("disk_space",)
    assert "10.0 MB free" in report.check("disk_space").message


def test_disk_space_threshold_inclusive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_disk(monkeypatch, 100)
    assert run_preflight(tmp_path, min_free_mb=100).ready is True
    assert run_preflight(tmp_path, min_free_mb=0).ready is True


# --------------------------------------------------------------------------- #
# allow_paid guard
# --------------------------------------------------------------------------- #
def test_allow_paid_true_fails(tmp_path: Path) -> None:
    report = run_preflight(tmp_path, allow_paid=True)
    assert report.ready is False
    assert report.blocking_failures == ("allow_paid",)


def test_config_allow_paid_fails(tmp_path: Path) -> None:
    assert run_preflight(tmp_path, config={"budget": {"allow_paid": True}}).ready is False
    assert run_preflight(tmp_path, config={"allow_paid": True}).ready is False
    assert run_preflight(tmp_path, config={"budget": {"allow_paid": False}}).ready is True
    assert run_preflight(tmp_path, config={}).ready is True


# --------------------------------------------------------------------------- #
# Required paths
# --------------------------------------------------------------------------- #
def test_required_paths(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.txt").write_text("a", encoding="utf-8")
    ok = run_preflight(tmp_path, required_paths=["assets/a.txt", "assets"])
    assert ok.ready is True
    assert "required_path:assets/a.txt" in _names(ok)
    bad = run_preflight(tmp_path, required_paths=["assets/missing.txt"])
    assert bad.blocking_failures == ("required_path:assets/missing.txt",)


def test_required_path_symlink_refused(tmp_path: Path) -> None:
    (tmp_path / "real.txt").write_text("a", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(tmp_path / "real.txt")
    report = run_preflight(tmp_path, required_paths=["link.txt"])
    assert report.ready is False
    assert "symlink" in report.check("required_path:link.txt").message


# --------------------------------------------------------------------------- #
# Bad arguments
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "kwargs",
    [
        {"required_tools": "ffmpeg"},
        {"required_tools": ("",)},
        {"required_tools": ("bin/ffmpeg",)},
        {"required_tools": (3,)},
        {"min_free_mb": -1},
        {"min_free_mb": float("nan")},
        {"min_free_mb": True},
        {"min_free_mb": "100"},
        {"check_writable": "yes"},
        {"probe_versions": 1},
        {"probe_timeout_s": 0},
        {"probe_timeout_s": None},
        {"allow_paid": "false"},
        {"config": ["allow_paid"]},
        {"config": {"allow_paid": "yes"}},
        {"min_python": (3,)},
        {"min_python": (3, True)},
        {"output_dir": "/abs/out"},
        {"output_dir": "../out"},
        {"output_dir": ""},
        {"required_paths": "a.txt"},
        {"required_paths": ["../a.txt"]},
    ],
)
def test_bad_arguments(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    with pytest.raises(PreflightError):
        run_preflight(tmp_path, **kwargs)


def test_bad_workspace_argument() -> None:
    with pytest.raises(PreflightError):
        run_preflight(42)
    with pytest.raises(PreflightError):
        run_preflight("")


# --------------------------------------------------------------------------- #
# Serialization
# --------------------------------------------------------------------------- #
def test_deterministic_json(tmp_path: Path) -> None:
    a = serialize_preflight_report(run_preflight(tmp_path, required_paths=["x"]))
    b = serialize_preflight_report(run_preflight(tmp_path, required_paths=["x"]))
    assert a == b
    assert a.endswith("\n")
    doc = json.loads(a)
    assert list(doc) == sorted(doc)
    assert doc["ready"] is False
    assert doc["blocking_failures"] == ["required_path:x"]
    assert doc["format"] == "animepipe-preflight-report"
    assert doc == run_preflight(tmp_path, required_paths=["x"]).to_dict()
    assert str(tmp_path) not in a
    assert WORKSPACE_TOKEN not in a and HOME_TOKEN not in a


def test_serialize_rejects_non_report() -> None:
    with pytest.raises(PreflightError):
        serialize_preflight_report({})


# --------------------------------------------------------------------------- #
# Import and guardrails
# --------------------------------------------------------------------------- #
def test_module_import_subprocess() -> None:
    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import animepipe.ops.preflight as m; print(len(m.__all__))"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc.returncode == 0, proc.stderr
    assert int(proc.stdout.strip()) == len(pf.__all__)


def test_source_guardrails() -> None:
    root = Path(__file__).resolve().parents[1]
    for rel in ("animepipe/ops/preflight.py", "tests/test_preflight.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert private_term_hit_count(text) == 0
        low = text.lower()
        for term in ("ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest"):
            assert term not in low
        assert ("I" "GS") not in text
        for marker in ("# no" "qa", "# type:" " ignore", "# prag" "ma"):
            assert marker not in low
        assert WORKSPACE_TOKEN not in text and HOME_TOKEN not in text
    mod = (root / "animepipe/ops/preflight.py").read_text(encoding="utf-8")
    for net in ("urllib", "http", "requests", "httpx", "socket", "aiohttp", "ssl"):
        assert ("import " + net) not in mod and ("from " + net) not in mod
    assert "encoding=" in mod or "decode(" in mod
