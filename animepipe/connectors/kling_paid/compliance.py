"""Structural rights gates for the offline Kling paid API connector scaffold.

Each gate maps to a generic rights-ledger identifier:

* G2    free/consumer web tier output is not cleared for commercial use, and web
        automation (scripts, bots, scrapers) is barred, so only the paid API
        surface is accepted.
* G2-P  web membership rights are unknown; a membership is not the paid API and
        is never accepted as a substitute.
* G2-in confidential story/character input is not cleared for upload unless two
        independent reviews and an exact-item owner approval are all recorded.
* N1    program submissions are an owner-only decision; the connector refuses
        any job marked as intended for a program submission.
* S7    paid API: commercial use of output is not restricted, but inputs must be
        owned or licensed, keys stay bound to the authorized client application,
        and live calls/spend stay held until the owner approves spend.

Audio, voice, and likeness rights are kept separate from visual rights: an
attached audio track, a voice clone, or a real-person likeness needs its own
recorded clearance.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlsplit

from animepipe.connectors.kling_paid.models import (
    ALLOWED_PAID_API_HOSTS,
    InputRights,
    KlingComplianceAttestation,
    KlingJobRequest,
    KlingPaidConfig,
    MediaKind,
    RequestValidationError,
    ServiceSurface,
)

PROVIDER_LOG_RETENTION_DAYS = 30

ACCEPTED_INPUT_RIGHTS: frozenset[InputRights] = frozenset(
    {
        InputRights.OWNED_ORIGINAL,
        InputRights.LICENSED_THIRD_PARTY,
        InputRights.NON_LORE_TEST_MATERIAL,
    }
)


class RightsGate(str, Enum):
    G2 = "G2"
    G2_P = "G2-P"
    G2_IN = "G2-in"
    N1 = "N1"
    S7 = "S7"
    AUDIO_VOICE_LIKENESS = "AVL"


class ComplianceBlockedError(PermissionError):
    """Raised when a job fails one or more rights gates."""

    def __init__(self, verdict: ComplianceVerdict) -> None:
        super().__init__("compliance blocked: " + "; ".join(verdict.failures))
        self.verdict = verdict


@dataclass(frozen=True)
class GateResult:
    gate: RightsGate
    passed: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ComplianceVerdict:
    results: tuple[GateResult, ...]

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def failures(self) -> tuple[str, ...]:
        return tuple(
            f"{r.gate.value}: {reason}" for r in self.results if not r.passed for reason in r.reasons
        )

    def gate_table(self) -> tuple[tuple[str, bool], ...]:
        return tuple((r.gate.value, r.passed) for r in self.results)

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "gates": {
                r.gate.value: {"passed": r.passed, "reasons": list(r.reasons)} for r in self.results
            },
        }


def _gate(gate: RightsGate, reasons: list[str]) -> GateResult:
    return GateResult(gate=gate, passed=not reasons, reasons=tuple(reasons))


def _check_g2(config: KlingPaidConfig) -> GateResult:
    reasons: list[str] = []
    if config.surface is ServiceSurface.WEB_FREE:
        reasons.append("free/consumer web tier is not cleared for commercial output")
    if config.surface is ServiceSurface.UNOFFICIAL:
        reasons.append("unofficial, scraper, or reverse-engineered surfaces are barred")
    parts = urlsplit(config.base_url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_PAID_API_HOSTS:
        reasons.append("base_url must be an https paid API host")
    if parts.username or parts.password or parts.query or parts.fragment:
        reasons.append("base_url must not carry credentials, query, or fragment")
    return _gate(RightsGate.G2, reasons)


def _check_g2_p(config: KlingPaidConfig) -> GateResult:
    reasons: list[str] = []
    if config.surface is ServiceSurface.WEB_MEMBERSHIP:
        reasons.append("web membership rights are unknown and are not the paid API")
    if config.surface is not ServiceSurface.PAID_API and not reasons:
        reasons.append("only the paid API surface is accepted")
    return _gate(RightsGate.G2_P, reasons)


def _check_g2_in(att: KlingComplianceAttestation) -> GateResult:
    reasons: list[str] = []
    if att.contains_confidential_story_material:
        if not att.confidential_review_stage1_approved:
            reasons.append("confidential input lacks review stage 1 approval")
        if not att.confidential_review_stage2_approved:
            reasons.append("confidential input lacks review stage 2 approval")
        if not att.owner_exact_item_approved:
            reasons.append("confidential input lacks exact-item owner approval")
    return _gate(RightsGate.G2_IN, reasons)


def _check_n1(att: KlingComplianceAttestation) -> GateResult:
    reasons: list[str] = []
    if att.program_submission_intended:
        reasons.append("program submissions are owner-only and out of scope for this connector")
    return _gate(RightsGate.N1, reasons)


def _check_s7(
    config: KlingPaidConfig, request: KlingJobRequest, att: KlingComplianceAttestation
) -> GateResult:
    reasons: list[str] = []
    if not att.paid_api_tier_confirmed:
        reasons.append("paid API tier is not attested")
    if att.input_rights not in ACCEPTED_INPUT_RIGHTS:
        reasons.append(f"input rights '{att.input_rights.value}' are not owned or licensed")
    if request.kind is MediaKind.IMAGE_TO_VIDEO and not att.input_sha256:
        reasons.append("image input lacks a provenance hash")
    if not att.ai_label_preserved:
        reasons.append("AI-generated content labels must be preserved")
    if att.output_used_for_model_training:
        reasons.append("outputs must not be used to train or fine-tune models")
    if config.allow_paid and not config.allow_live_calls:
        reasons.append("allow_paid requires allow_live_calls")
    return _gate(RightsGate.S7, reasons)


def _check_audio_voice_likeness(att: KlingComplianceAttestation) -> GateResult:
    reasons: list[str] = []
    if att.audio_track_attached and not att.audio_rights_cleared_separately:
        reasons.append("attached audio needs its own separate rights clearance")
    if att.voice_clone_requested:
        reasons.append("voice cloning is outside the visual connector's clearance")
    if att.depicts_real_person_likeness and not att.likeness_consent_recorded:
        reasons.append("real-person likeness requires recorded consent")
    return _gate(RightsGate.AUDIO_VOICE_LIKENESS, reasons)


def _revalidate_attestation(att: object) -> tuple[KlingComplianceAttestation, str | None]:
    """Re-run attestation shape validation, so post-construction tampering fails closed."""
    if not isinstance(att, KlingComplianceAttestation):
        return KlingComplianceAttestation(), "attestation must be a KlingComplianceAttestation"
    try:
        fresh = KlingComplianceAttestation(
            **{f: getattr(att, f) for f in att.__dataclass_fields__}
        )
    except (RequestValidationError, TypeError, AttributeError):
        return KlingComplianceAttestation(), "attestation failed re-validation"
    return fresh, None


def evaluate_compliance(
    config: KlingPaidConfig,
    request: KlingJobRequest,
    attestation: KlingComplianceAttestation | None = None,
) -> ComplianceVerdict:
    """Evaluate every rights gate without raising."""
    raw_att = request.attestation if attestation is None else attestation
    att, problem = _revalidate_attestation(raw_att)
    verdict = ComplianceVerdict(
        results=(
            _check_g2(config),
            _check_g2_p(config),
            _check_g2_in(att),
            _check_n1(att),
            _check_s7(config, request, att),
            _check_audio_voice_likeness(att),
        )
    )
    if problem:
        results = tuple(
            _gate(r.gate, [*r.reasons, problem]) if r.gate is RightsGate.S7 else r
            for r in verdict.results
        )
        verdict = ComplianceVerdict(results=results)
    return verdict


def require_compliance(
    config: KlingPaidConfig,
    request: KlingJobRequest,
    attestation: KlingComplianceAttestation | None = None,
) -> ComplianceVerdict:
    verdict = evaluate_compliance(config, request, attestation)
    if not verdict.passed:
        raise ComplianceBlockedError(verdict)
    return verdict
