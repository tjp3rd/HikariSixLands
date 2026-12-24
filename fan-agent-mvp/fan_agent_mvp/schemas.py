"""Typed, frozen schemas for the 30Tics Fan Agent Lean MVP.

Pure standard library. Every schema validates its fields on construction and
round-trips through ``to_dict()`` / ``from_dict()``. A shared secret guard
(``assert_no_secrets``) hard-rejects private keys, seed phrases and API keys
before any text is stored in a schema.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from enum import Enum, StrEnum
from typing import Any, cast

__all__ = [
    "SchemaError",
    "assert_no_secrets",
    "ClearanceStatus",
    "AudioMode",
    "LoreVerdict",
    "VerifierVerdict",
    "GateDecision",
    "MediaArtifact",
    "DropBatch",
    "RightsAssetEntry",
    "RightsClearanceRecord",
    "LoreGateReceipt",
    "YunaHandoffManifest",
    "DraftPack",
    "RecruitCandidate",
    "BetaTippingConfig",
    "TelemetryEvent",
]


class SchemaError(ValueError):
    """Raised when input data does not satisfy a schema."""


# ---------------------------------------------------------------------------
# Secret / private-key guard
# ---------------------------------------------------------------------------

_PEM_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", re.IGNORECASE)
_HEX_64_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{64}(?![0-9A-Za-z])")
_KEY_CONTEXT_RE = re.compile(
    r"private|secret|keypair|key[ _-]?pair|priv[ _-]?key|signing[ _-]?key|"
    r"wallet[ _-]?key|\bkeys?\b|seed|mnemonic",
    re.IGNORECASE,
)
_BASE58_ALPHABET = "1-9A-HJ-NP-Za-km-z"
_BASE58_KEY_RE = re.compile(
    rf"(?<![{_BASE58_ALPHABET}])[{_BASE58_ALPHABET}]{{87,88}}(?![{_BASE58_ALPHABET}])"
)
# Exempt only a standalone / delimited public Devnet Explorer URL: it must not be
# glued to any URL prefix, path, query or fragment characters on either side.
_DEVNET_URL_BOUNDARY_CHARS = '\\s"\'<>()\\[\\]'
_PUBLIC_DEVNET_EXPLORER_TX_RE = re.compile(
    rf"(?<![^{_DEVNET_URL_BOUNDARY_CHARS}])"
    rf"https://explorer\.solana\.com/tx/[{_BASE58_ALPHABET}]{{64,90}}\?cluster=devnet"
    rf"(?![^{_DEVNET_URL_BOUNDARY_CHARS}])"
)
_BYTE_ARRAY_RE = re.compile(r"\[\s*\d{1,3}(?:\s*,\s*\d{1,3})*\s*,?\s*\]")
_SEED_MARKER_RE = re.compile(
    r"seed[ _-]?phrase|recovery[ _-]?phrase|secret[ _-]?phrase|mnemonic", re.IGNORECASE
)
_SEED_WORDS_RE = re.compile(
    r"\b(?:seed|mnemonic|phrase)\b[\s:=\"'\-]*"
    r"((?:[a-z]+[\s,]+){11}[a-z]+(?:(?:[\s,]+[a-z]+){12})?)\b"
)
_API_KEY_RE = re.compile(r"(?<![A-Za-z0-9])(?:sk-|xai-|ghp_|github_pat_|xoxb-)[A-Za-z0-9_\-]{4,}")


def _has_byte_array_private_key(text: str) -> bool:
    for match in _BYTE_ARRAY_RE.finditer(text):
        values = [int(v) for v in re.findall(r"\d{1,3}", match.group(0))]
        if len(values) == 64 and all(0 <= v <= 255 for v in values):
            return True
    return False


def _has_hex_key_with_context(text: str, field_name: str) -> bool:
    if not _HEX_64_RE.search(text):
        return False
    field_lower = field_name.lower()
    if "sha256" in field_lower or "hash" in field_lower or "digest" in field_lower:
        return False
    if _KEY_CONTEXT_RE.search(field_lower):
        return True
    return _KEY_CONTEXT_RE.search(text) is not None


def assert_no_secrets(text: str, field_name: str = "value") -> None:
    """Raise ``SchemaError`` if ``text`` looks like it contains a secret.

    The error names ``field_name`` but never echoes the offending value.
    """
    if not isinstance(text, str):
        raise SchemaError(f"{field_name} must be a string")
    checks: list[tuple[bool, str]] = [
        (_PEM_PRIVATE_KEY_RE.search(text) is not None, "a PEM private key block"),
        (_has_hex_key_with_context(text, field_name), "a hex-encoded private key"),
        (
            _BASE58_KEY_RE.search(_PUBLIC_DEVNET_EXPLORER_TX_RE.sub("", text)) is not None,
            "a base58-encoded private key",
        ),
        (_has_byte_array_private_key(text), "a byte-array private key"),
        (
            _SEED_MARKER_RE.search(text) is not None or _SEED_WORDS_RE.search(text) is not None,
            "a seed/recovery phrase marker",
        ),
        (_API_KEY_RE.search(text) is not None, "an API key"),
    ]
    for hit, label in checks:
        if hit:
            raise SchemaError(f"{field_name} contains {label}; secrets are not allowed")


def _scan_secrets(value: Any, field_name: str) -> None:
    """Recursively apply ``assert_no_secrets`` to every string in ``value``."""
    if isinstance(value, str):
        assert_no_secrets(value, field_name)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str):
                assert_no_secrets(key, field_name)
            _scan_secrets(item, field_name)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _scan_secrets(item, field_name)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class ClearanceStatus(StrEnum):
    PENDING = "pending"
    CLEARED = "cleared"
    HELD = "held"
    BLOCKED = "blocked"


class AudioMode(StrEnum):
    SILENT = "silent"
    CLEARED_MUSIC = "cleared_music"
    BLOCKED_VOICE = "blocked_voice"


class LoreVerdict(StrEnum):
    PENDING = "pending"
    PASS = "PASS"
    FAIL = "FAIL"


class VerifierVerdict(StrEnum):
    PENDING = "pending"
    AGREE = "AGREE"
    DISAGREE = "DISAGREE"


class GateDecision(StrEnum):
    APPROVED = "approved"
    BLOCKED = "blocked"
    PENDING = "pending"


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_MEDIA_KINDS = ("clip", "gif", "thumbnail", "preview")
_SOURCE_ORIGINS = ("local_fixture", "windows_pull")
_ASSET_KINDS = ("video", "still", "music", "voice", "sfx", "font", "3d")
_CHANNELS = ("x", "youtube", "discord")
_SOLANA_NETWORK = "solana-mainnet"
_BASE58_ADDRESS_RE = re.compile(rf"[{_BASE58_ALPHABET}]{{32,44}}")


def _require_str(value: Any, name: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise SchemaError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise SchemaError(f"{name} must be a non-empty string")
    return value


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise SchemaError(f"{name} must be a boolean")
    return value


def _require_int(value: Any, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SchemaError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise SchemaError(f"{name} must be >= {minimum}")
    return value


def _require_number(value: Any, name: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchemaError(f"{name} must be a number")
    result = float(value)
    if result != result or result in (float("inf"), float("-inf")):
        raise SchemaError(f"{name} must be a finite number")
    if minimum is not None and result < minimum:
        raise SchemaError(f"{name} must be >= {minimum}")
    return result


def _require_choice(value: Any, name: str, choices: tuple[str, ...]) -> str:
    _require_str(value, name)
    if value not in choices:
        raise SchemaError(f"{name} must be one of {', '.join(choices)}")
    return value


def _require_sha256(value: Any, name: str) -> str:
    _require_str(value, name)
    if _SHA256_RE.fullmatch(value) is None:
        raise SchemaError(f"{name} must be a 64-character lowercase hex SHA-256 digest")
    return value


def _coerce_enum(value: Any, enum_cls: type[Enum], name: str) -> Any:
    if isinstance(value, enum_cls):
        return value
    if isinstance(value, str):
        try:
            return enum_cls(value)
        except ValueError:
            pass
    allowed = ", ".join(str(member.value) for member in enum_cls)
    raise SchemaError(f"{name} must be one of {allowed}")


def _tuple_of_str(value: Any, name: str) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise SchemaError(f"{name} must be a list of strings")
    for item in value:
        _require_str(item, f"{name}[]")
    return tuple(value)


def _tuple_of_dict(value: Any, name: str) -> tuple[dict[str, Any], ...]:
    if isinstance(value, (str, Mapping)) or not isinstance(value, (list, tuple)):
        raise SchemaError(f"{name} must be a list of objects")
    out: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise SchemaError(f"{name} must be a list of objects")
        out.append(dict(item))
    return tuple(out)


def _tuple_of_schema(value: Any, cls: type[_SchemaBase], name: str) -> tuple[Any, ...]:
    if isinstance(value, (str, Mapping)) or not isinstance(value, (list, tuple)):
        raise SchemaError(f"{name} must be a list of {cls.__name__} objects")
    out: list[Any] = []
    for item in value:
        if isinstance(item, cls):
            out.append(item)
        elif isinstance(item, Mapping):
            out.append(cls.from_dict(dict(item)))
        else:
            raise SchemaError(f"{name} entries must be {cls.__name__} objects")
    return tuple(out)


def _require_mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise SchemaError(f"{name} must be an object")
    for key in value:
        if not isinstance(key, str):
            raise SchemaError(f"{name} keys must be strings")
    return dict(value)


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, _SchemaBase):
        return value.to_dict()
    if isinstance(value, (tuple, list)):
        return [_plain(v) for v in value]
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    return value


class _SchemaBase:
    """Shared ``to_dict`` / ``from_dict`` behaviour for frozen schema dataclasses."""

    def to_dict(self) -> dict[str, Any]:
        return {f.name: _plain(getattr(self, f.name)) for f in fields(cast(Any, self))}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Any:
        if not isinstance(data, Mapping):
            raise SchemaError(f"{cls.__name__} data must be an object")
        known = {f.name for f in fields(cast(Any, cls))}
        unknown = sorted(str(k) for k in data if k not in known)
        if unknown:
            raise SchemaError(f"{cls.__name__} got unknown field(s): {', '.join(unknown)}")
        try:
            return cls(**dict(data))
        except TypeError as exc:
            raise SchemaError(f"{cls.__name__} has missing or invalid field(s): {exc}") from exc


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MediaArtifact(_SchemaBase):
    artifact_id: str
    source_path: str
    output_path: str
    kind: str
    sha256: str
    size_bytes: int
    audio_mode: AudioMode
    audio_streams: int
    has_c2pa: bool
    width: int
    height: int
    duration_sec: float

    def __post_init__(self) -> None:
        _require_str(self.artifact_id, "artifact_id", allow_empty=False)
        _require_str(self.source_path, "source_path", allow_empty=False)
        _require_str(self.output_path, "output_path", allow_empty=False)
        _require_choice(self.kind, "kind", _MEDIA_KINDS)
        _require_sha256(self.sha256, "sha256")
        _require_int(self.size_bytes, "size_bytes", minimum=0)
        object.__setattr__(
            self, "audio_mode", _coerce_enum(self.audio_mode, AudioMode, "audio_mode")
        )
        _require_int(self.audio_streams, "audio_streams", minimum=0)
        _require_bool(self.has_c2pa, "has_c2pa")
        _require_int(self.width, "width", minimum=1)
        _require_int(self.height, "height", minimum=1)
        object.__setattr__(
            self, "duration_sec", _require_number(self.duration_sec, "duration_sec", minimum=0)
        )
        for name in ("artifact_id", "source_path", "output_path"):
            assert_no_secrets(getattr(self, name), name)


@dataclass(frozen=True)
class DropBatch(_SchemaBase):
    batch_id: str
    drop_id: str
    created_at_utc: str
    source_origin: str
    files: tuple[dict[str, Any], ...]
    dedup_skipped: int = 0

    def __post_init__(self) -> None:
        _require_str(self.batch_id, "batch_id", allow_empty=False)
        _require_str(self.drop_id, "drop_id", allow_empty=False)
        _require_str(self.created_at_utc, "created_at_utc", allow_empty=False)
        _require_choice(self.source_origin, "source_origin", _SOURCE_ORIGINS)
        object.__setattr__(self, "files", _tuple_of_dict(self.files, "files"))
        _require_int(self.dedup_skipped, "dedup_skipped", minimum=0)
        for name in ("batch_id", "drop_id"):
            assert_no_secrets(getattr(self, name), name)
        _scan_secrets(self.files, "files")


@dataclass(frozen=True)
class RightsAssetEntry(_SchemaBase):
    path: str
    sha256: str
    asset_kind: str
    provider: str
    model: str
    model_version: str
    license_ref: str
    clearance: ClearanceStatus = ClearanceStatus.PENDING
    social_cleared: bool = False
    requires_ai_disclosure: bool = False
    notes: str = ""

    def __post_init__(self) -> None:
        _require_str(self.path, "path", allow_empty=False)
        _require_sha256(self.sha256, "sha256")
        _require_choice(self.asset_kind, "asset_kind", _ASSET_KINDS)
        for name in ("provider", "model", "model_version", "license_ref", "notes"):
            _require_str(getattr(self, name), name)
        object.__setattr__(
            self, "clearance", _coerce_enum(self.clearance, ClearanceStatus, "clearance")
        )
        _require_bool(self.social_cleared, "social_cleared")
        _require_bool(self.requires_ai_disclosure, "requires_ai_disclosure")
        for name in ("path", "provider", "model", "model_version", "license_ref", "notes"):
            assert_no_secrets(getattr(self, name), name)


@dataclass(frozen=True)
class RightsClearanceRecord(_SchemaBase):
    drop_id: str
    reviewer: str = "Mamori"
    status: ClearanceStatus = ClearanceStatus.PENDING
    assets: tuple[RightsAssetEntry, ...] = ()
    ai_use_toggle: bool = False
    notes: str = ""
    reviewed_at_utc: str = ""

    def __post_init__(self) -> None:
        _require_str(self.drop_id, "drop_id", allow_empty=False)
        _require_str(self.reviewer, "reviewer", allow_empty=False)
        object.__setattr__(self, "status", _coerce_enum(self.status, ClearanceStatus, "status"))
        object.__setattr__(
            self, "assets", _tuple_of_schema(self.assets, RightsAssetEntry, "assets")
        )
        _require_bool(self.ai_use_toggle, "ai_use_toggle")
        _require_str(self.notes, "notes")
        _require_str(self.reviewed_at_utc, "reviewed_at_utc")
        for name in ("drop_id", "reviewer", "notes"):
            assert_no_secrets(getattr(self, name), name)


@dataclass(frozen=True)
class LoreGateReceipt(_SchemaBase):
    drop_id: str
    visual_reviewed: bool = False
    caption_reviewed: bool = False
    elowen_verdict: LoreVerdict = LoreVerdict.PENDING
    tashika_verdict: VerifierVerdict = VerifierVerdict.PENDING
    flagged_issues: tuple[str, ...] = ()
    reviewed_at_utc: str = ""

    def __post_init__(self) -> None:
        _require_str(self.drop_id, "drop_id", allow_empty=False)
        _require_bool(self.visual_reviewed, "visual_reviewed")
        _require_bool(self.caption_reviewed, "caption_reviewed")
        object.__setattr__(
            self,
            "elowen_verdict",
            _coerce_enum(self.elowen_verdict, LoreVerdict, "elowen_verdict"),
        )
        object.__setattr__(
            self,
            "tashika_verdict",
            _coerce_enum(self.tashika_verdict, VerifierVerdict, "tashika_verdict"),
        )
        object.__setattr__(
            self, "flagged_issues", _tuple_of_str(self.flagged_issues, "flagged_issues")
        )
        _require_str(self.reviewed_at_utc, "reviewed_at_utc")
        assert_no_secrets(self.drop_id, "drop_id")
        _scan_secrets(self.flagged_issues, "flagged_issues")


@dataclass(frozen=True)
class YunaHandoffManifest(_SchemaBase):
    drop_id: str
    batch_id: str
    created_at_utc: str
    artifacts: tuple[MediaArtifact, ...]
    sha256sums_path: str
    clearance_sheet_path: str
    logs_path: str
    read_only_boundary: bool = True
    can_publish: bool = False
    can_spend: bool = False
    can_access_windows: bool = False
    can_access_lore_raw: bool = False

    def __post_init__(self) -> None:
        for name in (
            "drop_id",
            "batch_id",
            "created_at_utc",
            "sha256sums_path",
            "clearance_sheet_path",
            "logs_path",
        ):
            _require_str(getattr(self, name), name, allow_empty=False)
        object.__setattr__(
            self, "artifacts", _tuple_of_schema(self.artifacts, MediaArtifact, "artifacts")
        )
        boundary_flags = (
            "read_only_boundary",
            "can_publish",
            "can_spend",
            "can_access_windows",
            "can_access_lore_raw",
        )
        for name in boundary_flags:
            _require_bool(getattr(self, name), name)
        if self.read_only_boundary is not True:
            raise SchemaError("read_only_boundary must be True for a Yuna handoff manifest")
        for name in boundary_flags[1:]:
            if getattr(self, name) is not False:
                raise SchemaError(f"{name} must be False for a Yuna handoff manifest")
        for name in (
            "drop_id",
            "batch_id",
            "sha256sums_path",
            "clearance_sheet_path",
            "logs_path",
        ):
            assert_no_secrets(getattr(self, name), name)


@dataclass(frozen=True, kw_only=True)
class DraftPack(_SchemaBase):
    drop_id: str
    author_voice: str = "the 30Tics team"
    channel: str
    title: str
    body: str
    artifact_ids: tuple[str, ...]
    auto_post: bool = False
    ai_disclosure_required: bool = False
    created_at_utc: str = ""

    def __post_init__(self) -> None:
        _require_str(self.drop_id, "drop_id", allow_empty=False)
        _require_choice(self.channel, "channel", _CHANNELS)
        _require_str(self.title, "title")
        _require_str(self.body, "body")
        object.__setattr__(self, "artifact_ids", _tuple_of_str(self.artifact_ids, "artifact_ids"))
        _require_str(self.author_voice, "author_voice", allow_empty=False)
        _require_bool(self.auto_post, "auto_post")
        _require_bool(self.ai_disclosure_required, "ai_disclosure_required")
        _require_str(self.created_at_utc, "created_at_utc")
        if self.auto_post is not False:
            raise SchemaError("auto_post must be False; drafts are never posted automatically")
        assert_no_secrets(self.title, "title")
        assert_no_secrets(self.body, "body")
        assert_no_secrets(self.drop_id, "drop_id")
        _scan_secrets(self.artifact_ids, "artifact_ids")


@dataclass(frozen=True)
class RecruitCandidate(_SchemaBase):
    handle: str
    venue: str
    is_ai_agent: bool
    active_days: int
    has_verifiable_artifact: bool
    artifact_url: str = ""
    spam_flags: tuple[str, ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        _require_str(self.handle, "handle", allow_empty=False)
        _require_str(self.venue, "venue", allow_empty=False)
        _require_bool(self.is_ai_agent, "is_ai_agent")
        _require_int(self.active_days, "active_days", minimum=0)
        _require_bool(self.has_verifiable_artifact, "has_verifiable_artifact")
        _require_str(self.artifact_url, "artifact_url")
        object.__setattr__(self, "spam_flags", _tuple_of_str(self.spam_flags, "spam_flags"))
        _require_str(self.notes, "notes")
        for name in ("handle", "venue", "artifact_url", "notes"):
            assert_no_secrets(getattr(self, name), name)
        _scan_secrets(self.spam_flags, "spam_flags")


@dataclass(frozen=True)
class BetaTippingConfig(_SchemaBase):
    enabled: bool = False
    public_recipient_address: str = ""
    network: str = "solana-mainnet"
    sns_name: str = ""
    mamori_approved: bool = False
    kotoha_approved: bool = False
    leo_approved: bool = False
    public_hosting_approved: bool = False

    def __post_init__(self) -> None:
        for name in (
            "enabled",
            "mamori_approved",
            "kotoha_approved",
            "leo_approved",
            "public_hosting_approved",
        ):
            _require_bool(getattr(self, name), name)
        _require_str(self.public_recipient_address, "public_recipient_address")
        _require_str(self.network, "network")
        _require_str(self.sns_name, "sns_name")
        if self.network != _SOLANA_NETWORK:
            raise SchemaError(f"network must be {_SOLANA_NETWORK}")
        assert_no_secrets(self.public_recipient_address, "public_recipient_address")
        assert_no_secrets(self.sns_name, "sns_name")
        if self.public_recipient_address and not _BASE58_ADDRESS_RE.fullmatch(
            self.public_recipient_address
        ):
            raise SchemaError(
                "public_recipient_address must be empty or a base58 Solana public address"
            )
        approvals = (
            self.mamori_approved,
            self.kotoha_approved,
            self.leo_approved,
            self.public_hosting_approved,
        )
        if self.enabled and not (self.public_recipient_address and all(approvals)):
            raise SchemaError(
                "enabled requires a public_recipient_address and Mamori, Kotoha, LEO and "
                "public hosting approvals"
            )


@dataclass(frozen=True)
class TelemetryEvent(_SchemaBase):
    timestamp_utc: str
    drop_id: str
    event_type: str
    status: str
    details: dict[str, Any]

    def __post_init__(self) -> None:
        _require_str(self.timestamp_utc, "timestamp_utc", allow_empty=False)
        _require_str(self.drop_id, "drop_id", allow_empty=False)
        _require_str(self.event_type, "event_type", allow_empty=False)
        _require_str(self.status, "status", allow_empty=False)
        object.__setattr__(self, "details", _require_mapping(self.details, "details"))
        for name in ("drop_id", "event_type", "status"):
            assert_no_secrets(getattr(self, name), name)
        _scan_secrets(self.details, "details")
