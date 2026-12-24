"""Immutable domain types for the offline Kling paid API connector scaffold.

Data shape first: every request, response, receipt, attestation, and config is a
frozen dataclass with tuple collections, so instances are hashable and their
JSON form is deterministic (sorted keys, canonical separators).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

SCHEMA_VERSION = "1.0.0"

PAID_API_BASE_URL = "https://api-singapore.klingai.com"
ALLOWED_PAID_API_HOSTS: frozenset[str] = frozenset(
    {"api-singapore.klingai.com", "api-beijing.klingai.com"}
)

ACCESS_KEY_ENV = "KLING_ACCESS_KEY"
SECRET_KEY_ENV = "KLING_SECRET_KEY"
API_KEY_ENV = "KLING_API_KEY"

MAX_PROMPT_CHARS = 2500
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
EXTERNAL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class RequestValidationError(ValueError):
    """Raised when a request, attestation, or config violates its shape contract."""


class ServiceSurface(str, Enum):
    """Which Kling surface a job targets. Only PAID_API is accepted."""

    PAID_API = "paid_api"
    WEB_FREE = "web_free"
    WEB_MEMBERSHIP = "web_membership"
    UNOFFICIAL = "unofficial"


class MediaKind(str, Enum):
    TEXT_TO_VIDEO = "text_to_video"
    IMAGE_TO_VIDEO = "image_to_video"


class InputRights(str, Enum):
    """Rights basis for every input attached to a job."""

    OWNED_ORIGINAL = "owned_original"
    LICENSED_THIRD_PARTY = "licensed_third_party"
    NON_LORE_TEST_MATERIAL = "non_lore_test_material"
    UNOWNED_THIRD_PARTY = "unowned_third_party"
    UNKNOWN = "unknown"


class JobStatus(str, Enum):
    DRY_RUN = "dry_run"
    SUBMITTED = "submitted"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


RESOLUTIONS: tuple[str, ...] = ("720p", "1080p")
ASPECT_RATIOS: tuple[str, ...] = ("16:9", "9:16", "1:1")
DURATIONS_S: tuple[int, ...] = (5, 10)

CREATE_PATHS: Mapping[MediaKind, str] = MappingProxyType(
    {
        MediaKind.TEXT_TO_VIDEO: "/v1/videos/text2video",
        MediaKind.IMAGE_TO_VIDEO: "/v1/videos/image2video",
    }
)


def to_jsonable(value: Any) -> Any:
    """Convert frozen domain values into plain JSON-compatible data."""
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_jsonable(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(to_jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


# Private project/lore terms are stored ONLY as SHA-256 digests of their lowercase
# form (same hash-only set used elsewhere in animepipe), so no plain term lives here.
_PRIVATE_TERM_HASHES: frozenset[str] = frozenset({
    "d5e70eb9b007396d7c29bc1244a57b6c8c2fbe8959986d59cc3af33278c699fd",
    "720e8c5da0dafa670f09d4be23ec8484491a6a7763103079a4d2e98500dfef84",
    "292a7cdef3731a2f1b15ff81035ecd995eabe4d8e6a8d88eaa96bc4bb613249a",
    "9f94fe8ec99e848fe7349d72257f8226a771de3655aaff0e18e075bdc367d1b6",
    "837f63a468c9eebe9c439a7233d795f6b8f7b0f0f9afcda43900b45f8349503d",
    "d55b828a8770c69e1980fbeba9c74677fe96a6df5e8c51cb1a8eb1f494f634f3",
    "337fdd5f2e6755baba8f77889f6628823fa8ed7e78365ed7fd81b646fd5fd7c0",
    "cd48778622e132e80108f63cb552570306f292c9ddaccc43bc72b872adf37cf6",
    "bf5b1a77289a1fcacf2eb34c8c1ae7a0b6243b7c58437d175ff8ca1921e1021a",
    "57f62077f2be1597bc218171dfd22f1ae5cef287735b393a6615d670d8c8376a",
})
_PRIVATE_TERM_MAX_WINDOW = 32

_LOCAL_PATH_MARKERS: tuple[str, ...] = ("/" + "workspace/", "/" + "home/" + "box/")
_WINDOWS_DRIVE_RE = re.compile(r"(?<![a-z0-9])[a-z]:[\\\\/]")
_BASE58_SECRET_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{87,88}")
_PEM_RE = re.compile(r"-----\s*BEGIN[A-Z0-9 ]*PRIVATE KEY", re.IGNORECASE)
_SK_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}")


def _strip_format_chars(text: str) -> str:
    """Drop invisible Unicode format (Cf) characters so they cannot hide markers."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def contains_private_term(text: str) -> bool:
    """Hash-only private-term check over NFKC-casefolded text and its alphanumeric fold."""
    folded = unicodedata.normalize("NFKC", _strip_format_chars(text)).casefold()
    for low in (folded, "".join(ch for ch in folded if ch.isalnum())):
        n = len(low)
        for i in range(n):
            for j in range(i + 3, min(n, i + _PRIVATE_TERM_MAX_WINDOW) + 1):
                if hashlib.sha256(low[i:j].encode("utf-8")).hexdigest() in _PRIVATE_TERM_HASHES:
                    return True
    return False


def contains_local_path(text: str) -> bool:
    """Detect host paths and Windows drive paths after Cf stripping and NFKC folding."""
    visible = _strip_format_chars(text)
    lowered = unicodedata.normalize("NFKC", visible).casefold()
    slashed = lowered.replace("\\", "/").replace("\u2215", "/").replace("\u2044", "/")
    collapsed = "/".join(part for part in slashed.split("/") if part not in ("", ".", ".."))
    compact = collapsed.replace("/", "")
    for marker in _LOCAL_PATH_MARKERS:
        bare = marker.strip("/")
        if bare in collapsed or bare.replace("/", "") in compact:
            return True
    return bool(_WINDOWS_DRIVE_RE.search(lowered))


def contains_secret_material(text: str) -> bool:
    """Detect secret-shaped strings: sk- tokens, PEM private key blocks, base58 keys."""
    folded = unicodedata.normalize("NFKC", _strip_format_chars(text))
    return bool(
        _BASE58_SECRET_RE.search(folded) or _PEM_RE.search(folded) or _SK_TOKEN_RE.search(folded)
    )


def reject_unsafe_text(name: str, value: str, *, allow_backslash: bool = False) -> None:
    """Reject control/format characters, local paths, and private terms (and backslashes by default)."""
    if not allow_backslash and "\\" in value:
        raise RequestValidationError(f"{name} must not contain backslashes")
    for ch in value:
        if unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            raise RequestValidationError(f"{name} contains a control or format character")
    if contains_local_path(value):
        raise RequestValidationError(f"{name} must not contain local host or drive paths")
    if contains_private_term(value):
        raise RequestValidationError(f"{name} must not contain private project terms")


def reject_secret_text(name: str, value: str) -> None:
    if contains_secret_material(value):
        raise RequestValidationError(f"{name} must not contain secret-shaped strings")


def validate_https_url(name: str, value: object, *, allow_query: bool = False) -> str:
    """Strict https-only URL check; every failure is a RequestValidationError."""
    if not isinstance(value, str) or not value:
        raise RequestValidationError(f"{name} must be a non-empty string")
    reject_unsafe_text(name, value)
    if not value.startswith("https://"):
        raise RequestValidationError(f"{name} must start with https://")
    if any(ch.isspace() for ch in value):
        raise RequestValidationError(f"{name} must not contain whitespace")
    try:
        parts = urlsplit(value)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise RequestValidationError(f"{name} is not a valid URL: {exc}") from exc
    if not host:
        raise RequestValidationError(f"{name} must include a host")
    if parts.netloc.endswith(":"):
        raise RequestValidationError(f"{name} has an empty port")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise RequestValidationError(f"{name} must not contain credentials")
    if port is not None and not 1 <= port <= 65535:
        raise RequestValidationError(f"{name} has an invalid port")
    if (parts.query and not allow_query) or parts.fragment:
        raise RequestValidationError(f"{name} must not contain a query or fragment")
    return value


def ensure_finite_json(value: object, name: str = "value", _depth: int = 0, _seen: set[int] | None = None) -> None:
    """Reject NaN/Infinity, non-JSON types, excessive depth, and circular containers."""
    if _depth > 64:
        raise RequestValidationError(f"{name} exceeds the maximum nesting depth")
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise RequestValidationError(f"{name} must be finite")
        return
    if isinstance(value, Enum):
        return
    if isinstance(value, (Mapping, list, tuple)):
        seen = set() if _seen is None else _seen
        if id(value) in seen:
            raise RequestValidationError(f"{name} contains a circular reference")
        seen.add(id(value))
        try:
            if isinstance(value, Mapping):
                for k, v in value.items():
                    if not isinstance(k, str):
                        raise RequestValidationError(f"{name} keys must be strings")
                    ensure_finite_json(v, f"{name}.{k}", _depth + 1, seen)
            else:
                for i, v in enumerate(value):
                    ensure_finite_json(v, f"{name}[{i}]", _depth + 1, seen)
        finally:
            seen.discard(id(value))
        return
    raise RequestValidationError(f"{name} has unsupported type {type(value).__name__}")


def _as_tuple(name: str, value: object) -> tuple[object, ...]:
    if isinstance(value, tuple):
        return value
    if isinstance(value, list):
        return tuple(value)
    raise RequestValidationError(f"{name} must be a list or tuple")


def _require_bool(name: str, value: Any) -> None:
    if not isinstance(value, bool):
        raise RequestValidationError(f"{name} must be a bool, got {type(value).__name__}")


def _require_str(name: str, value: Any, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str):
        raise RequestValidationError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise RequestValidationError(f"{name} must be a non-empty string")


@dataclass(frozen=True)
class KlingPaidConfig:
    """Connector configuration. Offline and unpaid by default."""

    base_url: str = PAID_API_BASE_URL
    surface: ServiceSurface = ServiceSurface.PAID_API
    allow_live_calls: bool = False
    allow_paid: bool = False
    dry_run: bool = True
    auth_mode: str = "jwt_hs256"
    request_timeout_s: int = 30

    def __post_init__(self) -> None:
        validate_https_url("base_url", self.base_url)
        if not isinstance(self.surface, ServiceSurface):
            raise RequestValidationError("surface must be a ServiceSurface")
        for name in ("allow_live_calls", "allow_paid", "dry_run"):
            _require_bool(name, getattr(self, name))
        if self.auth_mode not in ("jwt_hs256", "api_key"):
            raise RequestValidationError("auth_mode must be 'jwt_hs256' or 'api_key'")
        if isinstance(self.request_timeout_s, bool) or not isinstance(self.request_timeout_s, int):
            raise RequestValidationError("request_timeout_s must be an int")
        if not 1 <= self.request_timeout_s <= 300:
            raise RequestValidationError("request_timeout_s must be between 1 and 300")

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass(frozen=True)
class KlingComplianceAttestation:
    """Caller-supplied rights and provenance declarations for one job.

    Every flag defaults to the safe (unapproved) value, so an omitted
    attestation can never pass a rights gate.
    """

    input_rights: InputRights = InputRights.UNKNOWN
    input_sha256: tuple[str, ...] = ()
    commercial_use_intended: bool = False
    paid_api_tier_confirmed: bool = False
    contains_confidential_story_material: bool = False
    confidential_review_stage1_approved: bool = False
    confidential_review_stage2_approved: bool = False
    owner_exact_item_approved: bool = False
    program_submission_intended: bool = False
    audio_track_attached: bool = False
    audio_rights_cleared_separately: bool = False
    depicts_real_person_likeness: bool = False
    likeness_consent_recorded: bool = False
    voice_clone_requested: bool = False
    ai_label_preserved: bool = True
    output_used_for_model_training: bool = False
    provenance_source: str = "animepipe.connectors.kling_paid"

    def __post_init__(self) -> None:
        if not isinstance(self.input_rights, InputRights):
            raise RequestValidationError("input_rights must be an InputRights value")
        object.__setattr__(self, "input_sha256", _as_tuple("input_sha256", self.input_sha256))
        for digest in self.input_sha256:
            if not isinstance(digest, str) or not SHA256_RE.match(digest):
                raise RequestValidationError("input_sha256 entries must be lowercase sha256 hex")
        for f in fields(self):
            if f.type == "bool":
                _require_bool(f.name, getattr(self, f.name))
        _require_str("provenance_source", self.provenance_source)
        reject_unsafe_text("provenance_source", self.provenance_source)
        reject_secret_text("provenance_source", self.provenance_source)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass(frozen=True)
class KlingJobRequest:
    """A paid-API generation request (legacy task-style API shape)."""

    job_id: str
    kind: MediaKind
    prompt: str
    model_name: str = "kling-v1"
    duration_s: int = 5
    aspect_ratio: str = "16:9"
    resolution: str = "720p"
    negative_prompt: str = ""
    image_sha256: str = ""
    external_task_id: str = ""
    attestation: KlingComplianceAttestation = field(default_factory=KlingComplianceAttestation)

    def __post_init__(self) -> None:
        _require_str("job_id", self.job_id)
        if not EXTERNAL_ID_RE.match(self.job_id):
            raise RequestValidationError("job_id must match [A-Za-z0-9_-]{1,64}")
        if not isinstance(self.kind, MediaKind):
            raise RequestValidationError("kind must be a MediaKind")
        _require_str("prompt", self.prompt)
        if len(self.prompt) > MAX_PROMPT_CHARS:
            raise RequestValidationError(f"prompt exceeds {MAX_PROMPT_CHARS} characters")
        _require_str("model_name", self.model_name)
        if type(self.duration_s) is not int or self.duration_s not in DURATIONS_S:
            raise RequestValidationError(f"duration_s must be one of {DURATIONS_S}")
        if self.aspect_ratio not in ASPECT_RATIOS:
            raise RequestValidationError(f"aspect_ratio must be one of {ASPECT_RATIOS}")
        if self.resolution not in RESOLUTIONS:
            raise RequestValidationError(f"resolution must be one of {RESOLUTIONS}")
        _require_str("negative_prompt", self.negative_prompt, allow_empty=True)
        _require_str("image_sha256", self.image_sha256, allow_empty=True)
        if self.kind is MediaKind.IMAGE_TO_VIDEO:
            if not SHA256_RE.match(self.image_sha256):
                raise RequestValidationError("image_to_video requires image_sha256 (sha256 hex)")
            if self.image_sha256 not in self.attestation.input_sha256:
                raise RequestValidationError("image_sha256 must be listed in attestation.input_sha256")
        elif self.image_sha256:
            raise RequestValidationError("image_sha256 is only valid for image_to_video")
        _require_str("external_task_id", self.external_task_id, allow_empty=True)
        if self.external_task_id and not EXTERNAL_ID_RE.match(self.external_task_id):
            raise RequestValidationError("external_task_id must match [A-Za-z0-9_-]{1,64}")
        if not isinstance(self.attestation, KlingComplianceAttestation):
            raise RequestValidationError("attestation must be a KlingComplianceAttestation")
        for name in ("job_id", "prompt", "model_name", "negative_prompt", "external_task_id"):
            reject_unsafe_text(name, getattr(self, name))
        for name in ("prompt", "negative_prompt", "model_name"):
            reject_secret_text(name, getattr(self, name))

    def api_payload(self) -> dict[str, Any]:
        """Wire payload for the paid API. Rights metadata stays local."""
        payload: dict[str, Any] = {
            "model_name": self.model_name,
            "prompt": self.prompt,
            "duration": str(self.duration_s),
            "aspect_ratio": self.aspect_ratio,
            "mode": "std" if self.resolution == "720p" else "pro",
        }
        if self.negative_prompt:
            payload["negative_prompt"] = self.negative_prompt
        if self.external_task_id:
            payload["external_task_id"] = self.external_task_id
        return payload

    def request_hash(self) -> str:
        return sha256_hex(canonical_json(self))

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass(frozen=True)
class KlingJobResponse:
    """Normalized task status returned by submit or poll."""

    task_id: str
    status: JobStatus
    request_id: str = ""
    external_task_id: str = ""
    output_urls: tuple[str, ...] = ()
    output_duration_s: str = ""
    message: str = ""

    def __post_init__(self) -> None:
        _require_str("task_id", self.task_id)
        if not isinstance(self.status, JobStatus):
            raise RequestValidationError("status must be a JobStatus")
        object.__setattr__(self, "output_urls", _as_tuple("output_urls", self.output_urls))
        for url in self.output_urls:
            validate_https_url("output_urls", url, allow_query=True)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass(frozen=True)
class KlingGenerationReceipt:
    """Deterministic audit receipt for one connector operation."""

    schema_version: str
    job_id: str
    request_hash: str
    surface: ServiceSurface
    status: JobStatus
    dry_run: bool
    network_called: bool
    cost_usd: float
    rights_gates: tuple[tuple[str, bool], ...]
    compliance_passed: bool
    input_rights: InputRights
    input_sha256: tuple[str, ...]
    provenance_source: str
    provider_log_retention_days: int
    task_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = to_jsonable(self)
        data["rights_gates"] = {code: ok for code, ok in self.rights_gates}
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2, ensure_ascii=True) + "\n"
