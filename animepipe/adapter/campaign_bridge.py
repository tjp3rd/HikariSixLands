"""adapter/campaign_bridge: platform-agnostic distribution playbook handoff seam.

Pure standard library, offline ($0) and deterministic. Matches mastered or reframed
video, thumbnail and caption artifacts to distribution slots (CampaignSlot) by
aspect ratio, duration ceiling, container format and clearance status, and emits a
deterministic JSON DistributionManifest.

The seam is platform-agnostic: a slot names a generic channel label chosen by the
caller, never a brand. Every path written into a manifest is a portable relative
POSIX path; absolute paths, drive-letter paths, URLs and ".." escapes are rejected
so a manifest can move between machines unchanged.

Input shapes (plain dicts, or CampaignSlot for slots):

- slot: slot_id (required), aspect_ratio ("W:H", required), max_duration_s (duration
  ceiling, optional = no ceiling), formats (list of accepted video containers,
  optional = any), channel (generic label, default "generic"), require_thumbnail /
  require_captions (bool, default False), accepted_clearance (list, default ["cleared"]).
- artifact (export): path (required, relative), kind ("video", "thumbnail" or
  "caption"; default "video"), aspect_ratio (required for video/thumbnail),
  duration_s (required for video), format (optional, defaults to the lowercase file
  extension), clearance (default "unknown").
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

__all__ = [
    "ARTIFACT_KINDS",
    "DEFAULT_ACCEPTED_CLEARANCE",
    "MANIFEST_SCHEMA",
    "MANIFEST_VERSION",
    "CampaignBridgeError",
    "CampaignSlot",
    "DistributionManifest",
    "build_distribution_manifest",
    "match_exports_to_slots",
    "validate_distribution_manifest",
]

MANIFEST_SCHEMA = "distribution_manifest"
MANIFEST_VERSION = "1.0"
ARTIFACT_KINDS: tuple[str, ...] = ("video", "thumbnail", "caption")
DEFAULT_ACCEPTED_CLEARANCE: tuple[str, ...] = ("cleared",)
DEFAULT_CHANNEL = "generic"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_ASPECT_RE = re.compile(r"^([1-9][0-9]*):([1-9][0-9]*)$")
_FORMAT_RE = re.compile(r"^[a-z0-9]+$")
_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_HOST_PREFIXES = ("/" + "workspace" + "/", "/" + "home" + "/")

_SLOT_KEYS = frozenset({
    "slot_id", "aspect_ratio", "max_duration_s", "formats", "channel",
    "require_thumbnail", "require_captions", "accepted_clearance",
})
_ARTIFACT_KEYS = frozenset({
    "path", "kind", "aspect_ratio", "duration_s", "format", "clearance", "artifact_id",
})


class CampaignBridgeError(ValueError):
    """Raised when a slot, artifact or manifest input is malformed."""


# --------------------------------------------------------------------------- #
# Small validators
# --------------------------------------------------------------------------- #
def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise CampaignBridgeError(f"{label} must be a non-empty id of [A-Za-z0-9._-], got {value!r}")
    return value


def _normalize_aspect(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise CampaignBridgeError(f"{label} must be an aspect ratio string like '16:9', got {value!r}")
    text = value.strip().lower().replace("x", ":")
    m = _ASPECT_RE.match(text)
    if not m:
        raise CampaignBridgeError(f"{label} must be an aspect ratio 'W:H', got {value!r}")
    frac = Fraction(int(m.group(1)), int(m.group(2)))
    return f"{frac.numerator}:{frac.denominator}"


def _normalize_format(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise CampaignBridgeError(f"{label} must be a format string, got {value!r}")
    text = value.strip().lower().lstrip(".")
    if text == "jpeg":
        text = "jpg"
    if not _FORMAT_RE.match(text):
        raise CampaignBridgeError(f"{label} must be a simple container/extension name, got {value!r}")
    return text


def _normalize_label(value: object, label: str) -> str:
    if not isinstance(value, str) or not _LABEL_RE.match(value.strip().lower()):
        raise CampaignBridgeError(f"{label} must be a lowercase label of [a-z0-9_-], got {value!r}")
    return value.strip().lower()


def portable_relative_path(value: object, label: str = "path") -> str:
    """Return value as a portable relative POSIX path, or raise CampaignBridgeError."""
    if not isinstance(value, str) or not value.strip():
        raise CampaignBridgeError(f"{label} must be a non-empty relative path string, got {value!r}")
    raw = value.strip()
    text = raw.replace("\\", "/")
    if text.startswith("/") or PureWindowsPath(raw).drive or "://" in text:
        raise CampaignBridgeError(f"{label} must be relative, not absolute: {value!r}")
    parts = [p for p in PurePosixPath(text).parts if p != "."]
    if not parts or ".." in parts:
        raise CampaignBridgeError(f"{label} must stay inside the package (no '..'): {value!r}")
    return "/".join(parts)


def _check_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise CampaignBridgeError(f"{label} must be a boolean, got {value!r}")
    return value


def _str_list(value: object, label: str, normalize: Any) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise CampaignBridgeError(f"{label} must be a list of strings, got {value!r}")
    out: list[str] = []
    for item in value:
        norm = normalize(item, label)
        if norm not in out:
            out.append(norm)
    if not out:
        raise CampaignBridgeError(f"{label} must not be empty")
    return tuple(sorted(out))


def _tuple_or_self(value: Any) -> Any:
    if isinstance(value, str) or not isinstance(value, Sequence):
        return value
    return tuple(value)


# --------------------------------------------------------------------------- #
# CampaignSlot
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CampaignSlot:
    """One distribution slot a playbook wants filled."""

    slot_id: str
    aspect_ratio: str
    max_duration_s: float | None = None
    formats: tuple[str, ...] = ()
    channel: str = DEFAULT_CHANNEL
    require_thumbnail: bool = False
    require_captions: bool = False
    accepted_clearance: tuple[str, ...] = DEFAULT_ACCEPTED_CLEARANCE

    def __post_init__(self) -> None:
        object.__setattr__(self, "slot_id", _check_id(self.slot_id, "slot_id"))
        object.__setattr__(self, "aspect_ratio", _normalize_aspect(self.aspect_ratio, "aspect_ratio"))
        if self.max_duration_s is not None:
            if not _is_number(self.max_duration_s) or self.max_duration_s <= 0:
                raise CampaignBridgeError(
                    f"max_duration_s must be a positive finite number, got {self.max_duration_s!r}"
                )
            object.__setattr__(self, "max_duration_s", float(self.max_duration_s))
        formats: tuple[str, ...] = ()
        if self.formats:
            formats = _str_list(_tuple_or_self(self.formats), "formats", _normalize_format)
        object.__setattr__(self, "formats", formats)
        object.__setattr__(self, "channel", _normalize_label(self.channel, "channel"))
        _check_bool(self.require_thumbnail, "require_thumbnail")
        _check_bool(self.require_captions, "require_captions")
        object.__setattr__(
            self,
            "accepted_clearance",
            _str_list(_tuple_or_self(self.accepted_clearance), "accepted_clearance", _normalize_label),
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CampaignSlot:
        if not isinstance(data, Mapping):
            raise CampaignBridgeError(f"slot must be an object, got {type(data).__name__}")
        unknown = sorted(set(data) - _SLOT_KEYS)
        if unknown:
            raise CampaignBridgeError(f"slot has unknown keys: {unknown}")
        for key in ("slot_id", "aspect_ratio"):
            if key not in data:
                raise CampaignBridgeError(f"slot is missing required key {key!r}")
        kwargs: dict[str, Any] = {"slot_id": data["slot_id"], "aspect_ratio": data["aspect_ratio"]}
        for key in ("max_duration_s", "channel", "require_thumbnail", "require_captions"):
            if key in data:
                kwargs[key] = data[key]
        if data.get("formats") is not None:
            kwargs["formats"] = _tuple_or_self(data["formats"])
        if "accepted_clearance" in data:
            kwargs["accepted_clearance"] = _tuple_or_self(data["accepted_clearance"])
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "channel": self.channel,
            "aspect_ratio": self.aspect_ratio,
            "max_duration_s": self.max_duration_s,
            "formats": list(self.formats),
            "require_thumbnail": self.require_thumbnail,
            "require_captions": self.require_captions,
            "accepted_clearance": list(self.accepted_clearance),
        }


def _coerce_slot(item: Any) -> CampaignSlot:
    if isinstance(item, CampaignSlot):
        return item
    return CampaignSlot.from_dict(item)


def _coerce_slots(slots: Any) -> list[CampaignSlot]:
    if isinstance(slots, (str, bytes, Mapping)) or not isinstance(slots, Sequence):
        raise CampaignBridgeError("slots must be a list of slots")
    out = [_coerce_slot(s) for s in slots]
    ids = [s.slot_id for s in out]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise CampaignBridgeError(f"duplicate slot_id values: {dupes}")
    return sorted(out, key=lambda s: s.slot_id)


# --------------------------------------------------------------------------- #
# Artifacts
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class _Artifact:
    path: str
    kind: str
    aspect_ratio: str | None
    duration_s: float | None
    format: str
    clearance: str
    artifact_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "path": self.path,
            "kind": self.kind,
            "aspect_ratio": self.aspect_ratio,
            "duration_s": self.duration_s,
            "format": self.format,
            "clearance": self.clearance,
        }
        if self.artifact_id is not None:
            out["artifact_id"] = self.artifact_id
        return out


def _coerce_artifact(item: Any, index: int) -> _Artifact:
    where = f"artifact[{index}]"
    if not isinstance(item, Mapping):
        raise CampaignBridgeError(f"{where} must be an object, got {type(item).__name__}")
    unknown = sorted(set(item) - _ARTIFACT_KEYS)
    if unknown:
        raise CampaignBridgeError(f"{where} has unknown keys: {unknown}")
    path = portable_relative_path(item.get("path"), f"{where}.path")
    kind = item.get("kind", "video")
    if kind not in ARTIFACT_KINDS:
        raise CampaignBridgeError(f"{where}.kind must be one of {list(ARTIFACT_KINDS)}, got {kind!r}")
    aspect: str | None = None
    if item.get("aspect_ratio") is not None:
        aspect = _normalize_aspect(item["aspect_ratio"], f"{where}.aspect_ratio")
    elif kind in ("video", "thumbnail"):
        raise CampaignBridgeError(f"{where}.aspect_ratio is required for {kind} artifacts")
    duration: float | None = None
    if item.get("duration_s") is not None:
        if not _is_number(item["duration_s"]) or item["duration_s"] < 0:
            raise CampaignBridgeError(f"{where}.duration_s must be a non-negative finite number")
        duration = float(item["duration_s"])
    elif kind == "video":
        raise CampaignBridgeError(f"{where}.duration_s is required for video artifacts")
    if item.get("format") is not None:
        fmt = _normalize_format(item["format"], f"{where}.format")
    else:
        suffix = PurePosixPath(path).suffix
        if not suffix:
            raise CampaignBridgeError(f"{where}.format is missing and {path!r} has no extension")
        fmt = _normalize_format(suffix, f"{where}.format")
    clearance = _normalize_label(item.get("clearance", "unknown"), f"{where}.clearance")
    aid = item.get("artifact_id")
    if aid is not None:
        aid = _check_id(aid, f"{where}.artifact_id")
    return _Artifact(path, kind, aspect, duration, fmt, clearance, aid)


def _coerce_artifacts(artifacts: Any) -> list[_Artifact]:
    if isinstance(artifacts, (str, bytes, Mapping)) or not isinstance(artifacts, Sequence):
        raise CampaignBridgeError("artifacts must be a list of artifact objects")
    out = [_coerce_artifact(a, i) for i, a in enumerate(artifacts)]
    keys = [(a.kind, a.path) for a in out]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        raise CampaignBridgeError(f"duplicate artifacts (kind, path): {dupes}")
    return sorted(out, key=lambda a: (a.kind, a.path))


def _reject_reason(slot: CampaignSlot, art: _Artifact) -> str | None:
    if art.aspect_ratio is not None and art.aspect_ratio != slot.aspect_ratio:
        return "aspect_ratio"
    if art.clearance not in slot.accepted_clearance:
        return "clearance"
    if art.kind == "video":
        if slot.formats and art.format not in slot.formats:
            return "format"
        if slot.max_duration_s is not None and (art.duration_s or 0.0) > slot.max_duration_s:
            return "duration_ceiling"
    return None


def _required_kinds(slot: CampaignSlot) -> list[str]:
    req = ["video"]
    if slot.require_thumbnail:
        req.append("thumbnail")
    if slot.require_captions:
        req.append("caption")
    return req


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #
def match_exports_to_slots(exports: Sequence[Mapping[str, Any]], slots: Sequence[Any]) -> dict[str, Any]:
    """Match export artifacts to distribution slots; returns a deterministic JSON-ready dict.

    Result: {"slots": [...], "unassigned_artifacts": [...]} where each slot entry has
    slot_id, status ("matched", "partial" or "unmatched"), video, thumbnail, caption
    (artifact dicts or None), missing (required kinds not filled) and rejected (counts
    of candidate videos rejected per criterion). An artifact may serve several slots;
    it is unassigned only if no slot used it. For video the longest cut that fits the
    duration ceiling wins (ties broken by path); thumbnails and captions pick the
    first path in sorted order.
    """
    slot_list = _coerce_slots(slots)
    arts = _coerce_artifacts(exports)
    used: set[tuple[str, str]] = set()
    entries: list[dict[str, Any]] = []
    for slot in slot_list:
        rejected: dict[str, int] = {}
        videos: list[_Artifact] = []
        for art in arts:
            if art.kind != "video":
                continue
            reason = _reject_reason(slot, art)
            if reason is None:
                videos.append(art)
            else:
                rejected[reason] = rejected.get(reason, 0) + 1
        video = sorted(videos, key=lambda a: (-(a.duration_s or 0.0), a.path))[0] if videos else None
        chosen: dict[str, _Artifact | None] = {"video": video, "thumbnail": None, "caption": None}
        for kind in ("thumbnail", "caption"):
            # Optional sidecars are only attached to a slot that has a video.
            if video is None and kind not in _required_kinds(slot):
                continue
            pool = [a for a in arts if a.kind == kind and _reject_reason(slot, a) is None]
            chosen[kind] = sorted(pool, key=lambda a: a.path)[0] if pool else None
        missing = [k for k in _required_kinds(slot) if chosen[k] is None]
        if not missing:
            status = "matched"
        elif len(missing) == len(_required_kinds(slot)):
            status = "unmatched"
        else:
            status = "partial"
        for art in chosen.values():
            if art is not None:
                used.add((art.kind, art.path))
        entries.append({
            "slot_id": slot.slot_id,
            "status": status,
            "video": video.to_dict() if video else None,
            "thumbnail": chosen["thumbnail"].to_dict() if chosen["thumbnail"] else None,
            "caption": chosen["caption"].to_dict() if chosen["caption"] else None,
            "missing": missing,
            "rejected": {k: rejected[k] for k in sorted(rejected)},
        })
    unassigned = [a.to_dict() for a in arts if (a.kind, a.path) not in used]
    return {"slots": entries, "unassigned_artifacts": unassigned}


# --------------------------------------------------------------------------- #
# DistributionManifest
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class DistributionManifest:
    """Deterministic handoff manifest from pipeline exports to distribution slots."""

    slots: tuple[dict[str, Any], ...]
    matches: tuple[dict[str, Any], ...]
    unassigned_artifacts: tuple[dict[str, Any], ...]
    schema: str = MANIFEST_SCHEMA
    version: str = MANIFEST_VERSION
    summary: dict[str, int] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return bool(self.matches) and all(m["status"] == "matched" for m in self.matches)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "version": self.version,
            "ready": self.ready,
            "summary": dict(self.summary),
            "slots": [dict(s) for s in self.slots],
            "matches": [dict(m) for m in self.matches],
            "unassigned_artifacts": [dict(a) for a in self.unassigned_artifacts],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


_MANIFEST_KEYS = frozenset({
    "schema", "version", "ready", "summary", "slots", "matches", "unassigned_artifacts",
})
_MATCH_KEYS = frozenset({"slot_id", "status", "video", "thumbnail", "caption", "missing", "rejected"})


def build_distribution_manifest(
    slots: Sequence[Any], artifacts: Sequence[Mapping[str, Any]]
) -> DistributionManifest:
    """Build a deterministic DistributionManifest matching artifacts to slots."""
    slot_list = _coerce_slots(slots)
    result = match_exports_to_slots(artifacts, slot_list)
    matches = tuple(result["slots"])
    summary = {
        "slots": len(slot_list),
        "matched": sum(1 for m in matches if m["status"] == "matched"),
        "partial": sum(1 for m in matches if m["status"] == "partial"),
        "unmatched": sum(1 for m in matches if m["status"] == "unmatched"),
        "unassigned_artifacts": len(result["unassigned_artifacts"]),
    }
    return DistributionManifest(
        slots=tuple(s.to_dict() for s in slot_list),
        matches=matches,
        unassigned_artifacts=tuple(result["unassigned_artifacts"]),
        summary=summary,
    )


def _host_path_hits(obj: Any, where: str, errors: list[str]) -> None:
    if isinstance(obj, str):
        if any(p in obj for p in _HOST_PREFIXES):
            errors.append(f"{where}: host path {obj!r}")
    elif isinstance(obj, Mapping):
        for k in sorted(obj, key=str):
            _host_path_hits(obj[k], f"{where}.{k}", errors)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _host_path_hits(v, f"{where}[{i}]", errors)


def validate_distribution_manifest(manifest: Any) -> dict[str, Any]:
    """Validate a DistributionManifest (object, dict or JSON string).

    Returns {"ok": bool, "errors": [...], "warnings": [...]}. Checks structure,
    schema/version, slot validity, portable relative artifact paths, that every match
    refers to a declared slot and satisfies that slot's criteria, and that ready,
    status, missing and summary agree with the artifacts.
    """
    errors: list[str] = []
    warnings: list[str] = []
    data: Any = manifest
    if isinstance(manifest, DistributionManifest):
        data = manifest.to_dict()
    elif isinstance(manifest, str):
        try:
            data = json.loads(manifest)
        except json.JSONDecodeError as exc:
            return {"ok": False, "errors": [f"manifest is not valid JSON: {exc}"], "warnings": []}
    if not isinstance(data, Mapping):
        return {"ok": False, "errors": ["manifest must be an object"], "warnings": []}

    unknown = sorted(str(k) for k in set(data) - _MANIFEST_KEYS)
    if unknown:
        errors.append(f"manifest has unknown keys: {unknown}")
    for key in sorted(_MANIFEST_KEYS):
        if key not in data:
            errors.append(f"manifest is missing key {key!r}")
    if data.get("schema") != MANIFEST_SCHEMA:
        errors.append(f"schema must be {MANIFEST_SCHEMA!r}, got {data.get('schema')!r}")
    if data.get("version") != MANIFEST_VERSION:
        errors.append(f"version must be {MANIFEST_VERSION!r}, got {data.get('version')!r}")
    _host_path_hits(dict(data), "manifest", errors)

    slots_by_id: dict[str, CampaignSlot] = {}
    raw_slots = data.get("slots")
    if not isinstance(raw_slots, list):
        errors.append("slots must be a list")
        raw_slots = []
    else:
        for i, raw in enumerate(raw_slots):
            try:
                slot = CampaignSlot.from_dict(raw)
            except CampaignBridgeError as exc:
                errors.append(f"slots[{i}]: {exc}")
                continue
            if slot.slot_id in slots_by_id:
                errors.append(f"slots[{i}]: duplicate slot_id {slot.slot_id!r}")
            slots_by_id[slot.slot_id] = slot
        ids = [str(s.get("slot_id")) for s in raw_slots if isinstance(s, Mapping)]
        if ids != sorted(ids):
            warnings.append("slots are not sorted by slot_id")

    matches = data.get("matches")
    seen: set[str] = set()
    counts = {"matched": 0, "partial": 0, "unmatched": 0}
    structurally_ok = True
    if not isinstance(matches, list):
        errors.append("matches must be a list")
        matches = []
        structurally_ok = False
    for i, m in enumerate(matches):
        where = f"matches[{i}]"
        if not isinstance(m, Mapping):
            errors.append(f"{where}: must be an object")
            structurally_ok = False
            continue
        extra = sorted(str(k) for k in set(m) - _MATCH_KEYS)
        if extra:
            errors.append(f"{where}: unknown keys {extra}")
        sid = m.get("slot_id")
        slot_opt = slots_by_id.get(sid) if isinstance(sid, str) else None
        if slot_opt is None:
            errors.append(f"{where}: slot_id {sid!r} is not declared in slots")
            structurally_ok = False
            continue
        if sid in seen:
            errors.append(f"{where}: duplicate match for slot_id {sid!r}")
        seen.add(sid)
        slot = slot_opt
        missing: list[str] = []
        for kind in ARTIFACT_KINDS:
            art_raw = m.get(kind)
            if art_raw is None:
                if kind in _required_kinds(slot):
                    missing.append(kind)
                continue
            try:
                art = _coerce_artifact(art_raw, i)
            except CampaignBridgeError as exc:
                errors.append(f"{where}.{kind}: {exc}")
                continue
            if art.kind != kind:
                errors.append(f"{where}.{kind}: artifact kind is {art.kind!r}")
            reason = _reject_reason(slot, art)
            if reason is not None:
                errors.append(f"{where}.{kind}: artifact {art.path!r} fails slot criterion {reason}")
        status = m.get("status")
        required = _required_kinds(slot)
        expected = "matched" if not missing else (
            "unmatched" if len(missing) == len(required) else "partial"
        )
        if status not in counts:
            errors.append(f"{where}: status must be matched, partial or unmatched, got {status!r}")
            structurally_ok = False
        else:
            counts[status] += 1
            if status != expected:
                errors.append(f"{where}: status {status!r} but artifacts imply {expected!r}")
        if not isinstance(m.get("missing"), list) or sorted(map(str, m["missing"])) != sorted(missing):
            errors.append(f"{where}: missing list does not agree with artifacts")

    for sid in sorted(set(slots_by_id) - seen):
        errors.append(f"slot {sid!r} has no match entry")

    unassigned = data.get("unassigned_artifacts")
    if not isinstance(unassigned, list):
        errors.append("unassigned_artifacts must be a list")
        unassigned = []
    else:
        for i, a in enumerate(unassigned):
            try:
                _coerce_artifact(a, i)
            except CampaignBridgeError as exc:
                errors.append(f"unassigned_artifacts[{i}]: {exc}")

    expected_ready = structurally_ok and bool(matches) and counts["matched"] == len(matches)
    if "ready" in data and data["ready"] is not expected_ready:
        errors.append(f"ready is {data['ready']!r} but matches imply {expected_ready!r}")
    summary = data.get("summary")
    if not isinstance(summary, Mapping):
        errors.append("summary must be an object")
    else:
        expected_summary = {
            "slots": len(raw_slots),
            **counts,
            "unassigned_artifacts": len(unassigned),
        }
        for k, v in expected_summary.items():
            if summary.get(k) != v:
                errors.append(f"summary.{k} is {summary.get(k)!r} but expected {v!r}")

    return {"ok": not errors, "errors": errors, "warnings": warnings}
