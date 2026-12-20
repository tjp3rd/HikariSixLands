"""EpisodeManifest: multi-scene episode (and season) rollup contract.

An EpisodeManifest lists the scenes of one episode in playback order. Each scene is
a SceneRef pointing at that scene's SequenceContract file (by relative path) and
carrying that scene's runtime. Episodes can also be rolled up into a season total
with :func:`compute_season_runtime`.

Guarantees:
- deterministic ordering: scenes are ordered by explicit ``order`` (ties broken by
  input position), otherwise by input position, and renumbered 1..N;
- duplicate ``scene_id`` detection (build raises, validate reports);
- runtime rollup: ``total_duration_s`` is the sum of scene durations;
- :func:`safe_episode_id` turns any episode id into a single filesystem-safe path
  component (no separators, no ``..``), matching the ``safe_shot_id`` convention;
- ``sequence_path`` values must be relative and may not escape their base folder.

The manifest is a plain dict (JSON-serialisable). No schema file is added here;
the schema directory is reserved for the integration pass.

Standard library only; offline, $0.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Mapping

EPISODE_MANIFEST_VERSION = "1.0"
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_TOP_KEYS = frozenset({
    "manifest_version", "episode_id", "season_id", "episode_number", "title", "fps",
    "scenes", "total_duration_s",
})
_SCENE_KEYS = frozenset({"scene_id", "sequence_path", "duration_s", "order", "title"})

__all__ = [
    "EPISODE_MANIFEST_VERSION",
    "EpisodeManifest",
    "EpisodeManifestError",
    "EpisodeValidationResult",
    "SceneRef",
    "build_episode_manifest",
    "compute_episode_runtime",
    "compute_season_runtime",
    "safe_episode_id",
    "validate_episode_manifest",
]


class EpisodeManifestError(ValueError):
    """Raised when an EpisodeManifest cannot be built from the given inputs."""


def safe_episode_id(episode_id: Any) -> str:
    """Filesystem-safe episode id for folder/file names (no path separators or '..')."""
    cleaned = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(episode_id or "episode"))
    return cleaned.strip(".") or "episode"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _round_s(value: float) -> float:
    return round(float(value), 6)


def _path_problem(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return "must be a non-empty string"
    if "\x00" in value:
        return "must not contain NUL"
    norm = value.replace("\\", "/")
    if PurePosixPath(norm).is_absolute() or PureWindowsPath(value).is_absolute() or norm.startswith("~"):
        return "must be a relative path"
    if ".." in PurePosixPath(norm).parts:
        return "must not contain '..'"
    return None


@dataclass(frozen=True)
class SceneRef:
    """One scene inside an episode: its id, SequenceContract path, runtime and order."""

    scene_id: str
    sequence_path: str
    duration_s: float
    order: int | None = None
    title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "scene_id": self.scene_id,
            "sequence_path": self.sequence_path,
            "duration_s": _round_s(self.duration_s),
        }
        if self.order is not None:
            out["order"] = self.order
        if self.title is not None:
            out["title"] = self.title
        return out

    @classmethod
    def from_obj(cls, obj: Any) -> "SceneRef":
        """Coerce a SceneRef or a mapping into a SceneRef (raises EpisodeManifestError)."""
        if isinstance(obj, cls):
            return obj
        if not isinstance(obj, Mapping):
            raise EpisodeManifestError(f"scene entry must be a SceneRef or mapping, got {type(obj).__name__}")
        unknown = sorted(set(obj) - _SCENE_KEYS)
        if unknown:
            raise EpisodeManifestError(f"scene entry has unknown keys: {', '.join(map(str, unknown))}")
        for key in ("scene_id", "sequence_path", "duration_s"):
            if key not in obj:
                raise EpisodeManifestError(f"scene entry missing required key {key!r}")
        return cls(
            scene_id=obj["scene_id"],
            sequence_path=obj["sequence_path"],
            duration_s=obj["duration_s"],
            order=obj.get("order"),
            title=obj.get("title"),
        )


@dataclass
class EpisodeManifest:
    """Typed view of an EpisodeManifest dict."""

    episode_id: str
    scenes: list[SceneRef] = field(default_factory=list)
    season_id: str | None = None
    episode_number: int | None = None
    title: str | None = None
    fps: int | None = None
    manifest_version: str = EPISODE_MANIFEST_VERSION

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"manifest_version": self.manifest_version, "episode_id": self.episode_id}
        if self.season_id is not None:
            out["season_id"] = self.season_id
        if self.episode_number is not None:
            out["episode_number"] = self.episode_number
        if self.title is not None:
            out["title"] = self.title
        if self.fps is not None:
            out["fps"] = self.fps
        out["scenes"] = [s.to_dict() for s in self.scenes]
        out["total_duration_s"] = _round_s(sum(float(s.duration_s) for s in self.scenes))
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EpisodeManifest":
        scenes = data.get("scenes")
        if not isinstance(scenes, list):
            raise EpisodeManifestError("scenes must be a list")
        return cls(
            episode_id=data.get("episode_id", ""),
            scenes=[SceneRef.from_obj(s) for s in scenes],
            season_id=data.get("season_id"),
            episode_number=data.get("episode_number"),
            title=data.get("title"),
            fps=data.get("fps"),
            manifest_version=data.get("manifest_version", EPISODE_MANIFEST_VERSION),
        )


@dataclass
class EpisodeValidationResult:
    """Outcome of validating one EpisodeManifest."""

    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    duplicate_scene_ids: list[str] = field(default_factory=list)
    total_duration_s: float | None = None
    safe_episode_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "duplicate_scene_ids": list(self.duplicate_scene_ids),
            "total_duration_s": self.total_duration_s,
            "safe_episode_id": self.safe_episode_id,
        }


def _scene_errors(ref: SceneRef, label: str) -> list[str]:
    errs: list[str] = []
    if not isinstance(ref.scene_id, str) or not _ID_RE.match(ref.scene_id):
        errs.append(f"{label}: scene_id must match {_ID_RE.pattern}")
    problem = _path_problem(ref.sequence_path)
    if problem:
        errs.append(f"{label}: sequence_path {problem}")
    if not _is_number(ref.duration_s) or ref.duration_s < 0:
        errs.append(f"{label}: duration_s must be a finite number >= 0")
    if ref.order is not None and (not isinstance(ref.order, int) or isinstance(ref.order, bool) or ref.order < 1):
        errs.append(f"{label}: order must be an integer >= 1")
    if ref.title is not None and not isinstance(ref.title, str):
        errs.append(f"{label}: title must be a string")
    return errs


def _duplicates(ids: Iterable[Any]) -> list[str]:
    seen: set[Any] = set()
    dups: list[str] = []
    for i in ids:
        if not isinstance(i, str):
            continue
        if i in seen and i not in dups:
            dups.append(i)
        seen.add(i)
    return dups


def build_episode_manifest(
    episode_id: str,
    scenes: Iterable[SceneRef | Mapping[str, Any]],
    *,
    season_id: str | None = None,
    episode_number: int | None = None,
    title: str | None = None,
    fps: int | None = None,
) -> dict[str, Any]:
    """Build a validated EpisodeManifest dict with deterministic scene order and runtime rollup.

    Raises EpisodeManifestError on invalid ids, unsafe paths, bad durations, or duplicate
    scene ids.
    """
    if isinstance(scenes, (str, bytes, Mapping)):
        raise EpisodeManifestError("scenes must be a list of SceneRef or mappings")
    refs = [SceneRef.from_obj(s) for s in scenes]
    if not refs:
        raise EpisodeManifestError("scenes must contain at least one scene")
    problems: list[str] = []
    for idx, ref in enumerate(refs):
        problems.extend(_scene_errors(ref, f"scenes[{idx}]"))
    dups = _duplicates(r.scene_id for r in refs)
    if dups:
        problems.append(f"duplicate scene_id values: {', '.join(dups)}")
    if problems:
        raise EpisodeManifestError("; ".join(problems))

    indexed = list(enumerate(refs))
    indexed.sort(key=lambda pair: (pair[1].order if pair[1].order is not None else pair[0] + 1, pair[0]))
    ordered = [
        SceneRef(r.scene_id, r.sequence_path.replace("\\", "/"), float(r.duration_s), pos, r.title)
        for pos, (_, r) in enumerate(indexed, start=1)
    ]
    manifest = EpisodeManifest(
        episode_id=episode_id,
        scenes=ordered,
        season_id=season_id,
        episode_number=episode_number,
        title=title,
        fps=fps,
    ).to_dict()
    result = validate_episode_manifest(manifest)
    if not result.passed:
        raise EpisodeManifestError("; ".join(result.errors))
    return manifest


def validate_episode_manifest(manifest: Any) -> EpisodeValidationResult:
    """Validate an EpisodeManifest dict (or EpisodeManifest) and report all problems found."""
    if isinstance(manifest, EpisodeManifest):
        manifest = manifest.to_dict()
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(manifest, Mapping):
        return EpisodeValidationResult(False, [f"manifest must be a mapping, got {type(manifest).__name__}"])

    unknown = sorted(str(k) for k in set(manifest) - _TOP_KEYS)
    if unknown:
        errors.append(f"unknown keys: {', '.join(unknown)}")
    version = manifest.get("manifest_version", EPISODE_MANIFEST_VERSION)
    if version != EPISODE_MANIFEST_VERSION:
        errors.append(f"manifest_version must be {EPISODE_MANIFEST_VERSION!r}")

    episode_id = manifest.get("episode_id")
    safe: str | None = None
    if not isinstance(episode_id, str) or not episode_id:
        errors.append("episode_id must be a non-empty string")
    else:
        safe = safe_episode_id(episode_id)
        if not _ID_RE.match(episode_id):
            warnings.append(f"episode_id is not filesystem-safe; use safe_episode_id -> {safe!r} for paths")
    for key in ("season_id",):
        if key in manifest and (not isinstance(manifest[key], str) or not _ID_RE.match(manifest[key])):
            errors.append(f"{key} must match {_ID_RE.pattern}")
    if "episode_number" in manifest:
        n = manifest["episode_number"]
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            errors.append("episode_number must be an integer >= 1")
    if "title" in manifest and not isinstance(manifest["title"], str):
        errors.append("title must be a string")
    if "fps" in manifest:
        fps = manifest["fps"]
        if not isinstance(fps, int) or isinstance(fps, bool) or not 1 <= fps <= 120:
            errors.append("fps must be an integer between 1 and 120")

    total: float | None = None
    dups: list[str] = []
    scenes = manifest.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        errors.append("scenes must be a non-empty list")
    else:
        refs: list[SceneRef] = []
        ok = True
        for idx, item in enumerate(scenes):
            if not isinstance(item, Mapping):
                errors.append(f"scenes[{idx}]: must be a mapping")
                ok = False
                continue
            try:
                ref = SceneRef.from_obj(item)
            except EpisodeManifestError as exc:
                errors.append(f"scenes[{idx}]: {exc}")
                ok = False
                continue
            scene_errs = _scene_errors(ref, f"scenes[{idx}]")
            errors.extend(scene_errs)
            if scene_errs:
                ok = False
            refs.append(ref)
        dups = _duplicates(r.scene_id for r in refs)
        if dups:
            errors.append(f"duplicate scene_id values: {', '.join(dups)}")
        orders = [r.order for r in refs]
        if any(o is not None for o in orders):
            if any(o is None for o in orders):
                warnings.append("some scenes lack 'order'; ordering is only partly explicit")
            explicit = [o for o in orders if isinstance(o, int) and not isinstance(o, bool)]
            if len(set(explicit)) != len(explicit):
                warnings.append("duplicate order values; ties keep input order")
            elif explicit != sorted(explicit):
                warnings.append("scenes are not stored in ascending order; rebuild for deterministic order")
        if ok and len(refs) == len(scenes):
            total = _round_s(sum(float(r.duration_s) for r in refs))
            if "total_duration_s" in manifest:
                stored = manifest["total_duration_s"]
                if not _is_number(stored) or abs(float(stored) - total) > 1e-6:
                    errors.append(f"total_duration_s {stored!r} does not match scene sum {total}")

    return EpisodeValidationResult(not errors, errors, warnings, dups, total, safe)


def compute_episode_runtime(manifest: Any) -> float:
    """Total episode runtime in seconds (sum of scene durations). Raises on an invalid manifest."""
    result = validate_episode_manifest(manifest)
    if not result.passed or result.total_duration_s is None:
        raise EpisodeManifestError("; ".join(result.errors) or "invalid episode manifest")
    return result.total_duration_s


def compute_season_runtime(manifests: Iterable[Any]) -> float:
    """Season rollup: sum of episode runtimes. Raises on any invalid episode manifest."""
    return _round_s(sum(compute_episode_runtime(m) for m in manifests))
