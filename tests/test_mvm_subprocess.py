"""Regression tests for shared MVM subprocess helper, env scrubbing, tree kill, and bounded reads."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

from animepipe._mvm_subprocess import (
    SubprocessTimeoutError,
    check_no_symlink_in_path,
    kill_process_tree,
    resolve_executable,
    run_bounded_subprocess,
    scrubbed_env,
)
from animepipe.lipsync.adapters.hubertfa import AlignerError, HubertFAAdapter, _read_bounded_bytes
from animepipe.lipsync.adapters.mfa import MFAAdapter
from animepipe.mouthset.backends.blender_headless import BlenderHeadlessBackend


def _write_py_script(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def test_scrubbed_env_strips_secrets_and_keeps_allowlist():
    source = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/tester",
        "LANG": "en_US.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": "/tmp",
        "MFA_ROOT_DIR": "/opt/mfa",
        "KLING_ACCESS_KEY": "dummy",
        "FOO_TOKEN": "dummy",
        "AWS_SECRET_ACCESS_KEY": "dummy",
        "PYTHONPATH": "/evil/python",
        "VIRTUAL_ENV": "/evil/venv",
    }
    env = scrubbed_env(source_env=source)
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["HOME"] == "/home/tester"
    assert env["LANG"] == "en_US.UTF-8"
    assert env["LC_ALL"] == "C.UTF-8"
    assert env["TMPDIR"] == "/tmp"
    assert "MFA_ROOT_DIR" not in env
    assert "KLING_ACCESS_KEY" not in env
    assert "FOO_TOKEN" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "PYTHONPATH" not in env
    assert "VIRTUAL_ENV" not in env

    mfa_env = scrubbed_env(extra_allowed=("MFA_ROOT_DIR",), source_env=source)
    assert mfa_env["MFA_ROOT_DIR"] == "/opt/mfa"
    assert "KLING_ACCESS_KEY" not in mfa_env


def test_secrets_do_not_reach_child_via_portable_python_executable(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KLING_ACCESS_KEY", "synth-kling-secret")
    monkeypatch.setenv("FOO_TOKEN", "synth-foo-token")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "synth-aws-secret")
    monkeypatch.setenv("MFA_ROOT_DIR", str(tmp_path / "mfa_root"))

    dumper = _write_py_script(
        tmp_path / "dump_env.py",
        "import json, os; print(json.dumps(dict(os.environ)))\n",
    )

    # 1. BlenderHeadlessBackend._child_env()
    blender_backend = BlenderHeadlessBackend()
    res_b = run_bounded_subprocess(
        [sys.executable, str(dumper)],
        env=blender_backend._child_env(),
        timeout_s=10.0,
    )
    assert res_b.returncode == 0
    seen_b = json.loads(res_b.stdout)
    for secret in ("KLING_ACCESS_KEY", "FOO_TOKEN", "AWS_SECRET_ACCESS_KEY"):
        assert secret not in seen_b

    # 2. HubertFAAdapter._child_env() and MFAAdapter._child_env()
    from animepipe.lipsync.adapters.hubertfa import _Install

    fake_install = _Install(root=tmp_path, bindir=tmp_path, command=(sys.executable, str(dumper)))
    for adapter, expect_mfa in ((HubertFAAdapter(), False), (MFAAdapter(), True)):
        env = adapter._child_env(fake_install)
        res = run_bounded_subprocess([sys.executable, str(dumper)], env=env, timeout_s=10.0)
        assert res.returncode == 0
        seen = json.loads(res.stdout)
        for secret in ("KLING_ACCESS_KEY", "FOO_TOKEN", "AWS_SECRET_ACCESS_KEY"):
            assert secret not in seen
        if expect_mfa:
            assert seen.get("MFA_ROOT_DIR") == str(tmp_path / "mfa_root")
        else:
            assert "MFA_ROOT_DIR" not in seen


def test_bounded_subprocess_caps_stdout_and_stderr(tmp_path: Path):
    spammer = _write_py_script(
        tmp_path / "spam.py",
        (
            "import sys\n"
            "chunk = b'A' * 65536\n"
            "for _ in range(40):\n"
            "    sys.stdout.buffer.write(chunk)\n"
            "    sys.stderr.buffer.write(b'B' * 65536)\n"
            "sys.stdout.buffer.write(b'END_OUT')\n"
            "sys.stderr.buffer.write(b'END_ERR')\n"
        ),
    )
    cap = 128 * 1024
    res = run_bounded_subprocess(
        [sys.executable, str(spammer)],
        env=scrubbed_env(),
        timeout_s=15.0,
        max_output_bytes=cap,
    )
    assert res.returncode == 0
    assert res.stdout_truncated is True
    assert res.stderr_truncated is True
    assert len(res.stdout_bytes) == cap
    assert len(res.stderr_bytes) == cap
    assert res.stdout_bytes.endswith(b"END_OUT")
    assert res.stderr_bytes.endswith(b"END_ERR")


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group kill test")
def test_timeout_kills_descendant_processes_posix(tmp_path: Path):
    pid_file = tmp_path / "grandchild.pid"
    spawner = _write_py_script(
        tmp_path / "spawn_tree.py",
        (
            "import subprocess, sys, time\n"
            "from pathlib import Path\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"Path({str(pid_file)!r}).write_text(str(child.pid), encoding='utf-8')\n"
            "time.sleep(60)\n"
        ),
    )
    with pytest.raises(SubprocessTimeoutError):
        run_bounded_subprocess(
            [sys.executable, str(spawner)],
            env=scrubbed_env(),
            timeout_s=0.6,
            drain_timeout_s=2.0,
        )
    # Wait briefly for kernel reap, then verify grandchild PID is gone.
    assert pid_file.is_file()
    gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
    dead = False
    for _ in range(30):
        try:
            os.kill(gc_pid, 0)
        except ProcessLookupError:
            dead = True
            break
        time.sleep(0.05)
    assert dead, f"descendant process {gc_pid} survived timeout"


def test_kill_process_tree_windows_uses_taskkill():
    fake_proc = mock.MagicMock()
    fake_proc.pid = 4242
    fake_proc.poll.return_value = None
    with (
        mock.patch("animepipe._mvm_subprocess.os.name", "nt"),
        mock.patch("animepipe._mvm_subprocess._resolve_taskkill", return_value="C:\\Windows\\System32\\taskkill.exe"),
        mock.patch("animepipe._mvm_subprocess.subprocess.run") as run_mock,
    ):
        kill_process_tree(fake_proc, drain_timeout_s=2.0)
        run_mock.assert_called_once()
        cmd = run_mock.call_args[0][0]
        assert cmd == ["C:\\Windows\\System32\\taskkill.exe", "/T", "/F", "/PID", "4242"]
        fake_proc.kill.assert_called_once()


@pytest.mark.skipif(os.name != "posix", reason="symlink test on POSIX")
def test_check_no_symlink_in_path_rejects_intermediate_dir_symlink(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "TextGrid").mkdir()
    (outside / "TextGrid" / "seg.TextGrid").write_text("hi", encoding="utf-8")

    root = tmp_path / "work"
    root.mkdir()
    (root / "output").symlink_to(outside)

    target = root / "output" / "TextGrid" / "seg.TextGrid"
    with pytest.raises(ValueError, match="symbolic link"):
        check_no_symlink_in_path(root, target)


def test_resolve_executable_returns_absolute_path():
    resolved = resolve_executable(Path(sys.executable).name, env={"PATH": str(Path(sys.executable).parent)})
    assert resolved is not None
    assert resolved.is_absolute()


def test_bounded_read_rejects_oversized_file(tmp_path: Path):
    big = tmp_path / "vocab.json"
    big.write_bytes(b"x" * 2048)
    with pytest.raises(AlignerError, match="exceeds 1024 bytes"):
        _read_bounded_bytes(big, max_bytes=1024)


def test_cleanup_timeout_preserves_original_base_exception(monkeypatch):
    """If cleanup proc.wait(timeout=...) expires during KeyboardInterrupt, KeyboardInterrupt is preserved."""
    import io
    import subprocess
    import animepipe._mvm_subprocess as ms

    killed = []

    class _FakeProc:
        pid = 99999
        stdout = io.BytesIO(b"")
        stderr = io.BytesIO(b"")
        _calls = 0

        def wait(self, timeout=None):
            assert timeout is not None, "cleanup wait must be bounded"
            self._calls += 1
            if self._calls == 1:
                raise KeyboardInterrupt("user interrupted")
            raise subprocess.TimeoutExpired(["fake"], timeout)

        def poll(self):
            return None

        def kill(self):
            pass

    monkeypatch.setattr(ms.subprocess, "Popen", lambda *a, **kw: _FakeProc())
    monkeypatch.setattr(ms, "kill_process_tree", lambda proc, **kw: killed.append(proc.pid))

    with pytest.raises(KeyboardInterrupt, match="user interrupted"):
        ms.run_bounded_subprocess(["fake"], env={}, timeout_s=5.0, drain_timeout_s=0.1)
    assert killed == [99999]
