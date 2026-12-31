"""Separate pytest sessions in one checkout must not share or overwrite smoke runs."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


CHILD = r'''
import json
import os
import time
from pathlib import Path


def test_child(smoke_run, tmp_path_factory):
    control = Path(os.environ["SMOKE_TEST_CONTROL"])
    name = os.environ["SMOKE_TEST_NAME"]
    assert smoke_run.resolve().is_relative_to(tmp_path_factory.getbasetemp().resolve())
    reel = smoke_run / "dailies" / "dailies_reel.mp4"
    assert reel.is_file()
    (smoke_run / "session-marker.txt").write_text(name, encoding="utf-8")
    temporary = control / f"{name}.tmp"
    temporary.write_text(json.dumps({"smoke": str(smoke_run)}), encoding="utf-8")
    temporary.replace(control / f"{name}.json")
    deadline = time.monotonic() + 180
    while not all((control / f"{peer}.json").is_file() for peer in ("first", "second")):
        assert time.monotonic() < deadline, "the other pytest session did not reach the barrier"
        time.sleep(0.1)
    assert (smoke_run / "session-marker.txt").read_text(encoding="utf-8") == name
    assert reel.is_file()
'''


def test_concurrent_pytest_sessions_have_isolated_smoke_runs(tmp_path: Path, smoke_run: Path) -> None:
    before = _snapshot(smoke_run)
    assert before
    legacy = ROOT / "runs" / "v0_smoke_clean"
    legacy_before = _snapshot(legacy) if legacy.is_dir() else None
    sentinel = smoke_run / "parent-session-sentinel.txt"
    processes = []
    logs = []
    try:
        sentinel.write_text("parent", encoding="utf-8")
        for name in ("first", "second"):
            child = tmp_path / name
            child.mkdir()
            (child / "conftest.py").write_text(
                "import importlib.util\n"
                f"spec = importlib.util.spec_from_file_location('smoke_child_config', {str(ROOT / 'tests/conftest.py')!r})\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n"
                "synthetic_3shot_media = module.synthetic_3shot_media\n"
                "smoke_run = module.smoke_run\n",
                encoding="utf-8",
            )
            (child / "test_child.py").write_text(CHILD, encoding="utf-8")
            env = dict(os.environ)
            env.update({
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": str(ROOT),
                "SMOKE_TEST_CONTROL": str(tmp_path),
                "SMOKE_TEST_NAME": name,
            })
            env.pop("PYTEST_ADDOPTS", None)
            log = (child / "pytest.log").open("w", encoding="utf-8")
            logs.append(log)
            processes.append(subprocess.Popen(
                [
                    sys.executable, "-B", "-m", "pytest", "-q", "-W", "error",
                    "-p", "no:cacheprovider", "--confcutdir", str(child),
                    "--basetemp", str(tmp_path / f"temp-{name}"), str(child / "test_child.py"),
                ],
                cwd=child, env=env, stdout=log, stderr=subprocess.STDOUT, text=True,
            ))
        deadline = time.monotonic() + 240
        for proc in processes:
            proc.wait(timeout=max(1, deadline - time.monotonic()))
        for log in logs:
            log.flush()
        details = "\n".join((tmp_path / n / "pytest.log").read_text(encoding="utf-8") for n in ("first", "second"))
        assert [p.returncode for p in processes] == [0, 0], details
        children = [
            Path(json.loads((tmp_path / f"{name}.json").read_text(encoding="utf-8"))["smoke"]).resolve()
            for name in ("first", "second")
        ]
        directories = [smoke_run.resolve(), *children]
        assert len(set(directories)) == 3
        for i, left in enumerate(directories):
            assert not left.is_relative_to(ROOT)
            for right in directories[i + 1:]:
                assert not left.is_relative_to(right) and not right.is_relative_to(left)
        assert sentinel.read_text(encoding="utf-8") == "parent"
        for name, child in zip(("first", "second"), children, strict=True):
            assert (child / "session-marker.txt").read_text(encoding="utf-8") == name
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        for log in logs:
            log.close()
        sentinel.unlink(missing_ok=True)
    assert _snapshot(smoke_run) == before
    legacy_after = _snapshot(legacy) if legacy.is_dir() else None
    assert legacy_after == legacy_before
