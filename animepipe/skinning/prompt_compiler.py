"""Deterministic prompt compiler and linter for Skinning (animepipe v1.2).

``compile_provider_prompt`` turns a ``ShotContract`` plus optional ``BeatSheet``
and ``performance_recipe`` into a provider-normalized prompt:

* fixed section order: ``blueprint.prompt`` (authored prompt), the matching
  ``BeatSheet`` beat labels, performance directives (recipe
  ``prompt_directives``), motion cadence, screen direction, duration and
  control mode;
* normalization: Unicode NFC, control characters removed, whitespace collapsed
  to single spaces, and a single provider-specific sentence joiner;
* provider length limits (``PROVIDER_PROMPT_LIMITS``): over-limit prompts raise
  ``PromptCompileError`` unless ``on_overflow="truncate"`` is requested, which
  cuts at a word boundary and records ``truncated=True``;
* lint (``lint_prompt``): rejects built-in generic retired terms and internal
  paths (stored as split fragments so this source never contains them) plus any
  caller-supplied banned or private terms (for example a project's private
  lore list, which is never stored in this module);
* SHA-256 fingerprint of the canonical JSON of the compiled result, so the same
  inputs always yield the same prompt and fingerprint.

Pure standard library plus existing animepipe helpers. $0, offline, no
network imports, no timestamps, no absolute paths in results.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import jsonschema

from animepipe.contract.validation_gate import ValidationGate, load_schema
from animepipe.performance.registry import get_recipe, list_recipes, validate_recipe_id

SUPPORTED_PROMPT_PROVIDERS: tuple[str, ...] = ("grok_imagine", "kling", "seedance", "runway", "generic")

# Compiler-side defaults (characters). They are not verified provider API limits;
# callers can override any of them per call with ``max_chars``.
PROVIDER_PROMPT_LIMITS: dict[str, int] = {
    "grok_imagine": 2000,
    "kling": 2500,
    "seedance": 2000,
    "runway": 2000,
    "generic": 2000,
}

# Provider-specific joiner between prompt sections.
PROVIDER_SECTION_JOINER: dict[str, str] = {
    "grok_imagine": ". ",
    "kling": ", ",
    "seedance": ". ",
    "runway": ". ",
    "generic": ". ",
}

OVERFLOW_POLICIES: tuple[str, ...] = ("error", "truncate")

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"

CADENCE_PHRASES: dict[str, str] = {
    "on_1s": "smooth motion animated on ones",
    "on_2s": "animation held on twos",
    "on_3s": "animation held on threes",
}
SCREEN_DIRECTION_PHRASES: dict[str, str] = {
    "L_to_R": "screen direction left to right",
    "R_to_L": "screen direction right to left",
    "neutral": "neutral screen direction",
}

# Split fragments: joined at import time, so this source never contains a
# retired term or internal path literally. Project-specific private terms are
# supplied by the caller via extra_banned_terms and never stored here.
_BUILTIN_BANNED_FRAGMENTS: tuple[tuple[str, ...], ...] = (
    ("ani", "mpipe"),
    ("shot", "manifest"),
    ("sheet", "manifest"),
    ("/home", "/box"),
    ("/work", "space/"),
)
_BUILTIN_BANNED_WORD_FRAGMENTS: tuple[tuple[str, ...], ...] = (("IG", "S"),)
BUILTIN_BANNED_TERMS: tuple[str, ...] = tuple("".join(parts) for parts in _BUILTIN_BANNED_FRAGMENTS)
_BUILTIN_BANNED_WORD_RES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(r"\b" + re.escape("".join(parts)) + r"\b") for parts in _BUILTIN_BANNED_WORD_FRAGMENTS
)

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\ufeff]")
_WS_RE = re.compile(r"\s+")
_TRAILING_PUNCT = " .,;:"


class PromptCompileError(ValueError):
    """Raised when a prompt cannot be compiled (invalid input, lint failure, overflow)."""

    def __init__(self, message: str, issues: Sequence[LintIssue] = ()) -> None:
        super().__init__(message)
        self.issues: tuple[LintIssue, ...] = tuple(issues)


@dataclass(frozen=True)
class LintIssue:
    """One lint finding. ``term`` is the matched banned term, if any."""

    code: str
    severity: str
    message: str
    term: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "severity": self.severity, "message": self.message, "term": self.term}


@dataclass(frozen=True)
class LintReport:
    """Result of ``lint_prompt``; ``passed`` is False when any issue is an error."""

    provider: str
    char_count: int
    max_chars: int
    issues: tuple[LintIssue, ...] = ()

    @property
    def passed(self) -> bool:
        return not any(issue.severity == SEVERITY_ERROR for issue in self.issues)

    @property
    def errors(self) -> tuple[LintIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == SEVERITY_ERROR)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "char_count": self.char_count,
            "max_chars": self.max_chars,
            "passed": self.passed,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class CompiledPrompt:
    """Deterministic compiled prompt for one shot and one provider."""

    shot_id: str
    provider: str
    prompt: str
    sections: tuple[str, ...]
    char_count: int
    max_chars: int
    truncated: bool
    performance_recipe: str | None
    beat_ids: tuple[str, ...]
    fingerprint: str
    lint: LintReport
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "provider": self.provider,
            "prompt": self.prompt,
            "sections": list(self.sections),
            "char_count": self.char_count,
            "max_chars": self.max_chars,
            "truncated": self.truncated,
            "performance_recipe": self.performance_recipe,
            "beat_ids": list(self.beat_ids),
            "fingerprint": self.fingerprint,
            "lint": self.lint.to_dict(),
            "warnings": list(self.warnings),
        }


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def normalize_prompt_text(text: Any) -> str:
    """NFC-normalize, drop control/zero-width characters, collapse whitespace, strip."""
    if text is None:
        return ""
    value = unicodedata.normalize("NFC", str(text))
    value = _CONTROL_RE.sub(" ", value)
    return _WS_RE.sub(" ", value).strip()


def _clean_section(text: Any) -> str:
    return normalize_prompt_text(text).rstrip(_TRAILING_PUNCT).strip()


def resolve_provider(shot_contract: Mapping[str, Any], provider: str | None = None) -> str:
    """Pick the provider: explicit argument, else ``blueprint.provider``, else ``generic``."""
    if provider is None:
        blueprint = shot_contract.get("blueprint")
        if isinstance(blueprint, Mapping):
            provider = blueprint.get("provider")
        if provider is None:
            provider = "generic"
    if not isinstance(provider, str) or provider not in SUPPORTED_PROMPT_PROVIDERS:
        raise PromptCompileError(
            f"unknown prompt provider {provider!r}; supported: {', '.join(SUPPORTED_PROMPT_PROVIDERS)}"
        )
    return provider


def provider_prompt_limit(provider: str, max_chars: int | None = None) -> int:
    """Return the effective character limit for ``provider`` (override wins)."""
    if provider not in PROVIDER_PROMPT_LIMITS:
        raise PromptCompileError(
            f"unknown prompt provider {provider!r}; supported: {', '.join(SUPPORTED_PROMPT_PROVIDERS)}"
        )
    if max_chars is None:
        return PROVIDER_PROMPT_LIMITS[provider]
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise PromptCompileError(f"max_chars must be a positive integer, got {max_chars!r}")
    return max_chars


def _check_terms(extra_banned_terms: Iterable[str] | None) -> tuple[str, ...]:
    if extra_banned_terms is None:
        return ()
    if isinstance(extra_banned_terms, (str, bytes)):
        raise PromptCompileError("extra_banned_terms must be an iterable of strings, not a bare string")
    terms: list[str] = []
    seen: set[str] = set()
    for term in extra_banned_terms:
        if not isinstance(term, str):
            raise PromptCompileError(f"banned term must be a string, got {type(term).__name__}")
        cleaned = normalize_prompt_text(term)
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            terms.append(cleaned)
    return tuple(sorted(terms, key=lambda t: (t.lower(), t)))


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def fingerprint_prompt(payload: Mapping[str, Any]) -> str:
    """SHA-256 hex digest of the canonical JSON of ``payload``."""
    return hashlib.sha256(_canonical_json(dict(payload)).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Linter
# --------------------------------------------------------------------------- #
def lint_prompt(
    prompt: str,
    *,
    provider: str = "generic",
    max_chars: int | None = None,
    extra_banned_terms: Iterable[str] | None = None,
    require_nonempty: bool = True,
) -> LintReport:
    """Lint a prompt: emptiness, length limit, built-in banned terms, caller banned terms."""
    if not isinstance(prompt, str):
        raise PromptCompileError(f"prompt must be a string, got {type(prompt).__name__}")
    limit = provider_prompt_limit(provider, max_chars)
    extra = _check_terms(extra_banned_terms)
    normalized = normalize_prompt_text(prompt)
    issues: list[LintIssue] = []

    if require_nonempty and not normalized:
        issues.append(LintIssue("empty_prompt", SEVERITY_ERROR, "prompt is empty"))
    if prompt != normalized and normalized:
        issues.append(
            LintIssue(
                "not_normalized",
                SEVERITY_WARNING,
                "prompt contains irregular whitespace, control characters or non-NFC text",
            )
        )
    count = len(normalized)
    if count > limit:
        issues.append(
            LintIssue(
                "prompt_too_long",
                SEVERITY_ERROR,
                f"prompt is {count} characters; {provider} limit is {limit}",
            )
        )
    lowered = normalized.lower()
    for term in BUILTIN_BANNED_TERMS:
        if term.lower() in lowered:
            issues.append(
                LintIssue(
                    "banned_term", SEVERITY_ERROR, "prompt contains a retired term, bot name or internal path", term
                )
            )
    for pattern in _BUILTIN_BANNED_WORD_RES:
        match = pattern.search(normalized)
        if match:
            issues.append(
                LintIssue("banned_term", SEVERITY_ERROR, "prompt contains a retired abbreviation", match.group(0))
            )
    for term in extra:
        if term.lower() in lowered:
            issues.append(
                LintIssue("caller_banned_term", SEVERITY_ERROR, "prompt contains a caller-supplied banned term", term)
            )
    return LintReport(provider=provider, char_count=count, max_chars=limit, issues=tuple(issues))


# --------------------------------------------------------------------------- #
# Section gathering
# --------------------------------------------------------------------------- #
def _validate_inputs(shot_contract: Any, beat_sheet: Any) -> None:
    if not isinstance(shot_contract, Mapping):
        raise PromptCompileError(f"shot_contract must be a mapping, got {type(shot_contract).__name__}")
    result = ValidationGate().validate_shot_contract(dict(shot_contract), check_files=False)
    if not result.passed:
        raise PromptCompileError("shot_contract failed ValidationGate: " + "; ".join(result.errors))
    _validate_beat_sheet(beat_sheet)


def _validate_beat_sheet(beat_sheet: Any) -> None:
    if beat_sheet is None:
        return
    if not isinstance(beat_sheet, Mapping):
        raise PromptCompileError(f"beat_sheet must be a mapping, got {type(beat_sheet).__name__}")
    validator = jsonschema.Draft202012Validator(load_schema("beat_sheet"))
    errors = sorted(validator.iter_errors(dict(beat_sheet)), key=lambda e: list(e.absolute_path))
    if errors:
        raise PromptCompileError(
            "beat_sheet failed schema validation: "
            + "; ".join(
                f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors
            )
        )


def _matching_beats(
    shot_contract: Mapping[str, Any], beat_sheet: Mapping[str, Any] | None
) -> list[Mapping[str, Any]]:
    if beat_sheet is None:
        return []
    shot_id = shot_contract["shot_id"]
    return [beat for beat in beat_sheet["beats"] if beat.get("shot_id") == shot_id]


def _recipe_directives(recipe: Any) -> tuple[str | None, list[str]]:
    """Return (recipe id or None, directives) for a recipe id string or recipe mapping."""
    if recipe is None:
        return None, []
    if isinstance(recipe, str):
        if not validate_recipe_id(recipe):
            raise PromptCompileError(
                f"unknown performance_recipe {recipe!r} (known recipes: {', '.join(list_recipes())})"
            )
        data = get_recipe(recipe)
        return recipe, [str(d) for d in data.get("prompt_directives", [])]
    if isinstance(recipe, Mapping):
        directives = recipe.get("prompt_directives", [])
        if isinstance(directives, (str, bytes)) or not isinstance(directives, Sequence):
            raise PromptCompileError("performance_recipe.prompt_directives must be a list of strings")
        for item in directives:
            if not isinstance(item, str):
                raise PromptCompileError("performance_recipe.prompt_directives must be a list of strings")
        rid = recipe.get("recipe_id", recipe.get("id"))
        return (rid if isinstance(rid, str) and rid else None), list(directives)
    raise PromptCompileError(
        f"performance_recipe must be a recipe id string or a mapping, got {type(recipe).__name__}"
    )


def _format_seconds(value: float) -> str:
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return text or "0"


def _truncate_at_word(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if text[limit] != " " and " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(_TRAILING_PUNCT + ",")


# --------------------------------------------------------------------------- #
# Compiler
# --------------------------------------------------------------------------- #
def compile_provider_prompt(
    shot_contract: Mapping[str, Any],
    beat_sheet: Mapping[str, Any] | None = None,
    performance_recipe: str | Mapping[str, Any] | None = None,
    *,
    provider: str | None = None,
    extra_banned_terms: Iterable[str] | None = None,
    max_chars: int | None = None,
    on_overflow: str = "error",
    validate: bool = True,
    strict: bool = True,
) -> CompiledPrompt:
    """Compile a deterministic, provider-normalized prompt for one shot.

    Recipe precedence: explicit ``performance_recipe`` argument, else the first
    matching ``BeatSheet`` beat that names one. ``strict=True`` raises
    ``PromptCompileError`` when the final lint has errors; ``strict=False``
    returns the result with the failing ``lint`` report attached.
    """
    if on_overflow not in OVERFLOW_POLICIES:
        raise PromptCompileError(f"on_overflow must be one of {OVERFLOW_POLICIES}, got {on_overflow!r}")
    if validate:
        _validate_inputs(shot_contract, beat_sheet)
    elif not isinstance(shot_contract, Mapping) or "shot_id" not in shot_contract:
        raise PromptCompileError("shot_contract must be a mapping with shot_id")
    name = resolve_provider(shot_contract, provider)
    limit = provider_prompt_limit(name, max_chars)
    warnings: list[str] = []

    beats = _matching_beats(shot_contract, beat_sheet)
    if beat_sheet is not None and not beats:
        warnings.append(f"beat_sheet has no beat for shot_id {shot_contract['shot_id']!r}")
    beat_ids = tuple(str(beat["beat_id"]) for beat in beats)

    recipe: Any = performance_recipe
    if recipe is None:
        for beat in beats:
            if "performance_recipe" in beat:
                recipe = beat["performance_recipe"]
                break
    recipe_id, directives = _recipe_directives(recipe)

    blueprint = shot_contract.get("blueprint")
    blueprint = blueprint if isinstance(blueprint, Mapping) else {}

    sections: list[str] = []

    def add(value: Any) -> None:
        cleaned = _clean_section(value)
        if cleaned and cleaned.lower() not in {s.lower() for s in sections}:
            sections.append(cleaned)

    add(blueprint.get("prompt"))
    for beat in beats:
        add(beat.get("label"))
    for directive in directives:
        add(directive)
    cadence = shot_contract.get("cadence")
    if isinstance(cadence, str) and cadence in CADENCE_PHRASES:
        add(CADENCE_PHRASES[cadence])
    direction = shot_contract.get("screen_direction")
    if isinstance(direction, str) and direction in SCREEN_DIRECTION_PHRASES:
        add(SCREEN_DIRECTION_PHRASES[direction])
    duration = shot_contract.get("duration_s")
    if isinstance(duration, (int, float)) and not isinstance(duration, bool):
        add(f"{_format_seconds(duration)} second shot")
    control_mode = blueprint.get("control_mode")
    if isinstance(control_mode, str) and control_mode:
        add(control_mode.replace("_", " ") + " control")

    joiner = PROVIDER_SECTION_JOINER[name]
    prompt = joiner.join(sections)
    if prompt:
        prompt += "."
    truncated = False
    if len(prompt) > limit:
        if on_overflow == "truncate":
            prompt = _truncate_at_word(prompt, limit)
            truncated = True
            warnings.append(f"prompt truncated to {name} limit of {limit} characters")
        else:
            issue = LintIssue(
                "prompt_too_long",
                SEVERITY_ERROR,
                f"prompt is {len(prompt)} characters; {name} limit is {limit}",
            )
            raise PromptCompileError(issue.message, [issue])

    report = lint_prompt(prompt, provider=name, max_chars=limit, extra_banned_terms=extra_banned_terms)
    if strict and not report.passed:
        raise PromptCompileError(
            "compiled prompt failed lint: "
            + "; ".join(i.message + (f" ({i.term!r})" if i.term else "") for i in report.errors),
            report.errors,
        )

    fingerprint = fingerprint_prompt(
        {
            "shot_id": str(shot_contract["shot_id"]),
            "provider": name,
            "prompt": prompt,
            "sections": sections,
            "performance_recipe": recipe_id,
            "beat_ids": list(beat_ids),
            "truncated": truncated,
            "max_chars": limit,
        }
    )
    return CompiledPrompt(
        shot_id=str(shot_contract["shot_id"]),
        provider=name,
        prompt=prompt,
        sections=tuple(sections),
        char_count=len(prompt),
        max_chars=limit,
        truncated=truncated,
        performance_recipe=recipe_id,
        beat_ids=beat_ids,
        fingerprint=fingerprint,
        lint=report,
        warnings=tuple(warnings),
    )


def compile_beat_sheet_prompts(
    beat_sheet: Mapping[str, Any],
    shot_contracts: Sequence[Mapping[str, Any]],
    *,
    provider: str | None = None,
    extra_banned_terms: Iterable[str] | None = None,
    max_chars: int | None = None,
    on_overflow: str = "error",
    strict: bool = True,
) -> list[CompiledPrompt]:
    """Compile one prompt per ``BeatSheet`` beat, in beat order (deterministic)."""
    if isinstance(shot_contracts, (str, bytes)) or not isinstance(shot_contracts, Sequence):
        raise PromptCompileError("shot_contracts must be a sequence of ShotContract mappings")
    by_id: dict[str, Mapping[str, Any]] = {}
    for contract in shot_contracts:
        if not isinstance(contract, Mapping) or "shot_id" not in contract:
            raise PromptCompileError("every shot contract must be a mapping with shot_id")
        sid = str(contract["shot_id"])
        if sid in by_id:
            raise PromptCompileError(f"duplicate shot_id {sid!r} in shot_contracts")
        by_id[sid] = contract
    _validate_beat_sheet(beat_sheet)
    compiled: list[CompiledPrompt] = []
    for beat in beat_sheet["beats"]:
        sid = str(beat["shot_id"])
        if sid not in by_id:
            raise PromptCompileError(f"beat {beat['beat_id']!r} references unknown shot_id {sid!r}")
        compiled.append(
            compile_provider_prompt(
                by_id[sid],
                beat_sheet,
                None,
                provider=provider,
                extra_banned_terms=extra_banned_terms,
                max_chars=max_chars,
                on_overflow=on_overflow,
                strict=strict,
            )
        )
    return compiled


__all__ = [
    "BUILTIN_BANNED_TERMS",
    "CADENCE_PHRASES",
    "OVERFLOW_POLICIES",
    "PROVIDER_PROMPT_LIMITS",
    "PROVIDER_SECTION_JOINER",
    "SCREEN_DIRECTION_PHRASES",
    "SUPPORTED_PROMPT_PROVIDERS",
    "CompiledPrompt",
    "LintIssue",
    "LintReport",
    "PromptCompileError",
    "compile_beat_sheet_prompts",
    "compile_provider_prompt",
    "fingerprint_prompt",
    "lint_prompt",
    "normalize_prompt_text",
    "provider_prompt_limit",
    "resolve_provider",
]
