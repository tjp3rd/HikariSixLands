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
import math
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from animepipe.cache.dag_cache import contract_input_hash, hash_bytes, hash_file
from animepipe.skinning.provider import (
    SkinProvider,
    finite_timestamp,
    is_symlink_path,
    validate_api_live_budget,
    validate_seed,
)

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

KLING_MODELS: tuple[str, ...] = ("kling-4.0", "kling-4.5-preview", "kling-3.0", "kling-2.6")
DEFAULT_KLING_MODEL = "kling-4.0"
DEPRECATED_KLING_4X_FIELDS: tuple[str, ...] = (
    "negative_prompt",
    "cfg_scale",
    "seed",
    "camera_control",
    "mode",
)
KLING_40_MIN_DURATION_S = 3.0
KLING_40_MAX_DURATION_S = 30.0
KLING_40_MAX_TOTAL_REFS = 15
KLING_40_MAX_IMAGE_REFS = 10
KLING_40_MAX_VIDEO_REFS = 5
KLING_40_MAX_VIDEO_DURATION_S = 30.0
KLING_40_MAX_ELEMENTS = 7
KLING_40_MAX_KEYFRAMES = 10
KLING_45_MIN_DURATION_S = 3.0
KLING_45_MAX_DURATION_S = 45.0
KLING_45_CONVERSION_WINDOW_DAYS = 14

_PHASE2_TRIGGER_KEYS = (
    "camera_continuity_mode", "screen_direction_lock", "kinetic_signature",
    "acoustic_signature", "audio_mode", "native_audio_post_policy", "allow_fog",
)
_KLING_4X_BP_KEYS = (
    "model", "elements", "feature_video", "base_video",
    "reference_board", "conversion_target", "draft_task_id",
)


def validate_kling_request_payload(payload: dict[str, Any], model: str) -> None:
    """Fail-closed guard: reject any deprecated 4.0/4.5 field in a Kling request payload."""
    if model in ("kling-4.0", "kling-4.5-preview"):
        bad = [k for k in DEPRECATED_KLING_4X_FIELDS if k in payload]
        if bad:
            raise ValueError(f"{model} forbids deprecated API fields: {', '.join(bad)}")


def _parse_utc(ts: str) -> datetime:
    cleaned = str(ts).strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_kling_45_conversion_payload(
    draft_task_id: str,
    draft_created_utc: str,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Build a 480p Draft -> 1080p no-reprompt conversion payload (14-day window enforced)."""
    tid = str(draft_task_id or "").strip()
    if not tid:
        raise ValueError("draft_task_id is required for kling-4.5-preview 1080p conversion")
    created = _parse_utc(draft_created_utc)
    now = now_utc.astimezone(timezone.utc) if now_utc is not None else datetime.now(timezone.utc)
    age = now - created
    if age < timedelta(0) or age > timedelta(days=KLING_45_CONVERSION_WINDOW_DAYS):
        raise ValueError(
            f"kling-4.5-preview 1080p conversion window expired (must be within {KLING_45_CONVERSION_WINDOW_DAYS} days)"
        )
    payload: dict[str, Any] = {
        "model": "kling-4.5-preview",
        "action": "convert_480p_to_1080p",
        "draft_task_id": tid,
        "target_resolution": "1080p",
        "reprompt": False,
    }
    validate_kling_request_payload(payload, "kling-4.5-preview")
    return payload

STAGE_RECEIPT_FIELDS = (
    "shot_id", "stage", "input_hash", "output_paths", "output_hashes", "stochastic",
    "passed", "errors", "cost_usd", "fallback_audit", "timestamp_utc",
)

__all__ = [
    "DEFAULT_EXECUTION_MODE",
    "EXECUTION_MODES",
    "HANDOFF_SPEC_FILENAME",
    "DEFAULT_KLING_MODEL",
    "DEPRECATED_KLING_4X_FIELDS",
    "KLING_MODELS",
    "KlingProvider",
    "build_kling_45_conversion_payload",
    "validate_kling_request_payload",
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
        value = value.get("path", value.get("uri"))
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


def clip_display_name(path: str | Path) -> str:
    """Basename-only label for a missing manual clip; never raises, never leaks directories."""
    name = PurePosixPath(str(path).replace("\\", "/")).name
    if name in ("", ".", ".."):
        return "<invalid>"
    return name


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

    def build_kling_request_payload(
        self,
        contract: dict,
        *,
        asset_pack: dict | None = None,
        beat_sheet: dict | None = None,
        prompt_brief: dict | None = None,
        model: str | None = None,
        base_dir: str | Path | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Compile 4-block prompt, run 20-check Pre-Roll Lint fail-closed, and build Kling 4.0/4.5 payload."""
        from animepipe.skinning.prompt_compiler import compile_structured_prompt

        bp = contract.get("blueprint") if isinstance(contract.get("blueprint"), dict) else {}
        eff_model = str(model or bp.get("model") or DEFAULT_KLING_MODEL).strip().lower()
        if eff_model not in KLING_MODELS:
            raise ValueError(f"unsupported Kling model {eff_model!r}; supported: {', '.join(KLING_MODELS)}")

        if eff_model in ("kling-4.0", "kling-4.5-preview"):
            bad_bp = [k for k in DEPRECATED_KLING_4X_FIELDS if k in bp]
            if bad_bp:
                raise ValueError(f"{eff_model} forbids deprecated blueprint fields: {', '.join(bad_bp)}")

        is_conversion = eff_model == "kling-4.5-preview" and bp.get("conversion_target") == "1080p_conversion"
        if is_conversion:
            conv = build_kling_45_conversion_payload(
                str(bp.get("draft_task_id") or ""),
                str(bp.get("draft_created_utc") or ""),
            )
            res_map0 = contract.get("resolution") if isinstance(contract.get("resolution"), dict) else {}
            source_res = str(bp.get("draft_resolution") or bp.get("resolution") or "").strip().lower()
            source_is_480 = source_res == "480p" or (not source_res and res_map0.get("height") == 480)
            if not source_is_480:
                raise ValueError(
                    "kling-4.5-preview 1080p conversion requires a 480p draft source "
                    "(blueprint.draft_resolution/resolution '480p' or contract height 480)"
                )

        raw_dur = bp.get("duration_s", contract.get("duration_s"))
        duration: float | None = None
        if raw_dur is not None:
            if isinstance(raw_dur, bool) or not isinstance(raw_dur, (int, float, str)):
                raise ValueError("duration_s must be a finite number")
            try:
                duration = float(raw_dur)
            except (OverflowError, ValueError):
                raise ValueError("duration_s must be a finite number") from None
            if not math.isfinite(duration):
                raise ValueError("duration_s must be a finite number")

        if eff_model == "kling-4.5-preview":
            if duration is None:
                raise ValueError("kling-4.5-preview requires explicit duration_s (3-45s) to prevent 30s default billing trap")
            if not (KLING_45_MIN_DURATION_S <= duration <= KLING_45_MAX_DURATION_S):
                raise ValueError(f"kling-4.5-preview duration_s must be within [3, 45], got {duration}")
            for forbidden in ("reference_images", "elements", "feature_video", "base_video", "keyframes"):
                if bp.get(forbidden):
                    raise ValueError(f"kling-4.5-preview supports Keyframes (start/end) mode only; {forbidden} is forbidden")
        elif eff_model == "kling-4.0":
            if duration is not None and not (KLING_40_MIN_DURATION_S <= duration <= KLING_40_MAX_DURATION_S):
                raise ValueError(f"kling-4.0 duration_s must be within [3, 30], got {duration}")

        compiled = compile_structured_prompt(
            contract,
            asset_pack=asset_pack,
            beat_sheet=beat_sheet,
            prompt_brief=prompt_brief,
            provider="kling",
            model=eff_model,
            strict=True,
            validate=False,
        )

        base = Path(base_dir) if base_dir is not None else None
        start = self._portable(bp.get("image") or bp.get("hero_frame") or contract.get("hero_frame"), base)
        end = self._portable(bp.get("last_frame"), base)
        hero_frames = [self._portable(p, base) for p in (bp.get("hero_frames") or ()) if self._portable(p, base)]
        if start is None and hero_frames:
            start = hero_frames[0]
        if end is None and len(hero_frames) >= 2:
            end = hero_frames[-1]

        if is_conversion:
            conv["duration"] = duration
            validate_kling_request_payload(conv, eff_model)
            return conv, compiled.preroll_lint.to_dict()

        if eff_model == "kling-4.5-preview":
            res_map = contract.get("resolution") if isinstance(contract.get("resolution"), dict) else {}
            res_tag = "480p" if bp.get("conversion_target") == "480p_draft" or res_map.get("height") == 480 else "1080p"
            payload: dict[str, Any] = {
                "model": eff_model,
                "prompt": compiled.prompt,
                "duration": duration,
                "resolution": res_tag,
                "start_frame": start,
                "end_frame": end,
            }
            validate_kling_request_payload(payload, eff_model)
            return payload, compiled.preroll_lint.to_dict()

        # Kling 4.0 Native Omni: contents[] builder
        contents: list[dict[str, Any]] = []
        img_refs = [r for r in (self._portable(x, base) for x in (bp.get("reference_images") or ())) if r is not None]
        if len(img_refs) > KLING_40_MAX_IMAGE_REFS:
            raise ValueError(f"kling-4.0 allows at most {KLING_40_MAX_IMAGE_REFS} reference images, got {len(img_refs)}")
        for r in img_refs:
            contents.append({"type": "image", "path": r})

        elements = bp.get("elements") or []
        if len(elements) > KLING_40_MAX_ELEMENTS:
            raise ValueError(f"kling-4.0 allows at most {KLING_40_MAX_ELEMENTS} elements, got {len(elements)}")
        for el in elements:
            if isinstance(el, dict):
                el_imgs = [p for p in (self._portable(x, base) for x in (el.get("images") or ())) if p]
                contents.append({"type": "element", "id": el.get("id"), "images": el_imgs})

        vid_refs: list[dict[str, Any]] = []
        for vkey in ("feature_video", "base_video", "source_video", "reference_video", "motion_video", "control_video"):
            raw_v = bp.get(vkey)
            vp = self._portable(raw_v, base)
            if vp is not None:
                if isinstance(raw_v, dict) and raw_v.get("duration_s") is not None:
                    vd = raw_v.get("duration_s")
                    if isinstance(vd, bool) or not isinstance(vd, (int, float)):
                        raise ValueError(f"kling-4.0 video ref {vkey} duration_s must be a finite number")
                    try:
                        vdf = float(vd)
                    except (OverflowError, ValueError):
                        raise ValueError(f"kling-4.0 video ref {vkey} duration_s must be a finite number") from None
                    if not math.isfinite(vdf) or vdf <= 0:
                        raise ValueError(f"kling-4.0 video ref {vkey} duration_s must be a finite positive number")
                    if vdf > KLING_40_MAX_VIDEO_DURATION_S:
                        raise ValueError(f"kling-4.0 video ref {vkey} exceeds {KLING_40_MAX_VIDEO_DURATION_S}s")
                vid_refs.append({"type": "video", "role": vkey, "path": vp})
        if len(vid_refs) > KLING_40_MAX_VIDEO_REFS:
            raise ValueError(f"kling-4.0 allows at most {KLING_40_MAX_VIDEO_REFS} video refs, got {len(vid_refs)}")
        contents.extend(vid_refs)

        if len(contents) > KLING_40_MAX_TOTAL_REFS:
            raise ValueError(f"kling-4.0 allows at most {KLING_40_MAX_TOTAL_REFS} total refs in contents[], got {len(contents)}")

        kfs = []
        for kf in bp.get("keyframes") or ():
            src = kf.get("image") if isinstance(kf, dict) and "image" in kf else kf
            p = self._portable(src, base)
            if p is not None:
                entry: dict[str, Any] = {"path": p}
                if isinstance(kf, dict) and "timestamp_s" in kf:
                    entry["timestamp_s"] = finite_timestamp(kf["timestamp_s"])
                kfs.append(entry)
        if len(kfs) > KLING_40_MAX_KEYFRAMES:
            raise ValueError(f"kling-4.0 allows at most {KLING_40_MAX_KEYFRAMES} keyframes, got {len(kfs)}")

        payload = {
            "model": eff_model,
            "prompt": compiled.prompt,
            "duration": duration,
            "contents": contents,
            "keyframes": kfs,
            "start_frame": start,
            "end_frame": end,
        }
        if bp.get("feature_video"):
            payload["feature_video"] = self._portable(bp.get("feature_video"), base)
        if bp.get("base_video"):
            payload["base_video"] = self._portable(bp.get("base_video"), base)
        validate_kling_request_payload(payload, eff_model)
        return payload, compiled.preroll_lint.to_dict()

    def compile_handoff_spec(
        self,
        contract: dict,
        base_dir: str | Path | None = None,
        *,
        asset_pack: dict | None = None,
        beat_sheet: dict | None = None,
        prompt_brief: dict | None = None,
    ) -> dict:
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
                entry["timestamp_s"] = finite_timestamp(kf["timestamp_s"])
            keyframes.append(entry)

        source_video = None
        for key in ("source_video", "reference_video", "motion_video", "control_video"):
            source_video = self._portable(bp.get(key), base) or self._portable(contract.get(key), base)
            if source_video is not None:
                break

        gap = bp.get("gap_bridge_s", contract.get("gap_bridge_s"))
        duration = bp.get("duration_s", contract.get("duration_s"))
        if gap is not None:
            if isinstance(gap, bool):
                raise ValueError("gap_bridge_s must be a finite number")
            gap = float(gap)
            if not (GAP_BRIDGE_MIN_S <= gap <= GAP_BRIDGE_MAX_S):
                raise ValueError(f"gap_bridge_s must be within [{GAP_BRIDGE_MIN_S}, {GAP_BRIDGE_MAX_S}]")
            duration = gap
        if duration is not None:
            if isinstance(duration, bool):
                raise ValueError("duration_s must be a finite number")
            duration = float(duration)
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("duration_s must be a finite positive number")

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
            "duration_s": duration,
            "gap_bridge_s": gap,
            "seed": validate_seed(contract.get("seed")),
            "cost_usd": 0.0,
            "instructions": (
                "Run this spec manually in the Kling AI interface, download the clip, set "
                "blueprint.manual_clip_path to the downloaded file, and re-run Skinning to ingest it."
            ),
        }
        # Every Kling handoff spec routes through 4.x payload validation + Pre-Roll Lint (fail-closed).
        use_4x = True
        if asset_pack is None and isinstance(contract.get("asset_pack_sheet"), dict):
            asset_pack = contract["asset_pack_sheet"]
        if prompt_brief is None and isinstance(contract.get("prompt_brief"), dict):
            prompt_brief = contract["prompt_brief"]
        if use_4x:
            api_payload, preroll_report = self.build_kling_request_payload(
                contract,
                asset_pack=asset_pack,
                beat_sheet=beat_sheet,
                prompt_brief=prompt_brief,
                base_dir=base_dir,
            )
            spec["model"] = api_payload["model"]
            if "prompt" in api_payload:
                spec["prompt"] = api_payload["prompt"]
            spec["preroll_lint"] = preroll_report
            spec["api_request_payload"] = api_payload
        return spec

    @staticmethod
    def write_handoff_spec(spec: dict, output_dir: Path) -> Path:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / HANDOFF_SPEC_FILENAME
        path.write_text(json.dumps(spec, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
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
        if src.is_symlink() or not src.is_file():
            reason = "manual clip is a symlink (not followed)" if src.is_symlink() else "manual clip not found"
            return _receipt(shot_id, input_hash, status="manual_clip_missing",
                            errors=[f"{reason}: {clip_display_name(src)}"], **common)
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
        except (ValueError, OverflowError) as exc:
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
        if clip is not None and not is_symlink_path(clip) and Path(clip).is_file():
            result = self.ingest_clip(clip, output_dir, str(shot_id), contract, control_mode)
            result.update(common)
            return result
        if clip is None:
            errors = []
        elif is_symlink_path(clip):
            errors = [f"manual_clip_path is a symlink (not followed): {clip_display_name(clip)}"]
        else:
            errors = [f"manual_clip_path not found: {clip_display_name(clip)}"]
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
        validate_api_live_budget(contract, provider_label="Kling Skinning")
        # v0 deliberately ships no live transport: never spend and never call the network.
        return _receipt(
            shot_id, contract_input_hash(contract), status="api_live_not_implemented_v0",
            provider=self.name, execution_mode="api_live", control_mode=control_mode,
            errors=["api_live transport is not enabled in v0; use manual_handoff"],
        )


def _assert_protocol() -> None:
    assert isinstance(KlingProvider(), SkinProvider)


_assert_protocol()
