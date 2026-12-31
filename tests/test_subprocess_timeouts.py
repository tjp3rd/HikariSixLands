"""Guardrail: every subprocess.run and process wait in animepipe/ has an explicit, non-None timeout.

A bare wait or run can hang forever on a stuck ffmpeg/ffprobe child. The only waits
allowed without timeout= are the reap calls inside an except subprocess.TimeoutExpired
handler, which run after the child was killed.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "animepipe"
RUN_FUNCS = frozenset({"run", "check_output", "check_call", "call"})


def _is_timeout_handler(handler: ast.ExceptHandler) -> bool:
    t = handler.type
    names: list[str] = []
    if isinstance(t, ast.Attribute):
        names.append(t.attr)
    elif isinstance(t, ast.Name):
        names.append(t.id)
    elif isinstance(t, ast.Tuple):
        for e in t.elts:
            if isinstance(e, ast.Attribute):
                names.append(e.attr)
            elif isinstance(e, ast.Name):
                names.append(e.id)
    return "TimeoutExpired" in names


def _has_timeout(call: ast.Call) -> bool:
    """True only when timeout= is passed with a value other than literal None."""
    for kw in call.keywords:
        if kw.arg == "timeout":
            return not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
    return False


def _violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    reap_calls: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and _is_timeout_handler(node):
            for stmt in node.body:
                for inner in ast.walk(stmt):
                    reap_calls.add(id(inner))
    bad: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        attr = node.func.attr
        if attr in RUN_FUNCS and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
            if not _has_timeout(node):
                bad.append(f"{path.name}:{node.lineno}: subprocess.{attr} without a non-None timeout=")
        elif attr in ("wait", "communicate") and not _has_timeout(node) and id(node) not in reap_calls:
            bad.append(f"{path.name}:{node.lineno}: .{attr}() without a non-None timeout=")
    return bad


def test_every_subprocess_run_and_wait_has_timeout() -> None:
    files = sorted(p for p in PKG.rglob("*.py") if "__pycache__" not in p.parts)
    assert files
    bad: list[str] = []
    for path in files:
        bad.extend(_violations(path))
    assert bad == [], bad


def test_guardrail_detects_missing_timeouts(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import subprocess\n"
        "def f(proc):\n"
        "    subprocess.run(['x'])\n"
        "    proc.wait()\n"
        "    try:\n"
        "        proc.wait(timeout=1)\n"
        "    except subprocess.TimeoutExpired:\n"
        "        proc.kill()\n"
        "        proc.wait()\n",
        encoding="utf-8",
    )
    bad = _violations(sample)
    assert len(bad) == 2, bad


def test_guardrail_rejects_timeout_none(tmp_path: Path) -> None:
    sample = tmp_path / "none.py"
    sample.write_text(
        "import subprocess\n"
        "def f(proc):\n"
        "    subprocess.run(['x'], timeout=None)\n"
        "    proc.wait(timeout=None)\n"
        "    proc.communicate(timeout=None)\n"
        "    subprocess.run(['x'], timeout=5)\n"
        "    proc.wait(timeout=5)\n",
        encoding="utf-8",
    )
    bad = _violations(sample)
    assert len(bad) == 3, bad


def test_deadline_watchdog_kills_stalled_child() -> None:
    import subprocess
    import sys
    import time

    from animepipe.puppet_2d import renderer
    from animepipe.qa import av_sync, frame_metrics

    for mod in (renderer, av_sync, frame_metrics):
        proc = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"])
        watchdog = mod._DeadlineWatchdog(proc, 0.3).start()
        try:
            start = time.monotonic()
            proc.wait(timeout=10)
            elapsed = time.monotonic() - start
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
        assert watchdog.expired, mod.__name__
        assert elapsed < 10, (mod.__name__, elapsed)


def test_deadline_watchdog_cancel_leaves_child_alone() -> None:
    import subprocess
    import sys

    from animepipe.qa import av_sync

    proc = subprocess.Popen([sys.executable, "-B", "-c", "pass"])
    watchdog = av_sync._DeadlineWatchdog(proc, 30).start()
    try:
        assert proc.wait(timeout=10) == 0
    finally:
        watchdog.cancel()
    assert not watchdog.expired


def test_mvm_modules_have_no_unbounded_waits_even_in_timeout_handlers() -> None:
    """MVM subprocess helper, lipsync, and mouthset must bound EVERY wait/communicate with zero exemptions."""
    targets = [PKG / "_mvm_subprocess.py"]
    for sub in ("lipsync", "mouthset"):
        targets.extend(sorted(p for p in (PKG / sub).rglob("*.py") if "__pycache__" not in p.parts))
    bad: list[str] = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            attr = node.func.attr
            if attr in RUN_FUNCS and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
                if not _has_timeout(node):
                    bad.append(f"{path.relative_to(PKG)}:{node.lineno}: subprocess.{attr} without timeout=")
            elif attr in ("wait", "communicate") and not _has_timeout(node):
                bad.append(f"{path.relative_to(PKG)}:{node.lineno}: .{attr}() without timeout=")
    assert bad == [], bad
