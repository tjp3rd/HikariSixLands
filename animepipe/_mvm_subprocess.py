"""Shared offline subprocess, env-scrubbing, and path-safety helpers for MVM.

Used by HubertFA, MFA, and headless Blender launchers so that:
- Secrets from the parent environment (e.g. KLING_ACCESS_KEY, *_TOKEN,
  AWS_SECRET_ACCESS_KEY) never reach child processes.
- Captured stdout/stderr are strictly bounded in memory.
- Timeouts kill the entire process tree (POSIX process group killpg;
  Windows CREATE_NEW_PROCESS_GROUP + taskkill /T /F) and never hang on
  an unbounded communicate().
- Symlinked intermediate directories between a work/temp root and an
  output artifact are rejected fail-closed.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_OUTPUT_BYTES = 2 * 1024 * 1024
DEFAULT_DRAIN_TIMEOUT_S = 5.0

# Explicit environment allowlist passed to MVM child processes.
# Each entry is required for local offline tool execution and carries no secrets:
# - PATH: locate tool binaries and runtime shared libraries.
# - HOME: user home directory for tool config/cache lookup (Blender, MFA, git).
# - LANG, LANGUAGE (+ LC_* prefix): UTF-8 locale and text encoding.
# - TMPDIR, TMP, TEMP: scratch temporary directories.
# - SYSTEMROOT, COMSPEC, PATHEXT, WINDIR: Windows OS runtime and executable lookup.
# - USERPROFILE, APPDATA, LOCALAPPDATA: Windows user profile and app data paths.
# - XDG_RUNTIME_DIR, XDG_CONFIG_HOME, XDG_CACHE_HOME: POSIX XDG runtime/cache dirs.
ALLOWED_BASE_ENV_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "LANG",
        "LANGUAGE",
        "TMPDIR",
        "TMP",
        "TEMP",
        "SYSTEMROOT",
        "COMSPEC",
        "PATHEXT",
        "WINDIR",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
    }
)


def _is_allowed_env_key(key: str, extra: frozenset[str]) -> bool:
    if key in ALLOWED_BASE_ENV_KEYS or key in extra:
        return True
    upper = key.upper() if os.name == "nt" else key
    if upper in ALLOWED_BASE_ENV_KEYS or upper in extra:
        return True
    if key.startswith("LC_") and len(key) <= 32:
        return True
    return False


def scrubbed_env(
    *,
    extra_allowed: Iterable[str] = (),
    overrides: Mapping[str, str] | None = None,
    prepend_path: Sequence[str | Path] = (),
    source_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a minimal allowlisted environment for an offline child process."""
    src = os.environ if source_env is None else source_env
    extra = frozenset(extra_allowed)
    env: dict[str, str] = {}
    for key, value in src.items():
        if _is_allowed_env_key(key, extra):
            env[key] = value
    if prepend_path:
        parts: list[str] = []
        for entry in prepend_path:
            text = str(entry)
            if text and text not in parts:
                parts.append(text)
        existing_path = env.get("PATH") or env.get("Path") or ""
        if existing_path:
            parts.append(existing_path)
        env["PATH"] = os.pathsep.join(parts)
    if overrides:
        for key, value in overrides.items():
            env[key] = value
    return env


@dataclass(frozen=True)
class BoundedSubprocessResult:
    returncode: int
    stdout_bytes: bytes
    stderr_bytes: bytes
    stdout_truncated: bool = False
    stderr_truncated: bool = False

    @property
    def stdout(self) -> str:
        return self.stdout_bytes.decode("utf-8", errors="replace")

    @property
    def stderr(self) -> str:
        return self.stderr_bytes.decode("utf-8", errors="replace")


class SubprocessTimeoutError(TimeoutError):
    """Raised when a bounded subprocess exceeds timeout_s."""

    def __init__(
        self,
        command: Sequence[str],
        timeout_s: float,
        *,
        stdout_bytes: bytes = b"",
        stderr_bytes: bytes = b"",
        stdout_truncated: bool = False,
        stderr_truncated: bool = False,
    ) -> None:
        self.command = tuple(command)
        self.timeout_s = timeout_s
        self.stdout_bytes = stdout_bytes
        self.stderr_bytes = stderr_bytes
        self.stdout_truncated = stdout_truncated
        self.stderr_truncated = stderr_truncated
        super().__init__(f"command timed out after {timeout_s:g} s")

    @property
    def stdout(self) -> str:
        return self.stdout_bytes.decode("utf-8", errors="replace")

    @property
    def stderr(self) -> str:
        return self.stderr_bytes.decode("utf-8", errors="replace")


class _BoundedTailBuffer:
    """Keep at most max_bytes of the tail of a byte stream."""

    def __init__(self, max_bytes: int) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        self.max_bytes = max_bytes
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self.truncated = False

    def append(self, chunk: bytes) -> None:
        if not chunk:
            return
        if len(chunk) >= self.max_bytes:
            self._chunks.clear()
            self._chunks.append(chunk[-self.max_bytes :])
            self._size = self.max_bytes
            self.truncated = True
            return
        self._chunks.append(chunk)
        self._size += len(chunk)
        while self._size > self.max_bytes:
            overflow = self._size - self.max_bytes
            head = self._chunks[0]
            if len(head) <= overflow:
                self._chunks.popleft()
                self._size -= len(head)
            else:
                self._chunks[0] = head[overflow:]
                self._size -= overflow
            self.truncated = True

    def value(self) -> bytes:
        return b"".join(self._chunks)


def _drain_stream(stream, buf: _BoundedTailBuffer) -> None:
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            buf.append(chunk)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _resolve_taskkill() -> str:
    sysroot = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR")
    if sysroot:
        candidate = Path(sysroot) / "System32" / "taskkill.exe"
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("taskkill")
    return str(Path(found).resolve()) if found else "taskkill"


def kill_process_tree(
    proc: subprocess.Popen[bytes],
    *,
    drain_timeout_s: float = DEFAULT_DRAIN_TIMEOUT_S,
) -> None:
    """Terminate a subprocess and all of its descendant processes."""
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
    elif os.name == "nt":
        try:
            subprocess.run(
                [_resolve_taskkill(), "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=drain_timeout_s,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass


def run_bounded_subprocess(
    command: Sequence[str],
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str],
    timeout_s: float,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    drain_timeout_s: float = DEFAULT_DRAIN_TIMEOUT_S,
) -> BoundedSubprocessResult:
    """Run a child process with bounded stdout/stderr capture and tree kill on timeout."""
    popen_kwargs: dict[str, object] = {
        "shell": False,
        "cwd": None if cwd is None else str(cwd),
        "env": dict(env),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True
    elif os.name == "nt":
        popen_kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )

    proc = subprocess.Popen(list(command), **popen_kwargs)  # type: ignore[arg-type]
    out_buf = _BoundedTailBuffer(max_output_bytes)
    err_buf = _BoundedTailBuffer(max_output_bytes)
    t_out = threading.Thread(
        target=_drain_stream, args=(proc.stdout, out_buf), daemon=True
    )
    t_err = threading.Thread(
        target=_drain_stream, args=(proc.stderr, err_buf), daemon=True
    )
    t_out.start()
    t_err.start()

    try:
        returncode = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        kill_process_tree(proc, drain_timeout_s=drain_timeout_s)
        try:
            proc.wait(timeout=drain_timeout_s)
        except subprocess.TimeoutExpired:
            pass
        t_out.join(timeout=drain_timeout_s)
        t_err.join(timeout=drain_timeout_s)
        raise SubprocessTimeoutError(
            command,
            timeout_s,
            stdout_bytes=out_buf.value(),
            stderr_bytes=err_buf.value(),
            stdout_truncated=out_buf.truncated,
            stderr_truncated=err_buf.truncated,
        ) from exc
    except BaseException:
        kill_process_tree(proc, drain_timeout_s=drain_timeout_s)
        try:
            proc.wait(timeout=drain_timeout_s)
        except subprocess.TimeoutExpired:
            pass
        t_out.join(timeout=drain_timeout_s)
        t_err.join(timeout=drain_timeout_s)
        raise

    t_out.join(timeout=drain_timeout_s)
    t_err.join(timeout=drain_timeout_s)
    return BoundedSubprocessResult(
        returncode=returncode,
        stdout_bytes=out_buf.value(),
        stderr_bytes=err_buf.value(),
        stdout_truncated=out_buf.truncated,
        stderr_truncated=err_buf.truncated,
    )


def check_no_symlink_in_path(
    root: Path,
    target: Path,
    *,
    check_target: bool = True,
) -> None:
    """Reject any symlink at root, between root and target, or at target."""
    root_abs = Path(os.path.abspath(root))
    target_abs = Path(os.path.abspath(target))
    try:
        rel = target_abs.relative_to(root_abs)
    except ValueError as exc:
        raise ValueError(
            f"path {str(target)!r} escapes root {str(root)!r}"
        ) from exc
    if root_abs.is_symlink():
        raise ValueError(f"root directory is a symbolic link: {str(root_abs)!r}")
    cur = root_abs
    parts = rel.parts if check_target else rel.parts[:-1]
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"symbolic link not allowed in path: {str(cur)!r}")


def resolve_executable(
    name: str, *, env: Mapping[str, str] | None = None
) -> Path | None:
    """Resolve an executable name to an absolute path."""
    path_var = None if env is None else env.get("PATH")
    found = shutil.which(name, path=path_var)
    if found is None:
        return None
    return Path(found).resolve()
