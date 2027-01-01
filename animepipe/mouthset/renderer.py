"""MouthSetRenderer shared layer: selection, retry, fallback, post, pack, receipt.

Backends (``blender_headless``, ``cc4_rlpy``) implement the frozen
``MouthSetBackend`` protocol and only report capabilities and render raw RGBA
PNGs. This module owns the policy:

1. ``auto`` picks ``blender_headless`` if its capability check passes, else
   ``cc4_rlpy`` if its check passes, else stops and reports. An explicit
   backend is used if capable; if it is not capable, the other backend is used
   only when ``allow_fallback`` is true and that backend's check passes.
2. A runtime failure (exception, missing or invalid output, wrong backend,
   failed consistency check) is retried once. If it fails again, the other
   backend is used only when ``allow_fallback`` is true and its capability
   check, including the license check, passes.
3. Never falls back to Midjourney or any AI editor; only the two backends exist.
4. Never mixes backends within one character-angle set: one backend renders
   every shape, and an existing set made by the other backend is not overwritten.
5. Every fallback is recorded with its reason in the receipt (and manifest).
6. The attended CC4 backend signals that a person has not run CC4 yet by
   raising an exception whose ``status`` attribute is
   ``"awaiting_attended_cc4_run"``. That is a PENDING state, not a failure: no
   retry, no fallback. ``MouthSetPending`` is raised with a receipt whose
   ``status`` is ``pending``. On resume the same attempt directory is reused.
   The signal is detected duck-typed, without importing the backend module.

The capability check combines the backend report with the license-class rule
in ``capability.py``. Failed runs write a receipt with ``passed: false`` and
raise ``MouthSetRenderError`` carrying that receipt.
"""

from __future__ import annotations

import json
import os
import tempfile

from animepipe.lipsync.component_registry import (
    ComponentRegistry,
    ComponentRegistryError,
    load_component_registry,
)
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from animepipe.mouthset import pack_writer, receipt as receipt_mod
from animepipe.mouthset.backend_base import (
    BACKEND_NAMES,
    MouthSetBackend,
    MouthSetRequest,
    MouthSetResult,
)
from animepipe.mouthset.capability import CapabilityReport, evaluate_capability
from animepipe.mouthset.errors import ProductionStopError
from animepipe.mouthset.mapping import SHAPES, MappingError, ShapeMapping, file_sha256, load_mapping
from animepipe.mouthset.post import (
    ColorMatch,
    PatchBox,
    PostError,
    LineMatchOptions,
    apply_color_match,
    apply_line_match,
    build_mic_mask,
    compute_color_match,
    crop_patch,
    encode_png,
    patch_box,
    read_rgba_png,
    register_anchors,
    require_outside_consistency,
    sha256_bytes,
)

REQUESTED_BACKENDS: tuple[str, ...] = ("auto", *BACKEND_NAMES)
AUTO_ORDER: tuple[str, ...] = ("blender_headless", "cc4_rlpy")
RUN_MODES: tuple[str, ...] = ("production", "test")
BACKEND_REGISTRY_ID: dict[str, str] = {
    "blender_headless": "blender",
    "cc4_rlpy": "cc4_rlpy",
}
BACKEND_REGISTRY_IDS: dict[str, tuple[str, ...]] = {
    "blender_headless": ("blender", "cc_blender_tools"),
    "cc4_rlpy": ("cc4_rlpy",),
}
ANGLES: tuple[str, ...] = ("front", "three_quarter", "profile")
MAX_ATTEMPTS = 2  # first try plus one retry
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(?![\s\S])")
_SHA_RE = re.compile(r"^[0-9a-f]{64}(?![\s\S])")


class MouthSetError(ValueError):
    """Invalid mouth-set job or configuration."""


class MouthSetRenderError(RuntimeError):
    """The mouth set could not be rendered; ``receipt`` explains why."""

    def __init__(self, message: str, receipt: dict[str, Any], receipt_path: Path | None = None):
        super().__init__(message)
        self.receipt = receipt
        self.receipt_path = receipt_path


@dataclass(frozen=True)
class RenderOptions:
    """Job options outside the frozen ``MouthSetRequest`` (mouth_job fields)."""

    pack_dir: Path
    mouth_center: tuple[int, int]
    patch_size: tuple[int, int]
    backend: str = "auto"
    allow_fallback: bool = True
    mapping_sha256: str | None = None
    color_reference: Path | None = None
    coordinate_space: str = "patch_px"
    base_still: Path | None = None
    base_mouth_center: tuple[float, float] | None = None
    camera_id: str | None = None
    run_mode: str = "production"
    registry: ComponentRegistry | str | Path | None = None
    line_match: LineMatchOptions | None = None
    mic_mask_source: Path | None = None


@dataclass(frozen=True)
class MouthSetOutcome:
    backend_requested: str
    backend_used: str
    manifest: dict[str, Any]
    manifest_path: Path
    receipt: dict[str, Any]
    receipt_path: Path
    files: tuple[Path, ...]
    fallbacks: tuple[dict[str, Any], ...] = field(default_factory=tuple)


class _AttemptFailure(Exception):
    pass


class _InternalStop(_AttemptFailure):
    def __init__(self, message: str, capabilities: Any, kind: str = "version"):
        super().__init__(message)
        self.capabilities = capabilities
        self.kind = kind


PENDING_STATUS = "awaiting_attended_cc4_run"


class _PendingSignal(Exception):
    def __init__(self, backend: str, work_dir: Path, cause: BaseException):
        super().__init__(f"{backend}: awaiting attended CC4 run")
        self.backend = backend
        self.work_dir = work_dir
        self.cause = cause


class MouthSetPending(RuntimeError):
    """The attended backend is waiting for a person to run it; resume later.

    Not a failure: nothing was retried or switched. ``work_dir`` is the attempt
    directory that the resume call reuses.
    """

    status = "pending"

    def __init__(
        self,
        message: str,
        receipt: dict[str, Any],
        receipt_path: Path | None,
        *,
        backend: str,
        work_dir: Path,
    ):
        super().__init__(message)
        self.receipt = receipt
        self.receipt_path = receipt_path
        self.backend = backend
        self.work_dir = work_dir
        self.backend_status = PENDING_STATUS


def is_pending_signal(exc: BaseException) -> bool:
    """True when a backend exception means 'awaiting attended CC4 run'."""
    return getattr(exc, "status", None) == PENDING_STATUS


def _other(backend: str) -> str:
    return "cc4_rlpy" if backend == "blender_headless" else "blender_headless"


def _validate(request: MouthSetRequest, options: RenderOptions) -> None:
    if options.backend not in REQUESTED_BACKENDS:
        raise MouthSetError(
            f"backend {options.backend!r} is not allowed; expected one of "
            f"{', '.join(REQUESTED_BACKENDS)} (never Midjourney or an AI editor)"
        )
    if not isinstance(options.allow_fallback, bool):
        raise MouthSetError("allow_fallback must be a boolean")
    if type(options.run_mode) is not str or options.run_mode not in RUN_MODES:
        raise MouthSetError(
            f"run_mode {options.run_mode!r} is not allowed; expected exact match in "
            f"{', '.join(RUN_MODES)}"
        )
    if not isinstance(request.job_id, str) or not _ID_RE.fullmatch(request.job_id):
        raise MouthSetError(f"invalid job_id {request.job_id!r}")
    if not isinstance(request.character_id, str) or not _ID_RE.fullmatch(request.character_id):
        raise MouthSetError(f"invalid character_id {request.character_id!r}")
    if request.angle not in ANGLES:
        raise MouthSetError(f"invalid angle {request.angle!r}")
    shapes = tuple(request.shapes)
    if not shapes:
        raise MouthSetError("shapes must not be empty")
    bad = [s for s in shapes if s not in SHAPES]
    if bad:
        raise MouthSetError("unknown shapes: " + ", ".join(map(repr, bad)))
    if len(set(shapes)) != len(shapes):
        raise MouthSetError("shapes must be unique")
    if not isinstance(request.character_sha256, str) or not _SHA_RE.fullmatch(request.character_sha256):
        raise MouthSetError("character_sha256 must be 64 lowercase hex characters")


def _settings_hashes(request: MouthSetRequest) -> dict[str, str]:
    return {
        key: receipt_mod.content_hash(getattr(request, key))
        for key in ("camera", "lighting", "pose", "look")
    }


def _input_hash(
    request: MouthSetRequest, options: RenderOptions, mapping_sha: str | None
) -> str:
    return receipt_mod.content_hash(
        {
            "job_id": request.job_id,
            "character_id": request.character_id,
            "character_sha256": request.character_sha256,
            "angle": request.angle,
            "shapes": list(request.shapes),
            "resolution": list(request.resolution),
            "license_record": request.license_record,
            "mapping_sha256": mapping_sha,
            "mic_variant": bool(request.mic_variant),
            "settings_sha256": _settings_hashes(request),
            "backend": options.backend,
            "allow_fallback": options.allow_fallback,
            "mouth_center": list(options.mouth_center),
            "patch_size": list(options.patch_size),
            "coordinate_space": options.coordinate_space,
        }
    )


def _check_capabilities(
    backends: Mapping[str, MouthSetBackend], request: MouthSetRequest
) -> dict[str, CapabilityReport]:
    reports: dict[str, CapabilityReport] = {}
    for name in AUTO_ORDER:
        backend = backends.get(name)
        if backend is None:
            reports[name] = evaluate_capability(
                name,
                _not_capable(name, "backend not provided"),
                request.license_record,
            )
            continue
        try:
            reported = backend.capabilities(request)
        except Exception as exc:  # a failing check means not capable
            if is_pending_signal(exc):
                raise _PendingSignal(name, Path(request.work_dir) / request.job_id, exc) from exc
            reported = _not_capable(name, f"capability check raised {type(exc).__name__}: {exc}")
        reports[name] = evaluate_capability(name, reported, request.license_record)
    return reports


def _not_capable(name: str, reason: str) -> Any:
    from animepipe.mouthset.backend_base import BackendCapabilities

    return BackendCapabilities(backend=name, capable=False, reasons=(reason,))


def _reasons(report: CapabilityReport) -> str:
    return "; ".join(report.reasons) or "not capable"


def _load_frames(
    result: Any, backend: str, request: MouthSetRequest, work_dir: Path
) -> dict[str, np.ndarray]:
    if not isinstance(result, MouthSetResult):
        raise _AttemptFailure(f"{backend}: render returned no MouthSetResult")
    if result.backend != backend:
        raise _AttemptFailure(
            f"{backend}: result names backend {result.backend!r}; one backend must render the whole set"
        )
    if not isinstance(result.files, Mapping):
        raise _AttemptFailure(f"{backend}: result files must map shape -> PNG path")
    missing = [s for s in request.shapes if s not in result.files]
    if missing:
        raise _AttemptFailure(f"{backend}: missing output for shapes: {', '.join(missing)}")
    extra = sorted(set(result.files) - set(request.shapes))
    if extra:
        raise _AttemptFailure(f"{backend}: unexpected shapes in output: {', '.join(map(str, extra))}")
    frames: dict[str, np.ndarray] = {}
    expected = (int(request.resolution[0]), int(request.resolution[1]))
    root = work_dir.resolve()
    for shape in request.shapes:
        path = Path(result.files[shape])
        try:
            resolved = path.resolve()
        except OSError as exc:
            raise _AttemptFailure(f"{backend}: {shape}: bad output path: {exc}") from exc
        if root != resolved and root not in resolved.parents:
            raise _AttemptFailure(f"{backend}: {shape}: output is outside the attempt work directory")
        try:
            arr = read_rgba_png(path)
        except PostError as exc:
            raise _AttemptFailure(f"{backend}: {shape}: {exc}") from exc
        if (arr.shape[1], arr.shape[0]) != expected:
            raise _AttemptFailure(
                f"{backend}: {shape}: frame is {arr.shape[1]}x{arr.shape[0]}, expected {expected[0]}x{expected[1]}"
            )
        frames[shape] = arr
    return frames


def _render_once(
    backend: MouthSetBackend, name: str, request: MouthSetRequest, work_dir: Path, box_for: Any
) -> tuple[dict[str, np.ndarray], PatchBox, dict[str, Any], str | None, str]:
    work_dir.mkdir(parents=True, exist_ok=True)
    attempt_request = replace(request, work_dir=work_dir)
    try:
        result = backend.render(attempt_request)
    except Exception as exc:
        if isinstance(exc, ProductionStopError):
            raise _InternalStop(
                f"{name}: render raised {type(exc).__name__}: {exc}", exc.capabilities, exc.kind
            ) from exc
        if is_pending_signal(exc):
            raise _PendingSignal(name, work_dir, exc) from exc
        raise _AttemptFailure(f"{name}: render raised {type(exc).__name__}: {exc}") from exc
    frames = _load_frames(result, name, request, work_dir)
    reported_receipt = result.receipt if isinstance(result.receipt, Mapping) else None
    template_sha = reported_receipt.get("template_sha256") if reported_receipt is not None else None
    if not isinstance(template_sha, str) or not _SHA_RE.fullmatch(template_sha):
        raise _AttemptFailure(
            f"{name}: backend did not report a valid template_sha256 in result.receipt"
        )
    if template_sha != request.character_sha256:
        raise _AttemptFailure(
            f"{name}: backend reported template_sha256 {template_sha!r} != "
            f"request.character_sha256 {request.character_sha256!r}"
        )
    first = frames[request.shapes[0]]
    box = box_for((first.shape[1], first.shape[0]))
    qc = require_outside_consistency(frames, box).to_dict()
    version = result.software_version if isinstance(result.software_version, str) else None
    return frames, box, qc, version, template_sha


def render_mouth_set(
    request: MouthSetRequest,
    options: RenderOptions,
    backends: Mapping[str, MouthSetBackend],
) -> MouthSetOutcome:
    """Render, post-process and pack one character-angle mouth set."""
    _validate(request, options)
    for name, backend in backends.items():
        if name not in BACKEND_NAMES:
            raise MouthSetError(f"unknown backend {name!r} supplied")
        if getattr(backend, "name", None) != name:
            raise MouthSetError(f"backend registered as {name!r} has name {getattr(backend, 'name', None)!r}")
        if hasattr(backend, "run_mode"):
            b_mode = getattr(backend, "run_mode")
            if type(b_mode) is not str or b_mode not in RUN_MODES:
                raise MouthSetError(
                    f"backend {name!r} has invalid run_mode {b_mode!r}; "
                    f"expected exact match in {', '.join(RUN_MODES)}"
                )
            if b_mode != options.run_mode:
                raise MouthSetError(
                    f"run_mode mismatch: renderer is in {options.run_mode!r} mode "
                    f"but backend {name!r} is in {b_mode!r} mode"
                )

    try:
        mapping: ShapeMapping = load_mapping(
            request.mapping_file, expected_sha256=options.mapping_sha256
        )
    except MappingError as exc:
        raise MouthSetError(f"mapping file: {exc}") from exc
    effective_request = request
    mapping_sha = mapping.sha256
    if mapping_sha is None and request.mapping_file is None:
        mapping_sha = receipt_mod.content_hash(mapping.to_dict())
        job_work = Path(request.work_dir) / request.job_id
        job_work.mkdir(parents=True, exist_ok=True)
        resolved_map_path = job_work / "resolved_mapping.json"
        resolved_map_path.write_text(
            json.dumps(mapping.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        effective_request = replace(request, mapping_file=resolved_map_path)

    pack = Path(options.pack_dir)
    pack.mkdir(parents=True, exist_ok=True)
    input_hash = _input_hash(request, options, mapping_sha)
    test_only = options.run_mode == "test"
    pending_caps: _PendingSignal | None = None
    try:
        caps = _check_capabilities(backends, effective_request)
    except _PendingSignal as sig:
        pending_caps = sig
        caps = {}
    if pending_caps is None:
        try:
            reg = (
                options.registry
                if isinstance(options.registry, ComponentRegistry)
                else load_component_registry(options.registry)
            )
            reg_err: str | None = None
        except ComponentRegistryError as exc:
            reg = None
            reg_err = str(exc)
        for name, cap in list(caps.items()):
            comp_ids = BACKEND_REGISTRY_IDS[name]
            reg_reasons: list[str] = []
            if reg_err is not None:
                reg_reasons.append(reg_err)
            elif reg is not None:
                if options.run_mode == "production":
                    for comp_id in comp_ids:
                        try:
                            reg.require(comp_id)
                        except ComponentRegistryError as exc:
                            reg_reasons.append(str(exc))
                else:
                    for comp_id in comp_ids:
                        for comp in reg.components:
                            if comp.id == comp_id and comp.license_status == "blocked":
                                reg_reasons.append(
                                    f"component {comp_id!r} is not usable (blocked): its license status is blocked"
                                )
            if reg_reasons:
                joined = "; ".join(reg_reasons)
                new_reasons = list(cap.reasons)
                for msg in reg_reasons:
                    tagged = f"registry: {msg}"
                    if tagged not in new_reasons:
                        new_reasons.append(tagged)
                caps[name] = replace(
                    cap,
                    capable=False,
                    reasons=tuple(new_reasons),
                    checks={**cap.checks, "registry": False, "registry_reason": joined},
                )
    fallbacks: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    errors: list[str] = []

    def finish_failure(message: str, used: str | None = None) -> MouthSetRenderError:
        rec = receipt_mod.build_receipt(
            job_id=request.job_id,
            input_hash=input_hash,
            backend_requested=options.backend,
            backend_used=used,
            passed=False,
            errors=[*errors, message],
            fallbacks=fallbacks,
            attempts=attempts,
            capabilities={k: v.to_dict() for k, v in caps.items()},
            software_versions={k: v.software_version for k, v in caps.items()},
            software_versions_full={
                k: v.checks.get("software_version_full") or v.software_version for k, v in caps.items()
            },
            character_sha256=request.character_sha256,
            license_record=request.license_record,
            mapping_sha256=mapping_sha,
            settings_sha256=_settings_hashes(request),
            run_mode=options.run_mode,
            test_only=test_only,
        )
        path = pack / receipt_mod.RECEIPT_DIR / receipt_mod.receipt_filename(used, request.job_id)
        receipt_mod.write_receipt(path, rec)
        return MouthSetRenderError(message, rec, path)

    # ---- selection
    def _prod_stop_kind(cap: CapabilityReport) -> str | None:
        if cap.checks.get("registry") is False or cap.checks.get("registry_gate") is False:
            return "registry failure"
        if cap.checks.get("version_rejected") is True:
            return "version rejection"
        return None

    if pending_caps is None and options.run_mode == "production":
        primary = AUTO_ORDER[0] if options.backend == "auto" else options.backend
        if not caps[primary].capable:
            stop_kind = _prod_stop_kind(caps[primary])
            if stop_kind is not None:
                raise finish_failure(
                    f"{primary} failed production {stop_kind} ({_reasons(caps[primary])}); "
                    "stopping without fallback"
                )

    chosen = ""
    if pending_caps is None and options.backend == "auto":
        chosen = next((n for n in AUTO_ORDER if caps[n].capable), None)
        if chosen is None:
            raise finish_failure(
                "no backend is capable: "
                + " | ".join(f"{n}: {_reasons(caps[n])}" for n in AUTO_ORDER)
                + "; stopping (never falling back to Midjourney or an AI editor)"
            )
        if chosen != AUTO_ORDER[0]:
            fallbacks.append(
                {
                    "from": AUTO_ORDER[0],
                    "to": chosen,
                    "stage": "selection",
                    "reason": f"auto: {AUTO_ORDER[0]} not capable ({_reasons(caps[AUTO_ORDER[0]])})",
                }
            )
    elif pending_caps is None:
        chosen = options.backend
        if not caps[chosen].capable:
            other = _other(chosen)
            if options.allow_fallback and caps[other].capable:
                fallbacks.append(
                    {
                        "from": chosen,
                        "to": other,
                        "stage": "selection",
                        "reason": f"requested {chosen} not capable ({_reasons(caps[chosen])})",
                    }
                )
                chosen = other
            else:
                why = (
                    f"fallback disabled"
                    if not options.allow_fallback
                    else f"{other} not capable ({_reasons(caps[other])})"
                )
                raise finish_failure(
                    f"requested {chosen} not capable ({_reasons(caps[chosen])}); {why}; stopping"
                )

    def box_for(frame_size: tuple[int, int]) -> PatchBox:
        return patch_box(options.mouth_center, options.patch_size, frame_size)

    resumed: dict[str, tuple[int, Path]] = {}
    for _name in AUTO_ORDER:
        _marker = Path(request.work_dir) / request.job_id / f"{_name}_pending"
        if _marker.is_symlink():
            raise MouthSetError(f"pending marker must not be a symbolic link: {str(_marker)!r}")
        if _marker.is_file():
            _saved = _marker.read_text(encoding="utf-8").strip()
            _matched = False
            for _i in range(1, MAX_ATTEMPTS + 1):
                if _saved == f"{_name}_attempt{_i}":
                    resumed[_name] = (_i, Path(request.work_dir) / request.job_id / _saved)
                    _matched = True
                    break
            if not _matched:
                raise MouthSetError(
                    f"unexpected pending marker in {str(_marker)!r}: {_saved!r}; "
                    f"expected one of {_name}_attempt1..{_name}_attempt{MAX_ATTEMPTS}"
                )

    def attempt_plan(name: str) -> list[tuple[int, Path]]:
        """Attempts for one backend; a resumed pending attempt keeps its directory
        and its attempt number, so a resume never creates a new attempt."""
        base = Path(request.work_dir) / request.job_id
        if name in resumed:
            first, path = resumed[name]
            plan = [(first, path)]
            plan.extend((i, base / f"{name}_attempt{i}") for i in range(first + 1, MAX_ATTEMPTS + 1))
            return plan
        return [(i, base / f"{name}_attempt{i}") for i in range(1, MAX_ATTEMPTS + 1)]

    def clear_pending(name: str) -> None:
        marker = Path(request.work_dir) / request.job_id / f"{name}_pending"
        if marker.is_file():
            marker.unlink()

    def finish_pending(sig: _PendingSignal) -> MouthSetPending:
        base = Path(request.work_dir) / request.job_id
        if sig.work_dir.parent == base and sig.work_dir.name.startswith(f"{sig.backend}_attempt"):
            base.mkdir(parents=True, exist_ok=True)
            marker_path = base / f"{sig.backend}_pending"
            if marker_path.is_symlink():
                raise MouthSetError(f"pending marker must not be a symbolic link: {str(marker_path)!r}")
            fd, tmp_marker = tempfile.mkstemp(prefix=".pending-", suffix=".tmp", dir=str(base))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(sig.work_dir.name + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_marker, marker_path)
            except BaseException:
                if os.path.exists(tmp_marker):
                    os.unlink(tmp_marker)
                raise
        attempts.append(
            {
                "backend": sig.backend,
                "attempt": None,
                "ok": False,
                "pending": True,
                "reason": f"{sig.backend}: {PENDING_STATUS} (waiting for a person to run CC4)",
            }
        )
        rec = receipt_mod.build_receipt(
            job_id=request.job_id,
            input_hash=input_hash,
            backend_requested=options.backend,
            backend_used=sig.backend,
            passed=False,
            errors=[],
            fallbacks=fallbacks,
            attempts=attempts,
            capabilities={k: v.to_dict() for k, v in caps.items()},
            software_versions={k: v.software_version for k, v in caps.items()},
            software_versions_full={
                k: v.checks.get("software_version_full") or v.software_version for k, v in caps.items()
            },
            character_sha256=request.character_sha256,
            license_record=request.license_record,
            mapping_sha256=mapping_sha,
            settings_sha256=_settings_hashes(request),
            run_mode=options.run_mode,
            test_only=test_only,
        )
        rec["status"] = "pending"
        rec["pending_reason"] = PENDING_STATUS
        path = pack / receipt_mod.RECEIPT_DIR / receipt_mod.receipt_filename(sig.backend, request.job_id)
        receipt_mod.write_receipt(path, rec)
        return MouthSetPending(
            f"{sig.backend}: pending, awaiting attended CC4 run; resume after the CC4 run "
            "(no retry, no fallback)",
            rec,
            path,
            backend=sig.backend,
            work_dir=sig.work_dir,
        )

    if pending_caps is not None:
        raise finish_pending(pending_caps)

    def render_attempt(name: str, attempt: int, work: Path):
        try:
            return _render_once(backends[name], name, effective_request, work, box_for)
        except _InternalStop as exc:
            if options.run_mode != "production":
                raise
            attempts.append({"backend": name, "attempt": attempt, "ok": False, "reason": str(exc)})
            caps[name] = evaluate_capability(name, exc.capabilities, request.license_record)
            raise finish_failure(
                f"{name} failed production "
                f"{'registry failure' if exc.kind == 'registry' else 'version rejection'} "
                f"({_reasons(caps[name])}); "
                "stopping without fallback"
            ) from exc

    prev_reason = ""
    rendered = None
    used = chosen
    # run chosen with retry
    last = ""
    for attempt, work in attempt_plan(chosen):
        try:
            rendered = render_attempt(chosen, attempt, work)
        except _PendingSignal as sig:
            raise finish_pending(sig) from sig
        except (_AttemptFailure, PostError) as exc:
            last = str(exc)
            attempts.append({"backend": chosen, "attempt": attempt, "ok": False, "reason": last})
            continue
        attempts.append({"backend": chosen, "attempt": attempt, "ok": True})
        if attempt > 1:
            fallbacks.append(
                {
                    "from": chosen,
                    "to": chosen,
                    "stage": "retry",
                    "reason": f"{chosen}: retry succeeded after: {prev_reason}",
                }
            )
        break
    else:
        errors.append(f"{chosen}: failed {MAX_ATTEMPTS} attempts; last failure: {last}")
        other = _other(chosen)
        if not options.allow_fallback:
            raise finish_failure(
                f"{chosen} failed after one retry; fallback disabled; stopping", used=None
            )
        if not caps[other].capable:
            raise finish_failure(
                f"{chosen} failed after one retry; {other} not capable ({_reasons(caps[other])}); "
                "stopping (never falling back to Midjourney or an AI editor)",
                used=None,
            )
        fallbacks.append(
            {
                "from": chosen,
                "to": other,
                "stage": "runtime",
                "reason": f"{chosen} failed after one retry ({last}); switching to {other}",
            }
        )
        used = other
        prev_reason = ""
        last2 = ""
        for attempt, work in attempt_plan(other):
            try:
                rendered = render_attempt(other, attempt, work)
            except _PendingSignal as sig:
                raise finish_pending(sig) from sig
            except (_AttemptFailure, PostError) as exc:
                last2 = str(exc)
                attempts.append({"backend": other, "attempt": attempt, "ok": False, "reason": last2})
                prev_reason = last2
                continue
            attempts.append({"backend": other, "attempt": attempt, "ok": True})
            if attempt > 1:
                fallbacks.append(
                    {
                        "from": other,
                        "to": other,
                        "stage": "retry",
                        "reason": f"{other}: retry succeeded after: {prev_reason}",
                    }
                )
            break
        else:
            errors.append(f"{other}: failed {MAX_ATTEMPTS} attempts; last failure: {last2}")
            raise finish_failure(f"both backends failed; stopping", used=None)
    if rendered is None:
        raise finish_failure("render produced no output", used=None)
    clear_pending(used)
    # record retry reason for the first backend: recompute from attempts
    _fix_retry_reasons(fallbacks, attempts)

    frames, box, qc, version, template_sha = rendered
    shapes = list(request.shapes)
    ref_shape = shapes[0]
    patches = {s: crop_patch(frames[s], box) for s in shapes}
    color: ColorMatch | None = None
    if options.color_reference is not None:
        try:
            reference = read_rgba_png(options.color_reference)
        except PostError as exc:
            raise finish_failure(f"color reference: {exc}", used=used)
        color = compute_color_match(patches[ref_shape], reference, reference_shape=ref_shape)
        patches = {s: apply_color_match(p, color) for s, p in patches.items()}

    line_match_receipt: dict[str, Any] | None = None
    if options.line_match is not None:
        try:
            patches = {s: apply_line_match(patches[s], options.line_match) for s in shapes}
            line_match_receipt = options.line_match.to_dict()
        except PostError as exc:
            raise finish_failure(f"line match: {exc}", used=used)

    mic_mask_bytes: bytes | None = None
    mic_mask_meta: dict[str, Any] | None = None
    if request.mic_variant:
        try:
            mask_arr, mic_mask_meta = build_mic_mask(box, source_path=options.mic_mask_source)
            mic_mask_bytes = encode_png(mask_arr)
        except PostError as exc:
            raise finish_failure(f"mic mask: {exc}", used=used)
    elif options.mic_mask_source is not None:
        raise finish_failure("mic_mask_source requires request.mic_variant=True", used=used)

    base_still_ref = None
    base_still_receipt = None
    base_size = None
    if options.base_still is not None:
        try:
            still = read_rgba_png(options.base_still)
        except PostError as exc:
            raise finish_failure(f"base still: {exc}", used=used)
        base_size = (int(still.shape[1]), int(still.shape[0]))
        try:
            rel = Path(options.base_still).resolve().relative_to(pack.resolve()).as_posix()
        except ValueError:
            raise finish_failure("base still must be inside the pack directory", used=used)
        # Manifest paths resolve against the directory holding mouth_set.json;
        # a base still outside that directory would need "..", which the frozen
        # schema forbids, so it is then recorded in the receipt only.
        manifest_dir = pack_writer.set_dir(
            pack, request.character_id, request.angle, bool(request.mic_variant)
        ).resolve()
        still_path = Path(options.base_still).resolve()
        if manifest_dir == still_path.parent or manifest_dir in still_path.parents:
            base_still_ref = (still_path.relative_to(manifest_dir).as_posix(), file_sha256(still_path))
        base_still_receipt = {"path": rel, "sha256": file_sha256(still_path)}
    try:
        anchors = register_anchors(
            box,
            mouth_center=options.mouth_center,
            coordinate_space=options.coordinate_space,
            base_still=base_still_ref,
            base_still_size=base_size,
            base_mouth_center=options.base_mouth_center,
        )
    except PostError as exc:
        raise finish_failure(f"anchors: {exc}", used=used)

    encoded = {s: encode_png(p) for s, p in patches.items()}
    license_ref = None
    if isinstance(request.license_record, Mapping):
        lr = request.license_record.get("license_ref")
        license_ref = lr if isinstance(lr, str) and lr.strip() else None
    switch_reasons = [f["reason"] for f in fallbacks if f.get("stage") != "retry"]
    try:
        written = pack_writer.write_mouth_set(
            pack,
            character_id=request.character_id,
            angle=request.angle,
            backend=used,
            patches=encoded,
            patch_size=(box.w, box.h),
            anchors=anchors,
            mic_variant=bool(request.mic_variant),
            backend_requested=options.backend,
            fallback_reason="; ".join(switch_reasons) or None,
            character_sha256=request.character_sha256,
            template_sha256=template_sha,
            mapping_sha256=mapping_sha,
            license_ref=license_ref,
            camera_id=options.camera_id,
            run_mode=options.run_mode,
            mic_mask=mic_mask_bytes,
        )
    except pack_writer.PackWriteError as exc:
        raise finish_failure(f"pack write refused: {exc}", used=used)

    outputs = [
        {
            "path": (written.set_dir / pack_writer.shape_filename(s)).relative_to(pack).as_posix(),
            "sha256": sha256_bytes(encoded[s]),
            "shape": s,
        }
        for s in sorted(encoded, key=pack_writer.shape_order)
    ]
    mic_mask_receipt: dict[str, Any] | None = None
    if mic_mask_bytes is not None and mic_mask_meta is not None:
        mask_rel = (written.set_dir / pack_writer.MIC_MASK_NAME).relative_to(pack).as_posix()
        mask_sha = sha256_bytes(mic_mask_bytes)
        outputs.append({"path": mask_rel, "sha256": mask_sha, "kind": "mic_mask"})
        mic_mask_receipt = {
            **mic_mask_meta,
            "path": mask_rel,
            "sha256": mask_sha,
            "patch_size": {"width": box.w, "height": box.h},
            "anchors": dict(anchors),
        }
    outputs.append(
        {
            "path": written.manifest_path.relative_to(pack).as_posix(),
            "sha256": sha256_bytes(written.manifest_path.read_bytes()),
        }
    )
    qc_out = dict(qc)
    qc_out["patch_size"] = {"width": box.w, "height": box.h}
    qc_out["color_match"] = color.to_dict() if color is not None else None
    qc_out["line_match"] = line_match_receipt
    qc_out["mic_mask"] = mic_mask_receipt
    qc_out["base_still"] = base_still_receipt
    versions = {k: v.software_version for k, v in caps.items()}
    if version is not None:
        versions[used] = version
    versions_full = {
        k: v.checks.get("software_version_full") or v.software_version for k, v in caps.items()
    }
    if used in versions_full and versions_full[used] is None and version is not None:
        versions_full[used] = version
    rec = receipt_mod.build_receipt(
        job_id=request.job_id,
        input_hash=input_hash,
        backend_requested=options.backend,
        backend_used=used,
        passed=True,
        errors=errors,
        fallbacks=fallbacks,
        attempts=attempts,
        capabilities={k: v.to_dict() for k, v in caps.items()},
        software_versions=versions,
        software_versions_full=versions_full,
        character_sha256=request.character_sha256,
        license_record=request.license_record,
        mapping_sha256=mapping_sha,
        settings_sha256=_settings_hashes(request),
        outputs=outputs,
        patch_boxes=[{**box.to_dict(), "shapes": sorted(shapes, key=pack_writer.shape_order)}],
        qc=qc_out,
        run_mode=options.run_mode,
        test_only=test_only,
    )
    receipt_path = pack / receipt_mod.RECEIPT_DIR / receipt_mod.receipt_filename(used, request.job_id)
    receipt_mod.write_receipt(receipt_path, rec)
    return MouthSetOutcome(
        backend_requested=options.backend,
        backend_used=used,
        manifest=written.manifest,
        manifest_path=written.manifest_path,
        receipt=rec,
        receipt_path=receipt_path,
        files=tuple(pack / o["path"] for o in outputs),
        fallbacks=tuple(fallbacks),
    )


def _fix_retry_reasons(fallbacks: list[dict[str, Any]], attempts: list[dict[str, Any]]) -> None:
    """Fill retry records with the failure reason of the first attempt."""
    for f in fallbacks:
        if f.get("stage") != "retry":
            continue
        name = f["from"]
        failed = [a for a in attempts if a["backend"] == name and not a["ok"]]
        if failed:
            f["reason"] = f"{name}: retry succeeded after: {failed[0]['reason']}"
