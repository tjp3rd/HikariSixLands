"""Four-gate release check for the 30Tics Fan Agent Lean MVP.

Pure standard library. Evaluates a drop's draft pack against the four release
gates and returns a frozen :class:`FourGateReport`. The evaluation is
fail-closed: a gate is `APPROVED` only when every required piece of evidence
is present and positive, and any hard violation yields `BLOCKED`.

* Gate 1 - Lore (Elowen -> Tashika)
* Gate 2 - Rights (Mamori, fail-closed clearance + SHA256SUMS parity)
* Gate 3 - Platform, AI disclosure, zero-DM, $0 and technical checks
* Gate 4 - Owner final gate (LEO)

This module never posts, publishes, or spends anything; it only reports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from typing import Any

from fan_agent_mvp.clearance import (
    BLOCKED_VOICE_PROVIDERS,
    CLEARED_PACK_PREFIX,
    HELD_MUSIC_PROVIDERS,
)
from fan_agent_mvp.lore_gate import scan_text_for_lore_violations
from fan_agent_mvp.schemas import (
    AudioMode,
    ClearanceStatus,
    DraftPack,
    GateDecision,
    LoreGateReceipt,
    LoreVerdict,
    MediaArtifact,
    RightsClearanceRecord,
    VerifierVerdict,
)

__all__ = [
    "AUTHOR_VOICE",
    "BANNED_ENGAGEMENT_PHRASES",
    "FourGateReport",
    "evaluate_four_gates",
]

AUTHOR_VOICE = "the 30Tics team"

# Each phrase is matched case-insensitively, allowing spaces, hyphens,
# underscores or slashes between its words (e.g. "Follow-For-Follow").
BANNED_ENGAGEMENT_PHRASES: tuple[str, ...] = (
    "dm everyone",
    "mass dm",
    "follow for follow",
    "f4f",
    "like4like",
    "engagement pod",
)

_HARD_CLEARANCE = (ClearanceStatus.BLOCKED, ClearanceStatus.HELD)
_SEPARATOR = r"[\s_\-/]*"


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    words = [_SEPARATOR.join(re.escape(ch) for ch in word) for word in phrase.split()]
    body = r"[\s_\-/]+".join(words)
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])", re.IGNORECASE)


_BANNED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, _phrase_pattern(phrase)) for phrase in BANNED_ENGAGEMENT_PHRASES
)


@dataclass(frozen=True)
class FourGateReport:
    """Immutable outcome of the four-gate release check for one drop."""

    drop_id: str
    gate1_lore: GateDecision
    gate2_rights: GateDecision
    gate3_platform: GateDecision
    gate4_owner: GateDecision
    overall: GateDecision
    reasons: tuple[str, ...]
    ready_for_leo_publish: bool

    def __post_init__(self) -> None:
        if not isinstance(self.drop_id, str):
            raise TypeError("drop_id must be a string")
        for name in (
            "gate1_lore",
            "gate2_rights",
            "gate3_platform",
            "gate4_owner",
            "overall",
        ):
            if not isinstance(getattr(self, name), GateDecision):
                raise TypeError(f"{name} must be a GateDecision")
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if not isinstance(self.ready_for_leo_publish, bool):
            raise TypeError("ready_for_leo_publish must be a boolean")
        if self.ready_for_leo_publish and self.overall is not GateDecision.APPROVED:
            raise ValueError("ready_for_leo_publish is True only when overall is approved")

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, GateDecision):
                out[f.name] = value.value
            elif isinstance(value, tuple):
                out[f.name] = list(value)
            else:
                out[f.name] = value
        return out


def _require_type(value: Any, cls: type, name: str) -> None:
    if not isinstance(value, cls):
        raise TypeError(f"{name} must be a {cls.__name__}")


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be a boolean")
    return value


def _evaluate_lore(
    drop_id: str, receipt: LoreGateReceipt, draft: DraftPack
) -> tuple[GateDecision, list[str]]:
    blocked: list[str] = []
    pending: list[str] = []
    if receipt.drop_id != drop_id:
        blocked.append("gate1: lore receipt drop_id does not match the evaluated drop_id")
    if receipt.elowen_verdict is LoreVerdict.FAIL:
        blocked.append("gate1: Elowen lore verdict is FAIL")
    elif receipt.elowen_verdict is not LoreVerdict.PASS:
        pending.append("gate1: Elowen lore verdict is pending")
    if receipt.tashika_verdict is VerifierVerdict.DISAGREE:
        blocked.append("gate1: Tashika verifier verdict is DISAGREE")
    elif receipt.tashika_verdict is not VerifierVerdict.AGREE:
        pending.append("gate1: Tashika verifier verdict is pending")
    if receipt.flagged_issues:
        blocked.append(f"gate1: {len(receipt.flagged_issues)} flagged lore issue(s)")
    for violation in scan_text_for_lore_violations(f"{draft.title}\n{draft.body}"):
        blocked.append(f"gate1: {violation}")
    if not receipt.visual_reviewed:
        pending.append("gate1: visual not reviewed")
    if not receipt.caption_reviewed:
        pending.append("gate1: caption not reviewed")
    if blocked:
        return GateDecision.BLOCKED, blocked + pending
    if pending:
        return GateDecision.PENDING, pending
    return GateDecision.APPROVED, []


def _evaluate_rights(
    drop_id: str, record: RightsClearanceRecord, sha256sums_verified: bool
) -> tuple[GateDecision, list[str]]:
    blocked: list[str] = []
    pending: list[str] = []
    if record.drop_id != drop_id:
        blocked.append("gate2: rights record drop_id does not match the evaluated drop_id")
    if record.status in _HARD_CLEARANCE:
        blocked.append(f"gate2: rights record status is {record.status.value}")
    elif record.status is not ClearanceStatus.CLEARED:
        pending.append(f"gate2: rights record status is {record.status.value}")
    if not record.assets:
        pending.append("gate2: rights record lists no assets")
    for index, asset in enumerate(record.assets):
        label = f"gate2: asset[{index}] {asset.path}"
        haystacks = (asset.provider.casefold(), asset.notes.casefold())
        if asset.asset_kind == "voice" and any(
            needle in hay for needle in BLOCKED_VOICE_PROVIDERS for hay in haystacks
        ):
            blocked.append(f"{label} uses blocked voice provider {asset.provider!r}")
        if (
            asset.asset_kind == "music"
            and any(needle in hay for needle in HELD_MUSIC_PROVIDERS for hay in haystacks)
            and not asset.license_ref.startswith(CLEARED_PACK_PREFIX)
        ):
            blocked.append(f"{label} uses held music provider {asset.provider!r}")
        if asset.clearance in _HARD_CLEARANCE:
            blocked.append(f"{label} clearance is {asset.clearance.value}")
        elif asset.clearance is not ClearanceStatus.CLEARED:
            pending.append(f"{label} clearance is {asset.clearance.value}")
        if not asset.social_cleared:
            pending.append(f"{label} is not social_cleared")
    if not sha256sums_verified:
        pending.append("gate2: SHA256SUMS not verified against provenance")
    if blocked:
        return GateDecision.BLOCKED, blocked + pending
    if pending:
        return GateDecision.PENDING, pending
    return GateDecision.APPROVED, []


def _evaluate_platform(
    drop_id: str,
    record: RightsClearanceRecord,
    draft: DraftPack,
    artifacts: tuple[MediaArtifact, ...],
    allow_paid: bool,
) -> tuple[GateDecision, list[str]]:
    blocked: list[str] = []
    pending: list[str] = []
    if draft.drop_id != drop_id:
        blocked.append("gate3: draft drop_id does not match the evaluated drop_id")
    if allow_paid:
        blocked.append("gate3: allow_paid is True; the MVP is $0 only")
    if draft.auto_post is not False:
        blocked.append("gate3: draft auto_post is True; drafts are never auto-posted")
    if draft.author_voice != AUTHOR_VOICE:
        blocked.append(f'gate3: draft author_voice must be "{AUTHOR_VOICE}"')
    for phrase, pattern in _BANNED_PATTERNS:
        if pattern.search(draft.title) or pattern.search(draft.body):
            blocked.append(
                f'gate3: draft copy contains banned engagement phrasing "{phrase}"'
            )
    if not artifacts:
        pending.append("gate3: no media artifacts supplied")
    artifact_ids = {artifact.artifact_id for artifact in artifacts}
    for artifact in artifacts:
        label = f"gate3: artifact {artifact.artifact_id}"
        if artifact.has_c2pa:
            blocked.append(f"{label} carries C2PA/JUMBF provenance data")
        if artifact.audio_mode is AudioMode.BLOCKED_VOICE:
            blocked.append(f"{label} audio_mode is blocked_voice")
        elif artifact.audio_mode is AudioMode.SILENT and artifact.audio_streams != 0:
            blocked.append(
                f"{label} is silent but has {artifact.audio_streams} audio stream(s)"
            )
    for artifact_id in draft.artifact_ids:
        if artifact_id not in artifact_ids:
            pending.append(f"gate3: draft references unknown artifact {artifact_id}")
    needs_disclosure = record.ai_use_toggle or any(
        asset.requires_ai_disclosure for asset in record.assets
    )
    if needs_disclosure and not draft.ai_disclosure_required:
        blocked.append(
            "gate3: AI use is recorded but draft.ai_disclosure_required is False"
        )
    if blocked:
        return GateDecision.BLOCKED, blocked + pending
    if pending:
        return GateDecision.PENDING, pending
    return GateDecision.APPROVED, []


def _combine(decisions: tuple[GateDecision, ...]) -> GateDecision:
    if any(d is GateDecision.BLOCKED for d in decisions):
        return GateDecision.BLOCKED
    if all(d is GateDecision.APPROVED for d in decisions):
        return GateDecision.APPROVED
    return GateDecision.PENDING


def evaluate_four_gates(
    *,
    drop_id: str,
    lore_receipt: LoreGateReceipt,
    rights_record: RightsClearanceRecord,
    draft: DraftPack,
    artifacts: tuple[MediaArtifact, ...],
    leo_approved: bool = False,
    sha256sums_verified: bool = False,
    allow_paid: bool = False,
) -> FourGateReport:
    """Run the four-gate release check for ``drop_id`` and return a report."""
    if not isinstance(drop_id, str) or not drop_id.strip():
        raise TypeError("drop_id must be a non-empty string")
    _require_type(lore_receipt, LoreGateReceipt, "lore_receipt")
    _require_type(rights_record, RightsClearanceRecord, "rights_record")
    _require_type(draft, DraftPack, "draft")
    if isinstance(artifacts, (str, bytes)) or not isinstance(artifacts, (list, tuple)):
        raise TypeError("artifacts must be a tuple of MediaArtifact")
    artifacts = tuple(artifacts)
    for artifact in artifacts:
        _require_type(artifact, MediaArtifact, "artifacts[]")
    _require_bool(leo_approved, "leo_approved")
    _require_bool(sha256sums_verified, "sha256sums_verified")
    _require_bool(allow_paid, "allow_paid")

    gate1, reasons1 = _evaluate_lore(drop_id, lore_receipt, draft)
    gate2, reasons2 = _evaluate_rights(drop_id, rights_record, sha256sums_verified)
    gate3, reasons3 = _evaluate_platform(drop_id, rights_record, draft, artifacts, allow_paid)

    earlier = (gate1, gate2, gate3)
    reasons4: list[str] = []
    if any(d is GateDecision.BLOCKED for d in earlier):
        gate4 = GateDecision.BLOCKED
        reasons4.append("gate4: an earlier gate is BLOCKED")
    elif leo_approved and all(d is GateDecision.APPROVED for d in earlier):
        gate4 = GateDecision.APPROVED
    else:
        gate4 = GateDecision.PENDING
        if not leo_approved:
            reasons4.append("gate4: LEO has not approved")
        if any(d is GateDecision.PENDING for d in earlier):
            reasons4.append("gate4: an earlier gate is PENDING")

    overall = _combine((gate1, gate2, gate3, gate4))
    reasons = tuple(reasons1 + reasons2 + reasons3 + reasons4)
    return FourGateReport(
        drop_id=drop_id,
        gate1_lore=gate1,
        gate2_rights=gate2,
        gate3_platform=gate3,
        gate4_owner=gate4,
        overall=overall,
        reasons=reasons,
        ready_for_leo_publish=overall is GateDecision.APPROVED,
    )
