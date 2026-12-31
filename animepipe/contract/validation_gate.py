"""ValidationGate: JSON Schema (Draft 2020-12) + deterministic pipeline rules.

Canonical terms only: ShotContract, AssetPack, PuppetRoute, BlueprintRoute,
ControlPass, HeroFrame, BeatSheet, Skinning, SkinProvider, PostRecipe,
ValidationGate, Keeper.
"""

from __future__ import annotations

import copy
import json
import math
import re
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from animepipe.performance import list_recipes, validate_recipe_id

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# Budget defaults applied when keys are omitted (the schema documents the same defaults).
BUDGET_DEFAULTS: dict[str, Any] = {"allow_paid": False, "max_cost_usd": 0.0, "estimated_cost_usd": 0.0}

FALLBACK_LADDER_RUNGS = (1, 2, 3, 4)

# v0 PostRecipe upscale modes (realesrgan is not supported in v0).
V0_UPSCALE_MODES = ("none", "ffmpeg_lanczos")

_AXIS_BRIDGE_TRANSITIONS = ("whip_pan", "camera_cross")

# PuppetRoute layer / sprite paths read by puppet_2d/renderer.py from contract["puppet"].
_PUPPET_PATH_KEYS = (
    "background_path", "background", "bg_path", "bg",
    "foreground_path", "foreground", "character_path", "sprite_path", "fg_path", "fg",
    "mouth_closed_path", "mouth_half_path", "mouth_open_path", "eyes_closed_path",
)


@dataclass
class ValidationResult:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "errors": list(self.errors), "warnings": list(self.warnings)}


def load_schema(name: str) -> dict[str, Any]:
    """Load a schema by stem, e.g. load_schema("shot_contract")."""
    with (SCHEMA_DIR / f"{name}.schema.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _schema_errors(schema_name: str, doc: Any) -> list[str]:
    validator = Draft202012Validator(load_schema(schema_name), format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path])
    out = []
    for err in errors:
        loc = "/".join(str(p) for p in err.absolute_path) or "<root>"
        out.append(f"schema:{schema_name}: {loc}: {err.message}")
    return out


def _with_resolved_omitted_provider(contract: dict) -> dict:
    """Fill an omitted Blueprint provider from the shared resolver, without mutating input."""
    if not isinstance(contract, dict) or contract.get("route") != "BlueprintRoute":
        return contract
    blueprint = contract.get("blueprint")
    if not isinstance(blueprint, dict):
        return contract
    declared = blueprint.get("provider")
    if isinstance(declared, str) and declared.strip():
        return contract
    from animepipe.provider_defaults import GROK_PROVIDER
    from animepipe.skinning.ingest import resolve_provider
    from animepipe.skinning.provider import infer_grok_control_mode

    filled = copy.deepcopy(contract)
    filled_bp = dict(filled.get("blueprint") or {})
    filled_bp["provider"] = resolve_provider(contract)
    if filled_bp["provider"] == GROK_PROVIDER and not filled_bp.get("control_mode"):
        filled_bp["control_mode"] = infer_grok_control_mode(filled)
    filled["blueprint"] = filled_bp
    return filled


def _nonempty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (str, list, dict)):
        return len(value) > 0
    return True


class ValidationGate:
    """Deterministic gate for ShotContract, BeatSheet and fallback audit records."""

    # -------------------------------------------------------------- ShotContract
    def validate_shot_contract(self, contract: dict, check_files: bool = False) -> ValidationResult:
        contract = _with_resolved_omitted_provider(contract)
        errors = _schema_errors("shot_contract", contract)
        if errors:
            # Semantic rules assume a structurally valid document.
            return ValidationResult(passed=False, errors=errors)

        warnings: list[str] = []
        route = contract["route"]
        duration = float(contract["duration_s"])
        post = contract["post"]
        resolution = contract["resolution"]

        # (0) Even dimensions (yuv420p needs width and height divisible by 2)
        for dim in ("width", "height"):
            if int(resolution[dim]) % 2:
                errors.append(
                    f"resolution_guard: resolution.{dim} must be even (multiple of 2) for yuv420p, "
                    f"got {resolution[dim]}"
                )

        # (0b) v0 upscale support
        if post.get("upscale") not in V0_UPSCALE_MODES:
            errors.append(
                f"post_bounds: post.upscale {post.get('upscale')!r} is not supported in v0 "
                f"(allowed: {', '.join(V0_UPSCALE_MODES)})"
            )
        budget = {**BUDGET_DEFAULTS, **contract.get("budget", {})}
        blueprint = contract.get("blueprint")

        # (a) Provider / control_mode compatibility and Grok native 1080p vs 720p guard
        if route == "BlueprintRoute" and isinstance(blueprint, dict):
            from animepipe.skinning.ingest import (
                resolve_provider,
                validate_provider_control_mode,
            )

            provider_name = resolve_provider(contract)
            mode = blueprint.get("control_mode")
            mode_err = validate_provider_control_mode(provider_name, mode)
            if mode_err is not None:
                errors.append(f"provider_control_mode: {mode_err}")
            if provider_name == "grok_imagine" and mode == "image_to_video":
                for key in ("last_frame", "keyframes", "reference_images"):
                    if _nonempty(blueprint.get(key)):
                        errors.append(
                            f"resolution_guard: image_to_video rejects non-empty blueprint.{key} "
                            "(adding it switches to Reference-to-Video at 720p)"
                        )
                if post.get("upscale") != "none":
                    errors.append(
                        "resolution_guard: image_to_video renders native 1080p and requires "
                        f"post.upscale == 'none', got {post.get('upscale')!r}"
                    )
            elif provider_name == "grok_imagine" and mode == "pinned_keyframes":
                refs = blueprint.get("reference_images") or []
                kfs = blueprint.get("keyframes") or []
                if len(refs) > 14:
                    errors.append(
                        f"resolution_guard: pinned_keyframes allows at most 14 reference_images, got {len(refs)}"
                    )
                if len(kfs) > 4:
                    errors.append(f"resolution_guard: pinned_keyframes allows at most 4 keyframes, got {len(kfs)}")
                if duration > 15:
                    errors.append(f"resolution_guard: pinned_keyframes allows duration_s <= 15, got {duration}")
                for i, kf in enumerate(kfs):
                    ts = float(kf["timestamp_s"])
                    if not (0 <= ts <= duration):
                        errors.append(f"resolution_guard: keyframes[{i}].timestamp_s {ts} outside [0, {duration}]")
                if post.get("upscale") != "ffmpeg_lanczos":
                    errors.append(
                        "resolution_guard: pinned_keyframes renders at 720p and requires "
                        f"post.upscale == 'ffmpeg_lanczos' in v0, got {post.get('upscale')!r}"
                    )

        # (a2) Kling 4.0 / 4.5 duration and screen_direction_lock guards
        if (
            route == "BlueprintRoute"
            and isinstance(blueprint, dict)
            and resolve_provider(contract) == "kling"
        ):
            # Omitted blueprint.model defaults to kling-4.0 (the default production model).
            kmodel = str(blueprint.get("model") or "kling-4.0").strip().lower()
            gap_bridge = blueprint.get("gap_bridge_s")
            is_gap_bridge = (
                isinstance(gap_bridge, (int, float)) and not isinstance(gap_bridge, bool) and 0.5 <= gap_bridge <= 2.0
            )
            if not math.isfinite(duration):
                errors.append(f"kling_guard: duration_s must be a finite number, got {duration}")
            elif kmodel == "kling-4.0" and not ((3.0 <= duration or is_gap_bridge) and duration <= 30.0):
                # gap_bridge_s (0.5-2.0s) exempts only the lower floor, never the upper bound.
                errors.append(f"kling_guard: kling-4.0 requires 3 <= duration_s <= 30, got {duration}")
            elif kmodel == "kling-4.5-preview" and not ((3.0 <= duration or is_gap_bridge) and duration <= 45.0):
                errors.append(f"kling_guard: kling-4.5-preview requires 3 <= duration_s <= 45, got {duration}")
            elif kmodel not in ("kling-4.0", "kling-4.5-preview", "kling-3.0", "kling-2.6"):
                errors.append(f"kling_guard: unsupported blueprint.model {kmodel!r}")
        audio_map_vg = contract.get("audio") if isinstance(contract.get("audio"), dict) else {}
        if (
            "native_audio_post_policy" in contract
            and "native_audio_post_policy" in audio_map_vg
            and contract["native_audio_post_policy"] != audio_map_vg["native_audio_post_policy"]
        ):
            errors.append(
                "audio_policy: top-level native_audio_post_policy "
                f"{contract['native_audio_post_policy']!r} conflicts with audio.native_audio_post_policy "
                f"{audio_map_vg['native_audio_post_policy']!r}"
            )

        sdl = contract.get("screen_direction_lock")
        if isinstance(sdl, dict) and isinstance(sdl.get("entity_a"), dict) and isinstance(sdl.get("entity_b"), dict):
            if sdl["entity_a"].get("side") == sdl["entity_b"].get("side"):
                errors.append("screen_direction_lock: entity_a and entity_b cannot share the same side")

        # (b) $0 budget gate
        execution_mode = blueprint.get("execution_mode") if isinstance(blueprint, dict) else None
        estimated = float(budget["estimated_cost_usd"])
        max_cost = float(budget["max_cost_usd"])
        allow_paid = budget["allow_paid"] is True
        lip_sync = contract.get("lip_sync")
        paid_lip_sync = isinstance(lip_sync, dict) and lip_sync.get("renderer") == "kling_lip_sync"
        if execution_mode == "api_live" or estimated > 0 or paid_lip_sync:
            if execution_mode == "api_live":
                trigger = "execution_mode == 'api_live'"
            elif estimated > 0:
                trigger = f"estimated_cost_usd {estimated} > 0"
            else:
                trigger = "lip_sync.renderer == 'kling_lip_sync'"
            if not allow_paid:
                errors.append(f"budget_gate: {trigger} rejected because budget.allow_paid is not true ($0 default)")
            if estimated > max_cost:
                errors.append(f"budget_gate: estimated_cost_usd {estimated} exceeds max_cost_usd {max_cost}")
            if paid_lip_sync:
                # Paid lip sync needs a real, positive spend ceiling and finite costs,
                # so allow_paid alone (or a 0/NaN/inf budget) can never open it.
                if not (math.isfinite(max_cost) and max_cost > 0):
                    errors.append(
                        f"budget_gate: lip_sync.renderer 'kling_lip_sync' requires a finite max_cost_usd > 0, got {max_cost}"
                    )
                if not (math.isfinite(estimated) and estimated >= 0):
                    errors.append(
                        f"budget_gate: lip_sync.renderer 'kling_lip_sync' requires a finite estimated_cost_usd >= 0, got {estimated}"
                    )

        # (c) Audio gate
        audio = contract.get("audio")
        if isinstance(audio, dict):
            if audio.get("sample_rate_hz") != 48000:
                errors.append(f"audio_gate: audio.sample_rate_hz must be 48000, got {audio.get('sample_rate_hz')!r}")
            path = str(audio.get("path", ""))
            is_wav = path.lower().endswith(".wav")
            if not is_wav:
                errors.append(f"audio_gate: audio.path must be a .wav file, got {path!r}")
            if not str(audio.get("license_ref", "")).strip():
                errors.append("audio_gate: audio.license_ref must be non-empty")
            if check_files:
                p = Path(path)
                if not p.is_file():
                    errors.append(f"audio_gate: audio file not found: {path}")
                elif is_wav:
                    try:
                        with wave.open(str(p), "rb") as wf:
                            actual = wf.getframerate()
                            actual_channels = wf.getnchannels()
                    except (wave.Error, EOFError, OSError) as exc:
                        errors.append(f"audio_gate: cannot read WAV header of {path}: {exc}")
                    else:
                        if actual != 48000:
                            errors.append(
                                f"audio_gate: WAV header sample rate of {path} is {actual} Hz, expected 48000 Hz"
                            )
                        if actual_channels != audio.get("channels"):
                            warnings.append(
                                f"audio_gate: WAV header channels of {path} is {actual_channels}, "
                                f"contract declares {audio.get('channels')}"
                            )

        if isinstance(lip_sync, dict) and lip_sync.get("enabled", True) is not False and "audio_ref" in lip_sync:
            if not str(lip_sync.get("audio_license_ref", "")).strip():
                errors.append(
                    "audio_gate: lip_sync.audio_license_ref must be non-empty when lip_sync.audio_ref is present "
                    "and lip sync is enabled"
                )

        # (d) PostRecipe safety bounds
        hit_stop = post.get("hit_stop")
        if isinstance(hit_stop, dict):
            hold = hit_stop.get("hold_frames")
            if not (isinstance(hold, int) and not isinstance(hold, bool) and 2 <= hold <= 3):
                errors.append(f"post_bounds: hit_stop.hold_frames must be in [2, 3], got {hold!r}")
            ts = float(hit_stop.get("timestamp_s"))
            if not (0 <= ts < duration):
                errors.append(f"post_bounds: hit_stop.timestamp_s {ts} outside [0, {duration})")
        flash = post.get("impact_flash")
        if isinstance(flash, dict):
            ts = float(flash.get("timestamp_s"))
            if not (0 <= ts < duration):
                errors.append(f"post_bounds: impact_flash.timestamp_s {ts} outside [0, {duration})")
        shake = post.get("camera_shake")
        if isinstance(shake, dict):
            if float(shake["crop_margin_px"]) < float(shake["max_shake_px"]):
                errors.append(
                    f"post_bounds: camera_shake.crop_margin_px {shake['crop_margin_px']} "
                    f"< max_shake_px {shake['max_shake_px']}"
                )

        # (e) Surgical gap-bridging guard
        if isinstance(blueprint, dict) and blueprint.get("gap_bridge_s") is not None:
            gap = float(blueprint["gap_bridge_s"])
            if not (0.5 <= gap <= 2.0):
                errors.append(f"gap_bridge: blueprint.gap_bridge_s must be within [0.5, 2.0], got {gap}")

        # (f) Referenced inputs on disk (only when check_files=True)
        if check_files:
            errors.extend(self._check_contract_files(contract))

        return ValidationResult(passed=not errors, errors=errors, warnings=warnings)

    @staticmethod
    def _check_contract_files(contract: dict) -> list[str]:
        """check_files: AssetPack directory + sheet.json and every blueprint/puppet image must exist."""
        # Imported lazily: asset_pack imports load_schema from this module.
        from animepipe.contract.asset_pack import AssetPack

        errors: list[str] = []
        pack = contract.get("asset_pack")
        if isinstance(pack, str) and pack:
            root = Path(pack)
            if root.is_file() and root.name == "sheet.json":
                root = root.parent
            if not root.is_dir():
                errors.append(f"asset_pack_files: AssetPack directory not found: {pack}")
            elif not (root / "sheet.json").is_file():
                errors.append(f"asset_pack_files: AssetPack sheet.json not found: {root / 'sheet.json'}")
            else:
                try:
                    AssetPack.load(root, check_files=True)
                except ValueError as exc:
                    errors.append(f"asset_pack_files: {exc}")

        bp = contract.get("blueprint")
        if isinstance(bp, dict):
            refs: list[tuple[str, Any]] = []
            for key in ("image", "last_frame"):
                if isinstance(bp.get(key), str) and bp[key]:
                    refs.append((f"blueprint.{key}", bp[key]))
            for i, kf in enumerate(bp.get("keyframes") or []):
                if isinstance(kf, dict) and isinstance(kf.get("image"), str):
                    refs.append((f"blueprint.keyframes[{i}].image", kf["image"]))
            for i, ref in enumerate(bp.get("reference_images") or []):
                if isinstance(ref, str):
                    refs.append((f"blueprint.reference_images[{i}]", ref))
            # kling-only inputs (absent on grok_imagine contracts, so a no-op there).
            if isinstance(bp.get("hero_frame"), str) and bp["hero_frame"]:
                refs.append(("blueprint.hero_frame", bp["hero_frame"]))
            for i, hero in enumerate(bp.get("hero_frames") or []):
                if isinstance(hero, str) and hero:
                    refs.append((f"blueprint.hero_frames[{i}]", hero))
            for key in ("source_video", "reference_video", "motion_video", "control_video"):
                if isinstance(bp.get(key), str) and bp[key]:
                    refs.append((f"blueprint.{key}", bp[key]))
            for label, value in refs:
                if not Path(value).is_file():
                    errors.append(f"blueprint_files: {label} not found: {value}")

        puppet = contract.get("puppet")
        if isinstance(puppet, dict):
            for key in _PUPPET_PATH_KEYS:
                val = puppet.get(key)
                if isinstance(val, dict):
                    val = val.get("path")
                if isinstance(val, str) and val and not Path(val).is_file():
                    errors.append(f"puppet_files: puppet.{key} not found: {val}")
        return errors

    # -------------------------------------------------------------- Pre-Roll Lint Pack
    def validate_preroll(
        self,
        prompt: str,
        contract: dict,
        *,
        asset_pack: dict | None = None,
        prompt_brief: dict | None = None,
        model: str | None = None,
    ) -> ValidationResult:
        """Run the 20-check Pre-Roll Lint Pack fail-closed (any Fail blocks roll)."""
        from animepipe.skinning.preroll_lint import run_preroll_lint

        report = run_preroll_lint(
            prompt, contract, asset_pack=asset_pack, prompt_brief=prompt_brief, model=model
        )
        errors = [f"preroll_lint:{f.code}: {f.message}" for f in report.fail_findings]
        warnings = [f"preroll_lint:{f.code}: {f.message}" for f in report.warn_findings]
        return ValidationResult(passed=report.passed, errors=errors, warnings=warnings)

    # -------------------------------------------------------------- BeatSheet
    def validate_beat_sheet(self, beat_sheet: dict, shot_contracts: list[dict]) -> ValidationResult:
        errors = _schema_errors("beat_sheet", beat_sheet)
        if not isinstance(shot_contracts, list):
            errors.append("beat_sheet: shot_contracts must be a list")
            return ValidationResult(passed=False, errors=errors)

        by_id: dict[str, dict] = {}
        for idx, sc in enumerate(shot_contracts):
            res = self.validate_shot_contract(sc)
            if not res.passed:
                sid = sc.get("shot_id", f"#{idx}") if isinstance(sc, dict) else f"#{idx}"
                errors.extend(f"shot_contract[{sid}]: {e}" for e in res.errors)
                continue
            sid = sc["shot_id"]
            if sid in by_id:
                errors.append(f"beat_sheet: duplicate shot_id {sid!r} in shot_contracts")
            by_id[sid] = sc
        if errors:
            return ValidationResult(passed=False, errors=errors)

        ordered: list[dict] = []
        # Optional performance_recipe hook: when present it must name a known recipe.
        for beat in beat_sheet["beats"]:
            if "performance_recipe" in beat:
                recipe_id = beat["performance_recipe"]
                if not validate_recipe_id(recipe_id):
                    errors.append(
                        f"beat_sheet: beat {beat['beat_id']!r} has unknown performance_recipe {recipe_id!r} "
                        f"(known recipes: {', '.join(list_recipes())})"
                    )

        for beat in beat_sheet["beats"]:
            sid = beat["shot_id"]
            if sid not in by_id:
                errors.append(f"beat_sheet: beat {beat['beat_id']!r} references unknown shot_id {sid!r}")
            else:
                ordered.append(by_id[sid])
        if errors:
            return ValidationResult(passed=False, errors=errors)

        # 180-degree axis continuity: track the last non-neutral screen direction.
        # A neutral shot in between acts as a bridge; the incoming shot's own
        # transition may bridge via whip_pan / camera_cross.
        last_dir: str | None = None
        last_sid: str | None = None
        bridged = True
        for sc in ordered:
            direction = sc["screen_direction"]
            if direction == "neutral":
                bridged = True
                continue
            if (
                last_dir is not None
                and direction != last_dir
                and not bridged
                and sc["transition"] not in _AXIS_BRIDGE_TRANSITIONS
            ):
                errors.append(
                    f"axis_180: shot {sc['shot_id']!r} flips screen_direction {last_dir} -> {direction} "
                    f"after shot {last_sid!r} without a neutral bridge shot or whip_pan/camera_cross transition"
                )
            last_dir, last_sid, bridged = direction, sc["shot_id"], False

        return ValidationResult(passed=not errors, errors=errors)

    # -------------------------------------------------------------- Fallback ladder audit
    def record_fallback_audit(self, rung: int, action: str, reason: str, trigger_hash: str) -> dict:
        """Return a schema-valid fallback_audit record (4-step Hierarchical Fallback Ladder)."""
        audit = {"rung": rung, "action": action, "reason": reason, "trigger_hash": trigger_hash}
        schema = load_schema("stage_receipt")["$defs"]["fallback_audit"]
        problems = sorted(Draft202012Validator(schema).iter_errors(audit), key=lambda e: [str(p) for p in e.absolute_path])
        if problems:
            raise ValueError("invalid fallback_audit: " + "; ".join(p.message for p in problems))
        return audit


def is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.match(value))
