"""Key-ready, strictly offline client for the Kling paid API.

* Credentials are read only from environment variables (KLING_ACCESS_KEY and
  KLING_SECRET_KEY for legacy HS256 JWT auth, or KLING_API_KEY for bearer API
  key auth). They are never hardcoded, never logged, and redacted in reprs.
* Offline by default: validate_request and dry_run never touch the network.
  submit and poll raise LiveCallBlockedError before any dispatch unless
  allow_live_calls, allow_paid, and dry_run=False are all set AND a matching
  owner approval token is supplied. Even then, the default transport refuses
  to open sockets; a live transport must be injected explicitly.
* Tests use MockTransport, which performs no I/O.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, urlsplit

from animepipe.connectors.kling_paid.compliance import (
    PROVIDER_LOG_RETENTION_DAYS,
    ComplianceBlockedError,
    ComplianceVerdict,
    GateResult,
    RightsGate,
    require_compliance,
)
from animepipe.connectors.kling_paid.models import (
    ACCESS_KEY_ENV,
    API_KEY_ENV,
    CREATE_PATHS,
    SCHEMA_VERSION,
    SECRET_KEY_ENV,
    JobStatus,
    KlingGenerationReceipt,
    KlingJobRequest,
    KlingJobResponse,
    ALLOWED_PAID_API_HOSTS,
    KlingPaidConfig,
    MediaKind,
    RequestValidationError,
    ServiceSurface,
    canonical_json,
    ensure_finite_json,
    reject_unsafe_text,
    contains_local_path,
    contains_private_term,
    contains_secret_material,
    sha256_hex,
    validate_https_url,
)

JWT_TTL_S = 1800
JWT_NBF_SKEW_S = 5
REDACTED = "***REDACTED***"
UNSAFE_PROVIDER_TEXT = "[redacted: unsafe provider text]"
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

_STATUS_MAP: Mapping[str, JobStatus] = {
    "submitted": JobStatus.SUBMITTED,
    "processing": JobStatus.PROCESSING,
    "succeed": JobStatus.SUCCEEDED,
    "succeeded": JobStatus.SUCCEEDED,
    "failed": JobStatus.FAILED,
}


class LiveCallBlockedError(PermissionError):
    """Raised when a live network dispatch is attempted without every live gate open."""


class CredentialsMissingError(RuntimeError):
    """Raised when required credential environment variables are absent."""


class KlingApiError(RuntimeError):
    """Raised when the provider response is malformed or reports an error."""


def redact(text: str, secrets_to_hide: tuple[str, ...] = ()) -> str:
    """Replace every non-empty secret occurrence in text with a redaction marker."""
    out = text
    for value in secrets_to_hide:
        if value:
            out = out.replace(value, REDACTED)
    return out


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: Mapping[str, str] = field(repr=False)
    body: bytes | None = None

    def __repr__(self) -> str:
        return f"HttpRequest(method={self.method!r}, url={self.url!r}, headers={REDACTED})"


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes


class Transport(Protocol):
    def send(self, request: HttpRequest, timeout_s: int) -> HttpResponse: ...


class BlockedTransport:
    """Default transport: refuses every dispatch, so no socket is ever opened."""

    def send(self, request: HttpRequest, timeout_s: int) -> HttpResponse:
        raise LiveCallBlockedError("no live transport is configured; the scaffold is offline")


class MockTransport:
    """In-memory transport that replays queued responses and records requests."""

    def __init__(self, responses: list[HttpResponse] | tuple[HttpResponse, ...]) -> None:
        self._responses = list(responses)
        self.requests: list[HttpRequest] = []

    def send(self, request: HttpRequest, timeout_s: int) -> HttpResponse:
        self.requests.append(request)
        if not self._responses:
            raise KlingApiError("mock transport has no queued response")
        return self._responses.pop(0)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def encode_jwt_hs256(access_key: str, secret_key: str, now_s: int) -> str:
    """Build the legacy Kling API JWT (HS256; iss=access key, exp=now+1800, nbf=now-5)."""
    if not access_key or not secret_key:
        raise CredentialsMissingError("access key and secret key are required")
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"iss": access_key, "exp": now_s + JWT_TTL_S, "nbf": now_s - JWT_NBF_SKEW_S}
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    )
    signature = hmac.new(
        secret_key.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256
    ).digest()
    return signing_input + "." + _b64url(signature)


@dataclass(frozen=True)
class _Credentials:
    mode: str
    access_key: str = field(default="", repr=False)
    secret_key: str = field(default="", repr=False)
    api_key: str = field(default="", repr=False)

    def values(self) -> tuple[str, ...]:
        return tuple(v for v in (self.access_key, self.secret_key, self.api_key) if v)

    def __repr__(self) -> str:
        return f"_Credentials(mode={self.mode!r}, values={REDACTED})"


def _check_credential_chars(name: str, value: str) -> None:
    """Reject whitespace and control/format characters (e.g. CRLF header injection)."""
    if not isinstance(value, str):
        raise CredentialsMissingError(f"{name} has an invalid value")
    for ch in value:
        if ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            raise CredentialsMissingError(
                f"{name} must not contain whitespace or control characters"
            )


def _load_credentials(mode: str, environ: Mapping[str, str]) -> _Credentials:
    if mode == "api_key":
        api_key = environ.get(API_KEY_ENV, "")
        if not api_key:
            raise CredentialsMissingError(f"{API_KEY_ENV} is not set")
        _check_credential_chars(API_KEY_ENV, api_key)
        return _Credentials(mode=mode, api_key=api_key)
    access_key = environ.get(ACCESS_KEY_ENV, "")
    secret_key = environ.get(SECRET_KEY_ENV, "")
    missing = [n for n, v in ((ACCESS_KEY_ENV, access_key), (SECRET_KEY_ENV, secret_key)) if not v]
    if missing:
        raise CredentialsMissingError("missing credential env vars: " + ", ".join(missing))
    _check_credential_chars(ACCESS_KEY_ENV, access_key)
    _check_credential_chars(SECRET_KEY_ENV, secret_key)
    return _Credentials(mode=mode, access_key=access_key, secret_key=secret_key)


def credentials_present(mode: str, environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    try:
        _load_credentials(mode, env)
    except CredentialsMissingError:
        return False
    return True


def _decode_json(body: bytes) -> Any:
    def _no_constants(value: str) -> Any:
        raise KlingApiError(f"non-finite JSON constant {value}")

    def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                safe_key = safe_provider_text(key)
                if safe_key and safe_key != UNSAFE_PROVIDER_TEXT and len(safe_key) <= 64:
                    raise KlingApiError(f"duplicate JSON key {safe_key!r}")
                raise KlingApiError("duplicate JSON key in provider response")
            out[key] = value
        return out

    if not isinstance(body, (bytes, bytearray)):
        raise KlingApiError("provider response body must be bytes")
    try:
        data = json.loads(
            bytes(body).decode("utf-8"), parse_constant=_no_constants, object_pairs_hook=_pairs
        )
    except (UnicodeDecodeError, ValueError, RecursionError, MemoryError) as exc:
        # ValueError covers JSONDecodeError and oversized integer literals.
        raise KlingApiError("provider response is not valid JSON") from exc
    try:
        ensure_finite_json(data, "response")
    except RequestValidationError as exc:
        raise KlingApiError(str(exc)) from exc
    if not isinstance(data, dict):
        raise KlingApiError("provider response must be a JSON object")
    return data


def _status(value: Any) -> JobStatus:
    if not isinstance(value, str) or value not in _STATUS_MAP:
        shown = safe_provider_text(value)
        if shown and shown != UNSAFE_PROVIDER_TEXT and len(shown) <= 32 and shown.isascii():
            if all(ch.isalnum() or ch in "_-" for ch in shown):
                raise KlingApiError(f"unknown task status {shown!r}")
        raise KlingApiError("unknown task status in provider response")
    return _STATUS_MAP[value]


_DURATION_RE = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9})?")


def _output_duration(value: Any) -> str:
    """Accept only a finite, non-negative numeric duration; anything else is rejected."""
    if isinstance(value, bool):
        raise KlingApiError("provider output duration is not a finite number")
    if isinstance(value, int):
        if value < 0 or value > 10**9:
            raise KlingApiError("provider output duration is not a finite number")
        return str(value)
    if isinstance(value, float):
        if not (value == value and value not in (float("inf"), float("-inf"))) or value < 0:
            raise KlingApiError("provider output duration is not a finite number")
        if value > 10**9:
            raise KlingApiError("provider output duration is not a finite number")
        return repr(value)
    if isinstance(value, str) and _DURATION_RE.fullmatch(value):
        return value
    raise KlingApiError("provider output duration is not a finite number")


def safe_provider_text(value: Any) -> str:
    """Return provider free text only if it is safe to surface; otherwise a fixed marker.

    Unsafe means: not a string, control/format characters, local host or drive
    paths, private project terms, or secret-shaped strings. The replacement is
    deterministic and never echoes the unsafe value.
    """
    if not isinstance(value, str) or not value:
        return ""
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn") for ch in value):
        return UNSAFE_PROVIDER_TEXT
    if contains_local_path(value) or contains_private_term(value) or contains_secret_material(value):
        return UNSAFE_PROVIDER_TEXT
    return value


def parse_task_response(body: bytes) -> KlingJobResponse:
    """Normalize legacy (data object) and current (data array) task responses."""
    try:
        return _parse_task_response(body)
    except KlingApiError:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError, MemoryError, KeyError) as exc:
        raise KlingApiError("provider response could not be parsed") from exc


def _parse_task_response(body: bytes) -> KlingJobResponse:
    data = _decode_json(body)
    code = data.get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        raise KlingApiError("provider response lacks an integer code")
    if code != 0:
        raise KlingApiError(f"provider error code {code}")
    task = data.get("data")
    if isinstance(task, list):
        if len(task) != 1 or not isinstance(task[0], dict):
            raise KlingApiError("provider response data array must hold exactly one task")
        task = task[0]
    if not isinstance(task, dict):
        raise KlingApiError("provider response lacks task data")
    task_id = task.get("task_id", task.get("id"))
    if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
        raise KlingApiError("provider response lacks a valid task id")
    status = _status(task.get("task_status", task.get("status")))
    urls: list[str] = []
    result = task.get("task_result")
    if isinstance(result, dict) and isinstance(result.get("videos"), list):
        urls.extend(v.get("url") for v in result["videos"] if isinstance(v, dict))
    if isinstance(task.get("outputs"), list):
        urls.extend(o.get("url") for o in task["outputs"] if isinstance(o, dict))
    clean_urls: list[str] = []
    for url in urls:
        try:
            clean_urls.append(validate_https_url("output url", url, allow_query=True))
        except RequestValidationError as exc:
            raise KlingApiError(str(exc)) from exc
    duration = ""
    usage = task.get("usage")
    if isinstance(usage, dict) and "output_duration" in usage:
        duration = _output_duration(usage["output_duration"])
    elif "output_duration" in task:
        duration = _output_duration(task["output_duration"])
    request_id = safe_provider_text(data.get("request_id", ""))
    external = task.get("external_id", "")
    info = task.get("task_info")
    if not external and isinstance(info, dict):
        external = info.get("external_task_id", "")
    message = safe_provider_text(task.get("task_status_msg", task.get("message", "")))
    external_clean = safe_provider_text(external)
    return KlingJobResponse(
        task_id=task_id,
        status=status,
        request_id=request_id,
        external_task_id=external_clean,
        output_urls=tuple(clean_urls),
        output_duration_s=duration,
        message=message,
    )


@dataclass(frozen=True)
class DryRunPlan:
    """What a submit would send, with auth shown only as present/absent."""

    method: str
    url: str
    payload: Mapping[str, Any]
    request_hash: str
    credentials_present: bool
    auth_mode: str
    verdict: ComplianceVerdict

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "url": self.url,
            "payload": dict(self.payload),
            "request_hash": self.request_hash,
            "credentials_present": self.credentials_present,
            "auth_mode": self.auth_mode,
            "compliance": self.verdict.to_dict(),
            "network_called": False,
            "cost_usd": 0.0,
        }


class KlingPaidClient:
    """Offline-first client. Live dispatch needs every gate plus an injected transport."""

    def __init__(
        self,
        config: KlingPaidConfig | None = None,
        *,
        transport: Transport | None = None,
        environ: Mapping[str, str] | None = None,
        owner_approval_token: str | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = KlingPaidConfig() if config is None else config
        if not isinstance(self.config, KlingPaidConfig):
            raise RequestValidationError("config must be a KlingPaidConfig")
        self._transport: Transport = BlockedTransport() if transport is None else transport
        self._environ = environ
        self._owner_token = owner_approval_token
        self._clock = clock

    def __repr__(self) -> str:
        return (
            f"KlingPaidClient(allow_live_calls={self.config.allow_live_calls!r}, "
            f"allow_paid={self.config.allow_paid!r}, dry_run={self.config.dry_run!r}, "
            f"auth_mode={self.config.auth_mode!r}, credentials={REDACTED})"
        )

    def _env(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    def _url(self, path: str) -> str:
        base = self.config.base_url.rstrip("/")
        url = base + path
        validate_https_url("url", url)
        host = urlsplit(url).hostname
        if host != urlsplit(self.config.base_url).hostname:
            raise RequestValidationError("request URL escaped the configured host")
        return url

    def validate_request(self, request: KlingJobRequest) -> ComplianceVerdict:
        if not isinstance(request, KlingJobRequest):
            raise RequestValidationError("request must be a KlingJobRequest")
        return require_compliance(self.config, request)

    def dry_run(self, request: KlingJobRequest) -> DryRunPlan:
        verdict = self.validate_request(request)
        return DryRunPlan(
            method="POST",
            url=self._url(CREATE_PATHS[request.kind]),
            payload=request.api_payload(),
            request_hash=request.request_hash(),
            credentials_present=credentials_present(self.config.auth_mode, self._env()),
            auth_mode=self.config.auth_mode,
            verdict=verdict,
        )

    def receipt(
        self,
        request: KlingJobRequest,
        verdict: ComplianceVerdict,
        *,
        status: JobStatus,
        network_called: bool,
        task_id: str = "",
    ) -> KlingGenerationReceipt:
        return KlingGenerationReceipt(
            schema_version=SCHEMA_VERSION,
            job_id=request.job_id,
            request_hash=request.request_hash(),
            surface=self.config.surface,
            status=status,
            dry_run=not network_called,
            network_called=network_called,
            cost_usd=0.0,
            rights_gates=verdict.gate_table(),
            compliance_passed=verdict.passed,
            input_rights=request.attestation.input_rights,
            input_sha256=request.attestation.input_sha256,
            provenance_source=request.attestation.provenance_source,
            provider_log_retention_days=PROVIDER_LOG_RETENTION_DAYS,
            task_id=task_id,
        )

    def dry_run_receipt(self, request: KlingJobRequest) -> KlingGenerationReceipt:
        verdict = self.validate_request(request)
        return self.receipt(request, verdict, status=JobStatus.DRY_RUN, network_called=False)

    def _require_paid_dispatch_target(self) -> None:
        """G2 pre-dispatch check shared by submit and poll.

        The configured target must be the paid API surface on an allowlisted
        https paid API host. Runs before any credential is read, any JWT or
        Authorization header is built, and any transport call is made.
        """
        cfg = self.config
        reasons: list[str] = []
        if cfg.surface is not ServiceSurface.PAID_API:
            reasons.append("only the paid API surface is accepted")
        try:
            validate_https_url("base_url", cfg.base_url)
            parts = urlsplit(cfg.base_url)
        except (RequestValidationError, ValueError):
            reasons.append("base_url must be an https paid API host")
        else:
            if parts.scheme != "https" or parts.hostname not in ALLOWED_PAID_API_HOSTS:
                reasons.append("base_url must be an https paid API host")
            if parts.username or parts.password or parts.query or parts.fragment:
                reasons.append("base_url must not carry credentials, query, or fragment")
        if reasons:
            blocked = tuple(dict.fromkeys(reasons))
            verdict = ComplianceVerdict(
                results=(
                    GateResult(RightsGate.G2, False, blocked),
                )
            )
            raise ComplianceBlockedError(verdict)

    def auth_headers(self) -> dict[str, str]:
        """Build auth headers from env credentials. Callers must never log the result."""
        creds = _load_credentials(self.config.auth_mode, self._env())
        if creds.mode == "api_key":
            token = creds.api_key
        else:
            try:
                now = self._clock()
                if isinstance(now, bool) or not isinstance(now, (int, float)):
                    raise ValueError("clock")
                now_s = int(now)
            except (TypeError, ValueError, OverflowError) as exc:
                raise KlingApiError("clock did not return a finite timestamp") from exc
            token = encode_jwt_hs256(creds.access_key, creds.secret_key, now_s)
        return {"Authorization": "Bearer " + token, "Content-Type": "application/json"}

    def _require_live_gate(self, owner_approval_token: str | None) -> None:
        cfg = self.config
        reasons: list[str] = []
        if cfg.allow_live_calls is not True:
            reasons.append("allow_live_calls is False")
        if cfg.allow_paid is not True:
            reasons.append("allow_paid is False")
        if cfg.dry_run is not False:
            reasons.append("dry_run is True")
        expected = self._owner_token
        if not isinstance(expected, str) or not expected:
            reasons.append("no owner approval token is configured")
        elif not isinstance(owner_approval_token, str) or not secrets.compare_digest(
            owner_approval_token.encode("utf-8"), expected.encode("utf-8")
        ):
            reasons.append("owner approval token is missing or does not match")
        if isinstance(self._transport, BlockedTransport):
            reasons.append("no live transport is configured")
        if reasons:
            raise LiveCallBlockedError("live call blocked: " + "; ".join(reasons))

    def _send(self, request: HttpRequest) -> HttpResponse:
        response: HttpResponse | None = None
        failure: str | None = None
        try:
            response = self._transport.send(request, self.config.request_timeout_s)
        except LiveCallBlockedError:
            raise
        except Exception as exc:
            # Transport exception text may embed JWTs, Authorization headers, or
            # host paths, so it is dropped entirely. The replacement is raised
            # outside the except block so no implicit context chain survives.
            failure = type(exc).__name__
        if failure is not None:
            raise KlingApiError("transport failed")
        if not isinstance(response, HttpResponse):
            raise KlingApiError("transport returned an invalid response")
        if not 200 <= response.status < 300:
            raise KlingApiError(f"provider HTTP status {response.status}")
        return response

    def submit(
        self, request: KlingJobRequest, *, owner_approval_token: str | None = None
    ) -> tuple[KlingJobResponse, KlingGenerationReceipt]:
        self._require_live_gate(owner_approval_token)
        self._require_paid_dispatch_target()
        verdict = self.validate_request(request)
        headers = self.auth_headers()
        http = HttpRequest(
            method="POST",
            url=self._url(CREATE_PATHS[request.kind]),
            headers=headers,
            body=canonical_json(request.api_payload()).encode("utf-8"),
        )
        response = parse_task_response(self._send(http).body)
        receipt = self.receipt(
            request, verdict, status=response.status, network_called=True, task_id=response.task_id
        )
        return response, receipt

    def poll(
        self,
        kind: MediaKind,
        task_id: str,
        *,
        owner_approval_token: str | None = None,
    ) -> KlingJobResponse:
        self._require_live_gate(owner_approval_token)
        self._require_paid_dispatch_target()
        if not isinstance(kind, MediaKind):
            raise RequestValidationError("kind must be a MediaKind")
        if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
            raise RequestValidationError("task_id must match [A-Za-z0-9_-]{1,128}")
        reject_unsafe_text("task_id", task_id)
        url = self._url(CREATE_PATHS[kind] + "/" + quote(task_id, safe=""))
        http = HttpRequest(
            method="GET",
            url=url,
            headers=self.auth_headers(),
        )
        return parse_task_response(self._send(http).body)


def request_fingerprint(request: KlingJobRequest) -> str:
    return sha256_hex(canonical_json(request.api_payload()))
