"""Key-ready, strictly offline ($0) connector scaffold for the Kling paid API.

The package validates request shapes, evaluates rights gates, and signs auth
headers from environment credentials. It never performs network I/O unless an
owner-approved live gate is opened, and the default configuration keeps that
gate closed.
"""

from animepipe.connectors.kling_paid.client import (
    CredentialsMissingError,
    KlingApiError,
    KlingPaidClient,
    LiveCallBlockedError,
    MockTransport,
    redact,
)
from animepipe.connectors.kling_paid.compliance import (
    ComplianceBlockedError,
    ComplianceVerdict,
    RightsGate,
    evaluate_compliance,
)
from animepipe.connectors.kling_paid.models import (
    InputRights,
    JobStatus,
    KlingComplianceAttestation,
    KlingGenerationReceipt,
    KlingJobRequest,
    KlingJobResponse,
    KlingPaidConfig,
    MediaKind,
    RequestValidationError,
    ServiceSurface,
)

__all__ = [
    "ComplianceBlockedError",
    "ComplianceVerdict",
    "CredentialsMissingError",
    "InputRights",
    "JobStatus",
    "KlingApiError",
    "KlingComplianceAttestation",
    "KlingGenerationReceipt",
    "KlingJobRequest",
    "KlingJobResponse",
    "KlingPaidClient",
    "KlingPaidConfig",
    "LiveCallBlockedError",
    "MediaKind",
    "MockTransport",
    "RequestValidationError",
    "RightsGate",
    "ServiceSurface",
    "evaluate_compliance",
    "redact",
]
