"""One-command workspace bootstrapper for a clean, deterministic, $0-local animepipe project.

init_project_workspace(spec_or_root) creates a portable project directory tree:

    <target_dir>/
        animepipe.project.json     project config (allow_paid is always false)
        README.md                  short workspace guide
        contracts/
            sample_shot/           starter ShotContract, BeatSheet and AssetPack
                                   (only when include_sample_pack is true)
        assets/
        runs/
        exports/
        docs/

spec_or_root may be a ProjectInitSpec, a mapping of spec fields, or a target
directory path (str or Path). When a path is given, the remaining keyword
arguments build the spec.

Safety and determinism rules:
- allow_paid=True is always refused: the project config enforces a $0 ceiling.
- The target directory and every existing ancestor are checked with
  is_symlink() before any resolve(), and '..' components are refused, so the
  bootstrap never writes through a symlink or escapes the target.
- Existing managed paths inside the workspace are also checked for symlinks
  before being read or written, and the whole plan is checked before any
  write happens.
- Idempotent when overwrite=False: existing files are left untouched and
  reported in skipped_files. With overwrite=True, managed files whose content
  differs from the template are rewritten and reported in overwritten_files.
- Every written file is deterministic UTF-8 text with LF line endings and no
  timestamps, absolute paths or host paths, so two bootstraps with the same
  spec at different locations produce byte-identical trees. The result's
  fingerprint_sha256 is the SHA-256 of the canonical JSON of the sorted
  managed file paths and their content digests as they exist after the call.
- All reported paths are target-relative POSIX paths.

Standard library plus existing animepipe contract builders only; offline, $0.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path, PureWindowsPath
from typing import Any

from animepipe.contract.scaffold import (
    ASSET_PACK_DIRNAME,
    ASSET_PACK_FILENAME,
    BEAT_SHEET_FILENAME,
    SHEET_FILENAME,
    SHOT_CONTRACT_FILENAME,
    SLOT_CATEGORIES,
    SUPPORTED_ROUTES,
    build_asset_pack_sheet,
    build_beat_sheet,
    build_shot_contract,
)

PROJECT_CONFIG_FILENAME = "animepipe.project.json"
PROJECT_CONFIG_FORMAT = "animepipe-project-config"
LEGACY_PROJECT_CONFIG_FORMAT = "animepipe-project"
PROJECT_CONFIG_VERSION = 1
README_FILENAME = "README.md"
WORKSPACE_DIRS: tuple[str, ...] = ("assets", "contracts", "docs", "exports", "runs")
SAMPLE_SHOT_DIR = "contracts/sample_shot"
SAMPLE_SHOT_ID = "sample_shot"

_MAX_PROJECT_NAME = 64

__all__ = [
    "PROJECT_CONFIG_FILENAME",
    "LEGACY_PROJECT_CONFIG_FORMAT",
    "PROJECT_CONFIG_FORMAT",
    "PROJECT_CONFIG_VERSION",
    "README_FILENAME",
    "SAMPLE_SHOT_DIR",
    "WORKSPACE_DIRS",
    "ProjectInitError",
    "ProjectInitResult",
    "ProjectInitSpec",
    "init_project_workspace",
]


class ProjectInitError(ValueError):
    """Raised when a project bootstrap spec, path or existing workspace is invalid."""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class ProjectInitSpec:
    """Validated bootstrap settings. target_dir is the workspace root to create."""

    target_dir: str | Path
    project_name: str | None = None
    fps: int = 24
    width: int = 1920
    height: int = 1080
    route: str = "PuppetRoute"
    allow_paid: bool = False
    include_sample_pack: bool = True
    overwrite: bool = False

    def __post_init__(self) -> None:
        target = self.target_dir
        if isinstance(target, Path):
            target = str(target)
        if not isinstance(target, str) or not target.strip():
            raise ProjectInitError("target_dir must be a non-empty path")
        if "\x00" in target:
            raise ProjectInitError("target_dir must not contain NUL")
        if ".." in Path(target).parts or ".." in PureWindowsPath(target).parts:
            raise ProjectInitError("target_dir must not contain '..' components")
        if self.project_name is not None:
            _validate_project_name(self.project_name)
        if not _is_int(self.fps) or not 1 <= self.fps <= 120:
            raise ProjectInitError("fps must be an integer between 1 and 120")
        for name in ("width", "height"):
            value = getattr(self, name)
            if not _is_int(value) or value < 2 or value % 2 != 0:
                raise ProjectInitError(f"{name} must be an even integer of at least 2")
        if self.route not in SUPPORTED_ROUTES:
            raise ProjectInitError(
                f"route must be one of {', '.join(SUPPORTED_ROUTES)}: {self.route!r}"
            )
        for name in ("allow_paid", "include_sample_pack", "overwrite"):
            if not isinstance(getattr(self, name), bool):
                raise ProjectInitError(f"{name} must be a boolean")
        if self.allow_paid:
            raise ProjectInitError("allow_paid=True is refused: animepipe projects run $0-local")

    def to_dict(self) -> dict[str, Any]:
        return {
            "allow_paid": self.allow_paid,
            "fps": self.fps,
            "height": self.height,
            "include_sample_pack": self.include_sample_pack,
            "overwrite": self.overwrite,
            "project_name": self.project_name,
            "route": self.route,
            "target_dir": str(self.target_dir),
            "width": self.width,
        }


@dataclass(frozen=True)
class ProjectInitResult:
    """Summary of one bootstrap. All paths are target-relative POSIX paths."""

    project_name: str
    project_config_path: str
    created_directories: tuple[str, ...]
    created_files: tuple[str, ...]
    overwritten_files: tuple[str, ...]
    skipped_files: tuple[str, ...]
    fingerprint_sha256: str

    @property
    def changed(self) -> bool:
        return bool(self.created_directories or self.created_files or self.overwritten_files)

    def to_dict(self) -> dict[str, Any]:
        return {
            "changed": self.changed,
            "created_directories": list(self.created_directories),
            "created_files": list(self.created_files),
            "fingerprint_sha256": self.fingerprint_sha256,
            "overwritten_files": list(self.overwritten_files),
            "project_config_path": self.project_config_path,
            "project_name": self.project_name,
            "skipped_files": list(self.skipped_files),
        }


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _json_text(doc: Mapping[str, Any]) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _check_no_symlink_ancestors(target: Path) -> None:
    """Refuse when target or any existing ancestor is a symlink (checked before resolve)."""
    current = target
    while True:
        if current.is_symlink():
            label = current.name or str(current)
            raise ProjectInitError(f"refusing symlink in target path: {label!r}")
        parent = current.parent
        if parent == current:
            return
        current = parent


def _safe_child(root: Path, rel: str) -> Path:
    """Return root/rel after refusing any symlink on the way (root itself included)."""
    if root.is_symlink():
        raise ProjectInitError(f"refusing symlink target directory: {root.name!r}")
    current = root
    for part in rel.split("/"):
        current = current / part
        if current.is_symlink():
            raise ProjectInitError(f"refusing symlink inside workspace: {rel!r}")
    return current


def _validate_project_name(name: Any) -> str:
    """Return name if it is a safe display name: 1-64 printable characters, starting
    with a letter or digit, with no path separators."""
    if not isinstance(name, str) or not name or len(name) > _MAX_PROJECT_NAME:
        raise ProjectInitError("project_name must be a string of 1-64 characters")
    if not name[0].isalnum():
        raise ProjectInitError("project_name must start with a letter or digit")
    if "/" in name or "\\" in name or not name.isprintable():
        raise ProjectInitError("project_name must be printable and contain no path separators")
    return name


def _default_project_name(root: Path) -> str:
    name = root.name
    if not name:
        name = root.resolve().name
    cleaned = re.sub(r"[^A-Za-z0-9 _.-]", "_", name).strip(" _.-")
    cleaned = cleaned[:_MAX_PROJECT_NAME]
    if not cleaned:
        return "animepipe_project"
    try:
        return _validate_project_name(cleaned)
    except ProjectInitError:
        return "animepipe_project"


def _readme_text(project_name: str, include_sample_pack: bool) -> str:
    q = chr(96)

    def code(text: str) -> str:
        return q + text + q

    lines = [
        f"# {project_name}",
        "",
        "An animepipe project workspace created by the project bootstrapper.",
        "",
        "## Layout",
        "",
        f"- {code(PROJECT_CONFIG_FILENAME)}: project settings. Paid providers stay off"
        f" ({code('allow_paid')} is false).",
        f"- {code('contracts/')}: ShotContract, BeatSheet and AssetPack JSON files.",
        f"- {code('assets/')}: source art, audio and reference files.",
        f"- {code('runs/')}: per-run working output.",
        f"- {code('exports/')}: finished deliverables.",
        f"- {code('docs/')}: project notes.",
        "",
    ]
    if include_sample_pack:
        lines += [
            "## Starter shot",
            "",
            f"{code(SAMPLE_SHOT_DIR + '/')} holds a starter ShotContract, BeatSheet and AssetPack.",
            "Copy it, rename the shot id, and edit it to plan your own shots.",
            "",
        ]
    lines += [
        "## Cost",
        "",
        "This workspace is set up for $0 local rendering. Do not enable paid providers",
        "without an explicit approval.",
        "",
    ]
    return "\n".join(lines)


def _planned_dirs(include_sample_pack: bool) -> list[str]:
    dirs = list(WORKSPACE_DIRS)
    if include_sample_pack:
        dirs.append(SAMPLE_SHOT_DIR)
        dirs.append(f"{SAMPLE_SHOT_DIR}/{ASSET_PACK_DIRNAME}")
        for category in SLOT_CATEGORIES:
            dirs.append(f"{SAMPLE_SHOT_DIR}/{ASSET_PACK_DIRNAME}/{category}")
    return sorted(dirs)


def _planned_files(spec: ProjectInitSpec, project_name: str) -> dict[str, str]:
    # Written in the project_config schema (format animepipe-project-config,
    # flat width/height, default_route) so load_project_config reads it
    # directly. The bootstrap keys "resolution" and "route" are kept as
    # aliases for readers of earlier bootstrap output.
    config = {
        "format": PROJECT_CONFIG_FORMAT,
        "version": PROJECT_CONFIG_VERSION,
        "project_name": project_name,
        "fps": spec.fps,
        "width": spec.width,
        "height": spec.height,
        "default_route": spec.route,
        "resolution": {"width": spec.width, "height": spec.height},
        "route": spec.route,
        "allow_paid": False,
        "budget_usd_cap": 0.0,
        "directories": {
            "assets": "assets",
            "contracts": "contracts",
            "docs": "docs",
            "exports": "exports",
            "runs": "runs",
        },
    }
    files = {
        PROJECT_CONFIG_FILENAME: _json_text(config),
        README_FILENAME: _readme_text(project_name, spec.include_sample_pack),
    }
    if spec.include_sample_pack:
        contract = build_shot_contract(SAMPLE_SHOT_ID, spec.route)
        contract["fps"] = spec.fps
        contract["resolution"] = {"width": spec.width, "height": spec.height}
        sheet = build_asset_pack_sheet(SAMPLE_SHOT_ID)
        files[f"{SAMPLE_SHOT_DIR}/{SHOT_CONTRACT_FILENAME}"] = _json_text(contract)
        files[f"{SAMPLE_SHOT_DIR}/{BEAT_SHEET_FILENAME}"] = _json_text(
            build_beat_sheet(SAMPLE_SHOT_ID)
        )
        files[f"{SAMPLE_SHOT_DIR}/{ASSET_PACK_FILENAME}"] = _json_text(sheet)
        files[f"{SAMPLE_SHOT_DIR}/{ASSET_PACK_DIRNAME}/{SHEET_FILENAME}"] = _json_text(sheet)
    return dict(sorted(files.items()))


def _coerce_spec(spec_or_root: Any, overrides: Mapping[str, Any]) -> ProjectInitSpec:
    if isinstance(spec_or_root, (ProjectInitSpec, Mapping)):
        if overrides:
            names = ", ".join(sorted(overrides))
            raise ProjectInitError(
                f"keyword overrides are not allowed with a spec object or mapping: {names}"
            )
        if isinstance(spec_or_root, ProjectInitSpec):
            return spec_or_root
        known = {f.name for f in fields(ProjectInitSpec)}
        unknown = sorted(str(k) for k in set(spec_or_root) - known)
        if unknown:
            raise ProjectInitError(f"unknown spec fields: {', '.join(unknown)}")
        if "target_dir" not in spec_or_root:
            raise ProjectInitError("spec mapping must include target_dir")
        return ProjectInitSpec(**dict(spec_or_root))
    if isinstance(spec_or_root, (str, Path)):
        return ProjectInitSpec(target_dir=spec_or_root, **dict(overrides))
    raise ProjectInitError("spec_or_root must be a ProjectInitSpec, mapping, or path")


def _fingerprint(root: Path, rels: list[str]) -> str:
    entries: list[dict[str, Any]] = []
    for rel in sorted(rels):
        path = _safe_child(root, rel)
        if path.is_file():
            data = path.read_bytes()
            entries.append(
                {"path": rel, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
            )
        else:
            entries.append({"path": rel, "sha256": None, "size_bytes": None})
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


# --------------------------------------------------------------------------- #
# Bootstrap
# --------------------------------------------------------------------------- #
def init_project_workspace(
    spec_or_root: ProjectInitSpec | Mapping[str, Any] | str | Path,
    *,
    project_name: str | None = None,
    fps: int = 24,
    width: int = 1920,
    height: int = 1080,
    route: str = "PuppetRoute",
    allow_paid: bool = False,
    include_sample_pack: bool = True,
    overwrite: bool = False,
) -> ProjectInitResult:
    """Create (or top up) a deterministic $0-local animepipe project workspace.

    When spec_or_root is a path, the keyword arguments form the ProjectInitSpec.
    When it is a ProjectInitSpec or a mapping of spec fields, no keyword
    arguments may be given. project_name defaults to a cleaned form of the
    target directory name.
    """
    defaults: dict[str, Any] = {
        "project_name": None,
        "fps": 24,
        "width": 1920,
        "height": 1080,
        "route": "PuppetRoute",
        "allow_paid": False,
        "include_sample_pack": True,
        "overwrite": False,
    }
    given: dict[str, Any] = {
        "project_name": project_name,
        "fps": fps,
        "width": width,
        "height": height,
        "route": route,
        "allow_paid": allow_paid,
        "include_sample_pack": include_sample_pack,
        "overwrite": overwrite,
    }
    overrides: dict[str, Any] = {}
    if isinstance(spec_or_root, (ProjectInitSpec, Mapping)):
        for key, value in given.items():
            if value != defaults[key] or type(value) is not type(defaults[key]):
                overrides[key] = value
    else:
        overrides = given
    spec = _coerce_spec(spec_or_root, overrides)

    root = Path(spec.target_dir)
    _check_no_symlink_ancestors(root)
    if root.exists() and not root.is_dir():
        raise ProjectInitError(f"target path exists and is not a directory: {root.name!r}")

    name = spec.project_name if spec.project_name is not None else _default_project_name(root)
    planned_dirs = _planned_dirs(spec.include_sample_pack)
    planned_files = _planned_files(spec, name)

    # Pre-flight: refuse symlinks and type conflicts before writing anything.
    for rel in planned_dirs:
        path = _safe_child(root, rel)
        if path.exists() and not path.is_dir():
            raise ProjectInitError(f"workspace path exists and is not a directory: {rel!r}")
    for rel in planned_files:
        path = _safe_child(root, rel)
        if path.exists() and not path.is_file():
            raise ProjectInitError(f"workspace path exists and is not a regular file: {rel!r}")

    created_dirs: list[str] = []
    if not root.is_dir():
        root.mkdir(parents=True, exist_ok=True)
        created_dirs.append(".")
    for rel in planned_dirs:
        path = root / rel
        if not path.is_dir():
            path.mkdir(parents=True, exist_ok=True)
            created_dirs.append(rel)

    created_files: list[str] = []
    overwritten: list[str] = []
    skipped: list[str] = []
    for rel, text in planned_files.items():
        path = _safe_child(root, rel)
        data = text.encode("utf-8")
        if path.exists():
            if not spec.overwrite or path.read_bytes() == data:
                skipped.append(rel)
                continue
            path.write_text(text, encoding="utf-8", newline="\n")
            overwritten.append(rel)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        created_files.append(rel)

    return ProjectInitResult(
        project_name=name,
        project_config_path=PROJECT_CONFIG_FILENAME,
        created_directories=tuple(sorted(created_dirs)),
        created_files=tuple(sorted(created_files)),
        overwritten_files=tuple(sorted(overwritten)),
        skipped_files=tuple(sorted(skipped)),
        fingerprint_sha256=_fingerprint(root, list(planned_files)),
    )
