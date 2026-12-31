"""SkinProvider adapter layer (animepipe v0).

``SkinProvider`` is the pluggable protocol every Skinning backend implements.
``GrokImagineProvider`` is the low-cost testing provider for ``BlueprintRoute``:

* ``manual_handoff`` (DEFAULT, $0): compile a deterministic ``handoff_spec.json``
  (exact prompt, ordered ``<IMAGE_n>`` list, pinned frames, control mode, target
  resolution, surgical gap bridge). If LEO already dropped a clip at
  ``blueprint.manual_clip_path``, ingest it; otherwise report
  ``awaiting_manual_handoff``. No network, no spend.
* ``api_live`` (explicit opt-in): hard budget gate (``allow_paid`` and
  ``estimated_cost_usd <= max_cost_usd``), then requires ``XAI_API_KEY``. v0 ships no
  live transport, so it never performs a network call.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
import re
from pathlib import Path
import shutil
from typing import Any, Protocol, TypedDict, runtime_checkable

from animepipe.cache.dag_cache import contract_input_hash, hash_file

STAGE = "skinning"
EXECUTION_MODES = ("manual_handoff", "api_live")
DEFAULT_EXECUTION_MODE = "manual_handoff"

# Verified control modes (docs.grok.com, Dec 2026):
#   image_to_video   - `image` alone  -> native 1080p
#   pinned_keyframes - `image` + last_frame / keyframes / reference_images -> 720p ceiling
CONTROL_MODE_RESOLUTION = {"image_to_video": "1080p", "pinned_keyframes": "720p"}
MAX_REFERENCE_IMAGES = 14
MAX_MID_KEYFRAMES = 4
MAX_CLIP_SECONDS = 15.0
GAP_BRIDGE_MAX_S = 2.0


class ImageSlot(TypedDict):
    """Typed slot entry for an ordered reference/keyframe image."""

    slot: str
    path: str


class StageReceipt(TypedDict, total=False):
    """Canonical schema-valid StageReceipt shape."""

    shot_id: Any
    stage: str
    input_hash: str
    output_paths: list[str]
    output_hashes: list[str]
    stochastic: bool
    passed: bool
    errors: list[str]
    cost_usd: float
    fallback_audit: dict[str, Any]
    timestamp_utc: str


class SkinningReceipt(StageReceipt, total=False):
    """Full Skinning provider execution receipt."""

    status: str
    provider: str
    execution_mode: str
    control_mode: str
    target_resolution: str
    handoff_spec_path: str


@dataclass(frozen=True)
class ApiLiveBudgetCheck:
    """Validated, finite budget parameters for an opt-in api_live request."""

    allow_paid: bool
    max_cost_usd: float
    estimated_cost_usd: float


def _parse_finite_nonneg_float(value: Any, label: str, provider_label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PermissionError(
            f"api_live {provider_label} is blocked: {label} must be a finite non-negative number"
        )
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        raise PermissionError(
            f"api_live {provider_label} is blocked: {label} must be a finite non-negative number"
        ) from None
    if not math.isfinite(num) or num < 0.0:
        raise PermissionError(
            f"api_live {provider_label} is blocked: {label} must be a finite non-negative number"
        )
    return num


def validate_api_live_budget(
    contract: Mapping[str, Any], *, provider_label: str = "Skinning"
) -> ApiLiveBudgetCheck:
    """Enforce strict boolean allow_paid and finite non-negative cost bounds."""
    budget = contract.get("budget")
    budget_map = budget if isinstance(budget, Mapping) else {}
    bp = contract.get("blueprint")
    bp_map = bp if isinstance(bp, Mapping) else {}
    if budget_map.get("allow_paid", False) is not True:
        raise PermissionError(
            f"api_live {provider_label} is blocked: budget.allow_paid is false (free-only $0 default)"
        )
    raw_max = budget_map.get("max_cost_usd", 0.0)
    max_cost = 0.0 if raw_max is None else _parse_finite_nonneg_float(raw_max, "max_cost_usd", provider_label)
    est = budget_map.get("estimated_cost_usd", bp_map.get("estimated_cost_usd", contract.get("estimated_cost_usd")))
    if est is None:
        raise PermissionError(
            f"api_live {provider_label} is blocked: estimated_cost_usd is unknown; run a dry-run estimate first"
        )
    est_val = _parse_finite_nonneg_float(est, "estimated_cost_usd", provider_label)
    if est_val > max_cost:
        raise PermissionError(
            f"api_live {provider_label} is blocked: estimated_cost_usd {est_val} > max_cost_usd {max_cost}"
        )
    return ApiLiveBudgetCheck(allow_paid=True, max_cost_usd=max_cost, estimated_cost_usd=est_val)


@runtime_checkable
class SkinProvider(Protocol):
    """Pluggable Skinning backend."""

    name: str
    supported_control_modes: tuple[str, ...]

    def execute(self, contract: dict, output_dir: Path) -> dict: ...

_PROVIDER_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class ProviderCapabilities:
    """Static, lore-free description of one SkinProvider."""

    name: str
    supported_control_modes: tuple[str, ...]
    max_duration_sec: float
    supports_api_live: bool
    default_free_tier: bool
    notes: str = ""
    supported_models: tuple[str, ...] = ()
    max_reference_images: int | None = None
    max_keyframes: int | None = None
    supported_continuity_modes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _PROVIDER_NAME_RE.match(self.name):
            raise ValueError(
                f"invalid SkinProvider name {self.name!r}: use lowercase letters, digits and underscores"
            )
        modes = tuple(self.supported_control_modes)
        if not modes or not all(isinstance(m, str) and m for m in modes):
            raise ValueError("supported_control_modes must be a non-empty sequence of non-empty strings")
        object.__setattr__(self, "supported_control_modes", modes)
        if isinstance(self.max_duration_sec, bool):
            raise ValueError("max_duration_sec must be a finite number > 0")
        try:
            duration = float(self.max_duration_sec)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("max_duration_sec must be a finite number > 0") from None
        if not math.isfinite(duration) or not duration > 0:
            raise ValueError("max_duration_sec must be a finite number > 0")
        object.__setattr__(self, "max_duration_sec", duration)
        for field_name in ("supports_api_live", "default_free_tier"):
            if not isinstance(getattr(self, field_name), bool):
                raise ValueError(f"{field_name} must be a bool")
        if not isinstance(self.notes, str):
            raise ValueError("notes must be a string")
        for seq_field in ("supported_models", "supported_continuity_modes"):
            raw_seq = getattr(self, seq_field)
            if isinstance(raw_seq, (str, bytes)):
                raise ValueError(f"{seq_field} must be a sequence of strings, not a bare string")
            vals = tuple(raw_seq)
            if not all(isinstance(v, str) and v for v in vals):
                raise ValueError(f"{seq_field} must contain non-empty strings")
            object.__setattr__(self, seq_field, vals)
        for int_field in ("max_reference_images", "max_keyframes"):
            val = getattr(self, int_field)
            if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
                raise ValueError(f"{int_field} must be a non-negative int or None")



def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _receipt(shot_id: Any, input_hash: str = "", **fields: Any) -> dict:
    base: dict[str, Any] = {
        "shot_id": shot_id,
        "stage": STAGE,
        "input_hash": input_hash,
        "output_paths": [],
        "output_hashes": [],
        "stochastic": True,
        "passed": False,
        "errors": [],
        "cost_usd": 0.0,
        "timestamp_utc": _now_utc(),
    }
    base.update(fields)
    return base




def _as_path(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("path")
    if isinstance(value, (str, Path)) and str(value):
        return str(value)
    return None


def validate_seed(seed: Any) -> Any:
    """Return the seed unchanged, or raise ValueError if it cannot be written as JSON.

    NaN/Inf floats (also nested ones) and non-JSON values are rejected at compile
    time so a handoff spec or bundle is never partially written.
    """
    try:
        json.dumps(seed, allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError("seed must be a finite JSON value") from None
    return seed


def finite_timestamp(value: Any) -> float:
    """Parse a keyframe timestamp_s; reject bool, non-numeric and non-finite values."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("keyframe timestamp_s must be a finite number")
    try:
        ts = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("keyframe timestamp_s must be a finite number") from None
    if not math.isfinite(ts):
        raise ValueError("keyframe timestamp_s must be a finite number")
    return ts


def portable_media_path(path: str | Path) -> str:
    """Portable relative media path for handoff specs (no absolute host prefix).

    Delegates to kling_provider.portable_relative_path (lazy import: that module
    imports this one).
    """
    from animepipe.skinning.kling_provider import portable_relative_path

    return portable_relative_path(path)


def is_symlink_path(path: str | Path) -> bool:
    """True if path itself is a symlink (never followed)."""
    try:
        return Path(path).is_symlink()
    except (OSError, ValueError):
        return False


def infer_grok_control_mode(contract: dict) -> str:
    """Return Grok Imagine's control mode, inferring it when the shot omits one.

    ``blueprint.control_mode`` wins, then a top-level ``control_mode``. When both
    are omitted, ``pinned_keyframes`` is used if ``last_frame``, ``keyframes``,
    or ``reference_images`` is present; otherwise ``image_to_video``.
    """
    bp = contract.get("blueprint") if isinstance(contract.get("blueprint"), dict) else {}
    mode = bp.get("control_mode") or contract.get("control_mode")
    if mode is None:
        pinned = bp.get("last_frame") or bp.get("keyframes") or bp.get("reference_images")
        mode = "pinned_keyframes" if pinned else "image_to_video"
    return str(mode)


class GrokImagineProvider:
    """Grok Imagine ``SkinProvider`` (grok-imagine-video-1.5 for BlueprintRoute video)."""

    name = "grok_imagine"
    supported_control_modes: tuple[str, ...] = ("image_to_video", "pinned_keyframes")
    video_model = "grok-imagine-video-1.5"
    image_model = "grok-imagine-image-2.0"

    # ------------------------------------------------------------------ #
    # Spec compilation
    # ------------------------------------------------------------------ #
    def resolve_control_mode(self, contract: dict) -> str:
        mode = infer_grok_control_mode(contract)
        if mode not in self.supported_control_modes:
            raise ValueError(
                f"{self.name} does not support control_mode {mode!r}; "
                f"supported: {self.supported_control_modes}"
            )
        return mode

    def compile_handoff_spec(self, contract: dict) -> dict:
        """Build the deterministic manual-handoff spec (pure function of the contract)."""
        bp = dict(contract.get("blueprint") or {})
        control_mode = self.resolve_control_mode(contract)

        first = _as_path(bp.get("image")) or _as_path(bp.get("hero_frame")) or _as_path(
            contract.get("hero_frame")
        )
        last = _as_path(bp.get("last_frame"))
        hero_frames = bp.get("hero_frames") or contract.get("hero_frames")
        if last is None and isinstance(hero_frames, (list, tuple)) and len(hero_frames) >= 2:
            last = _as_path(hero_frames[-1])
            if first is None:
                first = _as_path(hero_frames[0])
        keyframes_in = bp.get("keyframes") or []
        refs_in = bp.get("reference_images") or contract.get("reference_images") or []

        keyframes = []
        for kf in keyframes_in:
            p = _as_path(kf.get("image")) if isinstance(kf, dict) and "image" in kf else _as_path(kf)
            if p is None:
                continue
            entry: dict[str, Any] = {"path": p}
            if isinstance(kf, dict) and "timestamp_s" in kf:
                entry["timestamp_s"] = finite_timestamp(kf["timestamp_s"])
            keyframes.append(entry)
        refs = [p for p in (_as_path(r) for r in refs_in) if p is not None]

        if control_mode == "image_to_video":
            # Single-image mode: any pin/ref would silently switch to Reference-to-Video (720p).
            last, keyframes, refs = None, [], []
        if len(keyframes) > MAX_MID_KEYFRAMES:
            raise ValueError(f"at most {MAX_MID_KEYFRAMES} mid-video keyframes are supported")

        # Ordered <IMAGE_n> list: first frame, last frame, mid keyframes, then references.
        ordered: list[str] = []
        for p in [first, last, *[k["path"] for k in keyframes], *refs]:
            if p is not None and p not in ordered:
                ordered.append(p)
        if len(ordered) > MAX_REFERENCE_IMAGES:
            raise ValueError(f"at most {MAX_REFERENCE_IMAGES} images (<IMAGE_0>..<IMAGE_13>)")
        # Portable media names: keep relative inputs, reduce absolute host paths to
        # their portable relative form (basename), matching kling/seedance/runway.
        portable = {q: portable_media_path(q) for q in ordered}
        image_index = {q: f"<IMAGE_{i}>" for i, q in enumerate(ordered)}

        gap = bp.get("gap_bridge_s", contract.get("gap_bridge_s"))
        duration = bp.get("duration_s", contract.get("duration_s"))
        if gap is not None:
            if isinstance(gap, bool):
                raise ValueError("gap_bridge_s must be a finite number")
            gap = float(gap)
            if not math.isfinite(gap) or not (0 < gap <= GAP_BRIDGE_MAX_S):
                raise ValueError(f"gap_bridge_s must be within (0, {GAP_BRIDGE_MAX_S}]")
            duration = gap
        if duration is not None:
            if isinstance(duration, bool):
                raise ValueError("duration_s must be a finite number")
            dur_val = float(duration)
            if not math.isfinite(dur_val) or dur_val <= 0:
                raise ValueError("duration_s must be a finite positive number")
            if dur_val > MAX_CLIP_SECONDS:
                raise ValueError(f"clip duration exceeds {MAX_CLIP_SECONDS}s model limit")
            duration = dur_val

        prompt = bp.get("prompt") or contract.get("prompt") or ""
        spec: dict[str, Any] = {
            "shot_id": contract.get("shot_id"),
            "provider": self.name,
            "model": self.video_model,
            "execution_mode": DEFAULT_EXECUTION_MODE,
            "control_mode": control_mode,
            "target_resolution": CONTROL_MODE_RESOLUTION[control_mode],
            "prompt": str(prompt),
            "images": [{"slot": image_index[q], "path": portable[q]} for q in ordered],
            "image": image_index.get(first) if first else None,
            "image_path": portable[first] if first else None,
            "last_frame": image_index.get(last) if last else None,
            "last_frame_path": portable[last] if last else None,
            "keyframes": [
                {**({"timestamp_s": k["timestamp_s"]} if "timestamp_s" in k else {}),
                 "slot": image_index[k["path"]], "path": portable[k["path"]]}
                for k in keyframes
            ],
            "reference_images": [{"slot": image_index[q], "path": portable[q]} for q in refs],
            "duration_s": float(duration) if duration is not None else None,
            "gap_bridge_s": gap,
            "seed": validate_seed(contract.get("seed")),
            "cost_usd": 0.0,
            "instructions": (
                "Run this spec manually in the grok.com/imagine UI, download the clip, set "
                "blueprint.manual_clip_path to the downloaded file, and re-run Skinning to ingest it."
            ),
        }
        return spec

    @staticmethod
    def write_handoff_spec(spec: dict, output_dir: Path) -> Path:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / "handoff_spec.json"
        path.write_text(json.dumps(spec, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
        return path

    # ------------------------------------------------------------------ #
    # Execution
    # ------------------------------------------------------------------ #
    def execute(self, contract: dict, output_dir: Path) -> dict:
        output_dir = Path(output_dir)
        shot_id = contract.get("shot_id")
        bp = contract.get("blueprint") or {}
        execution_mode = (
            bp.get("execution_mode")
            or (contract.get("skinning") or {}).get("execution_mode")
            or contract.get("execution_mode")
            or DEFAULT_EXECUTION_MODE
        )
        if execution_mode not in EXECUTION_MODES:
            return _receipt(shot_id, contract_input_hash(contract), errors=[f"unknown execution_mode {execution_mode!r}"],
                            status="invalid_execution_mode", provider=self.name)
        try:
            control_mode = self.resolve_control_mode(contract)
        except ValueError as exc:
            return _receipt(shot_id, contract_input_hash(contract), errors=[str(exc)], status="unsupported_control_mode",
                            provider=self.name, execution_mode=execution_mode)

        if execution_mode == "api_live":
            return self._execute_api_live(contract, output_dir, control_mode)
        return self._execute_manual_handoff(contract, output_dir, control_mode)

    def _execute_manual_handoff(self, contract: dict, output_dir: Path, control_mode: str) -> dict:
        shot_id = contract.get("shot_id")
        bp = contract.get("blueprint") or {}
        try:
            spec = self.compile_handoff_spec(contract)
        except (ValueError, OverflowError) as exc:
            return _receipt(shot_id, contract_input_hash(contract), errors=[str(exc)], status="invalid_blueprint",
                            provider=self.name, execution_mode=DEFAULT_EXECUTION_MODE)
        spec_path = self.write_handoff_spec(spec, output_dir)
        common = dict(
            provider=self.name,
            execution_mode=DEFAULT_EXECUTION_MODE,
            control_mode=control_mode,
            target_resolution=CONTROL_MODE_RESOLUTION[control_mode],
            # Portable: receipts record names relative to output_dir, never host paths
            # (matches kling/seedance/runway).
            handoff_spec_path=spec_path.name,
        )
        clip = _as_path(bp.get("manual_clip_path"))
        if clip is not None and not is_symlink_path(clip) and Path(clip).is_file():
            safe_shot = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(shot_id or "shot")).strip(".") or "shot"
            dest = output_dir / f"{safe_shot}_skinned.mp4"
            if Path(clip).resolve() != dest.resolve():
                shutil.copyfile(clip, dest)
            return _receipt(
            shot_id, contract_input_hash(contract),
                output_paths=[dest.name],
                output_hashes=[hash_file(dest)],
                passed=True,
                status="ingested_manual_clip",
                **common,
            )
        clip_name = None if clip is None else Path(str(clip).replace("\\", "/")).name
        errors = [] if clip is None else [f"manual_clip_path not found: {clip_name}"]
        return _receipt(
            shot_id, contract_input_hash(contract),
            passed=False,
            status="awaiting_manual_handoff",
            errors=errors,
            output_paths=[spec_path.name],
            output_hashes=[hash_file(spec_path)],
            **common,
        )

    def _execute_api_live(self, contract: dict, output_dir: Path, control_mode: str) -> dict:
        shot_id = contract.get("shot_id")
        validate_api_live_budget(contract, provider_label="Skinning")
        if not os.environ.get("XAI_API_KEY", "").strip():
            return _receipt(
            shot_id, contract_input_hash(contract), status="missing_api_key", provider=self.name, execution_mode="api_live",
                control_mode=control_mode, errors=["XAI_API_KEY is not set; no request was made"],
            )
        # v0 deliberately ships no live HTTP transport: never spend without an explicit,
        # reviewed integration. Report instead of calling the network.
        return _receipt(
            shot_id, contract_input_hash(contract), status="api_live_not_implemented_v0", provider=self.name,
            execution_mode="api_live", control_mode=control_mode,
            errors=["api_live transport is not enabled in v0; use manual_handoff"],
        )


STAGE_RECEIPT_FIELDS = (
    "shot_id", "stage", "input_hash", "output_paths", "output_hashes", "stochastic",
    "passed", "errors", "cost_usd", "fallback_audit", "timestamp_utc",
)


def to_stage_receipt(receipt: dict, fallback_audit: dict | None = None) -> dict:
    """Project a Skinning result onto the schema-valid StageReceipt fields.

    Provider details (status, handoff_spec_path, control_mode, ...) stay in the full
    result dict; only canonical StageReceipt fields are kept here.
    """
    out = {k: receipt[k] for k in STAGE_RECEIPT_FIELDS if k in receipt}
    if fallback_audit is not None:
        out["fallback_audit"] = dict(fallback_audit)
    return out
