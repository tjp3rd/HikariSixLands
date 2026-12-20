"""LocalizationPack: multi-language localization and dub/subtitle pack contract.

A LocalizationPack lists the localized deliverables of one content item (an episode,
a scene, or a single shot). Each deliverable is a LocaleTrack: one locale, one kind
(``subtitle``, ``caption``, ``dub`` or ``audio_description``), one relative file path,
and optionally the dialogue line ids it covers and its duration.

Guarantees:
- deterministic ordering: tracks are sorted by locale, then kind, then path;
- locale tags are canonicalised (language lower, script Title, region UPPER);
- duplicate ``(locale, kind)`` pairs are rejected (build raises, validate reports);
- every track path must be relative POSIX-style and may not escape its base folder;
- :func:`check_locale_parity` compares each locale against a reference locale and
  reports missing kinds, missing line ids, extra line ids, and duration drift.

The pack is a plain dict (JSON-serialisable). No schema file is added here; the
schema directory is reserved for the integration pass.

Standard library only; offline, $0.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Mapping

LOCALIZATION_PACK_VERSION = "1.0"
TRACK_KINDS: tuple[str, ...] = ("audio_description", "caption", "dub", "subtitle")
_TEXT_KINDS = frozenset({"subtitle", "caption"})
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_TOP_KEYS = frozenset({
    "pack_version", "content_id", "source_locale", "tracks", "locales", "kinds", "track_count",
})
_TRACK_KEYS = frozenset({"locale", "kind", "path", "line_ids", "duration_s", "format"})

__all__ = [
    "LOCALIZATION_PACK_VERSION",
    "TRACK_KINDS",
    "LocaleParityResult",
    "LocaleTrack",
    "LocalizationPack",
    "LocalizationPackError",
    "LocalizationValidationResult",
    "build_localization_pack",
    "canonical_locale",
    "check_locale_parity",
    "validate_localization_pack",
]


class LocalizationPackError(ValueError):
    """Raised when a LocalizationPack cannot be built from the given inputs."""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _round_s(value: float) -> float:
    return round(float(value), 6)


def canonical_locale(locale: Any) -> str:
    """Return a canonical locale tag (``en-us`` -> ``en-US``, ``zh-hant-tw`` -> ``zh-Hant-TW``).

    Raises LocalizationPackError when the tag is not well formed.
    """
    if not isinstance(locale, str) or not locale.strip():
        raise LocalizationPackError("locale must be a non-empty string")
    tag = locale.strip().replace("_", "-")
    if not _LOCALE_RE.match(tag):
        raise LocalizationPackError(f"locale {locale!r} is not a valid language tag")
    parts = tag.split("-")
    out = [parts[0].lower()]
    for part in parts[1:]:
        if len(part) == 4 and part.isalpha():
            out.append(part.title())
        elif (len(part) == 2 and part.isalpha()) or (len(part) == 3 and part.isdigit()):
            out.append(part.upper())
        else:
            out.append(part.lower())
    return "-".join(out)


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


def _line_ids_problem(value: Any) -> str | None:
    if not isinstance(value, (list, tuple)):
        return "must be a list of line ids"
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not _ID_RE.match(item):
            return f"contains invalid line id {item!r}"
        if item in seen:
            return f"contains duplicate line id {item!r}"
        seen.add(item)
    return None


@dataclass(frozen=True)
class LocaleTrack:
    """One localized deliverable: locale, kind, relative path, optional line ids / duration / format."""

    locale: str
    kind: str
    path: str
    line_ids: tuple[str, ...] | None = None
    duration_s: float | None = None
    format: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "locale": self.locale,
            "kind": self.kind,
            "path": self.path.replace("\\", "/") if isinstance(self.path, str) else self.path,
        }
        if self.line_ids is not None:
            out["line_ids"] = list(self.line_ids)
        if self.duration_s is not None:
            out["duration_s"] = _round_s(self.duration_s) if _is_number(self.duration_s) else self.duration_s
        if self.format is not None:
            out["format"] = self.format
        return out

    @classmethod
    def from_obj(cls, obj: Any) -> "LocaleTrack":
        """Coerce a LocaleTrack or a mapping into a LocaleTrack (raises LocalizationPackError)."""
        if isinstance(obj, cls):
            return obj
        if not isinstance(obj, Mapping):
            raise LocalizationPackError(f"track entry must be a LocaleTrack or mapping, got {type(obj).__name__}")
        unknown = sorted(str(k) for k in set(obj) - _TRACK_KEYS)
        if unknown:
            raise LocalizationPackError(f"track entry has unknown keys: {', '.join(unknown)}")
        for key in ("locale", "kind", "path"):
            if key not in obj:
                raise LocalizationPackError(f"track entry missing required key {key!r}")
        line_ids = obj.get("line_ids")
        return cls(
            locale=obj["locale"],
            kind=obj["kind"],
            path=obj["path"],
            line_ids=tuple(line_ids) if isinstance(line_ids, (list, tuple)) else line_ids,
            duration_s=obj.get("duration_s"),
            format=obj.get("format"),
        )


@dataclass
class LocalizationPack:
    """Typed view of a LocalizationPack dict."""

    content_id: str
    source_locale: str
    tracks: list[LocaleTrack] = field(default_factory=list)
    pack_version: str = LOCALIZATION_PACK_VERSION

    def to_dict(self) -> dict[str, Any]:
        tracks = [t.to_dict() for t in self.tracks]
        return {
            "pack_version": self.pack_version,
            "content_id": self.content_id,
            "source_locale": self.source_locale,
            "tracks": tracks,
            "locales": sorted({t["locale"] for t in tracks if isinstance(t["locale"], str)}),
            "kinds": sorted({t["kind"] for t in tracks if isinstance(t["kind"], str)}),
            "track_count": len(tracks),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "LocalizationPack":
        tracks = data.get("tracks")
        if not isinstance(tracks, list):
            raise LocalizationPackError("tracks must be a list")
        return cls(
            content_id=data.get("content_id", ""),
            source_locale=data.get("source_locale", ""),
            tracks=[LocaleTrack.from_obj(t) for t in tracks],
            pack_version=data.get("pack_version", LOCALIZATION_PACK_VERSION),
        )


@dataclass
class LocalizationValidationResult:
    """Outcome of validating one LocalizationPack."""

    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    locales: list[str] = field(default_factory=list)
    duplicate_tracks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "locales": list(self.locales),
            "duplicate_tracks": list(self.duplicate_tracks),
        }


@dataclass
class LocaleParityResult:
    """Outcome of comparing every locale in a pack against the reference locale."""

    passed: bool
    reference_locale: str | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing_kinds: dict[str, list[str]] = field(default_factory=dict)
    missing_line_ids: dict[str, list[str]] = field(default_factory=dict)
    extra_line_ids: dict[str, list[str]] = field(default_factory=dict)
    duration_drift: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "reference_locale": self.reference_locale,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "missing_kinds": {k: list(v) for k, v in sorted(self.missing_kinds.items())},
            "missing_line_ids": {k: list(v) for k, v in sorted(self.missing_line_ids.items())},
            "extra_line_ids": {k: list(v) for k, v in sorted(self.extra_line_ids.items())},
            "duration_drift": dict(sorted(self.duration_drift.items())),
        }


def _track_errors(track: LocaleTrack, label: str) -> list[str]:
    errs: list[str] = []
    try:
        canonical_locale(track.locale)
    except LocalizationPackError as exc:
        errs.append(f"{label}: {exc}")
    if not isinstance(track.kind, str) or track.kind not in TRACK_KINDS:
        errs.append(f"{label}: kind must be one of {', '.join(TRACK_KINDS)}")
    problem = _path_problem(track.path)
    if problem:
        errs.append(f"{label}: path {problem}")
    if track.line_ids is not None:
        problem = _line_ids_problem(track.line_ids)
        if problem:
            errs.append(f"{label}: line_ids {problem}")
    if track.duration_s is not None and (not _is_number(track.duration_s) or track.duration_s < 0):
        errs.append(f"{label}: duration_s must be a finite number >= 0")
    if track.format is not None and (not isinstance(track.format, str) or not _ID_RE.match(track.format)):
        errs.append(f"{label}: format must be a short identifier string")
    return errs


def _duplicate_pairs(tracks: Iterable[LocaleTrack]) -> list[str]:
    seen: set[tuple[str, str]] = set()
    dups: list[str] = []
    for t in tracks:
        try:
            loc = canonical_locale(t.locale)
        except LocalizationPackError:
            continue
        if not isinstance(t.kind, str):
            continue
        key = (loc, t.kind)
        label = f"{key[0]}/{key[1]}"
        if key in seen and label not in dups:
            dups.append(label)
        seen.add(key)
    return dups


def _sort_key(track: LocaleTrack) -> tuple[str, str, str]:
    return str(track.locale), str(track.kind), str(track.path)


def build_localization_pack(
    content_id: str,
    source_locale: str,
    tracks: Iterable[LocaleTrack | Mapping[str, Any]],
    *,
    require_source_track: bool = True,
) -> dict[str, Any]:
    """Build a validated LocalizationPack dict with canonical locales and deterministic track order.

    Raises LocalizationPackError on invalid ids, locales, kinds, unsafe paths, bad line ids
    or durations, duplicate ``(locale, kind)`` pairs, or a missing source-locale track
    (unless ``require_source_track=False``).
    """
    if isinstance(tracks, (str, bytes, Mapping)):
        raise LocalizationPackError("tracks must be a list of LocaleTrack or mappings")
    items = [LocaleTrack.from_obj(t) for t in tracks]
    if not items:
        raise LocalizationPackError("tracks must contain at least one track")
    if not isinstance(content_id, str) or not _ID_RE.match(content_id):
        raise LocalizationPackError(f"content_id must match {_ID_RE.pattern}")
    source = canonical_locale(source_locale)

    problems: list[str] = []
    normalized: list[LocaleTrack] = []
    for idx, t in enumerate(items):
        problems.extend(_track_errors(t, f"tracks[{idx}]"))
        try:
            loc = canonical_locale(t.locale)
        except LocalizationPackError:
            loc = str(t.locale)
        path = t.path.replace("\\", "/") if isinstance(t.path, str) else t.path
        normalized.append(LocaleTrack(
            locale=loc,
            kind=t.kind,
            path=path,
            line_ids=tuple(t.line_ids) if isinstance(t.line_ids, tuple) else t.line_ids,
            duration_s=t.duration_s,
            format=t.format,
        ))
    dups = _duplicate_pairs(normalized)
    if dups:
        problems.append(f"duplicate locale/kind pairs: {', '.join(dups)}")
    if require_source_track and not problems and source not in {t.locale for t in normalized}:
        problems.append(f"no track for source_locale {source!r}")
    if problems:
        raise LocalizationPackError("; ".join(problems))

    normalized.sort(key=_sort_key)
    pack = LocalizationPack(content_id=content_id, source_locale=source, tracks=normalized).to_dict()
    result = validate_localization_pack(pack)
    if not result.passed:
        raise LocalizationPackError("; ".join(result.errors))
    return pack


def validate_localization_pack(pack: Any) -> LocalizationValidationResult:
    """Validate a LocalizationPack dict (or LocalizationPack) and report all problems found."""
    if isinstance(pack, LocalizationPack):
        pack = pack.to_dict()
    if not isinstance(pack, Mapping):
        return LocalizationValidationResult(False, [f"pack must be a mapping, got {type(pack).__name__}"])

    errors: list[str] = []
    warnings: list[str] = []
    unknown = sorted(str(k) for k in set(pack) - _TOP_KEYS)
    if unknown:
        errors.append(f"unknown keys: {', '.join(unknown)}")
    version = pack.get("pack_version", LOCALIZATION_PACK_VERSION)
    if version != LOCALIZATION_PACK_VERSION:
        errors.append(f"pack_version must be {LOCALIZATION_PACK_VERSION!r}, got {version!r}")
    content_id = pack.get("content_id")
    if not isinstance(content_id, str) or not _ID_RE.match(content_id):
        errors.append(f"content_id must match {_ID_RE.pattern}")

    source: str | None = None
    if "source_locale" not in pack:
        errors.append("missing required key 'source_locale'")
    else:
        try:
            source = canonical_locale(pack["source_locale"])
            if source != pack["source_locale"]:
                warnings.append(f"source_locale {pack['source_locale']!r} is not canonical; expected {source!r}")
        except LocalizationPackError as exc:
            errors.append(f"source_locale: {exc}")

    tracks_raw = pack.get("tracks")
    if not isinstance(tracks_raw, list):
        errors.append("tracks must be a list")
        return LocalizationValidationResult(False, errors, warnings)
    if not tracks_raw:
        errors.append("tracks must contain at least one track")
        return LocalizationValidationResult(False, errors, warnings)

    refs: list[LocaleTrack] = []
    for idx, raw in enumerate(tracks_raw):
        label = f"tracks[{idx}]"
        try:
            ref = LocaleTrack.from_obj(raw)
        except LocalizationPackError as exc:
            errors.append(f"{label}: {exc}")
            continue
        errs = _track_errors(ref, label)
        if not errs:
            if canonical_locale(ref.locale) != ref.locale:
                warnings.append(f"{label}: locale {ref.locale!r} is not canonical; rebuild for canonical tags")
            if isinstance(ref.path, str) and "\\" in ref.path:
                errors.append(f"{label}: path must use POSIX '/' separators")
        errors.extend(errs)
        refs.append(ref)

    dups = _duplicate_pairs(refs)
    if dups:
        errors.append(f"duplicate locale/kind pairs: {', '.join(dups)}")
    keys = [_sort_key(r) for r in refs if all(isinstance(v, str) for v in (r.locale, r.kind, r.path))]
    if len(keys) == len(refs) and keys != sorted(keys):
        warnings.append("tracks are not stored in sorted order; rebuild for deterministic order")
    locales: list[str] = []
    for r in refs:
        try:
            loc = canonical_locale(r.locale)
        except LocalizationPackError:
            continue
        if loc not in locales:
            locales.append(loc)
    locales.sort()
    if source is not None and locales and source not in locales:
        warnings.append(f"no track for source_locale {source!r}")
    stored_locales = sorted({r.locale for r in refs if isinstance(r.locale, str)})
    for key, expected in (
        ("locales", stored_locales),
        ("kinds", sorted({r.kind for r in refs if isinstance(r.kind, str)})),
    ):
        if key in pack and pack[key] != expected:
            errors.append(f"{key} {pack[key]!r} does not match tracks {expected!r}")
    if "track_count" in pack and pack["track_count"] != len(tracks_raw):
        errors.append(f"track_count {pack['track_count']!r} does not match {len(tracks_raw)} tracks")
    return LocalizationValidationResult(not errors, errors, warnings, locales, dups)


def check_locale_parity(
    pack: Any,
    *,
    reference_locale: str | None = None,
    required_kinds: Iterable[str] | None = None,
    duration_tolerance_s: float = 0.5,
) -> LocaleParityResult:
    """Compare every locale in a pack with the reference locale (default: ``source_locale``).

    For each kind present in the reference locale, every other locale must provide that kind.
    ``required_kinds`` adds kinds that every locale (including the reference) must provide.
    For text kinds (subtitle, caption) line ids are compared as sets when both tracks list
    them; audio kinds (dub, audio_description) compare durations against the reference within
    ``duration_tolerance_s`` (drift is an error for audio kinds, a warning for text kinds).
    An invalid pack yields ``passed=False`` with the validation errors.
    """
    if not _is_number(duration_tolerance_s) or duration_tolerance_s < 0:
        raise LocalizationPackError("duration_tolerance_s must be a finite number >= 0")
    validation = validate_localization_pack(pack)
    if not validation.passed:
        return LocaleParityResult(False, None, [f"invalid pack: {e}" for e in validation.errors])
    data = pack.to_dict() if isinstance(pack, LocalizationPack) else pack
    tracks = [LocaleTrack.from_obj(t) for t in data["tracks"]]
    by_locale: dict[str, dict[str, LocaleTrack]] = {}
    for t in tracks:
        by_locale.setdefault(canonical_locale(t.locale), {})[t.kind] = t

    ref = canonical_locale(reference_locale) if reference_locale is not None else canonical_locale(data["source_locale"])
    result = LocaleParityResult(True, ref)
    result.warnings.extend(validation.warnings)
    if ref not in by_locale:
        result.errors.append(f"reference locale {ref!r} has no tracks")
        result.passed = False
        return result

    extra_required: set[str] = set()
    if required_kinds is not None:
        if isinstance(required_kinds, (str, bytes)):
            raise LocalizationPackError("required_kinds must be a list of kinds")
        for k in required_kinds:
            if k not in TRACK_KINDS:
                raise LocalizationPackError(f"required kind {k!r} must be one of {', '.join(TRACK_KINDS)}")
            extra_required.add(k)

    ref_tracks = by_locale[ref]
    expected = sorted(set(ref_tracks) | extra_required)
    for kind in sorted(extra_required - set(ref_tracks)):
        result.missing_kinds.setdefault(ref, []).append(kind)
        result.errors.append(f"{ref}: missing required kind {kind!r}")

    for loc in sorted(by_locale):
        if loc == ref:
            continue
        have = by_locale[loc]
        for kind in expected:
            if kind not in have:
                result.missing_kinds.setdefault(loc, []).append(kind)
                result.errors.append(f"{loc}: missing kind {kind!r} required by reference {ref!r}")
                continue
            ref_t, loc_t = ref_tracks.get(kind), have[kind]
            label = f"{loc}/{kind}"
            if ref_t is None:
                continue
            if kind in _TEXT_KINDS and ref_t.line_ids is not None and loc_t.line_ids is not None:
                ref_ids, loc_ids = set(ref_t.line_ids), set(loc_t.line_ids)
                missing = sorted(ref_ids - loc_ids)
                extra = sorted(loc_ids - ref_ids)
                if missing:
                    result.missing_line_ids[label] = missing
                    result.errors.append(f"{label}: missing line ids {', '.join(missing)}")
                if extra:
                    result.extra_line_ids[label] = extra
                    result.warnings.append(f"{label}: extra line ids {', '.join(extra)}")
            elif kind in _TEXT_KINDS and (ref_t.line_ids is None) != (loc_t.line_ids is None):
                result.warnings.append(f"{label}: line ids listed on only one side; line parity not checked")
            if ref_t.duration_s is not None and loc_t.duration_s is not None:
                drift = _round_s(abs(float(loc_t.duration_s) - float(ref_t.duration_s)))
                if drift > duration_tolerance_s:
                    result.duration_drift[label] = drift
                    msg = f"{label}: duration differs from {ref!r} by {drift}s (tolerance {duration_tolerance_s}s)"
                    if kind in _TEXT_KINDS:
                        result.warnings.append(msg)
                    else:
                        result.errors.append(msg)

    result.passed = not result.errors
    return result
