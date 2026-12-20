"""SkinProvider adapter layer (animepipe v0).

``SkinProvider`` is the pluggable protocol every Skinning backend implements.
``GrokImagineProvider`` is the v0 primary provider for ``BlueprintRoute``:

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

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from animepipe.cache.dag_cache import contract_input_hash, hash_file
from typing import Any, Protocol, runtime_checkable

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


@runtime_checkable
class SkinProvider(Protocol):
    """Pluggable Skinning backend."""

    name: str
    supported_control_modes: tuple[str, ...]

    def execute(self, contract: dict, output_dir: Path) -> dict: ...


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
        bp = contract.get("blueprint") or {}
        mode = bp.get("control_mode") or contract.get("control_mode")
        if mode is None:
            pinned = bp.get("last_frame") or bp.get("keyframes") or bp.get("reference_images")
            mode = "pinned_keyframes" if pinned else "image_to_video"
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
                entry["timestamp_s"] = float(kf["timestamp_s"])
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
        image_index = {p: f"<IMAGE_{i}>" for i, p in enumerate(ordered)}

        gap = bp.get("gap_bridge_s", contract.get("gap_bridge_s"))
        duration = bp.get("duration_s", contract.get("duration_s"))
        if gap is not None:
            gap = float(gap)
            if not (0 < gap <= GAP_BRIDGE_MAX_S):
                raise ValueError(f"gap_bridge_s must be within (0, {GAP_BRIDGE_MAX_S}]")
            duration = gap
        if duration is not None and float(duration) > MAX_CLIP_SECONDS:
            raise ValueError(f"clip duration exceeds {MAX_CLIP_SECONDS}s model limit")

        prompt = bp.get("prompt") or contract.get("prompt") or ""
        spec: dict[str, Any] = {
            "shot_id": contract.get("shot_id"),
            "provider": self.name,
            "model": self.video_model,
            "execution_mode": DEFAULT_EXECUTION_MODE,
            "control_mode": control_mode,
            "target_resolution": CONTROL_MODE_RESOLUTION[control_mode],
            "prompt": str(prompt),
            "images": [{"slot": image_index[p], "path": p} for p in ordered],
            "image": image_index.get(first) if first else None,
            "image_path": first,
            "last_frame": image_index.get(last) if last else None,
            "last_frame_path": last,
            "keyframes": [
                {**({"timestamp_s": k["timestamp_s"]} if "timestamp_s" in k else {}),
                 "slot": image_index[k["path"]], "path": k["path"]}
                for k in keyframes
            ],
            "reference_images": [{"slot": image_index[p], "path": p} for p in refs],
            "duration_s": float(duration) if duration is not None else None,
            "gap_bridge_s": gap,
            "seed": contract.get("seed"),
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
        path.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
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
        except ValueError as exc:
            return _receipt(shot_id, contract_input_hash(contract), errors=[str(exc)], status="invalid_blueprint",
                            provider=self.name, execution_mode=DEFAULT_EXECUTION_MODE)
        spec_path = self.write_handoff_spec(spec, output_dir)
        common = dict(
            provider=self.name,
            execution_mode=DEFAULT_EXECUTION_MODE,
            control_mode=control_mode,
            target_resolution=CONTROL_MODE_RESOLUTION[control_mode],
            handoff_spec_path=str(spec_path),
        )
        clip = _as_path(bp.get("manual_clip_path"))
        if clip is not None and Path(clip).is_file():
            safe_shot = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(shot_id or "shot")).strip(".") or "shot"
            dest = output_dir / f"{safe_shot}_skinned.mp4"
            if Path(clip).resolve() != dest.resolve():
                shutil.copyfile(clip, dest)
            return _receipt(
            shot_id, contract_input_hash(contract),
                output_paths=[str(dest)],
                output_hashes=[hash_file(dest)],
                passed=True,
                status="ingested_manual_clip",
                **common,
            )
        errors = [] if clip is None else [f"manual_clip_path not found: {clip}"]
        return _receipt(
            shot_id, contract_input_hash(contract),
            passed=False,
            status="awaiting_manual_handoff",
            errors=errors,
            output_paths=[str(spec_path)],
            output_hashes=[hash_file(spec_path)],
            **common,
        )

    def _execute_api_live(self, contract: dict, output_dir: Path, control_mode: str) -> dict:
        shot_id = contract.get("shot_id")
        budget = contract.get("budget") or {}
        bp = contract.get("blueprint") or {}
        if not budget.get("allow_paid", False):
            raise PermissionError(
                "api_live Skinning is blocked: budget.allow_paid is false (free-only $0 default)"
            )
        max_cost = float(budget.get("max_cost_usd", 0.0) or 0.0)
        est = budget.get("estimated_cost_usd", bp.get("estimated_cost_usd", contract.get("estimated_cost_usd")))
        if est is None:
            raise PermissionError(
                "api_live Skinning is blocked: estimated_cost_usd is unknown; run a dry-run estimate first"
            )
        if float(est) > max_cost:
            raise PermissionError(
                f"api_live Skinning is blocked: estimated_cost_usd {float(est)} > max_cost_usd {max_cost}"
            )
        if not os.environ.get("XAI_API_KEY"):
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
