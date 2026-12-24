"""Tests for the offline, key-ready Kling paid API connector scaffold."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
import socket
import sys
from pathlib import Path

import pytest

from animepipe.connectors.kling_paid import client as kc
from animepipe.connectors.kling_paid import compliance as kp
from animepipe.connectors.kling_paid import models as km
from animepipe.connectors.kling_paid.client import (
    CredentialsMissingError,
    HttpRequest,
    HttpResponse,
    KlingApiError,
    KlingPaidClient,
    LiveCallBlockedError,
    MockTransport,
    encode_jwt_hs256,
    parse_task_response,
    redact,
)
from animepipe.connectors.kling_paid.compliance import (
    ComplianceBlockedError,
    RightsGate,
    evaluate_compliance,
)
from animepipe.connectors.kling_paid.models import (
    InputRights,
    JobStatus,
    KlingComplianceAttestation,
    KlingJobRequest,
    KlingPaidConfig,
    MediaKind,
    RequestValidationError,
    ServiceSurface,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_term_hashes import contains_private_term

PACKAGE_DIR = Path(km.__file__).resolve().parent
APPROVAL = "owner-" + "approval-" + "for-tests"


def fake_key(label: str) -> str:
    return "fake-test-" + label + "-" + hashlib.sha256(label.encode()).hexdigest()[:12]


FAKE_ENV = {
    "KLING_ACCESS_KEY": fake_key("access"),
    "KLING_SECRET_KEY": fake_key("secret"),
}


def ok_attestation(**overrides: object) -> KlingComplianceAttestation:
    params: dict[str, object] = {
        "input_rights": InputRights.NON_LORE_TEST_MATERIAL,
        "paid_api_tier_confirmed": True,
    }
    params.update(overrides)
    return KlingComplianceAttestation(**params)


def text_request(**overrides: object) -> KlingJobRequest:
    params: dict[str, object] = {
        "job_id": "job-001",
        "kind": MediaKind.TEXT_TO_VIDEO,
        "prompt": "A paper boat drifts across a rain puddle, soft daylight.",
        "attestation": ok_attestation(),
    }
    params.update(overrides)
    return KlingJobRequest(**params)


def image_request(**overrides: object) -> KlingJobRequest:
    digest = hashlib.sha256(b"synthetic test frame").hexdigest()
    params: dict[str, object] = {
        "job_id": "job-img-001",
        "kind": MediaKind.IMAGE_TO_VIDEO,
        "prompt": "Slow push-in on a paper boat.",
        "image_sha256": digest,
        "attestation": ok_attestation(input_sha256=(digest,)),
    }
    params.update(overrides)
    return KlingJobRequest(**params)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)


def legacy_body(task_id: str, status: str, **extra: object) -> bytes:
    data: dict[str, object] = {"task_id": task_id, "task_status": status}
    data.update(extra)
    return json.dumps({"code": 0, "message": "SUCCEED", "request_id": "req-1", "data": data}).encode()


# --- data shapes and validation -------------------------------------------------


def test_request_is_immutable_and_hashable() -> None:
    req = text_request()
    with pytest.raises(dataclasses.FrozenInstanceError):
        req.prompt = "changed"
    assert hash(req) == hash(text_request())
    assert req.request_hash() == text_request().request_hash()


def test_api_payload_excludes_rights_metadata() -> None:
    payload = image_request().api_payload()
    assert payload == {
        "model_name": "kling-v1",
        "prompt": "Slow push-in on a paper boat.",
        "duration": "5",
        "aspect_ratio": "16:9",
        "mode": "std",
    }
    assert "attestation" not in payload and "input_rights" not in payload


@pytest.mark.parametrize(
    "overrides",
    [
        {"job_id": ""},
        {"job_id": "bad id"},
        {"prompt": "   "},
        {"prompt": "x" * 2501},
        {"duration_s": 7},
        {"duration_s": True},
        {"aspect_ratio": "2:1"},
        {"resolution": "4k"},
        {"kind": "text_to_video"},
        {"prompt": "line" + chr(92) + "nbreak"},
        {"prompt": "bidi" + chr(92) + "u202e"},
        {"external_task_id": "bad/id"},
        {"image_sha256": "a" * 64},
    ],
)
def test_invalid_requests_rejected(overrides: dict[str, object]) -> None:
    prompt = overrides.get("prompt")
    if isinstance(prompt, str) and chr(92) in prompt:
        overrides = {"prompt": prompt.encode().decode("unicode_escape")}
    with pytest.raises(RequestValidationError):
        text_request(**overrides)


def test_image_to_video_requires_provenance_hash() -> None:
    with pytest.raises(RequestValidationError):
        image_request(image_sha256="")
    with pytest.raises(RequestValidationError):
        image_request(attestation=ok_attestation())


@pytest.mark.parametrize("bad", [1, 0, "true", "false", None, 1.0])
@pytest.mark.parametrize(
    "flag",
    [
        "commercial_use_intended",
        "paid_api_tier_confirmed",
        "contains_confidential_story_material",
        "confidential_review_stage1_approved",
        "confidential_review_stage2_approved",
        "owner_exact_item_approved",
        "program_submission_intended",
        "audio_track_attached",
        "depicts_real_person_likeness",
        "voice_clone_requested",
        "ai_label_preserved",
    ],
)
def test_attestation_flags_require_strict_bool(flag: str, bad: object) -> None:
    with pytest.raises(RequestValidationError):
        ok_attestation(**{flag: bad})


@pytest.mark.parametrize("bad", [1, "true", None])
@pytest.mark.parametrize("flag", ["allow_live_calls", "allow_paid", "dry_run"])
def test_config_flags_require_strict_bool(flag: str, bad: object) -> None:
    with pytest.raises(RequestValidationError):
        KlingPaidConfig(**{flag: bad})


def test_default_config_is_offline_and_unpaid() -> None:
    cfg = KlingPaidConfig()
    assert cfg.allow_live_calls is False
    assert cfg.allow_paid is False
    assert cfg.dry_run is True
    assert cfg.surface is ServiceSurface.PAID_API


@pytest.mark.parametrize(
    "url",
    [
        "http://api-singapore.klingai.com",
        "https://user:pw@api-singapore.klingai.com",
        "https://api-singapore.klingai.com" + chr(92) + "x",
        "https://api-singapore.klingai.com:99999",
        "https://api-singapore.klingai.com:abc",
        "https://api-singapore.klingai.com?x=1",
        "https://api-singapore.klingai.com#f",
        "https://",
        "https://api singapore.klingai.com",
        "",
        42,
    ],
)
def test_base_url_strict_https_validation(url: object) -> None:
    with pytest.raises(RequestValidationError):
        KlingPaidConfig(base_url=url)


def test_base_url_rejects_unicode_format_chars() -> None:
    with pytest.raises(RequestValidationError):
        KlingPaidConfig(base_url="https://api-singapore.klingai.com" + chr(0x200B))


def test_input_sha256_list_is_normalized_and_validated() -> None:
    att = ok_attestation(input_sha256=[hashlib.sha256(b"a").hexdigest()])
    assert isinstance(att.input_sha256, tuple)
    with pytest.raises(RequestValidationError):
        ok_attestation(input_sha256=("not-a-hash",))


def test_non_finite_and_circular_json_rejected() -> None:
    with pytest.raises(RequestValidationError):
        km.ensure_finite_json({"x": float("nan")})
    with pytest.raises(RequestValidationError):
        km.ensure_finite_json([float("inf")])
    loop: list[object] = []
    loop.append(loop)
    with pytest.raises(RequestValidationError):
        km.ensure_finite_json(loop)
    cyclic: dict[str, object] = {}
    cyclic["self"] = cyclic
    with pytest.raises(RequestValidationError):
        km.ensure_finite_json(cyclic)


# --- compliance gates -------------------------------------------------------------


def gates(config: KlingPaidConfig, request: KlingJobRequest) -> dict[str, bool]:
    return dict(evaluate_compliance(config, request).gate_table())


def test_compliant_request_passes_every_gate() -> None:
    result = gates(KlingPaidConfig(), text_request())
    assert result == {"G2": True, "G2-P": True, "G2-in": True, "N1": True, "S7": True, "AVL": True}
    assert gates(KlingPaidConfig(), image_request())["S7"] is True


def test_g2_rejects_free_web_tier_and_unofficial_surfaces() -> None:
    assert gates(KlingPaidConfig(surface=ServiceSurface.WEB_FREE), text_request())["G2"] is False
    assert gates(KlingPaidConfig(surface=ServiceSurface.UNOFFICIAL), text_request())["G2"] is False


def test_g2_rejects_non_paid_api_hosts() -> None:
    for host in ("https://kling.ai", "https://app.klingai.com", "https://example.com"):
        assert gates(KlingPaidConfig(base_url=host), text_request())["G2"] is False


def test_g2_p_rejects_web_membership_surface() -> None:
    result = gates(KlingPaidConfig(surface=ServiceSurface.WEB_MEMBERSHIP), text_request())
    assert result["G2-P"] is False


def test_g2_in_confidential_material_needs_two_reviews_and_owner() -> None:
    confidential = {"contains_confidential_story_material": True}
    assert gates(KlingPaidConfig(), text_request(attestation=ok_attestation(**confidential)))["G2-in"] is False
    partial = dict(confidential, confidential_review_stage1_approved=True, confidential_review_stage2_approved=True)
    assert gates(KlingPaidConfig(), text_request(attestation=ok_attestation(**partial)))["G2-in"] is False
    full = dict(partial, owner_exact_item_approved=True)
    assert gates(KlingPaidConfig(), text_request(attestation=ok_attestation(**full)))["G2-in"] is True


def test_n1_blocks_program_submission_intent() -> None:
    att = ok_attestation(program_submission_intended=True)
    assert gates(KlingPaidConfig(), text_request(attestation=att))["N1"] is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"paid_api_tier_confirmed": False},
        {"input_rights": InputRights.UNKNOWN},
        {"input_rights": InputRights.UNOWNED_THIRD_PARTY},
        {"ai_label_preserved": False},
        {"output_used_for_model_training": True},
    ],
)
def test_s7_failures(overrides: dict[str, object]) -> None:
    att = ok_attestation(**overrides)
    assert gates(KlingPaidConfig(), text_request(attestation=att))["S7"] is False


def test_s7_accepts_owned_and_licensed_inputs() -> None:
    for rights in (InputRights.OWNED_ORIGINAL, InputRights.LICENSED_THIRD_PARTY):
        att = ok_attestation(input_rights=rights)
        assert gates(KlingPaidConfig(), text_request(attestation=att))["S7"] is True


def test_default_attestation_fails_closed() -> None:
    req = KlingJobRequest(job_id="j", kind=MediaKind.TEXT_TO_VIDEO, prompt="a paper boat")
    assert evaluate_compliance(KlingPaidConfig(), req).passed is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"audio_track_attached": True},
        {"voice_clone_requested": True},
        {"depicts_real_person_likeness": True},
    ],
)
def test_audio_voice_likeness_separation(overrides: dict[str, object]) -> None:
    att = ok_attestation(**overrides)
    assert gates(KlingPaidConfig(), text_request(attestation=att))["AVL"] is False


def test_audio_and_likeness_pass_with_separate_clearance() -> None:
    att = ok_attestation(
        audio_track_attached=True,
        audio_rights_cleared_separately=True,
        depicts_real_person_likeness=True,
        likeness_consent_recorded=True,
    )
    assert gates(KlingPaidConfig(), text_request(attestation=att))["AVL"] is True


def test_validate_request_raises_with_gate_reasons() -> None:
    client = KlingPaidClient(KlingPaidConfig(surface=ServiceSurface.WEB_FREE), environ=FAKE_ENV)
    with pytest.raises(ComplianceBlockedError) as info:
        client.validate_request(text_request())
    assert "G2" in str(info.value)


def test_gate_enum_codes() -> None:
    assert [g.value for g in RightsGate][:5] == ["G2", "G2-P", "G2-in", "N1", "S7"]


# --- offline guard ----------------------------------------------------------------


def test_submit_blocked_by_default_without_touching_transport() -> None:
    mock = MockTransport([HttpResponse(200, legacy_body("t1", "submitted"))])
    client = KlingPaidClient(transport=mock, environ=FAKE_ENV)
    with pytest.raises(LiveCallBlockedError):
        client.submit(text_request(), owner_approval_token=APPROVAL)
    assert mock.requests == []


def test_poll_blocked_by_default() -> None:
    mock = MockTransport([])
    with pytest.raises(LiveCallBlockedError):
        KlingPaidClient(transport=mock, environ=FAKE_ENV).poll(MediaKind.TEXT_TO_VIDEO, "t1")
    assert mock.requests == []


@pytest.mark.parametrize(
    "config",
    [
        KlingPaidConfig(allow_live_calls=True, allow_paid=True, dry_run=True),
        KlingPaidConfig(allow_live_calls=True, allow_paid=False, dry_run=False),
        KlingPaidConfig(allow_live_calls=False, allow_paid=True, dry_run=False),
    ],
)
def test_partial_live_gate_still_blocked(config: KlingPaidConfig) -> None:
    mock = MockTransport([HttpResponse(200, legacy_body("t1", "submitted"))])
    client = KlingPaidClient(config, transport=mock, environ=FAKE_ENV, owner_approval_token=APPROVAL)
    with pytest.raises(LiveCallBlockedError):
        client.submit(text_request(), owner_approval_token=APPROVAL)
    assert mock.requests == []


def test_live_gate_requires_matching_owner_token_and_transport() -> None:
    live = KlingPaidConfig(allow_live_calls=True, allow_paid=True, dry_run=False)
    mock = MockTransport([HttpResponse(200, legacy_body("t1", "submitted"))])
    for token, configured in ((None, APPROVAL), ("wrong", APPROVAL), (APPROVAL, None)):
        client = KlingPaidClient(live, transport=mock, environ=FAKE_ENV, owner_approval_token=configured)
        with pytest.raises(LiveCallBlockedError):
            client.submit(text_request(), owner_approval_token=token)
    with pytest.raises(LiveCallBlockedError):
        KlingPaidClient(live, environ=FAKE_ENV, owner_approval_token=APPROVAL).submit(
            text_request(), owner_approval_token=APPROVAL
        )
    assert mock.requests == []


def test_dry_run_and_receipt_are_offline_and_deterministic() -> None:
    client = KlingPaidClient(environ={})
    plan = client.dry_run(text_request())
    assert plan.url == "https://api-singapore.klingai.com/v1/videos/text2video"
    assert plan.credentials_present is False
    receipt = client.dry_run_receipt(text_request())
    assert receipt.dry_run is True and receipt.network_called is False
    assert receipt.cost_usd == 0.0 and receipt.status is JobStatus.DRY_RUN
    assert receipt.to_json() == client.dry_run_receipt(text_request()).to_json()
    assert json.loads(receipt.to_json())["rights_gates"]["S7"] is True


# --- auth ---------------------------------------------------------------------------


def _decode(segment: str) -> dict[str, object]:
    return json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))


def test_jwt_hs256_matches_kling_legacy_spec() -> None:
    token = encode_jwt_hs256(FAKE_ENV["KLING_ACCESS_KEY"], FAKE_ENV["KLING_SECRET_KEY"], 1_000_000)
    head, body, sig = token.split(".")
    assert _decode(head) == {"alg": "HS256", "typ": "JWT"}
    assert _decode(body) == {
        "iss": FAKE_ENV["KLING_ACCESS_KEY"],
        "exp": 1_000_000 + 1800,
        "nbf": 1_000_000 - 5,
    }
    expected = hmac.new(
        FAKE_ENV["KLING_SECRET_KEY"].encode(), f"{head}.{body}".encode(), hashlib.sha256
    ).digest()
    assert sig == base64.urlsafe_b64encode(expected).rstrip(b"=").decode()


def test_auth_headers_from_env_and_api_key_mode() -> None:
    client = KlingPaidClient(environ=FAKE_ENV, clock=lambda: 1_000_000.0)
    headers = client.auth_headers()
    assert headers["Authorization"].startswith("Bearer ")
    assert headers["Content-Type"] == "application/json"
    api_env = {"KLING_API_KEY": fake_key("api")}
    api_client = KlingPaidClient(KlingPaidConfig(auth_mode="api_key"), environ=api_env)
    assert api_client.auth_headers()["Authorization"] == "Bearer " + api_env["KLING_API_KEY"]


def test_missing_credentials_raise_without_leaking() -> None:
    with pytest.raises(CredentialsMissingError) as info:
        KlingPaidClient(environ={"KLING_ACCESS_KEY": FAKE_ENV["KLING_ACCESS_KEY"]}).auth_headers()
    assert "KLING_SECRET_KEY" in str(info.value)
    assert FAKE_ENV["KLING_ACCESS_KEY"] not in str(info.value)
    with pytest.raises(CredentialsMissingError):
        encode_jwt_hs256("", "x", 0)


def test_secrets_redacted_in_repr_and_logs() -> None:
    client = KlingPaidClient(environ=FAKE_ENV)
    request = HttpRequest("GET", "https://api-singapore.klingai.com/x", client.auth_headers())
    shown = repr(client) + repr(request) + json.dumps(client.dry_run(text_request()).to_dict())
    for secret in FAKE_ENV.values():
        assert secret not in shown
    text = "token=" + FAKE_ENV["KLING_SECRET_KEY"]
    assert FAKE_ENV["KLING_SECRET_KEY"] not in redact(text, tuple(FAKE_ENV.values()))


# --- mocked end-to-end --------------------------------------------------------------


def test_mocked_submit_and_poll_flow() -> None:
    live = KlingPaidConfig(allow_live_calls=True, allow_paid=True, dry_run=False)
    done = legacy_body(
        "task-1",
        "succeed",
        task_result={"videos": [{"url": "https://cdn.example.com/out.mp4?sig=abc"}]},
    )
    mock = MockTransport(
        [
            HttpResponse(200, legacy_body("task-1", "submitted")),
            HttpResponse(200, legacy_body("task-1", "processing")),
            HttpResponse(200, done),
        ]
    )
    client = KlingPaidClient(
        live, transport=mock, environ=FAKE_ENV, owner_approval_token=APPROVAL, clock=lambda: 5.0
    )
    response, receipt = client.submit(text_request(), owner_approval_token=APPROVAL)
    assert response.task_id == "task-1" and response.status is JobStatus.SUBMITTED
    assert receipt.network_called is True and receipt.task_id == "task-1"
    sent = mock.requests[0]
    assert sent.method == "POST"
    assert sent.url == "https://api-singapore.klingai.com/v1/videos/text2video"
    assert json.loads(sent.body or b"{}")["prompt"].startswith("A paper boat")
    statuses = []
    for _ in range(2):
        polled = client.poll(MediaKind.TEXT_TO_VIDEO, response.task_id, owner_approval_token=APPROVAL)
        statuses.append(polled.status)
    assert statuses == [JobStatus.PROCESSING, JobStatus.SUCCEEDED]
    assert polled.output_urls == ("https://cdn.example.com/out.mp4?sig=abc",)
    assert mock.requests[1].url.endswith("/v1/videos/text2video/task-1")


def test_mocked_submit_still_enforces_compliance() -> None:
    live = KlingPaidConfig(allow_live_calls=True, allow_paid=True, dry_run=False)
    mock = MockTransport([HttpResponse(200, legacy_body("task-1", "submitted"))])
    client = KlingPaidClient(live, transport=mock, environ=FAKE_ENV, owner_approval_token=APPROVAL)
    bad = text_request(attestation=ok_attestation(input_rights=InputRights.UNOWNED_THIRD_PARTY))
    with pytest.raises(ComplianceBlockedError):
        client.submit(bad, owner_approval_token=APPROVAL)
    assert mock.requests == []


def test_current_api_array_response_shape() -> None:
    body = json.dumps(
        {
            "code": 0,
            "request_id": "r",
            "data": [
                {
                    "id": "abc",
                    "status": "succeeded",
                    "outputs": [{"url": "https://cdn.example.com/a.mp4"}],
                    "usage": {"output_duration": "5"},
                }
            ],
        }
    ).encode()
    parsed = parse_task_response(body)
    assert parsed.status is JobStatus.SUCCEEDED and parsed.output_duration_s == "5"


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"code": 1201, "message": "bad"}',
        b'{"code": 0, "data": {"task_status": "submitted"}}',
        b'{"code": 0, "data": {"task_id": "t", "task_status": "weird"}}',
        b'{"code": 0, "code": 0, "data": {}}',
        b'{"code": NaN, "data": {}}',
        b'{"code": 0, "data": {"task_id": "t", "task_status": "succeed", "task_result": {"videos": [{"url": "http://x/y.mp4"}]}}}',
        b'{"code": 0, "data": []}',
    ],
)
def test_malformed_provider_responses_rejected(body: bytes) -> None:
    with pytest.raises(KlingApiError):
        parse_task_response(body)


def test_http_error_status_raises() -> None:
    live = KlingPaidConfig(allow_live_calls=True, allow_paid=True, dry_run=False)
    mock = MockTransport([HttpResponse(401, b"{}")])
    client = KlingPaidClient(live, transport=mock, environ=FAKE_ENV, owner_approval_token=APPROVAL)
    with pytest.raises(KlingApiError):
        client.submit(text_request(), owner_approval_token=APPROVAL)


# --- hygiene ------------------------------------------------------------------------


def test_package_has_no_private_terms_or_machine_paths() -> None:
    for path in sorted(PACKAGE_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text), path.name
        assert "/work" + "space/" not in text and "/ho" + "me/" not in text
        assert "ani" + "mpipe" not in text


def test_client_module_has_no_urllib_request_import() -> None:
    source = Path(kc.__file__).read_text(encoding="utf-8")
    assert "urllib.request" not in source and "import http.client" not in source
    assert kp.PROVIDER_LOG_RETENTION_DAYS == 30


# --- co-review regressions ----------------------------------------------------------

import subprocess

REPO_ROOT = Path(__file__).resolve().parents[1]
CONNECTOR_SERVER = REPO_ROOT / "animepipe" / "connectors" / "kling_paid" / "server.py"
ZWSP = chr(0x200B)
BS = chr(92)
HOST_A = "/work" + "space/secret/clip.mp4"
HOST_B = "/ho" + "me/box/notes.txt"
LORE_A = "".join(chr(c) for c in (51, 48, 116, 105, 99, 115))
LORE_B = "".join(chr(c) for c in (104, 105, 107, 97, 114, 105))
SK_TOKEN = "sk-" + "test" + "0" * 12
PEM_BLOCK = "-----BEGIN " + "PRIVATE KEY-----"
B58_KEY = "5" * 88


def run_server(lines: list[str], repo_root: Path = REPO_ROOT) -> list[dict[str, object]]:
    import os

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(repo_root))
    proc = subprocess.run(
        [sys.executable, "-m", "animepipe.connectors.kling_paid.server"],
        cwd=repo_root,
        input="".join(line + "\n" for line in lines),
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return [json.loads(out) for out in proc.stdout.splitlines() if out.strip()]


def test_server_deeply_nested_json_returns_parse_error() -> None:
    nested = "[" * 200_000
    replies = run_server([nested, json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"})])
    assert replies[0]["error"]["code"] == -32700
    assert replies[1]["result"] == {}


def test_server_duplicate_json_keys_return_parse_error() -> None:
    dup_top = '{"jsonrpc": "2.0", "id": 1, "method": "ping", "method": "tools/list"}'
    dup_nested = (
        '{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "kling_paid_status",'
        ' "arguments": {"a": 1, "a": 2}}}'
    )
    replies = run_server([dup_top, dup_nested])
    assert [r["error"]["code"] for r in replies] == [-32700, -32700]


HOST_PATH_CASES = [
    HOST_A,
    HOST_B,
    "/WORK" + "SPACE/x",
    "/work" + "space//x",
    "C:" + BS + "Users" + BS + "x",
    "D:/clips/x",
    "c:" + ZWSP + "/clips",
    "/work" + ZWSP + "space/x",
    chr(0xFF0F) + "work" + chr(0xFF0F) + "space" + chr(0xFF0F) + "x",
]


@pytest.mark.parametrize("bad", HOST_PATH_CASES)
@pytest.mark.parametrize("field", ["prompt", "negative_prompt", "model_name"])
def test_request_text_rejects_host_and_drive_paths(field: str, bad: str) -> None:
    with pytest.raises(RequestValidationError):
        text_request(**{field: "see " + bad})


@pytest.mark.parametrize("bad", HOST_PATH_CASES)
def test_provenance_source_rejects_host_and_drive_paths(bad: str) -> None:
    with pytest.raises(RequestValidationError):
        ok_attestation(provenance_source="src " + bad)


LORE_CASES = [
    LORE_A,
    LORE_B,
    LORE_A.upper(),
    " ".join(LORE_B),
    "".join(chr(ord(c) + 0xFEE0) for c in LORE_B),
    ZWSP.join(LORE_A),
]


@pytest.mark.parametrize("term", LORE_CASES)
@pytest.mark.parametrize("field", ["prompt", "negative_prompt", "model_name"])
def test_request_text_rejects_hashed_private_terms(field: str, term: str) -> None:
    with pytest.raises(RequestValidationError):
        text_request(**{field: "scene with " + term})


@pytest.mark.parametrize("term", LORE_CASES)
def test_provenance_source_rejects_hashed_private_terms(term: str) -> None:
    with pytest.raises(RequestValidationError):
        ok_attestation(provenance_source="src " + term)


def test_fullwidth_and_cf_variants_are_detected_by_helpers() -> None:
    assert km.contains_private_term("".join(chr(ord(c) + 0xFEE0) for c in LORE_B))
    assert km.contains_private_term(ZWSP.join(LORE_A))
    assert km.contains_local_path("c:" + ZWSP + BS + "x")
    assert not km.contains_private_term("a paper boat on a pond")


@pytest.mark.parametrize("bad", [SK_TOKEN, PEM_BLOCK, B58_KEY, "7" * 87])
@pytest.mark.parametrize("field", ["prompt", "negative_prompt"])
def test_prompt_fields_reject_secret_shaped_strings(field: str, bad: str) -> None:
    with pytest.raises(RequestValidationError):
        text_request(**{field: "key " + bad})


def test_plain_sha256_digest_in_prompt_is_allowed() -> None:
    req = text_request(prompt="match frame " + hashlib.sha256(b"frame").hexdigest())
    assert req.prompt.startswith("match frame ")


def test_dry_run_never_echoes_rejected_paths() -> None:
    with pytest.raises(RequestValidationError):
        KlingPaidClient(environ={}).dry_run(text_request(prompt="open " + HOST_A))


UNSAFE_PROVIDER_CASES = [
    "failed at " + HOST_A,
    "see " + HOST_B,
    "drive D:/out",
    "task " + LORE_A,
    "leak " + SK_TOKEN,
    "bad" + chr(10) + "line",
    "zw" + ZWSP + "sp",
]


@pytest.mark.parametrize("bad", UNSAFE_PROVIDER_CASES)
def test_provider_message_and_request_id_are_sanitized(bad: str) -> None:
    body = json.dumps(
        {
            "code": 0,
            "request_id": bad,
            "data": {"task_id": "t1", "task_status": "failed", "task_status_msg": bad},
        }
    ).encode()
    parsed = parse_task_response(body)
    assert parsed.message == kc.UNSAFE_PROVIDER_TEXT
    assert parsed.request_id == kc.UNSAFE_PROVIDER_TEXT
    assert bad not in json.dumps(parsed.to_dict())


def test_provider_safe_text_passes_through_and_non_strings_drop() -> None:
    body = json.dumps(
        {
            "code": 0,
            "request_id": "req-123",
            "data": {"task_id": "t1", "task_status": "failed", "task_status_msg": "content rejected"},
        }
    ).encode()
    parsed = parse_task_response(body)
    assert parsed.request_id == "req-123" and parsed.message == "content rejected"
    body2 = json.dumps(
        {"code": 0, "request_id": 5, "data": {"task_id": "t1", "task_status": "failed", "message": ["x"]}}
    ).encode()
    parsed2 = parse_task_response(body2)
    assert parsed2.request_id == "" and parsed2.message == ""


# --- review Pass 1 Slice 3 regressions ---------------------------------------------

LIVE = KlingPaidConfig(allow_live_calls=True, allow_paid=True, dry_run=False)


def tampered_config(base_url: str | None = None, surface: ServiceSurface | None = None) -> KlingPaidConfig:
    cfg = KlingPaidConfig(allow_live_calls=True, allow_paid=True, dry_run=False)
    if base_url is not None:
        object.__setattr__(cfg, "base_url", base_url)
    if surface is not None:
        object.__setattr__(cfg, "surface", surface)
    return cfg


def live_client(config: KlingPaidConfig, mock: MockTransport) -> KlingPaidClient:
    return KlingPaidClient(
        config, transport=mock, environ=FAKE_ENV, owner_approval_token=APPROVAL, clock=lambda: 5.0
    )


@pytest.mark.parametrize(
    "base_url",
    [
        "https://evil.example",
        "https://127.0.0.1",
        "https://localhost",
        "http://api-singapore.klingai.com",
        "https://api-singapore.klingai.com.evil.example",
    ],
)
def test_poll_enforces_g2_paid_host_allowlist_before_dispatch(base_url: str) -> None:
    mock = MockTransport([HttpResponse(200, legacy_body("t1", "submitted"))])
    client = live_client(tampered_config(base_url=base_url), mock)
    with pytest.raises(ComplianceBlockedError):
        client.poll(MediaKind.TEXT_TO_VIDEO, "t1", owner_approval_token=APPROVAL)
    assert mock.requests == []


@pytest.mark.parametrize(
    "surface", [ServiceSurface.WEB_FREE, ServiceSurface.WEB_MEMBERSHIP, ServiceSurface.UNOFFICIAL]
)
def test_poll_enforces_paid_api_surface_before_dispatch(surface: ServiceSurface) -> None:
    mock = MockTransport([HttpResponse(200, legacy_body("t1", "submitted"))])
    client = live_client(tampered_config(surface=surface), mock)
    with pytest.raises(ComplianceBlockedError):
        client.poll(MediaKind.TEXT_TO_VIDEO, "t1", owner_approval_token=APPROVAL)
    assert mock.requests == []


@pytest.mark.parametrize("base_url", ["https://evil.example", "https://127.0.0.1"])
def test_submit_enforces_g2_paid_host_allowlist_before_dispatch(base_url: str) -> None:
    mock = MockTransport([HttpResponse(200, legacy_body("t1", "submitted"))])
    client = live_client(tampered_config(base_url=base_url), mock)
    with pytest.raises(ComplianceBlockedError):
        client.submit(text_request(), owner_approval_token=APPROVAL)
    assert mock.requests == []


def test_poll_g2_block_happens_before_credentials_are_read() -> None:
    mock = MockTransport([])
    client = KlingPaidClient(
        tampered_config(base_url="https://evil.example"),
        transport=mock,
        environ={},
        owner_approval_token=APPROVAL,
    )
    with pytest.raises(ComplianceBlockedError):
        client.poll(MediaKind.TEXT_TO_VIDEO, "t1", owner_approval_token=APPROVAL)
    assert mock.requests == []


def test_poll_on_allowlisted_host_still_dispatches() -> None:
    mock = MockTransport([HttpResponse(200, legacy_body("t1", "processing"))])
    client = live_client(tampered_config(base_url="https://api-beijing.klingai.com"), mock)
    assert client.poll(MediaKind.TEXT_TO_VIDEO, "t1", owner_approval_token=APPROVAL).task_id == "t1"
    assert mock.requests[0].url == "https://api-beijing.klingai.com/v1/videos/text2video/t1"


@pytest.mark.parametrize(
    "url",
    [
        "https://api-singapore.klingai.com:",
        "https://api-beijing.klingai.com:",
        "https://api-singapore.klingai.com:/v1",
    ],
)
def test_empty_trailing_colon_port_rejected(url: str) -> None:
    with pytest.raises(RequestValidationError):
        KlingPaidConfig(base_url=url)
    with pytest.raises(RequestValidationError):
        km.validate_https_url("url", url)


def test_explicit_valid_port_still_accepted() -> None:
    assert KlingPaidConfig(base_url="https://api-singapore.klingai.com:443").base_url.endswith(":443")


def test_duration_requires_exact_int() -> None:
    from decimal import Decimal

    for bad in (5.0, 10.0, Decimal(5), Decimal("10"), True, "5"):
        with pytest.raises(RequestValidationError):
            text_request(duration_s=bad)
    for good in (5, 10):
        assert text_request(duration_s=good).api_payload()["duration"] == str(good)


def test_unknown_task_status_error_is_sanitized() -> None:
    for bad in (HOST_B, "failed at " + HOST_A, "x" + chr(10) + "y", SK_TOKEN, ["a"], {"k": 1}, 7):
        body = json.dumps({"code": 0, "data": {"task_id": "t1", "task_status": bad}}).encode()
        with pytest.raises(KlingApiError) as info:
            parse_task_response(body)
        text = str(info.value)
        assert "/ho" + "me/" not in text and "/work" + "space/" not in text
        assert SK_TOKEN not in text and chr(10) not in text
    body = json.dumps({"code": 0, "data": {"task_id": "t1", "task_status": "weird"}}).encode()
    with pytest.raises(KlingApiError, match="weird"):
        parse_task_response(body)


def test_duplicate_json_key_error_is_sanitized() -> None:
    for key in (HOST_B, SK_TOKEN, "a" + chr(1) + "b"):
        quoted = json.dumps(key)
        body = ("{" + quoted + ": 1, " + quoted + ": 2, " + '"code": 0}').encode()
        with pytest.raises(KlingApiError) as info:
            parse_task_response(body)
        text = str(info.value)
        assert "duplicate JSON key" in text
        assert "/ho" + "me/" not in text and SK_TOKEN not in text and chr(1) not in text


def _duration_body(value: object) -> bytes:
    return json.dumps(
        {"code": 0, "data": [{"id": "abc", "status": "succeeded", "usage": {"output_duration": value}}]}
    ).encode()


@pytest.mark.parametrize("good", ["5", "10.5", 5, 5.5])
def test_output_duration_accepts_finite_numbers(good: object) -> None:
    assert parse_task_response(_duration_body(good)).output_duration_s == str(good)


@pytest.mark.parametrize(
    "bad", [HOST_B, HOST_A, "-1", "1e3", "abc", True, None, [5], {"a": 1}, "5" + chr(10)]
)
def test_output_duration_rejects_non_numeric_values(bad: object) -> None:
    with pytest.raises(KlingApiError) as info:
        parse_task_response(_duration_body(bad))
    assert "/ho" + "me/" not in str(info.value) and "/work" + "space/" not in str(info.value)


def test_hostile_provider_json_and_clock_raise_kling_api_error() -> None:
    for body in (
        b'{"code": ' + b"9" * 5000 + b'}',
        b"[" * 100_000 + b"]" * 100_000,
        b'{"code": 0, "data": ' + b"[" * 100_000 + b"]" * 100_000 + b"}",
    ):
        with pytest.raises(KlingApiError) as info:
            parse_task_response(body)
        assert "/work" + "space" not in str(info.value)
    for bad_clock in (float("nan"), float("inf"), "now", None):
        mock = MockTransport([HttpResponse(200, legacy_body("t1", "submitted"))])
        client = KlingPaidClient(
            LIVE,
            transport=mock,
            environ=FAKE_ENV,
            owner_approval_token=APPROVAL,
            clock=lambda bad_clock=bad_clock: bad_clock,
        )
        with pytest.raises(KlingApiError):
            client.poll(MediaKind.TEXT_TO_VIDEO, "t1", owner_approval_token=APPROVAL)
        assert mock.requests == []


class _LeakyTransport:
    def __init__(self, message: str) -> None:
        self.message = message
        self.calls = 0

    def send(self, request: HttpRequest, timeout_s: int) -> HttpResponse:
        self.calls += 1
        raise OSError(self.message)


def test_transport_exceptions_are_redacted() -> None:
    leak = "Authorization: Bearer eyJhbGciOi.secret " + HOST_B
    transport = _LeakyTransport(leak)
    client = KlingPaidClient(
        LIVE, transport=transport, environ=FAKE_ENV, owner_approval_token=APPROVAL
    )
    with pytest.raises(KlingApiError) as info:
        client.poll(MediaKind.TEXT_TO_VIDEO, "t1", owner_approval_token=APPROVAL)
    text = str(info.value) + repr(info.value.__cause__) + repr(info.value.__context__)
    assert "Bearer" not in text and "/ho" + "me/" not in text
    assert info.value.__cause__ is None and info.value.__context__ is None
    assert transport.calls == 1


@pytest.mark.parametrize(
    "bad", ["a" + chr(13) + chr(10) + "b", "a b", "a" + chr(9) + "b", "a" + chr(10), "a" + ZWSP]
)
def test_credentials_reject_whitespace_and_control_chars(bad: str) -> None:
    for env in (
        {"KLING_ACCESS_KEY": bad, "KLING_SECRET_KEY": FAKE_ENV["KLING_SECRET_KEY"]},
        {"KLING_ACCESS_KEY": FAKE_ENV["KLING_ACCESS_KEY"], "KLING_SECRET_KEY": bad},
    ):
        with pytest.raises(CredentialsMissingError) as info:
            KlingPaidClient(environ=env).auth_headers()
        assert bad not in str(info.value)
        assert kc.credentials_present("jwt_hs256", env) is False
    with pytest.raises(CredentialsMissingError):
        KlingPaidClient(KlingPaidConfig(auth_mode="api_key"), environ={"KLING_API_KEY": bad}).auth_headers()


def test_evaluate_compliance_revalidates_tampered_attestation() -> None:
    att = ok_attestation()
    object.__setattr__(att, "paid_api_tier_confirmed", "yes")
    verdict = evaluate_compliance(KlingPaidConfig(), text_request(attestation=att))
    assert verdict.passed is False
    att2 = ok_attestation()
    object.__setattr__(att2, "input_sha256", ("not-a-hash",))
    assert evaluate_compliance(KlingPaidConfig(), text_request(attestation=att2)).passed is False
    req = text_request()
    object.__setattr__(req, "attestation", {"paid_api_tier_confirmed": True})
    assert evaluate_compliance(KlingPaidConfig(), req).passed is False
    assert evaluate_compliance(KlingPaidConfig(), text_request()).passed is True


def test_server_rejects_invalid_jsonrpc_ids() -> None:
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": bad, "method": "ping"})
        for bad in (True, False, 1.5, [1], {"a": 1})
    ]
    lines += [
        json.dumps({"jsonrpc": "2.0", "id": None, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": "abc", "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}),
    ]
    replies = run_server(lines)
    assert len(replies) == 8
    for reply in replies[:5]:
        assert reply["error"]["code"] == -32600 and reply["id"] is None
    assert [r["id"] for r in replies[5:]] == [None, "abc", 7]
    assert all("result" in r for r in replies[5:])


def run_server_bytes(payload: bytes) -> tuple[int, bytes, bytes]:
    import os

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(REPO_ROOT))
    proc = subprocess.run(
        [sys.executable, "-m", "animepipe.connectors.kling_paid.server"],
        cwd=REPO_ROOT,
        input=payload,
        capture_output=True,
        timeout=60,
        env=env,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def test_server_oversized_line_is_bounded_and_next_request_succeeds() -> None:
    ping = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}).encode()
    big = b"{" + b" " * 5_000_000 + b"}"
    rc, out, err = run_server_bytes(big + b"\n" + ping + b"\n" + big)
    assert rc == 0 and err == b""
    replies = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert len(replies) == 3
    assert replies[0]["error"]["code"] == -32700
    assert replies[1] == {"jsonrpc": "2.0", "id": 3, "result": {}}
    assert replies[2]["error"]["code"] == -32700


def test_server_line_at_limit_is_not_treated_as_oversized() -> None:
    ping = json.dumps({"jsonrpc": "2.0", "id": 4, "method": "ping"}).encode()
    exact = ping + b" " * (1_000_000 - len(ping))
    rc, out, err = run_server_bytes(exact + b"\n")
    assert rc == 0 and err == b""
    assert json.loads(out) == {"jsonrpc": "2.0", "id": 4, "result": {}}


def test_server_direct_script_invocation_without_pythonpath(tmp_path: Path) -> None:
    import os

    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, str(CONNECTOR_SERVER)],
        cwd=tmp_path,
        input=json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping"}) + "\n",
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert json.loads(proc.stdout.strip()) == {"jsonrpc": "2.0", "id": 11, "result": {}}


def test_regression_mcp_unexpected_exception_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from animepipe.connectors.kling_paid import server

    leak = "boom at " + "/work" + "space/secret/file.py"
    original = server.kc.credentials_present
    calls = {"n": 0}

    def explode(mode: str) -> bool:
        calls["n"] += 1
        if calls["n"] <= 1:
            raise RuntimeError(leak)
        return original(mode)

    monkeypatch.setattr(server.kc, "credentials_present", explode)
    status = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "kling_paid_status"}}
    )
    ping = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"})

    class _Stdin:
        buffer = io.BytesIO((status + "\n" + status + "\n" + ping + "\n").encode())

    stdout = io.StringIO()
    monkeypatch.setattr(server.sys, "stdin", _Stdin())
    monkeypatch.setattr(server.sys, "stdout", stdout)
    assert server.main() == 0
    text = stdout.getvalue()
    out = [json.loads(line) for line in text.splitlines()]
    assert out[0] == {"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": "internal error"}}
    assert out[1]["id"] == 1 and out[1]["result"]["isError"] is False
    assert out[2] == {"jsonrpc": "2.0", "id": 2, "result": {}}
    for marker in ("/work" + "space", "/home/" + "box", "Traceback", "boom"):
        assert marker not in text


@pytest.mark.parametrize("bad_method", [123, None, [], {}, True, 1.5])
def test_regression_non_string_method_is_invalid_request(bad_method: object) -> None:
    replies = run_server(
        [
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": bad_method}),
            json.dumps({"jsonrpc": "2.0", "id": 6, "method": "ping"}),
        ]
    )
    assert replies[0]["error"]["code"] == -32600 and replies[0]["id"] is None
    assert replies[1] == {"jsonrpc": "2.0", "id": 6, "result": {}}


def test_regression_closed_stdout_pipe_exits_cleanly() -> None:
    import os

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(REPO_ROOT))
    proc = subprocess.Popen(
        [sys.executable, "-m", "animepipe.connectors.kling_paid.server"],
        cwd=REPO_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    proc.stdout.close()
    try:
        proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n").encode())
        proc.stdin.flush()
    except BrokenPipeError:
        pass
    proc.stdin.close()
    try:
        err = proc.stderr.read()
        rc = proc.wait(timeout=30)
    finally:
        proc.stderr.close()
    assert rc == 0, err
    assert err == b""
