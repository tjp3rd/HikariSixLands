"""Kling AI secondary `SkinProvider` comparator (animepipe v0).

Kling AI sits behind the same `SkinProvider` protocol as the primary provider and
is only wired into runs when a Kling surface is explicitly approved. It declares
the Kling-oriented `ControlMode`s (`ref_image`, `start_end_frame`,
`video_to_video`, `motion_control`) and fails fast with `ValueError` on any
other mode.

* `manual_handoff` (DEFAULT, $0): compile a deterministic, portable
  `kling_handoff_spec.json` whose media paths are relative only. If a clip was
  already produced manually and recorded at `blueprint.manual_clip_path` (or via
  `ingest_clip`), copy it in; otherwise report `awaiting_manual_handoff`.
  No network, no spend.
* `api_live` (explicit opt-in): raises `PermissionError` whenever
  `budget.allow_paid` is not true, and also when the estimate is unknown or
  exceeds `budget.max_cost_usd`. v0 ships no live transport, so no network call
  is ever made.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from animepipe.cache.dag_cache import contract_input_hash, hash_bytes, hash_file
from animepipe.skinning.provider import SkinProvider

STAGE = "skinning"
PROVIDER_NAME = "kling"
EXECUTION_MODES = ("manual_handoff", "api_live")
DEFAULT_EXECUTION_MODE = "manual_handoff"
HANDOFF_SPEC_FILENAME = "kling_handoff_spec.json"
SUPPORTED_CONTROL_MODES: tuple[str, ...] = (
    "ref_image",
    "start_end_frame",
    "video_to_video",
    "motion_control",
)
GAP_BRIDGE_MIN_S = 0.5
GAP_BRIDGE_MAX_S = 2.0

STAGE_RECEIPT_FIELDS = (
    "shot_id", "stage", "input_hash", "output_paths", "output_hashes", "stochastic",
    "passed", "errors", "cost_usd", "fallback_audit", "timestamp_utc",
)

__all__ = [
    "DEFAULT_EXECUTION_MODE",
    "EXECUTION_MODES",
    "HANDOFF_SPEC_FILENAME",
    "KlingProvider",
    "STAGE",
    "STAGE_RECEIPT_FIELDS",
    "SUPPORTED_CONTROL_MODES",
    "portable_relative_path",
    "to_stage_receipt",
]


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _receipt(shot_id: Any, input_hash: str = "", **fields: Any) -> dict[str, Any]:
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


def portable_relative_path(path: str | Path, base_dir: str | Path | None = None) -> str:
    """Return `path` as a portable POSIX relative path.

    Relative inputs are normalized (backslashes to slashes, `.` segments dropped).
    Absolute inputs are made relative to `base_dir` when given, otherwise reduced
    to their file name, so no absolute or machine-specific prefix is emitted.
    Raises `ValueError` if the result would be empty or escape upward via `..`.
    """
    raw = str(path).replace("\\", "/")
    if not raw:
        raise ValueError("empty path cannot be made portable")
    is_abs = PurePosixPath(raw).is_absolute() or PureWindowsPath(str(path)).is_absolute()
    if is_abs:
        if base_dir is not None:
            try:
                raw = os.path.relpath(str(path), str(base_dir)).replace(os.sep, "/")
            except ValueError:
                raw = PurePosixPath(raw).name
            if PurePosixPath(raw).is_absolute() or raw.startswith("../") or raw == "..":
                raw = PurePosixPath(str(path).replace("\\", "/")).name
        else:
            raw = PurePosixPath(raw).name or PureWindowsPath(str(path)).name
    parts = [p for p in PurePosixPath(raw).parts if p not in ("", ".")]
    if not parts:
        raise ValueError(f"path {str(path)!r} has no portable relative form")
    if parts[0] == "..":
        raise ValueError(f"path {str(path)!r} escapes upward and is not portable")
    return "/".join(parts)


def to_stage_receipt(receipt: dict, fallback_audit: dict | None = None) -> dict[str, Any]:
    """Project a Kling Skinning result onto the schema-valid StageReceipt fields.

    Provider details (`status`, `handoff_spec_path`, `control_mode`, ...) stay in
    the full result dict; only canonical StageReceipt fields are kept here.
    """
    out = {k: receipt[k] for k in STAGE_RECEIPT_FIELDS if k in receipt}
    if fallback_audit is not None:
        out["fallback_audit"] = dict(fallback_audit)
    return out


class KlingProvider:
    """Kling AI `SkinProvider` (secondary comparator behind the shared protocol)."""

    name = PROVIDER_NAME
    supported_control_modes: tuple[str, ...] = SUPPORTED_CONTROL_MODES

    def __init__(self, path_base: str | Path | None = None) -> None:
        """`path_base` is the directory absolute media paths are made relative to."""
        self.path_base = Path(path_base) if path_base is not None else None

    # ------------------------------------------------------------------ #
    # Spec compilation
    # ------------------------------------------------------------------ #
    def resolve_control_mode(self, contract: dict) -> str:
        """Return the declared Kling control mode or raise `ValueError`."""
        bp = contract.get("blueprint") or {}
        mode = bp.get("control_mode") or contract.get("control_mode")
        if mode not in self.supported_control_modes:
            raise ValueError(
                f"{self.name} does not support control_mode {mode!r}; "
                f"supported: {self.supported_control_modes}"
            )
        return str(mode)

    def _portable(self, value: Any, base_dir: Path | None) -> str | None:
        p = _as_path(value)
        if p is None:
            return None
        return portable_relative_path(p, base_dir if base_dir is not None else self.path_base)

    def compile_handoff_spec(self, contract: dict, base_dir: str | Path | None = None) -> dict:
        """Build the deterministic, portable manual-handoff spec (pure function of inputs)."""
        base = Path(base_dir) if base_dir is not None else None
        bp = dict(contract.get("blueprint") or {})
        control_mode = self.resolve_control_mode(contract)

        start = self._portable(bp.get("image"), base) or self._portable(bp.get("hero_frame"), base) \
            or self._portable(contract.get("hero_frame"), base)
        end = self._portable(bp.get("last_frame"), base)
        hero_frames = bp.get("hero_frames") or contract.get("hero_frames")
        if isinstance(hero_frames, (list, tuple)) and len(hero_frames) >= 2:
            if start is None:
                start = self._portable(hero_frames[0], base)
            if end is None:
                end = self._portable(hero_frames[-1], base)

        refs_in = bp.get("reference_images") or contract.get("reference_images") or []
        refs = [p for p in (self._portable(r, base) for r in refs_in) if p is not None]

        keyframes: list[dict[str, Any]] = []
        for kf in bp.get("keyframes") or []:
            src = kf.get("image") if isinstance(kf, dict) and "image" in kf else kf
            p = self._portable(src, base)
            if p is None:
                continue
            entry: dict[str, Any] = {"path": p}
            if isinstance(kf, dict) and "timestamp_s" in kf:
                entry["timestamp_s"] = float(kf["timestamp_s"])
            keyframes.append(entry)

        source_video = None
        for key in ("source_video", "reference_video", "motion_video", "control_video"):
            source_video = self._portable(bp.get(key), base) or self._portable(contract.get(key), base)
            if source_video is not None:
                break

        gap = bp.get("gap_bridge_s", contract.get("gap_bridge_s"))
        duration = bp.get("duration_s", contract.get("duration_s"))
        if gap is not None:
            gap = float(gap)
            if not (GAP_BRIDGE_MIN_S <= gap <= GAP_BRIDGE_MAX_S):
                raise ValueError(f"gap_bridge_s must be within [{GAP_BRIDGE_MIN_S}, {GAP_BRIDGE_MAX_S}]")
            duration = gap

        spec: dict[str, Any] = {
            "shot_id": contract.get("shot_id"),
            "provider": self.name,
            "execution_mode": DEFAULT_EXECUTION_MODE,
            "control_mode": control_mode,
            "prompt": str(bp.get("prompt") or contract.get("prompt") or ""),
            "start_frame_path": start,
            "end_frame_path": end if control_mode == "start_end_frame" else None,
            "reference_images": refs,
            "keyframes": keyframes,
            "source_video_path": source_video if control_mode in ("video_to_video", "motion_control") else None,
            "duration_s": float(duration) if duration is not None else None,
            "gap_bridge_s": gap,
            "seed": contract.get("seed"),
            "cost_usd": 0.0,
            "instructions": (
                "Run this spec manually in the Kling AI interface, download the clip, set "
                "blueprint.manual_clip_path to the downloaded file, and re-run Skinning to ingest it."
            ),
        }
        return spec

    @staticmethod
    def write_handoff_spec(spec: dict, output_dir: Path) -> Path:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / HANDOFF_SPEC_FILENAME
        path.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return path

    # ------------------------------------------------------------------ #
    # Clip ingest
    # ------------------------------------------------------------------ #
    def ingest_clip(
        self,
        clip_path: str | Path,
        output_dir: str | Path,
        shot_id: str,
        contract: dict | None = None,
        control_mode: str | None = None,
    ) -> dict[str, Any]:
        """Copy a manually produced clip into `output_dir` and return a $0 result dict.

        Output paths are recorded relative to `output_dir` (portable).
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        src = Path(clip_path)
        if contract is not None:
            input_hash = contract_input_hash(contract)
        elif src.is_file():
            input_hash = hash_file(src)
        else:
            input_hash = hash_bytes(str(shot_id).encode("utf-8"))
        common: dict[str, Any] = {"provider": self.name, "execution_mode": DEFAULT_EXECUTION_MODE}
        if control_mode is not None:
            common["control_mode"] = control_mode
        if not src.is_file():
            return _receipt(shot_id, input_hash, status="manual_clip_missing",
                            errors=[f"manual clip not found: {portable_relative_path(src)}"], **common)
        safe_shot = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(shot_id or "shot")).strip(".") or "shot"
        dest_name = f"{safe_shot}_skinned{src.suffix or '.mp4'}"
        dest = output_dir / dest_name
        if src.resolve() != dest.resolve():
            shutil.copyfile(src, dest)
        return _receipt(
            shot_id, input_hash,
            output_paths=[dest_name],
            output_hashes=[hash_file(dest)],
            passed=True,
            status="ingested_manual_clip",
            **common,
        )

    # ------------------------------------------------------------------ #
    # Execution
    # ------------------------------------------------------------------ #
    @staticmethod
    def _execution_mode(contract: dict) -> str:
        bp = contract.get("blueprint") or {}
        return str(
            bp.get("execution_mode")
            or (contract.get("skinning") or {}).get("execution_mode")
            or contract.get("execution_mode")
            or DEFAULT_EXECUTION_MODE
        )

    def execute(self, contract: dict, output_dir: Path) -> dict:
        """Run Skinning for `contract`; unsupported control modes raise `ValueError`."""
        output_dir = Path(output_dir)
        shot_id = contract.get("shot_id")
        execution_mode = self._execution_mode(contract)
        if execution_mode not in EXECUTION_MODES:
            return _receipt(shot_id, contract_input_hash(contract),
                            errors=[f"unknown execution_mode {execution_mode!r}"],
                            status="invalid_execution_mode", provider=self.name)
        control_mode = self.resolve_control_mode(contract)
        if execution_mode == "api_live":
            return self._execute_api_live(contract, control_mode)
        return self._execute_manual_handoff(contract, output_dir, control_mode)

    def _execute_manual_handoff(self, contract: dict, output_dir: Path, control_mode: str) -> dict:
        shot_id = contract.get("shot_id")
        bp = contract.get("blueprint") or {}
        try:
            spec = self.compile_handoff_spec(contract, base_dir=output_dir)
        except ValueError as exc:
            return _receipt(shot_id, contract_input_hash(contract), errors=[str(exc)],
                            status="invalid_blueprint", provider=self.name,
                            execution_mode=DEFAULT_EXECUTION_MODE, control_mode=control_mode)
        spec_path = self.write_handoff_spec(spec, output_dir)
        common: dict[str, Any] = dict(
            provider=self.name,
            execution_mode=DEFAULT_EXECUTION_MODE,
            control_mode=control_mode,
            handoff_spec_path=HANDOFF_SPEC_FILENAME,
        )
        clip = _as_path(bp.get("manual_clip_path"))
        if clip is not None and Path(clip).is_file():
            result = self.ingest_clip(clip, output_dir, str(shot_id), contract, control_mode)
            result.update(common)
            return result
        errors = [] if clip is None else [f"manual_clip_path not found: {portable_relative_path(clip)}"]
        return _receipt(
            shot_id, contract_input_hash(contract),
            passed=False,
            status="awaiting_manual_handoff",
            errors=errors,
            output_paths=[HANDOFF_SPEC_FILENAME],
            output_hashes=[hash_file(spec_path)],
            **common,
        )

    def _execute_api_live(self, contract: dict, control_mode: str) -> dict:
        shot_id = contract.get("shot_id")
        budget = contract.get("budget") or {}
        bp = contract.get("blueprint") or {}
        if not budget.get("allow_paid", False):
            raise PermissionError(
                "api_live Kling Skinning is blocked: budget.allow_paid is false (free-only $0 default)"
            )
        max_cost = float(budget.get("max_cost_usd", 0.0) or 0.0)
        est = budget.get("estimated_cost_usd", bp.get("estimated_cost_usd", contract.get("estimated_cost_usd")))
        if est is None:
            raise PermissionError(
                "api_live Kling Skinning is blocked: estimated_cost_usd is unknown; run a dry-run estimate first"
            )
        if float(est) > max_cost:
            raise PermissionError(
                f"api_live Kling Skinning is blocked: estimated_cost_usd {float(est)} > max_cost_usd {max_cost}"
            )
        # v0 deliberately ships no live transport: never spend and never call the network.
        return _receipt(
            shot_id, contract_input_hash(contract), status="api_live_not_implemented_v0",
            provider=self.name, execution_mode="api_live", control_mode=control_mode,
            errors=["api_live transport is not enabled in v0; use manual_handoff"],
        )


def _assert_protocol() -> None:
    assert isinstance(KlingProvider(), SkinProvider)


_assert_protocol()
