"""Stdlib sha256 content-addressed DAG cache with StageReceipt persistence.

Early cutoff: a stage is a cache hit only when the stored receipt's input_hash
matches the current input hash, the receipt passed, and every recorded output
still exists with an identical sha256. Because downstream stages hash their
input files, a rebuilt stage whose outputs are byte-identical lets downstream
stages stay cached (early cutoff).
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from jsonschema import Draft202012Validator, FormatChecker

from animepipe.contract.validation_gate import load_schema

_CHUNK = 1 << 20


def hash_file(path: str | Path) -> str:
    """sha256 hex digest of a file's bytes."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_bytes(data: bytes) -> str:
    """sha256 hex digest of an in-memory byte string."""
    return hashlib.sha256(data).hexdigest()


def contract_input_hash(contract: dict) -> str:
    """sha256 of the canonical JSON of a ShotContract (stage-local StageReceipt.input_hash).

    Canonical form: sorted keys, compact separators, default=str for non-JSON values.
    """
    blob = json.dumps(contract, sort_keys=True, separators=(",", ":"), default=str)
    return hash_bytes(blob.encode("utf-8"))


def canonical_json(payload: Any) -> str:
    """Deterministic JSON: sorted keys, compact separators, UTF-8 preserved, NaN rejected."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def compute_input_hash(
    payload: dict,
    file_paths: Iterable[str | Path],
    path_labels: Iterable[str] | None = None,
) -> str:
    """Content hash of a stage input: canonical payload + ordered (path name, file sha256) list.

    File order is significant (e.g. ordered reference slots). Paths are recorded
    by their POSIX string, so the hash is independent of where the workspace lives
    only if callers pass stable relative paths (or path_labels holding them).
    path_labels, when given, names each file in the hash instead of its path,
    so files can be read from absolute locations yet recorded workspace-relative.
    """
    paths = list(file_paths)
    labels = [Path(p).as_posix() for p in paths] if path_labels is None else list(path_labels)
    if len(labels) != len(paths):
        raise ValueError("path_labels must have one label per file path")
    files = [{"path": lab, "sha256": hash_file(p)} for p, lab in zip(paths, labels)]
    blob = canonical_json({"payload": payload, "files": files})
    return hash_bytes(blob.encode("utf-8"))


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def validate_receipt(receipt: dict) -> None:
    validator = Draft202012Validator(load_schema("stage_receipt"), format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(receipt), key=lambda e: [str(p) for p in e.absolute_path])
    if errors:
        msgs = "; ".join(f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors)
        raise ValueError(f"invalid StageReceipt: {msgs}")
    if len(receipt["output_paths"]) != len(receipt["output_hashes"]):
        raise ValueError("invalid StageReceipt: output_paths and output_hashes length mismatch")


def build_receipt(
    shot_id: str,
    stage: str,
    input_hash: str,
    output_paths: Iterable[str | Path],
    stochastic: bool,
    passed: bool,
    errors: Iterable[str] = (),
    cost_usd: float = 0.0,
    fallback_audit: dict | None = None,
    timestamp_utc: str | None = None,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build a schema-valid StageReceipt, hashing each existing output file.

    Output paths are recorded exactly as given. Relative output paths are read
    from base_dir when given, otherwise relative to the current working directory.
    """
    paths = [Path(p) for p in output_paths]
    root = Path(base_dir) if base_dir is not None else None

    def _locate(p: Path) -> Path:
        return root / p if (root is not None and not p.is_absolute()) else p

    receipt: dict[str, Any] = {
        "shot_id": shot_id,
        "stage": stage,
        "input_hash": input_hash,
        "output_paths": [p.as_posix() for p in paths],
        "output_hashes": [hash_file(_locate(p)) for p in paths],
        "stochastic": bool(stochastic),
        "passed": bool(passed),
        "errors": list(errors),
        "cost_usd": float(cost_usd),
        "timestamp_utc": timestamp_utc or utc_now_iso(),
    }
    if fallback_audit is not None:
        receipt["fallback_audit"] = dict(fallback_audit)
    validate_receipt(receipt)
    return receipt


def write_receipt(path: str | Path, receipt: dict) -> Path:
    """Validate and atomically write a StageReceipt JSON file."""
    validate_receipt(receipt)
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".receipt-", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return dest


def load_receipt(path: str | Path) -> dict[str, Any]:
    src = Path(path)
    try:
        receipt = json.loads(src.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"StageReceipt is not valid JSON: {src}: {exc}") from exc
    validate_receipt(receipt)
    return receipt


def receipt_path_for(cache_dir: str | Path, shot_id: str, stage: str) -> Path:
    return Path(cache_dir) / shot_id / f"{stage}.receipt.json"


def lookup_cache(
    receipt_path: str | Path,
    input_hash: str,
    base_dir: str | Path | None = None,
    allow_stochastic: bool = False,
) -> dict[str, Any] | None:
    """Return the cached StageReceipt on hit, else None.

    Hit requires: receipt exists and is valid, receipt.passed, input_hash equal,
    and every output path exists with matching sha256. Stochastic receipts are
    misses unless allow_stochastic=True (a stochastic stage is not guaranteed
    byte-reproducible, so reuse must be an explicit choice).
    Relative output paths resolve against base_dir (default: receipt's directory).
    """
    rp = Path(receipt_path)
    if not rp.is_file():
        return None
    try:
        receipt = load_receipt(rp)
    except (ValueError, OSError):
        return None
    if not receipt["passed"]:
        return None
    if receipt["input_hash"] != input_hash:
        return None
    if receipt["stochastic"] and not allow_stochastic:
        return None
    root = Path(base_dir) if base_dir is not None else rp.parent
    for rel, expected in zip(receipt["output_paths"], receipt["output_hashes"]):
        p = Path(rel)
        if not p.is_absolute():
            p = root / p
        if not p.is_file():
            return None
        if hash_file(p) != expected:
            return None
    return receipt
