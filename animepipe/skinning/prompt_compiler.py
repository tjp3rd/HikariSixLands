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
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import jsonschema

from animepipe.contract.validation_gate import ValidationGate, load_schema
from animepipe.performance.registry import get_recipe, list_recipes, validate_recipe_id
from animepipe.provider_defaults import GROK_PROVIDER, KLING_PROVIDER
from animepipe.skinning.preroll_lint import (
    ENUMERATED_MUSIC_EXCLUSIONS,
    PreRollLintFinding,
    PreRollLintReport,
    normalize_continuity_mode,
    run_preroll_lint,
)

SUPPORTED_PROMPT_PROVIDERS: tuple[str, ...] = (GROK_PROVIDER, KLING_PROVIDER, "seedance", "runway", "generic")

# Compiler-side defaults (characters). They are not verified provider API limits;
# callers can override any of them per call with ``max_chars``.
PROVIDER_PROMPT_LIMITS: dict[str, int] = {
    "grok_imagine": 2000,
    "kling": 2500,
    "seedance": 2000,
    "runway": 2000,
    "generic": 2000,
}

# Official Kling model prompt budgets (characters). Kling 4.0 accepts up to 8,000
# tokens (~26,000 English chars); Kling 4.5 Preview up to 16,000 tokens (~52,000
# English chars). "compact" keeps the conservative API-safe ceiling; "structured"
# and "master" use the official model budget. These apply only when a Kling 4.x
# model (or explicit profile) is supplied; otherwise the legacy defaults hold.
KLING_MODEL_PROMPT_BUDGETS: dict[str, dict[str, int]] = {
    "kling-4.0": {"compact": 4000, "structured": 26000, "master": 26000},
    "kling-4.5-preview": {"compact": 4000, "structured": 52000, "master": 52000},
}
PROMPT_BUDGET_PROFILES: tuple[str, ...] = ("compact", "structured", "master")
STRUCTURED_PROMPT_DEFAULT_LIMIT = 4000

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
    """Pick the provider: explicit argument, else the shared SkinProvider resolver.

    ``PuppetRoute`` shots with no declared provider stay ``generic``. A
    ``BlueprintRoute`` shot that omits its provider uses
    :func:`animepipe.skinning.ingest.resolve_provider`.
    """
    if provider is None:
        blueprint = shot_contract.get("blueprint")
        declared = None
        if isinstance(blueprint, Mapping):
            declared = blueprint.get("provider")
        if declared is None:
            declared = shot_contract.get("provider")
        if isinstance(declared, str) and declared.strip():
            provider = declared
        elif isinstance(blueprint, Mapping) or shot_contract.get("route") == "BlueprintRoute":
            from animepipe.skinning.ingest import resolve_provider as resolve_skin_provider

            provider = resolve_skin_provider(dict(shot_contract))
        else:
            provider = "generic"
    if not isinstance(provider, str) or provider not in SUPPORTED_PROMPT_PROVIDERS:
        raise PromptCompileError(
            f"unknown prompt provider {provider!r}; supported: {', '.join(SUPPORTED_PROMPT_PROVIDERS)}"
        )
    return provider


def provider_prompt_limit(
    provider: str,
    max_chars: int | None = None,
    *,
    model: str | None = None,
    profile: str | None = None,
) -> int:
    """Return the effective character limit for ``provider`` (override wins).

    With no ``model``/``profile`` the legacy provider default is returned
    (``kling`` -> 2500). When ``model`` is ``kling-4.0`` or ``kling-4.5-preview``
    the official model budget for ``profile`` is returned (default profile
    ``compact``). ``profile="structured"`` without a budgeted model returns the
    legacy structured floor of 4000.
    """
    if provider not in PROVIDER_PROMPT_LIMITS:
        raise PromptCompileError(
            f"unknown prompt provider {provider!r}; supported: {', '.join(SUPPORTED_PROMPT_PROVIDERS)}"
        )
    if profile is not None and profile not in PROMPT_BUDGET_PROFILES:
        raise PromptCompileError(
            f"unknown prompt budget profile {profile!r}; supported: {', '.join(PROMPT_BUDGET_PROFILES)}"
        )
    if max_chars is None:
        model_key = model.strip().lower() if isinstance(model, str) else None
        budgets = KLING_MODEL_PROMPT_BUDGETS.get(model_key or "") if provider == KLING_PROVIDER else None
        if budgets is not None:
            return budgets[profile or "compact"]
        if profile in ("structured", "master"):
            return max(PROVIDER_PROMPT_LIMITS[provider], STRUCTURED_PROMPT_DEFAULT_LIMIT)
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
    model: str | None = None,
    profile: str | None = None,
) -> LintReport:
    """Lint a prompt: emptiness, length limit, built-in banned terms, caller banned terms."""
    if not isinstance(prompt, str):
        raise PromptCompileError(f"prompt must be a string, got {type(prompt).__name__}")
    limit = provider_prompt_limit(provider, max_chars, model=model, profile=profile)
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




# --------------------------------------------------------------------------- #
# Canonical 4-Block + Tail CONSTRAINTS Compiler & Sidecar Loader (Kling 4.x)
# --------------------------------------------------------------------------- #
_ALLOWED_BRIEF_KEYS = frozenset({
    "shot_id", "asset_pack", "model", "medium", "shot_mood", "direction_mode",
    "camera_continuity_mode", "screen_direction_lock", "kinetic_signature",
    "acoustic_signature", "audio_mode", "native_audio_post_policy", "allow_fog",
    "style_anchor", "chromatic_budget", "persistent_landmarks", "named_characters",
    "hero_weapons", "differing_scales", "reference_board", "asset_roles",
    "shots", "foley_cues", "acoustic_space", "constraints_extra",
    "anti_mutation_guards", "structural_check_failed", "post_deferrals",
    "routing_intent", "open_gaps",
})


@dataclass(frozen=True)
class StructuredCompiledPrompt:
    """Deterministic 4-block + tail CONSTRAINTS prompt with 20-check Pre-Roll Lint."""

    shot_id: str
    provider: str
    model: str
    prompt: str
    blocks: dict[str, str]
    fingerprint: str
    lint: LintReport
    preroll_lint: PreRollLintReport

    @property
    def passed(self) -> bool:
        return self.lint.passed and self.preroll_lint.passed

    def to_dict(self) -> dict[str, Any]:
        return {
            "shot_id": self.shot_id,
            "provider": self.provider,
            "model": self.model,
            "prompt": self.prompt,
            "blocks": dict(self.blocks),
            "fingerprint": self.fingerprint,
            "passed": self.passed,
            "lint": self.lint.to_dict(),
            "preroll_lint": self.preroll_lint.to_dict(),
        }


SIDECAR_REQUIRED_KEYS: tuple[str, ...] = (
    "camera_continuity_mode",
    "allow_fog",
    "audio_mode",
    "native_audio_post_policy",
)
_SIDECAR_ENUMS: dict[str, tuple[str, ...]] = {
    "camera_continuity_mode": ("continuous_single_take", "hard_cut_multi_shot"),
    "native_audio_post_policy": ("strip_after_sync", "keep_foley_bed_48k"),
    "audio_mode": ("diegetic_foley_only", "native_lipsync_dialogue"),
    "medium": ("2d_anime", "3d_cg", "live_action"),
    "shot_mood": ("sakuga", "combat", "dramatic"),
    "direction_mode": ("sakuga", "combat", "dramatic"),
    "model": ("kling-4.0", "kling-4.5-preview", "kling-3.0", "kling-2.6"),
}
_SDL_SIDES = ("left", "right")


def _safe_label(value: Any) -> str:
    """Basename-only, surrogate-safe label for error messages (never leaks directories)."""
    text = str(value).replace("\\", "/")
    name = text.rstrip("/").rsplit("/", 1)[-1] or "<invalid>"
    return name.encode("utf-8", "replace").decode("utf-8")


def _reject_nonfinite(value: Any, where: str) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise PromptCompileError(f"malformed prompt_brief sidecar: non-finite number in {where}")
    if isinstance(value, int) and not isinstance(value, bool):
        try:
            finite = math.isfinite(float(value))
        except OverflowError:
            finite = False
        if not finite:
            raise PromptCompileError(f"malformed prompt_brief sidecar: non-finite number in {where}")
    if isinstance(value, Mapping):
        for k, v in value.items():
            _reject_nonfinite(v, f"{where}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _reject_nonfinite(v, f"{where}[{i}]")


def _check_sidecar_path(path: Path) -> None:
    """Reject '..' segments and symlinks on the sidecar file or any parent component."""
    raw_parts = str(path).replace("\\", "/").split("/")
    if ".." in raw_parts or ".." in path.parts:
        raise PromptCompileError(f"prompt_brief sidecar path must not contain '..': {_safe_label(path)}")
    absolute = path if path.is_absolute() else Path.cwd() / path
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            linked = current.is_symlink()
        except OSError:
            raise PromptCompileError(f"prompt_brief sidecar path cannot be inspected: {_safe_label(path)}") from None
        if linked:
            raise PromptCompileError(
                f"prompt_brief sidecar path contains a symlink (not followed): {_safe_label(current)}"
            )


def _validate_sdl_shape(sdl: Any, where: str) -> None:
    if not isinstance(sdl, Mapping):
        raise PromptCompileError(f"{where} must be an object of per-entity {{side, vector}} entries")
    for key, entry in sdl.items():
        if key == "axis_note":
            if not isinstance(entry, str):
                raise PromptCompileError(f"{where}.axis_note must be a string")
            continue
        if not isinstance(entry, Mapping):
            raise PromptCompileError(f"{where}.{key} must be an object with side and vector")
        if entry.get("side") not in _SDL_SIDES or entry.get("vector") not in _SDL_SIDES:
            raise PromptCompileError(f"{where}.{key} requires side and vector in {list(_SDL_SIDES)}")


def _validate_sidecar_contract(data: Mapping[str, Any]) -> None:
    missing = [k for k in SIDECAR_REQUIRED_KEYS if k not in data]
    if missing:
        raise PromptCompileError("prompt_brief sidecar missing required key(s): " + ", ".join(missing))
    for key, allowed in _SIDECAR_ENUMS.items():
        if key in data and (not isinstance(data[key], str) or data[key] not in allowed):
            raise PromptCompileError(f"prompt_brief sidecar {key} has invalid value; allowed: {', '.join(allowed)}")
    if not isinstance(data["allow_fog"], bool):
        raise PromptCompileError("prompt_brief sidecar allow_fog must be a boolean")
    if data["camera_continuity_mode"] == "hard_cut_multi_shot" and "screen_direction_lock" not in data:
        raise PromptCompileError("prompt_brief sidecar hard_cut_multi_shot requires screen_direction_lock")
    if "screen_direction_lock" in data:
        _validate_sdl_shape(data["screen_direction_lock"], "prompt_brief sidecar screen_direction_lock")
        lock = data["screen_direction_lock"]
        if not (lock.get("entity_a") and lock.get("entity_b")):
            raise PromptCompileError("prompt_brief sidecar screen_direction_lock requires entity_a and entity_b")
    for key in ("kinetic_signature", "acoustic_signature", "reference_board"):
        if key in data and not isinstance(data[key], Mapping):
            raise PromptCompileError(f"prompt_brief sidecar {key} must be an object")
    for key in ("shot_id", "asset_pack", "style_anchor", "chromatic_budget", "acoustic_space", "routing_intent"):
        if key in data and not isinstance(data[key], str):
            raise PromptCompileError(f"prompt_brief sidecar {key} must be a string")
    for key in (
        "persistent_landmarks", "named_characters", "hero_weapons", "asset_roles", "shots", "foley_cues",
        "constraints_extra", "anti_mutation_guards", "post_deferrals", "open_gaps",
    ):
        if key in data and (isinstance(data[key], (str, bytes)) or not isinstance(data[key], list)):
            raise PromptCompileError(f"prompt_brief sidecar {key} must be a list")
    for key in ("differing_scales", "structural_check_failed"):
        if key in data and not isinstance(data[key], bool):
            raise PromptCompileError(f"prompt_brief sidecar {key} must be a boolean")
    for i, shot in enumerate(data.get("shots") or []):
        if not isinstance(shot, Mapping):
            raise PromptCompileError(f"prompt_brief sidecar shots[{i}] must be an object")
        for tk in ("t_start", "t_end"):
            if tk in shot and (isinstance(shot[tk], bool) or not isinstance(shot[tk], (int, float))):
                raise PromptCompileError(f"prompt_brief sidecar shots[{i}].{tk} must be a finite number")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise PromptCompileError(f"malformed prompt_brief sidecar JSON: duplicate key {key!r}")
        out[key] = value
    return out


def _reject_constant(token: str) -> Any:
    raise PromptCompileError(f"malformed prompt_brief sidecar JSON: non-finite constant {token}")


def load_prompt_brief_sidecar(
    source: str | Path | Mapping[str, Any],
    *,
    expected_shot_id: str | None = None,
) -> dict[str, Any]:
    """Load and fail-closed validate a transitional <shot_id>.prompt_brief.json sidecar."""
    if isinstance(source, Mapping):
        data = dict(source)
    elif isinstance(source, (str, Path)):
        path = Path(source)
        _check_sidecar_path(path)
        if path.is_dir():
            raise PromptCompileError(f"prompt_brief sidecar is a directory, not a file: {_safe_label(path)}")
        if not path.is_file():
            raise PromptCompileError(f"prompt_brief sidecar not found: {_safe_label(path)}")
        try:
            text = path.read_bytes().decode("utf-8")
            raw = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_no_duplicate_keys)
        except PromptCompileError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
            raise PromptCompileError(
                f"malformed prompt_brief sidecar JSON in {_safe_label(path)}: {type(exc).__name__}"
            ) from None
        if not isinstance(raw, dict):
            raise PromptCompileError("prompt_brief sidecar must be a JSON object")
        data = raw
    else:
        raise PromptCompileError(f"prompt_brief must be a path or mapping, got {type(source).__name__}")

    try:
        unknown = sorted(str(k) for k in data if k not in _ALLOWED_BRIEF_KEYS)
        if unknown:
            raise PromptCompileError(f"malformed prompt_brief sidecar: unknown keys {', '.join(unknown)}")
        _reject_nonfinite(data, "sidecar")
        _validate_sidecar_contract(data)
    except RecursionError:
        raise PromptCompileError("malformed prompt_brief sidecar: nesting too deep") from None
    if expected_shot_id is not None and "shot_id" in data and str(data["shot_id"]) != str(expected_shot_id):
        raise PromptCompileError(
            f"prompt_brief sidecar shot_id {data['shot_id']!r} does not match contract {expected_shot_id!r}"
        )
    return data


def finite_seconds(value: Any, label: str) -> float:
    """Return value as a finite float or raise PromptCompileError (rejects bool, NaN, Inf, overflow)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise PromptCompileError(f"{label} must be a finite number")
    try:
        out = float(value)
    except (OverflowError, ValueError):
        raise PromptCompileError(f"{label} must be a finite number") from None
    if not math.isfinite(out):
        raise PromptCompileError(f"{label} must be a finite number")
    return out


def _format_ts(val: float) -> str:
    return f"{float(val):05.2f}"


_FILE_URI_RE = re.compile(r"^file:(?://(?P<auth>[^/]*))?(?P<path>.*)$", re.IGNORECASE | re.DOTALL)
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_HOME_PREFIX_RE = re.compile(r"^~[^/]*")


def _asset_pack_prompt_label(value: Any) -> str:
    """Portable AssetPack label: host paths (absolute, ``file:`` URIs with or without a host,
    ``~``/``~user`` home paths, and Windows drive prefixes) are reduced to the final path name.

    Leading/trailing whitespace is stripped and any CR/LF/Unicode line separator inside the
    value becomes ``/`` so the ``[Asset Roles]`` line can never split across lines.
    """
    if not value:
        return "default"
    if not isinstance(value, str):
        return str(value)
    raw = re.sub(r"[\r\n\u0085\u2028\u2029]+", "/", value.strip()).replace("\\", "/").strip()
    host_bound = False
    uri = _FILE_URI_RE.match(raw)
    if uri:
        host_bound = True
        authority = uri.group("auth") or ""
        path = uri.group("path")
        # ``file://~/packs/x`` keeps the home path; any other authority is a host name to drop.
        raw = f"~{authority[1:]}{path}" if authority.startswith("~") else path
    raw = raw.strip()
    if _DRIVE_PREFIX_RE.match(raw):
        host_bound = True
        raw = raw[2:]
    home = _HOME_PREFIX_RE.match(raw)
    if home:
        host_bound = True
        raw = raw[home.end():]
    if raw.startswith("/") or host_bound:
        name = PurePosixPath(raw.rstrip("/")).name if raw.strip("/") else ""
        name = re.sub(r"[\r\n\u0085\u2028\u2029]", "", name).strip()
        if not name or name.startswith("~") or name.lower().startswith("file:"):
            return "default"
        return name
    return raw or "default"


def compile_structured_prompt(
    shot_contract: Mapping[str, Any],
    *,
    asset_pack: Mapping[str, Any] | None = None,
    beat_sheet: Mapping[str, Any] | None = None,
    prompt_brief: Mapping[str, Any] | None = None,
    prompt_brief_path: str | Path | None = None,
    provider: str | None = None,
    model: str | None = None,
    extra_banned_terms: Iterable[str] | None = None,
    strict: bool = True,
    validate: bool = True,
) -> StructuredCompiledPrompt:
    """Compile canonical 4-block + tail CONSTRAINTS prompt and run 20-check Pre-Roll Lint."""
    gate_contract: Any = shot_contract
    if model is not None and isinstance(shot_contract, Mapping) and isinstance(shot_contract.get("blueprint"), Mapping):
        # Apply the explicit model override before the gate so the Kling duration
        # guard uses the effective model (e.g. --model kling-4.5-preview allows 31-45s).
        gate_contract = dict(shot_contract)
        gate_bp = dict(shot_contract["blueprint"])
        gate_bp["model"] = model
        gate_contract["blueprint"] = gate_bp
    if validate:
        _validate_inputs(gate_contract, beat_sheet)
    elif not isinstance(shot_contract, Mapping) or "shot_id" not in shot_contract:
        raise PromptCompileError("shot_contract must be a mapping with shot_id")

    shot_id = str(shot_contract["shot_id"])
    brief: dict[str, Any] = {}
    if prompt_brief_path is not None:
        brief.update(load_prompt_brief_sidecar(prompt_brief_path, expected_shot_id=shot_id))
    if prompt_brief is not None:
        brief.update(load_prompt_brief_sidecar(prompt_brief, expected_shot_id=shot_id))

    pack = dict(asset_pack) if isinstance(asset_pack, Mapping) else {}
    bp = shot_contract.get("blueprint") if isinstance(shot_contract.get("blueprint"), Mapping) else {}
    if provider is None:
        from animepipe.skinning.ingest import resolve_provider as resolve_skin_provider

        name = resolve_skin_provider(dict(shot_contract))
    else:
        name = resolve_provider(shot_contract, provider)
    eff_model = str(model or bp.get("model") or brief.get("model") or ("kling-4.0" if name == KLING_PROVIDER else "generic"))

    continuity = normalize_continuity_mode(
        shot_contract.get("camera_continuity_mode") or brief.get("camera_continuity_mode")
    ) or "continuous_single_take"
    sdl = shot_contract.get("screen_direction_lock") or brief.get("screen_direction_lock")
    ksig = shot_contract.get("kinetic_signature") or pack.get("kinetic_signature") or brief.get("kinetic_signature")
    asig = shot_contract.get("acoustic_signature") or pack.get("acoustic_signature") or brief.get("acoustic_signature")
    audio_map = shot_contract.get("audio") if isinstance(shot_contract.get("audio"), Mapping) else {}
    audio_mode = str(
        shot_contract.get("audio_mode") or audio_map.get("audio_mode") or brief.get("audio_mode") or "diegetic_foley_only"
    )
    raw_fog = shot_contract.get("allow_fog", brief.get("allow_fog", False))
    if not isinstance(raw_fog, bool):
        raise PromptCompileError("allow_fog must be a boolean")
    allow_fog = raw_fog
    medium = str(brief.get("medium") or pack.get("medium") or "2d_anime")
    shot_mood = str(brief.get("shot_mood") or brief.get("direction_mode") or "").lower()
    raw_dur = bp.get("duration_s", shot_contract.get("duration_s"))
    duration_s = finite_seconds(raw_dur, "duration_s") if raw_dur is not None else None
    if duration_s is not None and duration_s <= 0:
        raise PromptCompileError("duration_s must be a finite positive number")

    # Block 1: [Asset Roles]
    role_lines: list[str] = []
    board = bp.get("reference_board") if isinstance(bp.get("reference_board"), Mapping) else brief.get("reference_board")
    if isinstance(board, Mapping):
        role_lines.append(
            "Reference board design sheet only (not a scene to animate); poses, framing, and camera come strictly from text."
        )
        for p in board.get("panels") or ():
            if isinstance(p, Mapping):
                role_lines.append(f"- {p.get('panel_id', 'panel')} ({p.get('quadrant', 'panel')}): {p.get('role', '')}")
    for el in bp.get("elements") or ():
        if isinstance(el, Mapping):
            role_lines.append(f"- @{el.get('id')}: {el.get('role') or 'character element'}")
    for role in brief.get("asset_roles") or ():
        role_lines.append(f"- {_clean_section(role)}")
    if not role_lines:
        role_lines.append(f"- AssetPack {_asset_pack_prompt_label(shot_contract.get('asset_pack'))}: primary subject anchor.")
    asset_roles_block = "\n".join(role_lines)

    # Block 2: [Overall Settings]
    setting_parts: list[str] = []
    if brief.get("style_anchor"):
        setting_parts.append(_clean_section(brief["style_anchor"]))
    elif medium == "2d_anime":
        setting_parts.append(
            "2D hand-drawn cel-shaded theatrical dark-fantasy anime, crisp variable-weight ink linework, stepped 2-tone cel shading"
        )
    if brief.get("chromatic_budget"):
        setting_parts.append(_clean_section(brief["chromatic_budget"]))
    setting_parts.append(f"Camera continuity: {continuity}, real-time pacing")
    if isinstance(sdl, Mapping) and sdl.get("entity_a") and sdl.get("entity_b"):
        ea, eb = sdl["entity_a"], sdl["entity_b"]
        setting_parts.append(
            f"180-degree screen direction lock: {ea.get('name', 'Entity A')} on screen-{ea.get('side')} facing {ea.get('vector')}, "
            f"{eb.get('name', 'Entity B')} on screen-{eb.get('side')} facing {eb.get('vector')}"
        )
    if isinstance(ksig, Mapping):
        k_bits = [f"{k}={ksig[k]}" for k in ("weight_class", "stance_geometry", "attack_profile") if ksig.get(k)]
        if k_bits:
            setting_parts.append("Kinetic signature: " + ", ".join(k_bits))
    lms = brief.get("persistent_landmarks")
    if isinstance(lms, Sequence) and not isinstance(lms, (str, bytes)) and lms:
        setting_parts.append("Landmarks: " + "; ".join(_clean_section(x) for x in lms))
    overall_block = ". ".join(p for p in setting_parts if p) + "."

    # Block 3: [Sequence of Events]
    seq_lines: list[str] = []
    if isinstance(board, Mapping):
        seq_lines.append("00.00–00.25 | Reference hold: hold reference board static, then HARD CUT to live scene.")
    brief_shots = brief.get("shots")
    if isinstance(brief_shots, Sequence) and not isinstance(brief_shots, (str, bytes)) and brief_shots:
        for idx, sh in enumerate(brief_shots, 1):
            if not isinstance(sh, Mapping):
                continue
            t_start = finite_seconds(sh.get("t_start", 0.0), f"shots[{idx}].t_start")
            t_end = finite_seconds(sh.get("t_end", duration_s or 4.0), f"shots[{idx}].t_end")
            if t_end <= t_start:
                raise PromptCompileError(f"shots[{idx}].t_end must be greater than t_start")
            ts = f"{_format_ts(t_start)}–{_format_ts(t_end)}"
            title = _clean_section(sh.get("title") or f"Beat {idx}")
            action = _clean_section(sh.get("action") or "")
            if continuity == "hard_cut_multi_shot":
                fl = _clean_section(sh.get("focal_length") or "35mm")
                sz = _clean_section(sh.get("shot_size") or "medium shot")
                ref = _clean_section(sh.get("ref") or "")
                side = _clean_section(sh.get("screen_side") or "")
                prefix = f"HARD CUT to a {fl} {sz}"
                if ref:
                    prefix += f" anchoring {ref}"
                if side:
                    prefix += f" on {side}"
                seq_lines.append(f"{idx:02d} | {ts} | {title}: {prefix}. {action}".strip())
            else:
                seq_lines.append(f"{idx:02d} | {ts} | {title}: {action}".strip())
    else:
        start_t = 0.25 if isinstance(board, Mapping) else 0.0
        end_t = duration_s if duration_s is not None else 4.0
        base_action = _clean_section(bp.get("prompt") or "Hero subject performs primary beat.")
        beats = _matching_beats(shot_contract, beat_sheet)
        if beats:
            span = max((end_t - start_t) / len(beats), 0.5)
            for i, b in enumerate(beats):
                t0 = start_t + i * span
                t1 = end_t if i == len(beats) - 1 else start_t + (i + 1) * span
                seq_lines.append(f"{i + 1:02d} | {_format_ts(t0)}–{_format_ts(t1)} | {_clean_section(b.get('label') or 'Beat')}: {base_action}")
        else:
            seq_lines.append(f"01 | {_format_ts(start_t)}–{_format_ts(end_t)} | Primary beat: {base_action}")
    seq_block = "\n".join(seq_lines)

    # Block 4: [Audio] (audio exclusions live ONLY here)
    audio_parts: list[str] = []
    if brief.get("acoustic_space"):
        audio_parts.append(f"Acoustic space: {_clean_section(brief['acoustic_space'])}")
    cues = brief.get("foley_cues")
    if isinstance(cues, Sequence) and not isinstance(cues, (str, bytes)) and cues:
        cue_strs = []
        for cue in cues:
            if isinstance(cue, Mapping):
                cue_strs.append(_clean_section(f"{cue.get('object', '')} {cue.get('sound', '')}"))
            else:
                cue_strs.append(_clean_section(cue))
        audio_parts.append("Foley: " + "; ".join(c for c in cue_strs if c))
    if isinstance(asig, Mapping):
        sig_foley = asig.get("signature_foley") or ()
        a_bits = [x for x in (asig.get("pitch_register"), asig.get("breath_effort_profile"), *sig_foley) if x]
        if a_bits:
            audio_parts.append("Acoustic signature: " + ", ".join(_clean_section(x) for x in a_bits))
    if isinstance(sdl, Mapping) and sdl.get("entity_a"):
        audio_parts.append(f"Pan directional foley to match screen-{sdl['entity_a'].get('side')} to {sdl['entity_a'].get('vector')} lock")
    excl_list = list(ENUMERATED_MUSIC_EXCLUSIONS)
    if audio_mode != "native_lipsync_dialogue":
        excl_list.append("no spoken dialogue")
    audio_parts.append(", ".join(excl_list))
    audio_block = ". ".join(p for p in audio_parts if p) + "."

    # Tail Block 5: CONSTRAINTS (deduplicated, <=12 clauses, <=75 words, zero audio exclusions)
    clauses: list[str] = []

    def add_clause(c: str) -> None:
        cleaned = _clean_section(c)
        if cleaned and cleaned.lower() not in {x.lower() for x in clauses}:
            clauses.append(cleaned)

    add_clause("no on-screen text and no subtitles and no watermarks")
    if isinstance(board, Mapping):
        add_clause("no morphing transitions from the reference board")
    if shot_mood in ("sakuga", "combat"):
        add_clause("no slow motion")
        add_clause("no standing around")
    if not allow_fog:
        add_clause("no fog or haze")
    if medium == "2d_anime":
        add_clause("no photorealism and no live-action texture and no 3D CGI plastic sheen")
    named_chars = brief.get("named_characters")
    if isinstance(named_chars, Sequence) and not isinstance(named_chars, (str, bytes)) and len(named_chars) >= 2:
        parts: list[str] = []
        for entry in named_chars:
            if isinstance(entry, Mapping):
                nm = _clean_section(entry.get("name") or "")
                ref = _clean_section(entry.get("ref") or "ref")
                prop = _clean_section(entry.get("prop") or "signature gear")
            elif isinstance(entry, str):
                nm, ref, prop = _clean_section(entry), "ref", "signature gear"
            else:
                raise PromptCompileError("named_characters entries must be strings or objects")
            if not nm:
                raise PromptCompileError("named_characters entries must have a non-empty name")
            parts.append(f"exactly one {nm} ({ref}) carrying {prop}")
        add_clause(
            parts[0][0].upper() + parts[0][1:] + " and " + " and ".join(parts[1:])
            + " and never duplicate any character or swap signature props"
        )
    guards = list(brief.get("anti_mutation_guards") or pack.get("anti_mutation_guards") or ())
    for g in guards:
        add_clause(str(g))
    for ex in brief.get("constraints_extra") or ():
        add_clause(str(ex))
    if len(clauses) > 12 or len(" ".join(clauses).split()) > 75:
        raise PromptCompileError(
            f"CONSTRAINTS exceeds budget ({len(clauses)} clauses; cap <=12 clauses, <=75 words); "
            "reduce exclusions instead of dropping canon guards"
        )
    constraints_block = ", ".join(clauses) + "."

    blocks = {
        "asset_roles": asset_roles_block,
        "overall_settings": overall_block,
        "sequence_of_events": seq_block,
        "audio": audio_block,
        "constraints": constraints_block,
    }
    prompt = (
        f"[Asset Roles]\n{asset_roles_block}\n\n"
        f"[Overall Settings]\n{overall_block}\n\n"
        f"[Sequence of Events]\n{seq_block}\n\n"
        f"[Audio]\n{audio_block}\n\n"
        f"CONSTRAINTS: {constraints_block}"
    )

    declared_model = model or bp.get("model") or brief.get("model")
    limit = provider_prompt_limit(
        name, profile="structured", model=str(declared_model) if declared_model else None
    )
    base_lint = lint_prompt(prompt, provider=name, max_chars=limit, extra_banned_terms=extra_banned_terms)
    preroll = run_preroll_lint(
        prompt,
        shot_contract,
        asset_pack=pack or None,
        prompt_brief=brief or None,
        model=eff_model,
    )
    if strict and (not base_lint.passed or not preroll.passed):
        msgs = [i.message for i in base_lint.errors] + [f"{f.code}: {f.message}" for f in preroll.fail_findings]
        raise PromptCompileError("structured prompt failed lint: " + "; ".join(msgs), base_lint.errors)

    fp = fingerprint_prompt({"shot_id": shot_id, "provider": name, "model": eff_model, "prompt": prompt})
    return StructuredCompiledPrompt(
        shot_id=shot_id,
        provider=name,
        model=eff_model,
        prompt=prompt,
        blocks=blocks,
        fingerprint=fp,
        lint=base_lint,
        preroll_lint=preroll,
    )


__all__ = [
    "BUILTIN_BANNED_TERMS",
    "CADENCE_PHRASES",
    "OVERFLOW_POLICIES",
    "KLING_MODEL_PROMPT_BUDGETS",
    "PROMPT_BUDGET_PROFILES",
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
    "PreRollLintFinding",
    "PreRollLintReport",
    "StructuredCompiledPrompt",
    "compile_structured_prompt",
    "load_prompt_brief_sidecar",
    "resolve_provider",
    "run_preroll_lint",
]
