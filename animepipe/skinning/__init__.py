"""Skinning: SkinProvider adapters, registry, batch handoff, prompt compiler, dropbox matcher, and Fallback Ladder."""

from .batch_handoff import export_batch_handoff
from .dropbox_matcher import (
    CandidateScore,
    ClipInfo,
    ClipMatch,
    IngestPlan,
    ShotExpectation,
    load_shot_expectation,
    match_dropbox_clips,
    probe_dropbox_clip,
    score_clip,
    write_ingest_plan,
)
from .fallback_ladder import FallbackLadder, select_fallback_rung
from .ingest import (
    PROVIDER_CONTROL_MODES,
    IngestResult,
    classify_resolution,
    ingest_clip,
    probe_clip,
    register_provider_control_modes,
    resolve_provider,
    validate_provider_control_mode,
)
from .kling_provider import SUPPORTED_CONTROL_MODES, KlingProvider, portable_relative_path
from .prompt_compiler import (
    PROVIDER_PROMPT_LIMITS,
    SUPPORTED_PROMPT_PROVIDERS,
    CompiledPrompt,
    LintIssue,
    LintReport,
    PromptCompileError,
    compile_beat_sheet_prompts,
    compile_provider_prompt,
    fingerprint_prompt,
    lint_prompt,
    normalize_prompt_text,
    provider_prompt_limit,
)
from .prompt_compiler import resolve_provider as resolve_prompt_provider
from .provider import GrokImagineProvider, SkinProvider, to_stage_receipt
from .registry import (
    ProviderCapabilities,
    get_provider_capabilities,
    get_skin_provider,
    list_skin_providers,
    register_skin_provider,
    unregister_skin_provider,
)
from .runway_provider import SUPPORTED_CONTROL_MODES as RUNWAY_CONTROL_MODES
from .runway_provider import RunwayProvider
from .seedance_provider import SUPPORTED_CONTROL_MODES as SEEDANCE_CONTROL_MODES
from .seedance_provider import SeedanceProvider

__all__ = [
    "PROVIDER_CONTROL_MODES",
    "PROVIDER_PROMPT_LIMITS",
    "RUNWAY_CONTROL_MODES",
    "SEEDANCE_CONTROL_MODES",
    "SUPPORTED_CONTROL_MODES",
    "SUPPORTED_PROMPT_PROVIDERS",
    "CandidateScore",
    "ClipInfo",
    "ClipMatch",
    "CompiledPrompt",
    "FallbackLadder",
    "GrokImagineProvider",
    "IngestPlan",
    "IngestResult",
    "KlingProvider",
    "LintIssue",
    "LintReport",
    "PromptCompileError",
    "ProviderCapabilities",
    "RunwayProvider",
    "SeedanceProvider",
    "ShotExpectation",
    "SkinProvider",
    "classify_resolution",
    "compile_beat_sheet_prompts",
    "compile_provider_prompt",
    "export_batch_handoff",
    "fingerprint_prompt",
    "get_provider_capabilities",
    "get_skin_provider",
    "ingest_clip",
    "lint_prompt",
    "list_skin_providers",
    "load_shot_expectation",
    "match_dropbox_clips",
    "normalize_prompt_text",
    "portable_relative_path",
    "probe_clip",
    "probe_dropbox_clip",
    "provider_prompt_limit",
    "register_provider_control_modes",
    "register_skin_provider",
    "resolve_prompt_provider",
    "resolve_provider",
    "score_clip",
    "select_fallback_rung",
    "to_stage_receipt",
    "unregister_skin_provider",
    "validate_provider_control_mode",
    "write_ingest_plan",
]
