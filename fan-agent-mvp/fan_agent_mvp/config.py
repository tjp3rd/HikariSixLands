"""Configuration and path/bind safety guards for the Fan Agent Lean MVP.

Pure stdlib. Everything here fails closed: unsafe paths, non-localhost binds,
paid spend and auto-posting are refused with ConfigError.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

__all__ = [
    "DISPOSABLE_DIR_NAMES",
    "HIDDEN_CACHE_DIR_NAMES",
    "LOCALHOST_HOSTS",
    "ConfigError",
    "FanAgentConfig",
    "load_config",
    "save_config",
    "validate_durable_path",
    "validate_localhost_bind",
    "validate_windows_drop_folder",
]

DISPOSABLE_DIR_NAMES = frozenset({"build", "dist", "out", "coverage", "target"})
HIDDEN_CACHE_DIR_NAMES = frozenset({".cache", ".next", ".pytest_cache", "__pycache__"})
LOCALHOST_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

DEFAULT_KIOSK_HOST = "127.0.0.1"
DEFAULT_KIOSK_PORT = 3847
MIN_PORT = 1024
MAX_PORT = 65535

# Sub-directory defaults, relative to workspace_root.
_DIR_DEFAULTS: dict[str, tuple[str, ...]] = {
    "inbox_dir": ("story-watch", "inbox"),
    "processed_dir": ("story-watch", "processed"),
    "drafts_dir": ("drafts",),
    "clearance_dir": ("clearance",),
    "logs_dir": ("logs",),
    "kiosk_dir": ("kiosk",),
}

# Shell metacharacters that must never appear in a configured drop-folder string.
_SHELL_METACHARS = re.compile(r"[;&|\x60$<>]")


class ConfigError(ValueError):
    """Raised when configuration or a guarded path/bind is unsafe or invalid."""


def _coerce_path(path: Any, label: str) -> Path:
    if isinstance(path, Path):
        return path
    if isinstance(path, str):
        if not path:
            raise ConfigError(f"{label} must not be an empty path")
        return Path(path)
    raise ConfigError(f"{label} must be a pathlib.Path or str, got {type(path).__name__}")


def _is_hidden_cache(part: str) -> bool:
    return part in HIDDEN_CACHE_DIR_NAMES or (part.startswith(".") and part not in {".", ".."})


def _check_components(parts: tuple[str, ...], label: str) -> None:
    for part in parts:
        if part in DISPOSABLE_DIR_NAMES:
            raise ConfigError(
                f"{label} uses disposable directory '{part}' "
                "(build/dist/out/coverage/target are not durable)"
            )
        if _is_hidden_cache(part):
            raise ConfigError(f"{label} uses hidden cache directory '{part}'")


def _existing_prefixes(path: Path) -> list[Path]:
    """Return every prefix of path from the filesystem root (or start) down."""
    parts = path.parts
    prefixes: list[Path] = []
    if path.is_absolute():
        current = Path(parts[0])
        prefixes.append(current)
        rest = parts[1:]
    else:
        current = Path()
        rest = parts
    for part in rest:
        current = current / part if current.parts else Path(part)
        prefixes.append(current)
    return prefixes


def _check_no_symlink(path: Path, label: str) -> None:
    for prefix in _existing_prefixes(path):
        if prefix.is_symlink():
            raise ConfigError(f"{label} traverses a symlink at {str(prefix)!r}")


def validate_durable_path(path: Path) -> Path:
    """Return path resolved, or raise ConfigError.

    Refuses '..' components (before resolving), any existing symlink in any
    prefix of the path, disposable output directories and hidden caches.
    """
    raw = _coerce_path(path, "path")
    raw_text = os.fspath(raw)
    if "\x00" in raw_text:
        raise ConfigError("path contains a NUL byte")
    if ".." in raw.parts:
        raise ConfigError(f"path contains '..' component: {raw_text!r}")

    _check_components(raw.parts, f"path {raw_text!r}")
    _check_no_symlink(raw, f"path {raw_text!r}")

    # Relative paths are anchored at the current directory; check it without resolving.
    if not raw.is_absolute():
        cwd = Path.cwd()
        _check_no_symlink(cwd, "current directory")
        _check_no_symlink(cwd / raw, f"path {raw_text!r}")

    resolved = raw.resolve(strict=False)
    _check_components(resolved.parts, f"resolved path {str(resolved)!r}")
    _check_no_symlink(resolved, f"resolved path {str(resolved)!r}")
    return resolved


def validate_localhost_bind(host: str, port: int) -> tuple[str, int]:
    """Allow only loopback hosts and unprivileged ports; else raise ConfigError."""
    if not isinstance(host, str):
        raise ConfigError(f"kiosk host must be a string, got {type(host).__name__}")
    if host not in LOCALHOST_HOSTS:
        raise ConfigError(
            f"kiosk host {host!r} refused: only 127.0.0.1, localhost or ::1 are allowed"
        )
    if isinstance(port, bool) or not isinstance(port, int):
        raise ConfigError(f"kiosk port must be an integer, got {type(port).__name__}")
    if not (MIN_PORT <= port <= MAX_PORT):
        raise ConfigError(f"kiosk port {port} out of range {MIN_PORT}..{MAX_PORT}")
    return host, port


def validate_windows_drop_folder(value: str | None) -> str | None:
    """Validate the configured Windows drop-folder string (never touched on disk)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(
            f"windows_drop_folder must be a string or null, got {type(value).__name__}"
        )
    if not value.strip():
        raise ConfigError("windows_drop_folder must not be empty or whitespace")
    for ch in value:
        if ord(ch) < 32 or ord(ch) == 127:
            raise ConfigError("windows_drop_folder contains control characters")
    match = _SHELL_METACHARS.search(value)
    if match:
        raise ConfigError(f"windows_drop_folder contains shell metacharacter {match.group(0)!r}")
    return value


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{label} must be a boolean, got {type(value).__name__}")
    return value


@dataclass(frozen=True)
class FanAgentConfig:
    """Immutable Lean MVP configuration. Local-only, $0, draft-only."""

    workspace_root: Path
    inbox_dir: Path | None = None
    processed_dir: Path | None = None
    drafts_dir: Path | None = None
    clearance_dir: Path | None = None
    logs_dir: Path | None = None
    kiosk_dir: Path | None = None
    windows_drop_folder: str | None = None
    kiosk_host: str = DEFAULT_KIOSK_HOST
    kiosk_port: int = DEFAULT_KIOSK_PORT
    allow_paid: bool = False
    auto_post: bool = False
    beta_tipping_visible: bool = False

    def __post_init__(self) -> None:
        set_ = object.__setattr__
        root = validate_durable_path(self.workspace_root)
        set_(self, "workspace_root", root)
        for name, rel in _DIR_DEFAULTS.items():
            value = getattr(self, name)
            if value is None:
                value = root.joinpath(*rel)
            else:
                value = _coerce_path(value, name)
                if not value.is_absolute():
                    value = root / value
            set_(self, name, validate_durable_path(value))

        set_(self, "windows_drop_folder", validate_windows_drop_folder(self.windows_drop_folder))
        host, port = validate_localhost_bind(self.kiosk_host, self.kiosk_port)
        set_(self, "kiosk_host", host)
        set_(self, "kiosk_port", port)

        if _require_bool(self.allow_paid, "allow_paid"):
            raise ConfigError("Paid spend is disabled in Lean MVP ($0 rule)")
        if _require_bool(self.auto_post, "auto_post"):
            raise ConfigError("Auto-posting is permanently disabled; draft-only mode required")
        _require_bool(self.beta_tipping_visible, "beta_tipping_visible")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            data[f.name] = str(value) if isinstance(value, Path) else value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FanAgentConfig:
        if not isinstance(data, dict):
            raise ConfigError(f"config data must be an object, got {type(data).__name__}")
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ConfigError(f"unknown config keys: {', '.join(unknown)}")
        if "workspace_root" not in data:
            raise ConfigError("config is missing required key 'workspace_root'")
        kwargs: dict[str, Any] = {}
        for key, value in data.items():
            if key == "workspace_root" or key in _DIR_DEFAULTS:
                if value is None:
                    if key == "workspace_root":
                        raise ConfigError("workspace_root must not be null")
                    kwargs[key] = None
                else:
                    kwargs[key] = _coerce_path(value, key)
            else:
                kwargs[key] = value
        return cls(**kwargs)


def load_config(path: Path) -> FanAgentConfig:
    """Load a JSON config file (path itself must be durable and not a symlink)."""
    target = validate_durable_path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {str(target)!r}: {exc.strerror}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config {str(target)!r} is not valid JSON: {exc.msg}") from exc
    return FanAgentConfig.from_dict(data)


def save_config(config: FanAgentConfig, path: Path) -> Path:
    """Atomically write config as JSON to path (temp file + replace)."""
    if not isinstance(config, FanAgentConfig):
        raise ConfigError("save_config expects a FanAgentConfig")
    target = validate_durable_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.tmp-{os.getpid()}")
    payload = json.dumps(config.to_dict(), indent=2, sort_keys=True) + "\n"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except OSError as exc:
        if tmp.exists():
            tmp.unlink()
        raise ConfigError(f"cannot write config {str(target)!r}: {exc.strerror}") from exc
    return target
