"""ops/preflight: one-call pre-render preflight validator.

`run_preflight(workspace_root)` runs a fixed, deterministic list of local
readiness checks before a render starts and returns a :class:`PreflightReport`:

  1. `workspace`: the workspace root exists, is a directory, and neither it nor
     any of its ancestor directories is a symlink. Symlinks are detected with
     `is_symlink()` before any `resolve()` call, so a link is never followed.
  2. `writable`: the output directory (the workspace root by default, or a
     relative `output_dir` inside it) exists, is not a symlink, and accepts a
     temporary probe file that is removed again straight away.
  3. `python`: the running interpreter is at least `min_python`.
  4. `tool:<name>`: every required external binary is found with
     `shutil.which`. With `probe_versions=True` each found binary is also asked
     for its version through a subprocess call that passes an explicit timeout
     and arms a daemon `threading.Timer` watchdog, always cancelled in a
     `finally` block.
  5. `disk_space`: at least `min_free_mb` megabytes are free on the workspace
     file system.
  6. `allow_paid`: paid execution stays disabled (`allow_paid=False`).
  7. `required_path:<rel>`: every extra required relative path exists inside the
     workspace and is not reached through a symlink.

Each check is a :class:`PreflightCheck` with a status of `"pass"`, `"warn"` or
`"fail"`. `ready` is True when no blocking check failed. Expected readiness
problems are reported as failed checks rather than raised; only malformed
arguments raise :class:`PreflightError`.

Messages never contain absolute host paths: paths are reported by their final
name or by a workspace-relative POSIX path, so the same layout gives the same
report wherever it lives. The module is offline and free: it imports no network
client, writes nothing except a short-lived writability probe, and rejects
`allow_paid=True` as a blocking failure.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

__all__ = [
    "CHECK_STATUSES",
    "DEFAULT_MIN_FREE_MB",
    "DEFAULT_MIN_PYTHON",
    "DEFAULT_PROBE_TIMEOUT_S",
    "DEFAULT_REQUIRED_TOOLS",
    "PreflightCheck",
    "PreflightError",
    "PreflightReport",
    "STATUS_FAIL",
    "STATUS_PASS",
    "STATUS_WARN",
    "run_preflight",
    "serialize_preflight_report",
]

STATUS_PASS = "pass"
STATUS_WARN = "warn"
STATUS_FAIL = "fail"
CHECK_STATUSES: tuple[str, ...] = (STATUS_PASS, STATUS_WARN, STATUS_FAIL)

DEFAULT_REQUIRED_TOOLS: tuple[str, ...] = ("ffmpeg", "ffprobe")
DEFAULT_MIN_FREE_MB = 100
DEFAULT_MIN_PYTHON: tuple[int, int] = (3, 11)
DEFAULT_PROBE_TIMEOUT_S = 20.0
REPORT_FORMAT = "animepipe-preflight-report"
REPORT_VERSION = 1
_MB = 1024 * 1024
_PROBE_WRITE_PREFIX = ".animepipe-preflight-"


class PreflightError(ValueError):
    """Raised when a preflight argument is malformed."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class PreflightCheck:
    """One readiness check result."""

    name: str
    status: str
    message: str
    remediation: str
    blocking: bool

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise PreflightError(f"check name must be a non-empty string: {self.name!r}")
        if self.status not in CHECK_STATUSES:
            raise PreflightError(f"check status must be one of {CHECK_STATUSES}: {self.status!r}")
        if not isinstance(self.message, str) or not isinstance(self.remediation, str):
            raise PreflightError("check message and remediation must be strings")
        if not isinstance(self.blocking, bool):
            raise PreflightError(f"check blocking must be a bool: {self.blocking!r}")

    @property
    def blocking_failure(self) -> bool:
        return self.blocking and self.status == STATUS_FAIL

    def to_dict(self) -> dict[str, Any]:
        return {
            "blocking": self.blocking,
            "message": self.message,
            "name": self.name,
            "remediation": self.remediation,
            "status": self.status,
        }


@dataclass(frozen=True)
class PreflightReport:
    """Outcome of one preflight run. Check order is the fixed run order."""

    ready: bool
    checks: tuple[PreflightCheck, ...]
    blocking_failures: tuple[str, ...]
    warnings: tuple[str, ...]
    summary: str

    def check(self, name: str) -> PreflightCheck:
        """Return the check named `name`, or raise KeyError."""
        for c in self.checks:
            if c.name == name:
                return c
        raise KeyError(name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "blocking_failures": list(self.blocking_failures),
            "checks": [c.to_dict() for c in self.checks],
            "format": REPORT_FORMAT,
            "ready": self.ready,
            "summary": self.summary,
            "version": REPORT_VERSION,
            "warnings": list(self.warnings),
        }


def serialize_preflight_report(report: PreflightReport) -> str:
    """Return the report as deterministic JSON (sorted keys, 2-space indent, newline)."""
    if not isinstance(report, PreflightReport):
        raise PreflightError("report must be a PreflightReport")
    return json.dumps(report.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# Argument validation
# --------------------------------------------------------------------------- #
def _name_tuple(values: Any, what: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise PreflightError(f"{what} must be a sequence of names, not {type(values).__name__}")
    out: list[str] = []
    for v in values:
        if not isinstance(v, str) or not v.strip():
            raise PreflightError(f"{what} entries must be non-empty strings: {v!r}")
        if "/" in v or "\\" in v or os.sep in v:
            raise PreflightError(f"{what} entries must be plain command names: {v!r}")
        if v not in out:
            out.append(v)
    return tuple(out)


def _number(value: Any, what: str, *, allow_zero: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PreflightError(f"{what} must be a number: {value!r}")
    num = float(value)
    if not math.isfinite(num) or num < 0 or (num == 0 and not allow_zero):
        raise PreflightError(f"{what} must be a finite {'non-negative' if allow_zero else 'positive'} number")
    return num


def _python_tuple(value: Any) -> tuple[int, int]:
    if (
        isinstance(value, (str, bytes))
        or not isinstance(value, Sequence)
        or len(value) != 2
        or not all(_is_int(v) and v >= 0 for v in value)
    ):
        raise PreflightError(f"min_python must be a (major, minor) pair of integers: {value!r}")
    return (int(value[0]), int(value[1]))


def _relative_path(value: Any, what: str) -> str:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value:
        raise PreflightError(f"{what} must be a non-empty relative path: {value!r}")
    norm = value.replace("\\", "/")
    if norm.startswith("/") or PureWindowsPath(value).is_absolute() or PurePosixPath(norm).is_absolute():
        raise PreflightError(f"{what} must be a relative path: {value!r}")
    parts = PurePosixPath(norm).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise PreflightError(f"{what} must not contain '.' or '..' components: {value!r}")
    return "/".join(parts)


def _required_path_tuple(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes, os.PathLike)) or not isinstance(values, Iterable):
        raise PreflightError("required_paths must be a sequence of relative paths")
    out: list[str] = []
    for v in values:
        rel = _relative_path(v, "required_paths entry")
        if rel not in out:
            out.append(rel)
    return tuple(out)


def _allow_paid_from_config(config: Any) -> bool:
    """Return True when a config mapping enables paid execution anywhere it is declared."""
    if config is None:
        return False
    if not isinstance(config, Mapping):
        raise PreflightError("config must be a mapping or None")
    flags: list[Any] = []
    if "allow_paid" in config:
        flags.append(config["allow_paid"])
    budget = config.get("budget")
    if isinstance(budget, Mapping) and "allow_paid" in budget:
        flags.append(budget["allow_paid"])
    for flag in flags:
        if not isinstance(flag, bool):
            raise PreflightError(f"config allow_paid must be a bool: {flag!r}")
    return any(flag is True for flag in flags)


# --------------------------------------------------------------------------- #
# Path helpers (symlink checks always precede resolve)
# --------------------------------------------------------------------------- #
def _absolute_no_resolve(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _symlink_component(path: Path) -> Path | None:
    """Return the first symlink among path and its ancestors, or None."""
    current = _absolute_no_resolve(path)
    for candidate in (current, *current.parents):
        if candidate.is_symlink():
            return candidate
    return None


# --------------------------------------------------------------------------- #
# Subprocess with timeout + daemon watchdog
# --------------------------------------------------------------------------- #
class _DeadlineWatchdog:
    """Kill a child process if it has not finished within timeout_s."""

    def __init__(self, proc: subprocess.Popen[bytes], timeout_s: float) -> None:
        self.proc = proc
        self.timeout_s = float(timeout_s)
        self._expired = threading.Event()
        self._timer = threading.Timer(self.timeout_s, self._expire)
        self._timer.daemon = True

    def _expire(self) -> None:
        self._expired.set()
        try:
            self.proc.kill()
        except OSError:
            pass

    def start(self) -> _DeadlineWatchdog:
        self._timer.start()
        return self

    def cancel(self) -> None:
        self._timer.cancel()

    @property
    def expired(self) -> bool:
        return self._expired.is_set()


def _probe_version(exe: str, timeout_s: float) -> str | None:
    """Return the first line of `exe -version`, or None if the probe fails."""
    try:
        proc = subprocess.Popen(
            [exe, "-version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except OSError:
        return None
    watchdog = _DeadlineWatchdog(proc, timeout_s).start()
    timed_out = False
    out = b""
    try:
        try:
            out, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    finally:
        watchdog.cancel()
    if timed_out or watchdog.expired or proc.returncode != 0:
        return None
    lines = out.decode("utf-8", "replace").splitlines()
    return lines[0].strip() if lines and lines[0].strip() else None


# --------------------------------------------------------------------------- #
# Individual checks
# --------------------------------------------------------------------------- #
def _ok(name: str, message: str, *, blocking: bool = True) -> PreflightCheck:
    return PreflightCheck(name, STATUS_PASS, message, "", blocking)


def _check_workspace(root: Path) -> tuple[PreflightCheck, bool]:
    label = root.name or "workspace"
    link = _symlink_component(root)
    if link is not None:
        where = "the workspace root" if link == _absolute_no_resolve(root) else "an ancestor directory"
        return (
            PreflightCheck(
                "workspace",
                STATUS_FAIL,
                f"{where} is a symlink ({link.name!r}); symlinked workspaces are refused",
                "use a real directory that is not reached through a symlink",
                True,
            ),
            False,
        )
    if not root.exists():
        return (
            PreflightCheck(
                "workspace",
                STATUS_FAIL,
                f"workspace root {label!r} does not exist",
                "create the workspace directory or fix the workspace path",
                True,
            ),
            False,
        )
    if not root.is_dir():
        return (
            PreflightCheck(
                "workspace",
                STATUS_FAIL,
                f"workspace root {label!r} is not a directory",
                "point the workspace root at a directory",
                True,
            ),
            False,
        )
    return _ok("workspace", f"workspace root {label!r} exists and is not a symlink"), True


def _check_writable(root: Path, output_rel: str | None, workspace_ok: bool, enabled: bool) -> PreflightCheck:
    if not enabled:
        return PreflightCheck("writable", STATUS_PASS, "writable check skipped", "", False)
    label = output_rel if output_rel else (root.name or "workspace")
    if not workspace_ok:
        return PreflightCheck(
            "writable",
            STATUS_FAIL,
            "output directory cannot be checked because the workspace is not usable",
            "fix the workspace check first",
            True,
        )
    target = root if output_rel is None else root / output_rel
    rel_parts = () if output_rel is None else PurePosixPath(output_rel).parts
    walk = root
    for part in rel_parts:
        walk = walk / part
        if walk.is_symlink():
            return PreflightCheck(
                "writable",
                STATUS_FAIL,
                f"output directory {label!r} is reached through a symlink ({part!r})",
                "use a real directory inside the workspace",
                True,
            )
    if not target.exists():
        return PreflightCheck(
            "writable",
            STATUS_FAIL,
            f"output directory {label!r} does not exist",
            "create the output directory",
            True,
        )
    if not target.is_dir():
        return PreflightCheck(
            "writable",
            STATUS_FAIL,
            f"output path {label!r} is not a directory",
            "point the output directory at a directory",
            True,
        )
    try:
        fd, probe = tempfile.mkstemp(prefix=_PROBE_WRITE_PREFIX, dir=target)
    except OSError:
        return PreflightCheck(
            "writable",
            STATUS_FAIL,
            f"output directory {label!r} is not writable",
            "grant write permission on the output directory",
            True,
        )
    os.close(fd)
    try:
        os.unlink(probe)
    except OSError:
        return PreflightCheck(
            "writable",
            STATUS_WARN,
            f"output directory {label!r} is writable but the probe file could not be removed",
            "remove leftover preflight probe files from the output directory",
            False,
        )
    return _ok("writable", f"output directory {label!r} is writable")


def _check_python(min_python: tuple[int, int]) -> PreflightCheck:
    current = (sys.version_info[0], sys.version_info[1])
    need = f"{min_python[0]}.{min_python[1]}"
    have = f"{current[0]}.{current[1]}"
    if current >= min_python:
        return _ok("python", f"Python {have} meets the minimum {need}")
    return PreflightCheck(
        "python",
        STATUS_FAIL,
        f"Python {have} is older than the minimum {need}",
        f"run animepipe with Python {need} or newer",
        True,
    )


def _check_tools(tools: tuple[str, ...], probe: bool, timeout_s: float) -> list[PreflightCheck]:
    checks: list[PreflightCheck] = []
    for tool in tools:
        exe = shutil.which(tool)
        if exe is None:
            checks.append(
                PreflightCheck(
                    f"tool:{tool}",
                    STATUS_FAIL,
                    f"required tool {tool!r} was not found on PATH",
                    f"install {tool} and make sure it is on PATH",
                    True,
                )
            )
            continue
        if not probe:
            checks.append(_ok(f"tool:{tool}", f"required tool {tool!r} found on PATH"))
            continue
        version = _probe_version(exe, timeout_s)
        if version is None:
            checks.append(
                PreflightCheck(
                    f"tool:{tool}",
                    STATUS_WARN,
                    f"required tool {tool!r} found on PATH but its version probe failed",
                    f"run '{tool} -version' by hand to confirm it works",
                    False,
                )
            )
        else:
            checks.append(_ok(f"tool:{tool}", f"required tool {tool!r} found on PATH: {version}"))
    return checks


def _check_disk(root: Path, min_free_mb: float, workspace_ok: bool) -> PreflightCheck:
    if not workspace_ok:
        return PreflightCheck(
            "disk_space",
            STATUS_FAIL,
            "free disk space cannot be measured because the workspace is not usable",
            "fix the workspace check first",
            True,
        )
    try:
        free_mb = shutil.disk_usage(root).free / _MB
    except OSError:
        return PreflightCheck(
            "disk_space",
            STATUS_FAIL,
            "free disk space could not be measured",
            "check that the workspace file system is mounted and readable",
            True,
        )
    shown = f"{free_mb:.1f} MB free, minimum {min_free_mb:g} MB"
    if free_mb >= min_free_mb:
        return _ok("disk_space", shown)
    return PreflightCheck(
        "disk_space",
        STATUS_FAIL,
        shown,
        "free up disk space or lower min_free_mb if the render is small",
        True,
    )


def _check_allow_paid(allow_paid: Any, config: Any) -> PreflightCheck:
    if not isinstance(allow_paid, bool):
        raise PreflightError(f"allow_paid must be a bool: {allow_paid!r}")
    config_paid = _allow_paid_from_config(config)
    if allow_paid or config_paid:
        source = "allow_paid argument" if allow_paid else "config"
        return PreflightCheck(
            "allow_paid",
            STATUS_FAIL,
            f"paid execution is enabled by the {source}; preflight is local and free only",
            "set allow_paid to False",
            True,
        )
    return _ok("allow_paid", "paid execution is disabled (allow_paid=False)")


def _check_required_paths(root: Path, rels: tuple[str, ...], workspace_ok: bool) -> list[PreflightCheck]:
    checks: list[PreflightCheck] = []
    for rel in rels:
        name = f"required_path:{rel}"
        if not workspace_ok:
            checks.append(
                PreflightCheck(
                    name,
                    STATUS_FAIL,
                    f"required path {rel!r} cannot be checked because the workspace is not usable",
                    "fix the workspace check first",
                    True,
                )
            )
            continue
        walk = root
        linked = False
        for part in PurePosixPath(rel).parts:
            walk = walk / part
            if walk.is_symlink():
                linked = True
                break
        if linked:
            checks.append(
                PreflightCheck(
                    name,
                    STATUS_FAIL,
                    f"required path {rel!r} is reached through a symlink",
                    "replace the symlink with the real file or directory",
                    True,
                )
            )
        elif not walk.exists():
            checks.append(
                PreflightCheck(
                    name,
                    STATUS_FAIL,
                    f"required path {rel!r} does not exist",
                    f"create {rel!r} inside the workspace",
                    True,
                )
            )
        else:
            checks.append(_ok(name, f"required path {rel!r} exists"))
    return checks


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def _build_report(checks: list[PreflightCheck]) -> PreflightReport:
    blocking = tuple(c.name for c in checks if c.blocking_failure)
    warnings = tuple(c.name for c in checks if c.status == STATUS_WARN or (c.status == STATUS_FAIL and not c.blocking))
    ready = not blocking
    passed = sum(1 for c in checks if c.status == STATUS_PASS)
    state = "ready" if ready else "not ready"
    plural_b = "" if len(blocking) == 1 else "s"
    plural_w = "" if len(warnings) == 1 else "s"
    summary = (
        f"preflight {state}: {len(checks)} checks, {passed} passed, "
        f"{len(blocking)} blocking failure{plural_b}, {len(warnings)} warning{plural_w}"
    )
    return PreflightReport(
        ready=ready,
        checks=tuple(checks),
        blocking_failures=blocking,
        warnings=warnings,
        summary=summary,
    )


def run_preflight(
    workspace_root: str | os.PathLike[str],
    *,
    required_tools: Iterable[str] = DEFAULT_REQUIRED_TOOLS,
    min_free_mb: float = DEFAULT_MIN_FREE_MB,
    check_writable: bool = True,
    output_dir: str | os.PathLike[str] | None = None,
    probe_versions: bool = False,
    probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    allow_paid: bool = False,
    config: Mapping[str, Any] | None = None,
    min_python: Sequence[int] = DEFAULT_MIN_PYTHON,
    required_paths: Iterable[str | os.PathLike[str]] | None = None,
) -> PreflightReport:
    """Run every pre-render readiness check and return a deterministic report.

    `output_dir` is a relative path inside the workspace (default: the workspace
    root itself). `config` is an optional project config mapping; if it sets
    `allow_paid` or `budget.allow_paid` to True the `allow_paid` check fails.
    """
    if not isinstance(workspace_root, (str, os.PathLike)):
        raise PreflightError("workspace_root must be a path")
    if isinstance(os.fspath(workspace_root), bytes):
        raise PreflightError("workspace_root must be a text path")
    if not os.fspath(workspace_root):
        raise PreflightError("workspace_root must not be empty")
    tools = _name_tuple(required_tools, "required_tools")
    free_mb = _number(min_free_mb, "min_free_mb")
    if not isinstance(check_writable, bool):
        raise PreflightError(f"check_writable must be a bool: {check_writable!r}")
    if not isinstance(probe_versions, bool):
        raise PreflightError(f"probe_versions must be a bool: {probe_versions!r}")
    timeout_s = _number(probe_timeout_s, "probe_timeout_s", allow_zero=False)
    py_min = _python_tuple(min_python)
    output_rel = None if output_dir is None else _relative_path(output_dir, "output_dir")
    rels = _required_path_tuple(required_paths)

    root = Path(os.fspath(workspace_root))
    checks: list[PreflightCheck] = []
    ws_check, workspace_ok = _check_workspace(root)
    checks.append(ws_check)
    checks.append(_check_writable(root, output_rel, workspace_ok, check_writable))
    checks.append(_check_python(py_min))
    checks.extend(_check_tools(tools, probe_versions, timeout_s))
    checks.append(_check_disk(root, free_mb, workspace_ok))
    checks.append(_check_allow_paid(allow_paid, config))
    checks.extend(_check_required_paths(root, rels, workspace_ok))
    return _build_report(checks)
