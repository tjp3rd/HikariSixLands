"""adapter/playbook_export: platform-agnostic social playbook bundle exporter.

Pure standard library, offline ($0, allow_paid is always False) and deterministic.
Turns finished distribution artifacts (plain export items, or a campaign_bridge
DistributionManifest object/dict) plus generic channel playbook specs into one
portable PlaybookBundle: per channel, the posting entries (video, optional
thumbnail and caption sidecar, title, description, hashtags) that satisfy that
channel's criteria, a fill status, and the items that fit no channel.

Platform-agnostic: a channel is a generic label chosen by the caller (for example
"vertical_short" or "wide_feed"), never a brand or service name. Every path in a
bundle is a portable relative POSIX path; absolute paths, drive-letter paths,
URLs and ".." escapes are rejected so a bundle moves between machines unchanged.

Input shapes (plain dicts, or the dataclasses below):

- channel: channel_id (required), aspect_ratios (list of "W:H", required),
  max_duration_s / min_duration_s (optional), formats (accepted video containers,
  optional = any), label (generic label, default = channel_id),
  require_thumbnail / require_captions (bool, default False),
  max_title_chars / max_description_chars (optional positive ints),
  max_hashtags (optional non-negative int), accepted_clearance (default ["cleared"]).
- item: path (required, relative), aspect_ratio (required), duration_s (required),
  item_id (optional, default = path), format (optional, default = file extension),
  thumbnail_path / caption_path (optional, relative), title / description
  (optional strings), hashtags (optional list), clearance (default "unknown"),
  target_channels (optional list of channel_ids the item may be posted to).
- items may instead be a DistributionManifest (object or dict with "matches");
  every matched video becomes an item whose item_id is the slot_id and whose
  target_channels is [slot_id]; a slot_id that is not a channel_id falls back to
  criteria-only placement.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, cast

__all__ = [
    "PlaybookChannelSpec",
    "PlaybookExportItem",
    "PlaybookBundle",
    "build_playbook_bundle",
    "validate_playbook_bundle",
]

BUNDLE_SCHEMA = "playbook_bundle"
BUNDLE_VERSION = "1.0"
DEFAULT_ACCEPTED_CLEARANCE: tuple[str, ...] = ("cleared",)
CHANNEL_STATUSES: tuple[str, ...] = ("filled", "partial", "empty")

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_ASPECT_RE = re.compile(r"^([1-9][0-9]*):([1-9][0-9]*)$")
_FORMAT_RE = re.compile(r"^[a-z0-9]+$")
_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_TAG_RE = re.compile(r"^[^\s#]+$")
_HOST_PREFIXES = ("/" + "workspace" + "/", "/" + "home" + "/")

_CHANNEL_KEYS = frozenset({
    "channel_id", "aspect_ratios", "max_duration_s", "min_duration_s", "formats", "label",
    "require_thumbnail", "require_captions", "max_title_chars", "max_description_chars",
    "max_hashtags", "accepted_clearance",
})
_ITEM_KEYS = frozenset({
    "path", "aspect_ratio", "duration_s", "item_id", "format", "thumbnail_path",
    "caption_path", "title", "description", "hashtags", "clearance", "target_channels",
})
_BUNDLE_KEYS = frozenset({
    "schema", "version", "bundle_id", "ready", "allow_paid", "budget", "summary",
    "channels", "entries", "unassigned_items",
})
_ENTRY_KEYS = frozenset({
    "channel_id", "status", "posts", "missing_required", "rejected",
})
_POST_KEYS = frozenset({
    "item_id", "video_path", "thumbnail_path", "caption_path", "aspect_ratio",
    "duration_s", "format", "title", "description", "hashtags", "clearance",
})
_BUDGET = {"allow_paid": False, "max_cost_usd": 0}


class PlaybookExportError(ValueError):
    """Raised when a channel spec, export item or bundle input is malformed."""


# --------------------------------------------------------------------------- #
# Small validators
# --------------------------------------------------------------------------- #
def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise PlaybookExportError(f"{label} must be a non-empty id of [A-Za-z0-9._-], got {value!r}")
    return value


def _normalize_aspect(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise PlaybookExportError(f"{label} must be an aspect ratio string like '16:9', got {value!r}")
    text = value.strip().lower().replace("x", ":")
    m = _ASPECT_RE.match(text)
    if not m:
        raise PlaybookExportError(f"{label} must be an aspect ratio 'W:H', got {value!r}")
    frac = Fraction(int(m.group(1)), int(m.group(2)))
    return f"{frac.numerator}:{frac.denominator}"


def _normalize_format(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise PlaybookExportError(f"{label} must be a format string, got {value!r}")
    text = value.strip().lower().lstrip(".")
    if text == "jpeg":
        text = "jpg"
    if not _FORMAT_RE.match(text):
        raise PlaybookExportError(f"{label} must be a simple container/extension name, got {value!r}")
    return text


def _normalize_label(value: object, label: str) -> str:
    if not isinstance(value, str) or not _LABEL_RE.match(value.strip().lower()):
        raise PlaybookExportError(f"{label} must be a lowercase label of [a-z0-9_.-], got {value!r}")
    return value.strip().lower()


def portable_relative_path(value: object, label: str = "path") -> str:
    """Return value as a portable relative POSIX path, or raise PlaybookExportError."""
    if not isinstance(value, str) or not value.strip():
        raise PlaybookExportError(f"{label} must be a non-empty relative path string, got {value!r}")
    raw = value.strip()
    text = raw.replace("\\", "/")
    if text.startswith("/") or PureWindowsPath(raw).drive or "://" in text:
        raise PlaybookExportError(f"{label} must be relative, not absolute: {value!r}")
    parts = [p for p in PurePosixPath(text).parts if p != "."]
    if not parts or ".." in parts:
        raise PlaybookExportError(f"{label} must stay inside the bundle root (no '..'): {value!r}")
    return "/".join(parts)


def _check_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise PlaybookExportError(f"{label} must be a boolean, got {value!r}")
    return value


def _check_text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise PlaybookExportError(f"{label} must be a string, got {value!r}")
    return value


def _optional_number(value: object, label: str, *, minimum: float = 0.0) -> float | None:
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise PlaybookExportError(f"{label} must be a finite number >= {minimum}, got {value!r}")
    if value < minimum:
        raise PlaybookExportError(f"{label} must be a finite number >= {minimum}, got {value!r}")
    return float(value)


def _optional_int(value: object, label: str, *, minimum: int) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise PlaybookExportError(f"{label} must be an integer >= {minimum}, got {value!r}")
    return value


def _is_sequence(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _str_list(value: object, label: str, normalize: Any, *, allow_empty: bool) -> tuple[str, ...]:
    if not _is_sequence(value):
        raise PlaybookExportError(f"{label} must be a list of strings, got {value!r}")
    out: list[str] = []
    for item in cast(Sequence[object], value):
        norm = normalize(item, label)
        if norm not in out:
            out.append(norm)
    if not out and not allow_empty:
        raise PlaybookExportError(f"{label} must not be empty")
    return tuple(sorted(out))


def _normalize_tag(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise PlaybookExportError(f"{label} must be a hashtag string, got {value!r}")
    text = value.strip().lstrip("#")
    if not _TAG_RE.match(text):
        raise PlaybookExportError(f"{label} has an invalid hashtag {value!r}")
    return text


def _hashtags(value: object, label: str) -> tuple[str, ...]:
    if not _is_sequence(value):
        raise PlaybookExportError(f"{label} must be a list of hashtags, got {value!r}")
    out: list[str] = []
    for tag in cast(Sequence[object], value):
        norm = _normalize_tag(tag, label)
        if norm.lower() not in {t.lower() for t in out}:
            out.append(norm)
    return tuple(out)


def _extension(path: str) -> str:
    name = PurePosixPath(path).name
    if "." not in name[1:]:
        raise PlaybookExportError(f"cannot infer format from path without extension: {path!r}")
    return _normalize_format(name.rsplit(".", 1)[1], "format")


# --------------------------------------------------------------------------- #
# PlaybookChannelSpec
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PlaybookChannelSpec:
    """One generic social channel a playbook wants filled with posts."""

    channel_id: str
    aspect_ratios: tuple[str, ...]
    max_duration_s: float | None = None
    min_duration_s: float | None = None
    formats: tuple[str, ...] = ()
    label: str | None = None
    require_thumbnail: bool = False
    require_captions: bool = False
    max_title_chars: int | None = None
    max_description_chars: int | None = None
    max_hashtags: int | None = None
    accepted_clearance: tuple[str, ...] = DEFAULT_ACCEPTED_CLEARANCE

    def __post_init__(self) -> None:
        set_ = object.__setattr__
        set_(self, "channel_id", _check_id(self.channel_id, "channel_id"))
        set_(self, "aspect_ratios",
             _str_list(self.aspect_ratios, "aspect_ratios", _normalize_aspect, allow_empty=False))
        set_(self, "max_duration_s", _optional_number(self.max_duration_s, "max_duration_s"))
        set_(self, "min_duration_s", _optional_number(self.min_duration_s, "min_duration_s"))
        if (self.max_duration_s is not None and self.min_duration_s is not None
                and self.min_duration_s > self.max_duration_s):
            raise PlaybookExportError("min_duration_s must not exceed max_duration_s")
        set_(self, "formats", _str_list(self.formats, "formats", _normalize_format, allow_empty=True))
        label = self.channel_id.lower() if self.label is None else self.label
        set_(self, "label", _normalize_label(label, "label"))
        set_(self, "require_thumbnail", _check_bool(self.require_thumbnail, "require_thumbnail"))
        set_(self, "require_captions", _check_bool(self.require_captions, "require_captions"))
        set_(self, "max_title_chars", _optional_int(self.max_title_chars, "max_title_chars", minimum=1))
        set_(self, "max_description_chars",
             _optional_int(self.max_description_chars, "max_description_chars", minimum=1))
        set_(self, "max_hashtags", _optional_int(self.max_hashtags, "max_hashtags", minimum=0))
        set_(self, "accepted_clearance",
             _str_list(self.accepted_clearance, "accepted_clearance", _normalize_label,
                       allow_empty=False))

    @classmethod
    def from_dict(cls, data: Any) -> PlaybookChannelSpec:
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise PlaybookExportError(f"channel must be an object, got {type(data).__name__}")
        unknown = sorted(str(k) for k in set(data) - _CHANNEL_KEYS)
        if unknown:
            raise PlaybookExportError(f"channel has unknown keys: {unknown}")
        if "channel_id" not in data or "aspect_ratios" not in data:
            raise PlaybookExportError("channel requires channel_id and aspect_ratios")
        kwargs = {k: data[k] for k in _CHANNEL_KEYS if k in data}
        for key in ("aspect_ratios", "formats", "accepted_clearance"):
            if key in kwargs and _is_sequence(kwargs[key]):
                kwargs[key] = tuple(kwargs[key])
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel_id": self.channel_id,
            "label": self.label,
            "aspect_ratios": list(self.aspect_ratios),
            "min_duration_s": self.min_duration_s,
            "max_duration_s": self.max_duration_s,
            "formats": list(self.formats),
            "require_thumbnail": self.require_thumbnail,
            "require_captions": self.require_captions,
            "max_title_chars": self.max_title_chars,
            "max_description_chars": self.max_description_chars,
            "max_hashtags": self.max_hashtags,
            "accepted_clearance": list(self.accepted_clearance),
        }


# --------------------------------------------------------------------------- #
# PlaybookExportItem
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PlaybookExportItem:
    """One finished export (video plus optional sidecars and posting text)."""

    path: str
    aspect_ratio: str
    duration_s: float
    item_id: str | None = None
    format: str | None = None
    thumbnail_path: str | None = None
    caption_path: str | None = None
    title: str = ""
    description: str = ""
    hashtags: tuple[str, ...] = ()
    clearance: str = "unknown"
    target_channels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        set_ = object.__setattr__
        set_(self, "path", portable_relative_path(self.path, "path"))
        set_(self, "aspect_ratio", _normalize_aspect(self.aspect_ratio, "aspect_ratio"))
        if not _is_number(self.duration_s) or self.duration_s < 0:
            raise PlaybookExportError(f"duration_s must be a finite number >= 0, got {self.duration_s!r}")
        set_(self, "duration_s", float(self.duration_s))
        item_id = self.path if self.item_id is None else self.item_id
        if not isinstance(item_id, str) or not item_id.strip():
            raise PlaybookExportError(f"item_id must be a non-empty string, got {self.item_id!r}")
        set_(self, "item_id", item_id.strip())
        fmt = _extension(self.path) if self.format is None else _normalize_format(self.format, "format")
        set_(self, "format", fmt)
        for key in ("thumbnail_path", "caption_path"):
            value = getattr(self, key)
            if value is not None:
                set_(self, key, portable_relative_path(value, key))
        set_(self, "title", _check_text(self.title, "title"))
        set_(self, "description", _check_text(self.description, "description"))
        set_(self, "hashtags", _hashtags(self.hashtags, "hashtags"))
        set_(self, "clearance", _normalize_label(self.clearance, "clearance"))
        set_(self, "target_channels",
             _str_list(self.target_channels, "target_channels", _check_id, allow_empty=True))

    @classmethod
    def from_dict(cls, data: Any) -> PlaybookExportItem:
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise PlaybookExportError(f"item must be an object, got {type(data).__name__}")
        unknown = sorted(str(k) for k in set(data) - _ITEM_KEYS)
        if unknown:
            raise PlaybookExportError(f"item has unknown keys: {unknown}")
        for key in ("path", "aspect_ratio", "duration_s"):
            if key not in data:
                raise PlaybookExportError(f"item requires {key}")
        kwargs = {k: data[k] for k in _ITEM_KEYS if k in data}
        for key in ("hashtags", "target_channels"):
            if key in kwargs and _is_sequence(kwargs[key]):
                kwargs[key] = tuple(kwargs[key])
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "path": self.path,
            "aspect_ratio": self.aspect_ratio,
            "duration_s": self.duration_s,
            "format": self.format,
            "thumbnail_path": self.thumbnail_path,
            "caption_path": self.caption_path,
            "title": self.title,
            "description": self.description,
            "hashtags": list(self.hashtags),
            "clearance": self.clearance,
            "target_channels": list(self.target_channels),
        }

    def to_post(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "video_path": self.path,
            "thumbnail_path": self.thumbnail_path,
            "caption_path": self.caption_path,
            "aspect_ratio": self.aspect_ratio,
            "duration_s": self.duration_s,
            "format": self.format,
            "title": self.title,
            "description": self.description,
            "hashtags": list(self.hashtags),
            "clearance": self.clearance,
        }


def _post_to_item(post: Any, where: str) -> PlaybookExportItem:
    if not isinstance(post, Mapping):
        raise PlaybookExportError(f"{where} must be an object")
    unknown = sorted(str(k) for k in set(post) - _POST_KEYS)
    if unknown:
        raise PlaybookExportError(f"{where} has unknown keys: {unknown}")
    data = {k: v for k, v in post.items() if k != "video_path"}
    if "video_path" in post:
        data["path"] = post["video_path"]
    for key in ("hashtags",):
        if key in data and _is_sequence(data[key]):
            data[key] = tuple(data[key])
    return PlaybookExportItem.from_dict(data)


# --------------------------------------------------------------------------- #
# Placement
# --------------------------------------------------------------------------- #
def _reject_reason(channel: PlaybookChannelSpec, item: PlaybookExportItem) -> str | None:
    if item.target_channels and channel.channel_id not in item.target_channels:
        return "not_targeted"
    if item.aspect_ratio not in channel.aspect_ratios:
        return "aspect_ratio"
    if channel.max_duration_s is not None and item.duration_s > channel.max_duration_s:
        return "duration_above_max"
    if channel.min_duration_s is not None and item.duration_s < channel.min_duration_s:
        return "duration_below_min"
    if channel.formats and item.format not in channel.formats:
        return "format"
    if item.clearance not in channel.accepted_clearance:
        return "clearance"
    if channel.max_title_chars is not None and len(item.title) > channel.max_title_chars:
        return "title_too_long"
    if (channel.max_description_chars is not None
            and len(item.description) > channel.max_description_chars):
        return "description_too_long"
    if channel.max_hashtags is not None and len(item.hashtags) > channel.max_hashtags:
        return "too_many_hashtags"
    return None


def _missing_required(channel: PlaybookChannelSpec, item: PlaybookExportItem) -> list[str]:
    missing: list[str] = []
    if channel.require_thumbnail and item.thumbnail_path is None:
        missing.append("thumbnail")
    if channel.require_captions and item.caption_path is None:
        missing.append("captions")
    return missing


def _place(channels: Sequence[PlaybookChannelSpec],
           items: Sequence[PlaybookExportItem]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    used: set[str] = set()
    for channel in channels:
        posts: list[dict[str, Any]] = []
        rejected: dict[str, int] = {}
        for item in items:
            reason = _reject_reason(channel, item)
            if reason is not None:
                rejected[reason] = rejected.get(reason, 0) + 1
                continue
            missing = _missing_required(channel, item)
            posts.append({"item": item, "missing": missing})
            used.add(str(item.item_id))
        posts.sort(key=lambda p: (bool(p["missing"]), str(p["item"].item_id), p["item"].path))
        complete = sum(1 for p in posts if not p["missing"])
        if complete:
            status = "filled"
        elif posts:
            status = "partial"
        else:
            status = "empty"
        entries.append({
            "channel_id": channel.channel_id,
            "status": status,
            "posts": [{**p["item"].to_post(), "missing_required": p["missing"]} for p in posts],
            "missing_required": sorted({m for p in posts for m in p["missing"]}),
            "rejected": {k: rejected[k] for k in sorted(rejected)},
        })
    unassigned = [i.to_dict() for i in sorted(items, key=lambda i: (str(i.item_id), i.path))
                  if str(i.item_id) not in used]
    return entries, unassigned


def _items_from_manifest(manifest: Any) -> list[dict[str, Any]]:
    data = manifest.to_dict() if hasattr(manifest, "to_dict") else manifest
    if not isinstance(data, Mapping) or not _is_sequence(data.get("matches")):
        raise PlaybookExportError("distribution manifest must contain a matches list")
    out: list[dict[str, Any]] = []
    for i, match in enumerate(data["matches"]):
        where = f"matches[{i}]"
        if not isinstance(match, Mapping):
            raise PlaybookExportError(f"{where} must be an object")
        video = match.get("video")
        if video is None:
            continue
        if not isinstance(video, Mapping):
            raise PlaybookExportError(f"{where}.video must be an object or null")
        item: dict[str, Any] = {"path": video.get("path"), "aspect_ratio": video.get("aspect_ratio"),
                                "duration_s": video.get("duration_s"),
                                "clearance": video.get("clearance", "unknown")}
        if video.get("format") is not None:
            item["format"] = video.get("format")
        slot_id = match.get("slot_id")
        if isinstance(slot_id, str) and slot_id:
            item["item_id"] = slot_id
            item["target_channels"] = [slot_id]
        for kind, key in (("thumbnail", "thumbnail_path"), ("caption", "caption_path")):
            side = match.get(kind)
            if isinstance(side, Mapping) and side.get("path") is not None:
                item[key] = side.get("path")
        out.append(item)
    return out


def _coerce_channels(channels: Any) -> list[PlaybookChannelSpec]:
    if not _is_sequence(channels):
        raise PlaybookExportError("channels must be a list")
    out: list[PlaybookChannelSpec] = []
    seen: set[str] = set()
    for i, raw in enumerate(channels):
        try:
            spec = PlaybookChannelSpec.from_dict(raw)
        except PlaybookExportError as exc:
            raise PlaybookExportError(f"channels[{i}]: {exc}") from exc
        if spec.channel_id in seen:
            raise PlaybookExportError(f"duplicate channel_id {spec.channel_id!r}")
        seen.add(spec.channel_id)
        out.append(spec)
    return sorted(out, key=lambda c: c.channel_id)


def _coerce_items(items: Any, channel_ids: set[str]) -> list[PlaybookExportItem]:
    from_manifest = isinstance(items, Mapping) or (
        hasattr(items, "to_dict") and not isinstance(items, PlaybookExportItem)
    )
    raw_items: Any = _items_from_manifest(items) if from_manifest else items
    if not _is_sequence(raw_items):
        raise PlaybookExportError("items must be a list or a distribution manifest")
    out: list[PlaybookExportItem] = []
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    for i, raw in enumerate(raw_items):
        try:
            item = PlaybookExportItem.from_dict(raw)
        except PlaybookExportError as exc:
            raise PlaybookExportError(f"items[{i}]: {exc}") from exc
        if str(item.item_id) in seen_ids:
            raise PlaybookExportError(f"duplicate item_id {item.item_id!r}")
        if item.path in seen_paths:
            raise PlaybookExportError(f"duplicate item path {item.path!r}")
        seen_ids.add(str(item.item_id))
        seen_paths.add(item.path)
        # A manifest slot that names no declared channel falls back to criteria-only placement.
        if from_manifest and item.target_channels and not set(item.target_channels) & channel_ids:
            object.__setattr__(item, "target_channels", ())
        out.append(item)
    return out


# --------------------------------------------------------------------------- #
# PlaybookBundle
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PlaybookBundle:
    """Deterministic, portable social playbook bundle."""

    bundle_id: str
    channels: tuple[dict[str, Any], ...]
    entries: tuple[dict[str, Any], ...]
    unassigned_items: tuple[dict[str, Any], ...]
    summary: dict[str, int]
    schema: str = BUNDLE_SCHEMA
    version: str = BUNDLE_VERSION

    @property
    def ready(self) -> bool:
        return bool(self.entries) and all(e["status"] == "filled" for e in self.entries)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "version": self.version,
            "bundle_id": self.bundle_id,
            "ready": self.ready,
            "allow_paid": False,
            "budget": dict(_BUDGET),
            "summary": dict(self.summary),
            "channels": [dict(c) for c in self.channels],
            "entries": [dict(e) for e in self.entries],
            "unassigned_items": [dict(u) for u in self.unassigned_items],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def build_playbook_bundle(
    channels: Sequence[Any], items: Any, *, bundle_id: str = "playbook"
) -> PlaybookBundle:
    """Build a deterministic PlaybookBundle placing items on every channel they fit."""
    bid = _check_id(bundle_id, "bundle_id")
    specs = _coerce_channels(channels)
    parsed = _coerce_items(items, {c.channel_id for c in specs})
    entries, unassigned = _place(specs, parsed)
    summary = {
        "channels": len(specs),
        "items": len(parsed),
        "filled": sum(1 for e in entries if e["status"] == "filled"),
        "partial": sum(1 for e in entries if e["status"] == "partial"),
        "empty": sum(1 for e in entries if e["status"] == "empty"),
        "posts": sum(len(e["posts"]) for e in entries),
        "unassigned_items": len(unassigned),
    }
    return PlaybookBundle(
        bundle_id=bid,
        channels=tuple(c.to_dict() for c in specs),
        entries=tuple(entries),
        unassigned_items=tuple(unassigned),
        summary=summary,
    )


def _host_path_hits(obj: Any, where: str, errors: list[str]) -> None:
    if isinstance(obj, str):
        if any(p in obj for p in _HOST_PREFIXES) or obj.startswith("/"):
            errors.append(f"{where}: host or absolute path {obj!r}")
    elif isinstance(obj, Mapping):
        for k in sorted(obj, key=str):
            _host_path_hits(obj[k], f"{where}.{k}", errors)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _host_path_hits(v, f"{where}[{i}]", errors)


def validate_playbook_bundle(bundle: Any) -> dict[str, Any]:
    """Validate a PlaybookBundle (object, dict or JSON string).

    Returns {"ok": bool, "errors": [...], "warnings": [...]}. Checks structure,
    schema/version, the $0 budget, portable paths, that every post satisfies its
    channel's criteria and required sidecars, and that status, ready, summary and
    unassigned_items agree with the placement.
    """
    errors: list[str] = []
    warnings: list[str] = []
    data: Any = bundle
    if isinstance(bundle, PlaybookBundle):
        data = bundle.to_dict()
    elif isinstance(bundle, str):
        try:
            data = json.loads(bundle)
        except json.JSONDecodeError as exc:
            return {"ok": False, "errors": [f"bundle is not valid JSON: {exc}"], "warnings": []}
    if not isinstance(data, Mapping):
        return {"ok": False, "errors": ["bundle must be an object"], "warnings": []}
    data = dict(data)

    unknown = sorted(str(k) for k in set(data) - _BUNDLE_KEYS)
    if unknown:
        errors.append(f"bundle has unknown keys: {unknown}")
    for key in sorted(_BUNDLE_KEYS):
        if key not in data:
            errors.append(f"bundle is missing key {key!r}")
    if data.get("schema") != BUNDLE_SCHEMA:
        errors.append(f"schema must be {BUNDLE_SCHEMA!r}, got {data.get('schema')!r}")
    if data.get("version") != BUNDLE_VERSION:
        errors.append(f"version must be {BUNDLE_VERSION!r}, got {data.get('version')!r}")
    try:
        _check_id(data.get("bundle_id"), "bundle_id")
    except PlaybookExportError as exc:
        errors.append(str(exc))
    if data.get("allow_paid") is not False or data.get("budget") != _BUDGET:
        errors.append("bundle must stay $0 (allow_paid false, max_cost_usd 0)")
    _host_path_hits(data, "bundle", errors)

    specs: dict[str, PlaybookChannelSpec] = {}
    raw_channels = data.get("channels")
    if not _is_sequence(raw_channels):
        errors.append("channels must be a list")
        raw_channels = []
    for i, raw in enumerate(raw_channels):
        try:
            spec = PlaybookChannelSpec.from_dict(raw)
        except PlaybookExportError as exc:
            errors.append(f"channels[{i}]: {exc}")
            continue
        if spec.channel_id in specs:
            errors.append(f"channels[{i}]: duplicate channel_id {spec.channel_id!r}")
        specs[spec.channel_id] = spec
    ids = [str(c.get("channel_id")) for c in raw_channels if isinstance(c, Mapping)]
    if ids != sorted(ids):
        warnings.append("channels are not sorted by channel_id")

    placed: dict[str, dict[str, Any]] = {}
    counts = {"filled": 0, "partial": 0, "empty": 0}
    post_count = 0
    structurally_ok = True
    seen_channels: set[str] = set()
    entries = data.get("entries")
    if not _is_sequence(entries):
        errors.append("entries must be a list")
        entries = []
        structurally_ok = False
    for i, entry in enumerate(entries):
        where = f"entries[{i}]"
        if not isinstance(entry, Mapping):
            errors.append(f"{where}: must be an object")
            structurally_ok = False
            continue
        extra = sorted(str(k) for k in set(entry) - _ENTRY_KEYS)
        if extra:
            errors.append(f"{where}: unknown keys {extra}")
        cid = entry.get("channel_id")
        spec = specs.get(cid) if isinstance(cid, str) else None
        if spec is None:
            errors.append(f"{where}: channel_id {cid!r} is not declared in channels")
            structurally_ok = False
            continue
        if cid in seen_channels:
            errors.append(f"{where}: duplicate entry for channel_id {cid!r}")
        seen_channels.add(str(cid))
        posts = entry.get("posts")
        if not _is_sequence(posts):
            errors.append(f"{where}.posts must be a list")
            structurally_ok = False
            continue
        complete = 0
        all_missing: set[str] = set()
        for j, post in enumerate(posts):
            pwhere = f"{where}.posts[{j}]"
            post_count += 1
            if not isinstance(post, Mapping):
                errors.append(f"{pwhere}: must be an object")
                continue
            try:
                item = _post_to_item({k: v for k, v in post.items() if k != "missing_required"}, pwhere)
            except PlaybookExportError as exc:
                errors.append(str(exc))
                continue
            reason = _reject_reason(spec, item)
            if reason is not None:
                errors.append(f"{pwhere}: item {item.item_id!r} fails channel criterion {reason}")
            missing = _missing_required(spec, item)
            if post.get("missing_required") != missing:
                errors.append(f"{pwhere}: missing_required does not agree with channel requirements")
            all_missing.update(missing)
            if not missing:
                complete += 1
            placed.setdefault(str(item.item_id), item.to_dict())
        if entry.get("missing_required") != sorted(all_missing):
            errors.append(f"{where}: missing_required does not agree with posts")
        expected = "filled" if complete else ("partial" if posts else "empty")
        status = entry.get("status")
        if status not in CHANNEL_STATUSES:
            errors.append(f"{where}: status must be filled, partial or empty, got {status!r}")
            structurally_ok = False
        else:
            counts[str(status)] += 1
            if status != expected:
                errors.append(f"{where}: status {status!r} but posts imply {expected!r}")
        rejected = entry.get("rejected")
        if not isinstance(rejected, Mapping) or not all(
            isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in rejected.values()
        ):
            errors.append(f"{where}: rejected must map reasons to non-negative counts")
    for cid in sorted(set(specs) - seen_channels):
        errors.append(f"channel {cid!r} has no entry")

    unassigned = data.get("unassigned_items")
    unassigned_ids: set[str] = set()
    if not _is_sequence(unassigned):
        errors.append("unassigned_items must be a list")
        unassigned = []
    for i, raw in enumerate(unassigned):
        try:
            item = PlaybookExportItem.from_dict(raw)
        except PlaybookExportError as exc:
            errors.append(f"unassigned_items[{i}]: {exc}")
            continue
        if str(item.item_id) in placed:
            errors.append(f"unassigned_items[{i}]: item {item.item_id!r} is also placed")
        unassigned_ids.add(str(item.item_id))

    expected_ready = structurally_ok and bool(entries) and counts["filled"] == len(entries)
    if "ready" in data and data["ready"] is not expected_ready:
        errors.append(f"ready is {data['ready']!r} but entries imply {expected_ready!r}")
    summary = data.get("summary")
    if not isinstance(summary, Mapping):
        errors.append("summary must be an object")
    else:
        expected_summary = {
            "channels": len(raw_channels),
            "items": len(set(placed) | unassigned_ids),
            **counts,
            "posts": post_count,
            "unassigned_items": len(unassigned),
        }
        for k, v in expected_summary.items():
            if summary.get(k) != v:
                errors.append(f"summary.{k} is {summary.get(k)!r} but expected {v!r}")
    return {"ok": not errors, "errors": errors, "warnings": warnings}
