"""Runway clean-room manual-handoff `SkinProvider` adapter (animepipe v1.2).

Model-agnostic `SkinProvider` for Runway-style video generation, following the
same conventions and manual-handoff bundle format as the Seedance adapter
(`animepipe.skinning.seedance_provider`):

* `manual_handoff` (DEFAULT, $0): compile a deterministic, portable manual-handoff
  bundle made of `prompt.txt` (the exact prompt) and `handoff_manifest.json`
  (optional model label, control mode, duration, aspect ratio, resolution, portable
  relative asset references, seed). If a clip was already produced manually and
  recorded at `blueprint.manual_clip_path` (or passed to `ingest_clip`), copy it
  in; otherwise report `awaiting_manual_handoff`. No network, no spend.
* `api_live` (explicit opt-in): ALWAYS blocked for this adapter. Runway access is
  treated as credit-gated with no known free tier, so `api_live` raises
  `PermissionError` whenever `budget.allow_paid` is not true, and also when
  `budget.allow_paid` is true, because spending requires explicit user
  authorization that this offline adapter cannot verify. No live transport ships
  here, so no network call and no paid request is ever made.

Model-agnostic: no specific model identifier is hard-coded. An optional
`blueprint.model` (or `contract.model`) label is carried into the manifest
verbatim, or `null` when none is declared.

Supported control modes: `text_to_video`, `image_to_video`, `first_last_frame`,
`reference_guided`. Duration limit: the `ShotContract` `duration_s` maximum (15 s).
"""

from __future__ import annotations

import json
import re
from math import gcd
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from animepipe.cache.dag_cache import contract_input_hash, hash_bytes, hash_file
from animepipe.skinning.kling_provider import clip_display_name, portable_relative_path
from animepipe.skinning.provider import SkinProvider, is_symlink_path, validate_seed

STAGE = "skinning"
PROVIDER_NAME = "runway"
EXECUTION_MODES = ("manual_handoff", "api_live")
DEFAULT_EXECUTION_MODE = "manual_handoff"
PROMPT_FILENAME = "prompt.txt"
HANDOFF_MANIFEST_FILENAME = "handoff_manifest.json"
BUNDLE_FILENAMES: tuple[str, ...] = (PROMPT_FILENAME, HANDOFF_MANIFEST_FILENAME)
SUPPORTED_CONTROL_MODES: tuple[str, ...] = (
    "text_to_video",
    "image_to_video",
    "first_last_frame",
    "reference_guided",
)

# ShotContract `duration_s` schema maximum; this adapter declares no own cap.
MAX_DURATION_S = 15.0
MIN_RESOLUTION_P = 240
MAX_RESOLUTION_P = 2160
GAP_BRIDGE_MIN_S = 0.5
GAP_BRIDGE_MAX_S = 2.0
MAX_REFERENCE_IMAGES = 3
SUPPORTED_ASPECT_RATIOS: tuple[str, ...] = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
DEFAULT_ASPECT_RATIO = "16:9"

STAGE_RECEIPT_FIELDS = (
    "shot_id", "stage", "input_hash", "output_paths", "output_hashes", "stochastic",
    "passed", "errors", "cost_usd", "fallback_audit", "timestamp_utc",
)

__all__ = [
    "BUNDLE_FILENAMES",
    "DEFAULT_ASPECT_RATIO",
    "DEFAULT_EXECUTION_MODE",
    "EXECUTION_MODES",
    "GAP_BRIDGE_MAX_S",
    "GAP_BRIDGE_MIN_S",
    "HANDOFF_MANIFEST_FILENAME",
    "MAX_DURATION_S",
    "MAX_REFERENCE_IMAGES",
    "MAX_RESOLUTION_P",
    "MIN_RESOLUTION_P",
    "PROMPT_FILENAME",
    "PROVIDER_NAME",
    "STAGE",
    "STAGE_RECEIPT_FIELDS",
    "SUPPORTED_ASPECT_RATIOS",
    "SUPPORTED_CONTROL_MODES",
    "RunwayProvider",
    "normalize_aspect_ratio",
    "normalize_resolution",
    "portable_relative_path",
    "safe_shot_id",
    "to_stage_receipt",
]

_RES_P = re.compile(r"^(\d{3,4})\s*p$", re.IGNORECASE)
_RES_WH = re.compile(r"^(\d{2,5})\s*[xX*]\s*(\d{2,5})$")
_ASPECT = re.compile(r"^(\d{1,5})\s*[:/x]\s*(\d{1,5})$", re.IGNORECASE)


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


def _check_p(p: int) -> str:
    if not (MIN_RESOLUTION_P <= p <= MAX_RESOLUTION_P):
        raise ValueError(
            f"resolution {p}p is outside the supported range "
            f"{MIN_RESOLUTION_P}p-{MAX_RESOLUTION_P}p"
        )
    return f"{p}p"


def safe_shot_id(shot_id: Any) -> str:
    """Filesystem-safe shot id for output file names (no path separators or '..')."""
    cleaned = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(shot_id or "shot"))
    return cleaned.strip(".") or "shot"


def normalize_resolution(value: Any) -> str:
    """Return a canonical `"<N>p"` label for a resolution.

    Accepts `"720p"`-style labels, integers (short side in pixels), and
    `"WxH"` / `"W*H"` sizes or `{"width", "height"}` dicts (the shorter side is
    used). Raises `ValueError` on unparseable values or values outside 240p-2160p.
    """
    if isinstance(value, bool):
        raise ValueError(f"unsupported resolution {value!r}")
    if isinstance(value, (int, float)):
        if float(value) != int(value):
            raise ValueError(f"unsupported resolution {value!r}")
        return _check_p(int(value))
    if isinstance(value, dict):
        w, h = value.get("width"), value.get("height")
        if isinstance(w, (int, float)) and isinstance(h, (int, float)) \
                and not isinstance(w, bool) and not isinstance(h, bool):
            return _check_p(int(min(w, h)))
        raise ValueError(f"unsupported resolution {value!r}")
    if isinstance(value, str):
        s = value.strip()
        m = _RES_P.match(s)
        if m:
            return _check_p(int(m.group(1)))
        m = _RES_WH.match(s)
        if m:
            return _check_p(min(int(m.group(1)), int(m.group(2))))
        if s.isdigit():
            return _check_p(int(s))
    raise ValueError(f"unsupported resolution {value!r}")


def _ratio_label(w: int, h: int) -> str:
    if w <= 0 or h <= 0:
        raise ValueError(f"unsupported aspect ratio {w}:{h}")
    for label in SUPPORTED_ASPECT_RATIOS:
        lw, lh = (int(x) for x in label.split(":"))
        if w * lh == h * lw:
            return label
    g = gcd(w, h)
    return f"{w // g}:{h // g}"


def normalize_aspect_ratio(value: Any) -> str:
    """Return a canonical `"W:H"` aspect-ratio label.

    Accepts `"16:9"`, `"16/9"`, `"16x9"`, or a `{"width", "height"}` dict. The
    reduced label must be one of `SUPPORTED_ASPECT_RATIOS`; otherwise `ValueError`.
    """
    label: str | None = None
    if isinstance(value, str):
        m = _ASPECT.match(value.strip())
        if m:
            label = _ratio_label(int(m.group(1)), int(m.group(2)))
    elif isinstance(value, dict):
        w, h = value.get("width"), value.get("height")
        if isinstance(w, int) and isinstance(h, int) and not isinstance(w, bool) \
                and not isinstance(h, bool):
            label = _ratio_label(w, h)
    if label is None:
        raise ValueError(f"unsupported aspect ratio {value!r}")
    if label not in SUPPORTED_ASPECT_RATIOS:
        raise ValueError(
            f"aspect ratio {label!r} is not supported; supported: {SUPPORTED_ASPECT_RATIOS}"
        )
    return label


def to_stage_receipt(receipt: dict, fallback_audit: dict | None = None) -> dict[str, Any]:
    """Project a Runway Skinning result onto the schema-valid StageReceipt fields."""
    out = {k: receipt[k] for k in STAGE_RECEIPT_FIELDS if k in receipt}
    if fallback_audit is not None:
        out["fallback_audit"] = dict(fallback_audit)
    return out


class RunwayProvider:
    """Runway `SkinProvider` (model-agnostic, manual-handoff, $0 by default)."""

    name = PROVIDER_NAME
    supported_control_modes: tuple[str, ...] = SUPPORTED_CONTROL_MODES

    def __init__(self, path_base: str | Path | None = None) -> None:
        """`path_base` is the directory absolute media paths are made relative to."""
        self.path_base = Path(path_base) if path_base is not None else None

    # ------------------------------------------------------------------ #
    # Spec compilation
    # ------------------------------------------------------------------ #
    def resolve_control_mode(self, contract: dict) -> str:
        """Return the declared or inferred control mode, or raise `ValueError`."""
        bp = contract.get("blueprint") or {}
        mode = bp.get("control_mode") or contract.get("control_mode")
        if mode is None:
            if bp.get("last_frame") or len(bp.get("hero_frames") or contract.get("hero_frames") or []) >= 2:
                mode = "first_last_frame"
            elif bp.get("reference_images") or contract.get("reference_images"):
                mode = "reference_guided"
            elif bp.get("image") or bp.get("hero_frame") or contract.get("hero_frame"):
                mode = "image_to_video"
            else:
                mode = "text_to_video"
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

    @staticmethod
    def _model_label(contract: dict) -> str | None:
        bp = contract.get("blueprint") or {}
        model = bp.get("model", contract.get("model"))
        if model is None:
            return None
        if not isinstance(model, str) or not model.strip():
            raise ValueError(f"model must be a non-empty string label, got {model!r}")
        return model.strip()

    def compile_handoff_manifest(self, contract: dict, base_dir: str | Path | None = None) -> dict:
        """Build the deterministic, portable manual-handoff manifest (pure function of inputs)."""
        base = Path(base_dir) if base_dir is not None else None
        bp = dict(contract.get("blueprint") or {})
        control_mode = self.resolve_control_mode(contract)
        model = self._model_label(contract)

        first = self._portable(bp.get("image"), base) or self._portable(bp.get("hero_frame"), base) \
            or self._portable(contract.get("hero_frame"), base)
        last = self._portable(bp.get("last_frame"), base)
        hero_frames = bp.get("hero_frames") or contract.get("hero_frames")
        if isinstance(hero_frames, (list, tuple)) and len(hero_frames) >= 2:
            if first is None:
                first = self._portable(hero_frames[0], base)
            if last is None:
                last = self._portable(hero_frames[-1], base)
        refs_in = bp.get("reference_images") or contract.get("reference_images") or []
        refs: list[str] = []
        for r in refs_in:
            p = self._portable(r, base)
            if p is not None and p not in refs:
                refs.append(p)

        if control_mode == "text_to_video":
            first, last, refs = None, None, []
        elif control_mode == "image_to_video":
            if first is None:
                raise ValueError("image_to_video requires a first frame (blueprint.image or hero_frame)")
            last, refs = None, []
        elif control_mode == "first_last_frame":
            if first is None or last is None:
                raise ValueError("first_last_frame requires both a first frame and a last frame")
            refs = []
        elif control_mode == "reference_guided":
            if not refs:
                raise ValueError("reference_guided requires at least one reference image")
            last = None
        if len(refs) > MAX_REFERENCE_IMAGES:
            raise ValueError(f"at most {MAX_REFERENCE_IMAGES} reference images are supported")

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
            if not (0 < duration <= MAX_DURATION_S):
                raise ValueError(f"duration_s must be within (0, {MAX_DURATION_S}]")

        # The generation target comes only from the blueprint; the top-level
        # contract.resolution is the final-output size and is not used here.
        res_in = bp.get("resolution", bp.get("target_resolution"))
        resolution = None if res_in is None else normalize_resolution(res_in)
        aspect_in = bp.get("aspect_ratio", contract.get("aspect_ratio"))
        aspect_ratio = DEFAULT_ASPECT_RATIO if aspect_in is None else normalize_aspect_ratio(aspect_in)

        prompt = str(bp.get("prompt") or contract.get("prompt") or "")
        if control_mode == "text_to_video" and not prompt.strip():
            raise ValueError("text_to_video requires a non-empty prompt")

        assets: list[dict[str, str]] = []
        if first is not None:
            assets.append({"role": "first_frame", "path": first})
        if last is not None:
            assets.append({"role": "last_frame", "path": last})
        assets.extend({"role": "reference_image", "path": p} for p in refs)

        return {
            "shot_id": contract.get("shot_id"),
            "provider": self.name,
            "model": model,
            "execution_mode": DEFAULT_EXECUTION_MODE,
            "control_mode": control_mode,
            "prompt_file": PROMPT_FILENAME,
            "prompt": prompt,
            "first_frame_path": first,
            "last_frame_path": last,
            "reference_images": refs,
            "assets": assets,
            "duration_s": duration,
            "gap_bridge_s": gap,
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
            "seed": validate_seed(contract.get("seed")),
            "cost_usd": 0.0,
            "allow_paid": False,
            "instructions": (
                "Run this bundle manually in a Runway interface using prompt.txt and the listed "
                "assets, download the clip, set blueprint.manual_clip_path to the downloaded file, "
                "and re-run Skinning to ingest it. No paid generation is authorized by this bundle."
            ),
        }

    # Alias matching the sibling providers' method name.
    compile_handoff_spec = compile_handoff_manifest

    @staticmethod
    def write_bundle(manifest: dict, output_dir: Path) -> list[Path]:
        """Write `prompt.txt` and `handoff_manifest.json` deterministically; return both paths."""
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        # Serialise before writing anything so an invalid manifest leaves no stray prompt.txt.
        manifest_text = json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n"
        prompt_path = output_dir / PROMPT_FILENAME
        prompt_path.write_text(str(manifest.get("prompt", "")) + "\n", encoding="utf-8")
        manifest_path = output_dir / HANDOFF_MANIFEST_FILENAME
        manifest_path.write_text(manifest_text, encoding="utf-8")
        return [prompt_path, manifest_path]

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
        dest_name = f"{safe_shot_id(shot_id)}_skinned{src.suffix or '.mp4'}"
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
            manifest = self.compile_handoff_manifest(contract, base_dir=output_dir)
        except (ValueError, OverflowError) as exc:
            return _receipt(shot_id, contract_input_hash(contract), errors=[str(exc)],
                            status="invalid_blueprint", provider=self.name,
                            execution_mode=DEFAULT_EXECUTION_MODE, control_mode=control_mode)
        self.write_bundle(manifest, output_dir)
        common: dict[str, Any] = dict(
            provider=self.name,
            execution_mode=DEFAULT_EXECUTION_MODE,
            control_mode=control_mode,
            aspect_ratio=manifest["aspect_ratio"],
            resolution=manifest["resolution"],
            handoff_manifest_path=HANDOFF_MANIFEST_FILENAME,
            prompt_path=PROMPT_FILENAME,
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
            output_paths=list(BUNDLE_FILENAMES),
            output_hashes=[hash_file(output_dir / n) for n in BUNDLE_FILENAMES],
            **common,
        )

    def _execute_api_live(self, contract: dict, control_mode: str) -> dict:
        budget = contract.get("budget") or {}
        if budget.get("allow_paid", False) is not True:
            raise PermissionError(
                "api_live Runway Skinning is blocked: budget.allow_paid is false (free-only $0 default)"
            )
        raise PermissionError(
            "api_live Runway Skinning is blocked: Runway has no verified free tier and no live "
            "transport ships; spending requires explicit user authorization; use manual_handoff"
        )


def _assert_protocol() -> None:
    assert isinstance(RunwayProvider(), SkinProvider)


_assert_protocol()
