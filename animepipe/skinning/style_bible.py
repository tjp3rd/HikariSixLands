"""Pure-JSON visual style-bible token pack for Skinning (animepipe v1.3).

A style bible stores reusable visual style tokens (lighting, palette, line
weight, atmosphere, and negative-prompt tokens) as deterministic JSON. It
carries no lore, story, or character content: token text is supplied by the
caller and is only checked for structure.

* ``validate_style_bible(data)`` checks a decoded JSON object (or a
  ``StyleBible``) and returns a list of human-readable problems. An empty list
  means valid. It never raises for bad content and never mutates its input.
* ``load_style_bible(path)`` reads a UTF-8 JSON file and returns a frozen
  ``StyleBible``. Missing, non-UTF-8, non-JSON, or invalid files raise
  ``ValueError`` naming only the file's basename.
* ``merge_style_into_prompt(prompt, bible, provider="generic")`` appends the
  bible's positive tokens (base tokens, then that provider's override tokens)
  to a prompt in fixed category order, skipping tokens already present in the
  prompt as a whole phrase. It then appends the deduplicated negative tokens as
  a trailing ``negative prompt: ...`` section. Sections are joined with `, `
  for ``kling`` and `. ` for every other provider.

Supported providers: ``grok_imagine``, ``kling``, ``seedance``, ``runway``,
``generic``. Pure standard library. $0, offline, no network imports, no
timestamps, and no absolute paths in results or error messages.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STYLE_BIBLE_SCHEMA_VERSION = "1.0"

SUPPORTED_STYLE_PROVIDERS: tuple[str, ...] = ("grok_imagine", "kling", "seedance", "runway", "generic")

TOKEN_CATEGORIES: tuple[str, ...] = ("lighting", "palette", "line_weight", "atmosphere")
NEGATIVE_CATEGORY = "negative_prompt"
ALL_CATEGORIES: tuple[str, ...] = TOKEN_CATEGORIES + (NEGATIVE_CATEGORY,)

_TOP_LEVEL_META_KEYS: frozenset[str] = frozenset({"schema_version", "bible_id", "provider_overrides"})

PROVIDER_TOKEN_JOINER: dict[str, str] = {
    "grok_imagine": ". ",
    "kling": ", ",
    "seedance": ". ",
    "runway": ". ",
    "generic": ". ",
}

NEGATIVE_LABEL = "negative prompt: "
MAX_TOKEN_CHARS = 200

_BIBLE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\ufeff]")
_WS_RE = re.compile(r"\s+")
_TRAILING_PUNCT = " .,;:"


def _normalize(text: str) -> str:
    """NFC-normalize, drop control/zero-width characters, collapse whitespace, strip."""
    value = unicodedata.normalize("NFC", text)
    value = _CONTROL_RE.sub(" ", value)
    return _WS_RE.sub(" ", value).strip()


def _key(text: str) -> str:
    """Case-insensitive dedupe key that ignores surrounding punctuation."""
    return _normalize(text).strip(_TRAILING_PUNCT).casefold()


def _dedupe(tokens: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Drop empty and repeated tokens (case-insensitive), keeping first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for token in tokens:
        cleaned = _normalize(token).rstrip(_TRAILING_PUNCT).strip()
        k = _key(cleaned)
        if k and k not in seen:
            seen.add(k)
            out.append(cleaned)
    return tuple(out)


@dataclass(frozen=True)
class StyleTokenSet:
    """Visual style tokens grouped by category, in deterministic order."""

    lighting: tuple[str, ...] = ()
    palette: tuple[str, ...] = ()
    line_weight: tuple[str, ...] = ()
    atmosphere: tuple[str, ...] = ()
    negative_prompt: tuple[str, ...] = ()

    def positive_tokens(self) -> tuple[str, ...]:
        """Positive tokens in fixed order: lighting, palette, line weight, atmosphere."""
        out: list[str] = []
        for category in TOKEN_CATEGORIES:
            out.extend(getattr(self, category))
        return tuple(out)

    def to_dict(self) -> dict[str, list[str]]:
        return {category: list(getattr(self, category)) for category in ALL_CATEGORIES}


@dataclass(frozen=True)
class StyleBible:
    """A validated, normalized style bible."""

    bible_id: str
    tokens: StyleTokenSet
    provider_overrides: tuple[tuple[str, StyleTokenSet], ...] = ()
    schema_version: str = STYLE_BIBLE_SCHEMA_VERSION

    def tokens_for(self, provider: str) -> StyleTokenSet:
        """Base tokens followed by this provider's override tokens, deduplicated.

        A negative token that is also a positive token for this provider is dropped.
        """
        if not isinstance(provider, str) or provider not in SUPPORTED_STYLE_PROVIDERS:
            raise ValueError(
                f"unknown style provider {provider!r}; supported: {', '.join(SUPPORTED_STYLE_PROVIDERS)}"
            )
        override = StyleTokenSet()
        for name, token_set in self.provider_overrides:
            if name == provider:
                override = token_set
        merged: dict[str, tuple[str, ...]] = {}
        for category in ALL_CATEGORIES:
            merged[category] = _dedupe(
                list(getattr(self.tokens, category)) + list(getattr(override, category))
            )
        positives: set[str] = set()
        for category in TOKEN_CATEGORIES:
            positives.update(_key(t) for t in merged[category])
        merged[NEGATIVE_CATEGORY] = tuple(t for t in merged[NEGATIVE_CATEGORY] if _key(t) not in positives)
        return StyleTokenSet(**merged)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"schema_version": self.schema_version, "bible_id": self.bible_id}
        data.update(self.tokens.to_dict())
        data["provider_overrides"] = {name: ts.to_dict() for name, ts in self.provider_overrides}
        return data

    def to_json(self) -> str:
        """Canonical JSON (sorted keys, compact separators, non-ASCII kept)."""
        return json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )

    def fingerprint(self) -> str:
        """SHA-256 hex digest of the canonical JSON."""
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()


def _label(prefix: str, name: str) -> str:
    return f"{prefix}.{name}" if prefix else name


def _check_token_list(value: Any, label: str, problems: list[str]) -> tuple[str, ...]:
    if not isinstance(value, list):
        problems.append(f"{label} must be a list of strings")
        return ()
    out: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            problems.append(f"{label}[{index}] must be a string")
            continue
        cleaned = _normalize(item)
        if not _key(cleaned):
            problems.append(f"{label}[{index}] must not be empty")
            continue
        if len(cleaned) > MAX_TOKEN_CHARS:
            problems.append(f"{label}[{index}] exceeds {MAX_TOKEN_CHARS} characters")
            continue
        out.append(cleaned)
    return _dedupe(out)


def _check_token_set(
    data: Mapping[str, Any], prefix: str, meta_keys: frozenset[str], problems: list[str]
) -> StyleTokenSet:
    for key in sorted(data, key=str):
        if not isinstance(key, str):
            problems.append(f"{prefix or 'style bible'} keys must be strings")
        elif key not in ALL_CATEGORIES and key not in meta_keys:
            problems.append(f"{prefix or 'style bible'} has unknown key {key!r}")
    values: dict[str, tuple[str, ...]] = {}
    for category in ALL_CATEGORIES:
        if category in data:
            values[category] = _check_token_list(data[category], _label(prefix, category), problems)
        else:
            values[category] = ()
    token_set = StyleTokenSet(**values)
    positives = {_key(t) for t in token_set.positive_tokens()}
    for token in token_set.negative_prompt:
        if _key(token) in positives:
            problems.append(
                f"{_label(prefix, NEGATIVE_CATEGORY)} token {token!r} also appears as a positive token"
            )
    return token_set


def _parse(data: Any) -> tuple[StyleBible | None, list[str]]:
    if isinstance(data, StyleBible):
        data = data.to_dict()
    if not isinstance(data, Mapping):
        return None, ["style bible must be a JSON object"]
    problems: list[str] = []
    tokens = _check_token_set(data, "", _TOP_LEVEL_META_KEYS, problems)

    version = data.get("schema_version", STYLE_BIBLE_SCHEMA_VERSION)
    if not isinstance(version, str) or version != STYLE_BIBLE_SCHEMA_VERSION:
        problems.append(f"schema_version must be {STYLE_BIBLE_SCHEMA_VERSION!r}")

    bible_id = data.get("bible_id")
    if not isinstance(bible_id, str) or not _BIBLE_ID_RE.match(bible_id):
        problems.append("bible_id must be a lowercase slug matching [a-z][a-z0-9_-]{0,63}")
        bible_id = ""

    overrides: list[tuple[str, StyleTokenSet]] = []
    raw_overrides = data.get("provider_overrides", {})
    if not isinstance(raw_overrides, Mapping):
        problems.append("provider_overrides must be an object")
    else:
        for name in sorted(raw_overrides, key=str):
            if not isinstance(name, str) or name not in SUPPORTED_STYLE_PROVIDERS:
                problems.append(
                    f"provider_overrides has unknown provider {name!r}; "
                    f"supported: {', '.join(SUPPORTED_STYLE_PROVIDERS)}"
                )
                continue
            block = raw_overrides[name]
            if not isinstance(block, Mapping):
                problems.append(f"provider_overrides.{name} must be an object")
                continue
            overrides.append((name, _check_token_set(block, f"provider_overrides.{name}", frozenset(), problems)))

    if problems:
        return None, problems

    base_pos = {_key(t) for t in tokens.positive_tokens()}
    base_neg = {_key(t): t for t in tokens.negative_prompt}
    for name, override in overrides:
        override_pos = {_key(t) for t in override.positive_tokens()}
        for k in sorted(override_pos & set(base_neg)):
            problems.append(
                f"provider_overrides.{name}: positive token conflicts with base negative token {base_neg[k]!r}"
            )
        override_neg = {_key(t): t for t in override.negative_prompt}
        for k in sorted(set(override_neg) & base_pos):
            problems.append(
                f"provider_overrides.{name}: negative token {override_neg[k]!r} conflicts with a base positive token"
            )
    if problems:
        return None, problems
    return (
        StyleBible(
            bible_id=bible_id,
            tokens=tokens,
            provider_overrides=tuple(overrides),
            schema_version=STYLE_BIBLE_SCHEMA_VERSION,
        ),
        [],
    )


def validate_style_bible(data: Any) -> list[str]:
    """Return a list of problems with a decoded style bible; an empty list means valid."""
    return _parse(data)[1]


def _coerce(bible: Any) -> StyleBible:
    if not isinstance(bible, (StyleBible, Mapping)):
        raise TypeError(f"bible must be a StyleBible or mapping, got {type(bible).__name__}")
    parsed, problems = _parse(bible)
    if problems or parsed is None:
        raise ValueError("invalid style bible: " + "; ".join(problems))
    return parsed


def load_style_bible(path: str | Path) -> StyleBible:
    """Read and validate a UTF-8 JSON style bible file."""
    if not isinstance(path, (str, Path)):
        raise TypeError(f"path must be a string or Path, got {type(path).__name__}")
    file_path = Path(path)
    name = file_path.name
    try:
        with file_path.open("r", encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        raise ValueError(f"style bible file not found: {name}") from None
    except IsADirectoryError:
        raise ValueError(f"style bible path is a directory: {name}") from None
    except UnicodeDecodeError:
        raise ValueError(f"style bible file is not valid UTF-8: {name}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"style bible file is not valid JSON: {name} (line {exc.lineno})") from None
    parsed, problems = _parse(data)
    if problems or parsed is None:
        raise ValueError(f"invalid style bible {name}: " + "; ".join(problems))
    return parsed


def _present(token: str, text: str) -> bool:
    """True when ``token`` already appears in ``text`` as a whole phrase (case-insensitive)."""
    k = _key(token)
    if not k:
        return True
    haystack = _normalize(text).casefold()
    return re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", haystack) is not None


def merge_style_into_prompt(
    prompt: str, bible: StyleBible | Mapping[str, Any], provider: str = "generic"
) -> str:
    """Append deduplicated style tokens and a negative-prompt section to ``prompt``."""
    if not isinstance(prompt, str):
        raise TypeError(f"prompt must be a string, got {type(prompt).__name__}")
    if not isinstance(provider, str) or provider not in SUPPORTED_STYLE_PROVIDERS:
        raise ValueError(
            f"unknown style provider {provider!r}; supported: {', '.join(SUPPORTED_STYLE_PROVIDERS)}"
        )
    resolved = _coerce(bible)
    token_set = resolved.tokens_for(provider)
    joiner = PROVIDER_TOKEN_JOINER[provider]

    base = _normalize(prompt)
    positives = [t for t in _dedupe(token_set.positive_tokens()) if not _present(t, base)]

    parts: list[str] = []
    head = base.rstrip(_TRAILING_PUNCT).strip()
    if head:
        parts.append(head)
    parts.extend(positives)
    merged = joiner.join(parts)

    negatives = [t for t in _dedupe(token_set.negative_prompt) if not _present(t, merged)]
    if negatives:
        negative_section = NEGATIVE_LABEL + ", ".join(negatives)
        merged = joiner.join([merged, negative_section]) if merged else negative_section
    if merged and not merged.endswith("."):
        merged += "."
    return merged


__all__ = [
    "StyleBible",
    "StyleTokenSet",
    "load_style_bible",
    "merge_style_into_prompt",
    "validate_style_bible",
]
