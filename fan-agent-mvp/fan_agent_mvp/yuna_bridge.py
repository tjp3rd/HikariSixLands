"""Read-only Yuna handoff bridge for the 30Tics Fan Agent Lean MVP.

Pure standard library. The bridge builds the manifest that crosses from the
local pipeline into Yuna's drafting lane. It fails closed: every path handed
over must live strictly inside ``config.workspace_root`` and must not touch
raw lore, secrets, wallets, seeds or Windows locations, and no artifact with
blocked voice audio or C2PA metadata may cross. The resulting manifest is
always read-only: Yuna can never publish, spend, reach LEO's Windows machine
or read raw lore through it.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fan_agent_mvp.config import FanAgentConfig
from fan_agent_mvp.schemas import (
    AudioMode,
    MediaArtifact,
    SchemaError,
    YunaHandoffManifest,
)

__all__ = [
    "FORBIDDEN_PATH_TOKENS",
    "YunaBoundaryError",
    "assert_yuna_read_only",
    "build_yuna_handoff",
    "load_yuna_handoff",
    "write_yuna_handoff",
]


class YunaBoundaryError(PermissionError):
    """Raised when something would cross or weaken Yuna's read-only boundary."""


FORBIDDEN_PATH_TOKENS = (
    "lore-raw",
    "private-lore",
    "secrets",
    ".env",
    "wallet",
    "seed",
    "C:\\",
    "c:\\",
)

_FORBIDDEN_LOWER = tuple(token.lower() for token in FORBIDDEN_PATH_TOKENS)
# A Windows drive designator such as ``C:`` or ``d:/``.
_WINDOWS_DRIVE_RE = re.compile(r"(?:^|[^A-Za-z0-9])[A-Za-z]:")

# The five read-only boundary invariants: (attribute, required value).
_BOUNDARY_INVARIANTS: tuple[tuple[str, bool], ...] = (
    ("read_only_boundary", True),
    ("can_publish", False),
    ("can_spend", False),
    ("can_access_windows", False),
    ("can_access_lore_raw", False),
)


def _coerce_path(value: Any, label: str) -> Path:
    if isinstance(value, Path):
        return value
    if isinstance(value, str):
        if not value.strip():
            raise YunaBoundaryError(f"{label} must not be an empty path")
        return Path(value)
    raise YunaBoundaryError(
        f"{label} must be a pathlib.Path or str, got {type(value).__name__}"
    )


def _check_path_text(text: str, label: str) -> None:
    if "\x00" in text:
        raise YunaBoundaryError(f"{label} contains a NUL byte")
    lowered = text.lower()
    for token in _FORBIDDEN_LOWER:
        if token in lowered:
            raise YunaBoundaryError(
                f"{label} contains forbidden path token {token!r}; refused at Yuna boundary"
            )
    if "\\" in text or _WINDOWS_DRIVE_RE.search(text):
        raise YunaBoundaryError(
            f"{label} looks like a Windows path; refused at Yuna boundary"
        )


def _existing_prefixes(path: Path) -> list[Path]:
    parts = path.parts
    prefixes: list[Path] = []
    rest = parts
    current = Path()
    if path.is_absolute():
        current = Path(parts[0])
        prefixes.append(current)
        rest = parts[1:]
    for part in rest:
        current = current / part if current.parts else Path(part)
        prefixes.append(current)
    return prefixes


def _check_no_symlink(path: Path, label: str) -> None:
    for prefix in _existing_prefixes(path):
        if prefix.is_symlink():
            raise YunaBoundaryError(f"{label} traverses a symlink at {str(prefix)!r}")


def _validate_boundary_path(value: Any, root: Path, label: str) -> Path:
    """Return the resolved path if it lies strictly inside ``root``, else raise."""
    raw = _coerce_path(value, label)
    text = os.fspath(raw)
    _check_path_text(text, label)
    if ".." in raw.parts:
        raise YunaBoundaryError(f"{label} contains '..' path traversal: {text!r}")

    candidate = raw if raw.is_absolute() else root / raw
    _check_no_symlink(candidate, label)
    resolved = candidate.resolve(strict=False)
    _check_path_text(str(resolved), f"resolved {label}")
    _check_no_symlink(resolved, f"resolved {label}")

    if resolved == root or not resolved.is_relative_to(root):
        raise YunaBoundaryError(
            f"{label} {text!r} is outside workspace_root {str(root)!r}; "
            "refused at Yuna boundary"
        )
    return resolved


def _check_artifact_safe(artifact: MediaArtifact, index: int) -> None:
    if artifact.audio_mode == AudioMode.BLOCKED_VOICE:
        raise YunaBoundaryError(
            f"artifacts[{index}] ({artifact.artifact_id}) has blocked_voice audio; "
            "unsafe artifact refused at Yuna boundary"
        )
    if artifact.has_c2pa is True:
        raise YunaBoundaryError(
            f"artifacts[{index}] ({artifact.artifact_id}) carries C2PA metadata; "
            "unsafe artifact refused at Yuna boundary"
        )


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_yuna_handoff(
    config: FanAgentConfig,
    *,
    drop_id: str,
    batch_id: str,
    artifacts: list[MediaArtifact],
    sha256sums_path: Path,
    clearance_sheet_path: Path,
    logs_path: Path,
) -> YunaHandoffManifest:
    """Build a read-only Yuna handoff manifest, failing closed on any violation."""
    if not isinstance(config, FanAgentConfig):
        raise YunaBoundaryError("config must be a FanAgentConfig")
    root = Path(config.workspace_root).resolve(strict=False)

    if isinstance(artifacts, (str, bytes)) or not isinstance(artifacts, Sequence):
        raise YunaBoundaryError("artifacts must be a list of MediaArtifact objects")
    items = list(artifacts)
    for index, artifact in enumerate(items):
        if not isinstance(artifact, MediaArtifact):
            raise YunaBoundaryError(f"artifacts[{index}] must be a MediaArtifact")

    resolved_artifacts: list[MediaArtifact] = []
    for index, artifact in enumerate(items):
        out = _validate_boundary_path(
            artifact.output_path, root, f"artifacts[{index}].output_path"
        )
        src = _validate_boundary_path(
            artifact.source_path, root, f"artifacts[{index}].source_path"
        )
        _check_artifact_safe(artifact, index)
        resolved_artifacts.append(
            MediaArtifact.from_dict(
                {**artifact.to_dict(), "output_path": str(out), "source_path": str(src)}
            )
        )

    sums = _validate_boundary_path(sha256sums_path, root, "sha256sums_path")
    sheet = _validate_boundary_path(clearance_sheet_path, root, "clearance_sheet_path")
    logs = _validate_boundary_path(logs_path, root, "logs_path")

    try:
        manifest = YunaHandoffManifest(
            drop_id=drop_id,
            batch_id=batch_id,
            created_at_utc=_utc_now_iso(),
            artifacts=tuple(resolved_artifacts),
            sha256sums_path=str(sums),
            clearance_sheet_path=str(sheet),
            logs_path=str(logs),
            read_only_boundary=True,
            can_publish=False,
            can_spend=False,
            can_access_windows=False,
            can_access_lore_raw=False,
        )
    except SchemaError as exc:
        raise YunaBoundaryError(f"invalid Yuna handoff manifest: {exc}") from exc
    assert_yuna_read_only(manifest)
    return manifest


def assert_yuna_read_only(manifest: YunaHandoffManifest) -> None:
    """Assert all five read-only boundary invariants; raise YunaBoundaryError otherwise."""
    if not isinstance(manifest, YunaHandoffManifest):
        raise YunaBoundaryError("manifest must be a YunaHandoffManifest")
    for name, required in _BOUNDARY_INVARIANTS:
        value = getattr(manifest, name)
        if value is not required:
            raise YunaBoundaryError(
                f"Yuna boundary violated: {name} must be {required}, got {value!r}"
            )


def _manifest_paths(manifest: YunaHandoffManifest) -> list[tuple[str, str]]:
    paths = [
        ("sha256sums_path", manifest.sha256sums_path),
        ("clearance_sheet_path", manifest.clearance_sheet_path),
        ("logs_path", manifest.logs_path),
    ]
    for index, artifact in enumerate(manifest.artifacts):
        paths.append((f"artifacts[{index}].output_path", artifact.output_path))
        paths.append((f"artifacts[{index}].source_path", artifact.source_path))
    return paths


def _verify_manifest_contents(manifest: YunaHandoffManifest) -> None:
    """Re-check boundary invariants, artifact safety and path text of a manifest."""
    assert_yuna_read_only(manifest)
    for index, artifact in enumerate(manifest.artifacts):
        _check_artifact_safe(artifact, index)
    for label, text in _manifest_paths(manifest):
        _check_path_text(text, label)
        if ".." in Path(text).parts:
            raise YunaBoundaryError(f"{label} contains '..' path traversal: {text!r}")


def write_yuna_handoff(manifest: YunaHandoffManifest, output_path: Path) -> Path:
    """Atomically write a verified manifest as JSON; return the written path."""
    _verify_manifest_contents(manifest)
    target = _coerce_path(output_path, "output_path")
    _check_path_text(os.fspath(target), "output_path")
    if ".." in target.parts:
        raise YunaBoundaryError(
            f"output_path contains '..' path traversal: {os.fspath(target)!r}"
        )
    if target.is_symlink():
        raise YunaBoundaryError(f"output_path is a symlink: {os.fspath(target)!r}")
    _check_no_symlink(target.parent, "output_path parent")

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    payload = json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except OSError as exc:
        if tmp.exists():
            tmp.unlink()
        raise YunaBoundaryError(
            f"cannot write Yuna handoff {str(target)!r}: {exc.strerror}"
        ) from exc
    return target


def load_yuna_handoff(path: Path) -> YunaHandoffManifest:
    """Load a manifest JSON with strict schema and boundary validation."""
    target = _coerce_path(path, "path")
    _check_path_text(os.fspath(target), "path")
    if ".." in target.parts:
        raise YunaBoundaryError(
            f"handoff path contains '..' path traversal: {os.fspath(target)!r}"
        )
    if target.is_symlink():
        raise YunaBoundaryError(f"handoff path is a symlink: {os.fspath(target)!r}")
    _check_no_symlink(target.parent, "handoff path parent")
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise YunaBoundaryError(
            f"cannot read Yuna handoff {str(target)!r}: {exc.strerror}"
        ) from exc
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise YunaBoundaryError(f"Yuna handoff {str(target)!r} is not valid JSON") from exc
    if not isinstance(data, dict):
        raise YunaBoundaryError("Yuna handoff JSON must be an object")
    try:
        manifest = YunaHandoffManifest.from_dict(data)
    except SchemaError as exc:
        raise YunaBoundaryError(f"invalid Yuna handoff manifest: {exc}") from exc
    _verify_manifest_contents(manifest)
    return manifest
