"""StageReceipt-style receipt for one mouth-set render run.

The receipt carries the canonical StageReceipt fields (``shot_id``, ``stage``,
``input_hash``, ``output_paths``, ``output_hashes``, ``stochastic``, ``passed``,
``errors``, ``cost_usd``) plus the mouth-set fields listed in the mouth-set
research (mouth-set research note section 3, "Receipt"). ``timestamp_utc`` is left
out on purpose: the same inputs must give byte-identical receipts, so no
wall-clock value is written. ``cost_usd`` is always 0 and ``deterministic`` is
always true.

Paths are recorded relative to the pack directory.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

STAGE = "mouth_set"
RECEIPT_DIR = "receipts"


class ReceiptError(ValueError):
    """A receipt is invalid."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def content_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def dump_receipt(receipt: Mapping[str, Any]) -> str:
    return json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"


def receipt_filename(backend_used: str | None, job_id: str) -> str:
    """Deterministic receipt name (no timestamp)."""
    return f"mouth_set_{backend_used or 'none'}_{job_id}.json"


def build_receipt(
    *,
    job_id: str,
    input_hash: str,
    backend_requested: str,
    backend_used: str | None,
    passed: bool,
    errors: Iterable[str] = (),
    fallbacks: Iterable[Mapping[str, Any]] = (),
    attempts: Iterable[Mapping[str, Any]] = (),
    capabilities: Mapping[str, Any] | None = None,
    software_versions: Mapping[str, Any] | None = None,
    software_versions_full: Mapping[str, Any] | None = None,
    character_sha256: str | None = None,
    license_record: Mapping[str, Any] | None = None,
    mapping_sha256: str | None = None,
    settings_sha256: Mapping[str, str] | None = None,
    outputs: Iterable[Mapping[str, Any]] = (),
    patch_boxes: Iterable[Mapping[str, Any]] = (),
    qc: Mapping[str, Any] | None = None,
    run_mode: str = "production",
    test_only: bool = False,
) -> dict[str, Any]:
    """Build the receipt dict. Output entries are {"path", "sha256"}."""
    outs = [dict(o) for o in outputs]
    fallback_list = [dict(f) for f in fallbacks]
    receipt: dict[str, Any] = {
        "shot_id": job_id,
        "stage": STAGE,
        "input_hash": input_hash,
        "output_paths": [str(o["path"]) for o in outs],
        "output_hashes": [str(o["sha256"]) for o in outs],
        "stochastic": False,
        "run_mode": run_mode,
        "test_only": bool(test_only),
        "passed": bool(passed),
        "errors": [str(e) for e in errors],
        "cost_usd": 0,
        "deterministic": True,
        "backend_requested": backend_requested,
        "backend_used": backend_used,
        "fallback_reason": "; ".join(str(f["reason"]) for f in fallback_list) or None,
        "fallbacks": fallback_list,
        "attempts": [dict(a) for a in attempts],
        "capabilities": dict(capabilities or {}),
        "software_versions": dict(software_versions or {}),
        "software_versions_full": dict(software_versions_full or {}),
        "character_sha256": character_sha256,
        "license_record": dict(license_record) if isinstance(license_record, Mapping) else None,
        "license_ref": (
            license_record.get("license_ref") if isinstance(license_record, Mapping) else None
        ),
        "mapping_sha256": mapping_sha256,
        "settings_sha256": dict(settings_sha256 or {}),
        "outputs": outs,
        "patch_boxes": [dict(b) for b in patch_boxes],
        "qc": dict(qc or {}),
    }
    validate_receipt(receipt)
    return receipt


def validate_receipt(receipt: Mapping[str, Any]) -> None:
    required = (
        "shot_id", "stage", "input_hash", "output_paths", "output_hashes", "stochastic",
        "passed", "errors", "cost_usd", "deterministic", "backend_requested", "backend_used",
    )
    missing = [k for k in required if k not in receipt]
    if missing:
        raise ReceiptError("receipt missing: " + ", ".join(missing))
    if "timestamp_utc" in receipt or any("time" in str(k).lower() for k in receipt):
        raise ReceiptError("receipt must not contain wall-clock fields")
    if receipt["cost_usd"] != 0:
        raise ReceiptError("receipt cost_usd must be 0")
    if receipt["deterministic"] is not True or receipt["stochastic"] is not False:
        raise ReceiptError("receipt must be deterministic and not stochastic")
    if len(receipt["output_paths"]) != len(receipt["output_hashes"]):
        raise ReceiptError("receipt output_paths and output_hashes length mismatch")
    for f in receipt.get("fallbacks", []):
        if not isinstance(f, Mapping) or not f.get("reason"):
            raise ReceiptError("every fallback must record a reason")
    canonical_json(receipt)


def write_receipt(path: str | Path, receipt: Mapping[str, Any]) -> Path:
    """Validate and atomically write a receipt, refusing symlinked paths or parent dirs."""
    validate_receipt(receipt)
    dest = Path(path)
    if dest.is_symlink():
        raise ReceiptError(f"receipt path must not be a symbolic link: {str(dest)!r}")
    # Check immediate parent and any receipts/ ancestor for symlinks.
    for ancestor in (dest.parent, dest.parent.parent):
        if ancestor.is_symlink():
            raise ReceiptError(f"receipt directory must not be a symbolic link: {str(ancestor)!r}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".receipt-", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(dump_receipt(receipt))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return dest
