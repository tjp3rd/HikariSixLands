"""Brief intake: headless brief-to-contract compiler (external audience or campaign intake seam).

Turns a plain JSON-compatible brief dict into ValidationGate-valid ShotContract and
SequenceContract dicts. Pure and deterministic: no file writes, no network, $0.
Every compiled contract carries budget {"allow_paid": false, "max_cost_usd": 0,
"estimated_cost_usd": 0}; a brief that asks for paid spend is rejected.

Brief shape (all keys optional except that at least one shot must be derivable):

    {
      "brief_id": "teaser_01",          # sanitized into sequence_id / default shot_id
      "route": "PuppetRoute",           # or "BlueprintRoute"
      "fps": 24,
      "resolution": {"width": 1920, "height": 1080},
      "asset_pack": "asset_pack",
      "prompt": "wide establishing view",
      "shots": [                        # or a single "duration_s" for a one-shot brief
        {"shot_id": "opening", "duration_s": 3.0, "prompt": "...", "scene_id": "scene_a"}
      ]
    }

Caps: each shot 0 < duration_s <= 15 (the ShotContract schema maximum), at most
MAX_SHOTS shots, and total duration at most MAX_TOTAL_DURATION_S seconds.

Compiled SequenceContract shot entries point at relative contract paths
"<shot_id>.shot_contract.json" beside the SequenceContract, so every shot's relative
asset_pack resolves to the same directory (scene AssetPack consistency); the caller
writes each compiled ShotContract to that path.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from typing import Any

from animepipe.contract.scaffold import SUPPORTED_ROUTES, build_shot_contract
from animepipe.contract.sequence import validate_sequence_contract
from animepipe.provider_defaults import (
    DEFAULT_GROK_CONTROL_MODE,
    DEFAULT_KLING_CONTROL_MODE,
    GROK_PROVIDER,
    KLING_MIN_DURATION_S,
    KLING_PROVIDER,
)
from animepipe.contract.validation_gate import ValidationGate

__all__ = [
    "BriefIntakeResult",
    "BriefRequest",
    "compile_brief_to_sequence",
    "compile_brief_to_shot_contract",
    "validate_brief_request",
]

MAX_SHOT_DURATION_S = 15.0
MAX_SHOTS = 24
MAX_TOTAL_DURATION_S = 180.0

SHOT_CONTRACT_SUFFIX = ".shot_contract.json"
DEFAULT_BRIEF_ID = "brief"
DEFAULT_ROUTE = "PuppetRoute"
DEFAULT_FPS = 24
DEFAULT_RESOLUTION: dict[str, int] = {"width": 1920, "height": 1080}
DEFAULT_ASSET_PACK = "asset_pack"
DEFAULT_SHOT_DURATION_S = 2.0

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_CADENCES = ("on_1s", "on_2s", "on_3s")
_SCREEN_DIRECTIONS = ("L_to_R", "R_to_L", "neutral")
_TRANSITIONS = ("cut", "whip_pan", "camera_cross")
_ZERO_BUDGET: dict[str, Any] = {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}

_BRIEF_KEYS = frozenset(
    {
        "brief_id",
        "route",
        "fps",
        "resolution",
        "asset_pack",
        "prompt",
        "shots",
        "duration_s",
        "shot_id",
        "cadence",
        "screen_direction",
        "transition",
        "seed",
        "allow_paid",
        "budget",
        "provider",
    }
)
_SHOT_KEYS = frozenset(
    {
        "shot_id",
        "duration_s",
        "route",
        "prompt",
        "scene_id",
        "cadence",
        "screen_direction",
        "transition",
        "seed",
        "asset_pack",
        "allow_paid",
        "budget",
        "provider",
    }
)
_BRIEF_PROVIDERS = frozenset({GROK_PROVIDER, KLING_PROVIDER, "seedance", "runway"})


@dataclass(frozen=True)
class BriefShot:
    """One normalized shot inside a BriefRequest."""

    shot_id: str
    duration_s: float
    route: str
    prompt: str
    scene_id: str | None
    cadence: str
    screen_direction: str
    transition: str
    seed: int
    asset_pack: str
    provider: str | None = None


@dataclass(frozen=True)
class BriefRequest:
    """Normalized, sanitized brief ready to compile."""

    brief_id: str
    fps: int
    resolution: tuple[int, int]
    shots: tuple[BriefShot, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "brief_id": self.brief_id,
            "fps": self.fps,
            "resolution": {"width": self.resolution[0], "height": self.resolution[1]},
            "shots": [
                {
                    "shot_id": s.shot_id,
                    "duration_s": s.duration_s,
                    "route": s.route,
                    "prompt": s.prompt,
                    "scene_id": s.scene_id,
                    "cadence": s.cadence,
                    "screen_direction": s.screen_direction,
                    "transition": s.transition,
                    "seed": s.seed,
                    "asset_pack": s.asset_pack,
                    "provider": s.provider,
                }
                for s in self.shots
            ],
        }


@dataclass
class BriefIntakeResult:
    """Outcome of validating one brief."""

    accepted: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    request: BriefRequest | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "request": self.request.to_dict() if self.request is not None else None,
        }


# --------------------------------------------------------------------------- #
# Sanitization helpers
# --------------------------------------------------------------------------- #
def sanitize_safe_id(value: Any, fallback: str = DEFAULT_BRIEF_ID) -> str:
    """Return an id matching ^[A-Za-z0-9][A-Za-z0-9_.-]*$ and safe as a path segment."""
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", text.strip())
    text = re.sub(r"\.{2,}", ".", text)
    text = text.strip("_.-")
    if not text:
        text = fallback
    if not text[0].isalnum():
        text = "id_" + text.lstrip("_.-")
    if not _ID_RE.match(text):
        text = fallback
    return text


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_paid(holder: dict[str, Any], label: str, errors: list[str]) -> None:
    if "allow_paid" in holder and holder["allow_paid"] is not False:
        errors.append(f"budget_gate: {label}.allow_paid must be false ($0 local only)")
    budget = holder.get("budget")
    if "budget" in holder:
        if not isinstance(budget, dict):
            errors.append(f"budget_gate: {label}.budget must be an object")
            return
        if budget.get("allow_paid", False) is not False:
            errors.append(f"budget_gate: {label}.budget.allow_paid must be false ($0 local only)")
        for key in ("max_cost_usd", "estimated_cost_usd"):
            if key in budget and (not _is_number(budget[key]) or float(budget[key]) > 0):
                errors.append(f"budget_gate: {label}.budget.{key} must be 0 ($0 local only)")


def _enum(value: Any, allowed: tuple[str, ...], label: str, errors: list[str], default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str) or value not in allowed:
        errors.append(f"{label} must be one of {', '.join(allowed)}, got {value!r}")
        return default
    return value


def _safe_relative_path(value: Any, label: str, errors: list[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{label} must be a non-empty relative path string")
        return DEFAULT_ASSET_PACK
    text = value.strip().replace("\\", "/")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or ".." in parts or not parts:
        errors.append(f"{label} must be a relative path without '..' segments, got {value!r}")
        return DEFAULT_ASSET_PACK
    return "/".join(parts)


def _text(value: Any, label: str, errors: list[str]) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        errors.append(f"{label} must be a string")
        return ""
    return value


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def validate_brief_request(data: Any) -> BriefIntakeResult:
    """Validate and normalize a brief dict. Never raises on bad input."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return BriefIntakeResult(False, ["brief must be a JSON object"])

    unknown = sorted(str(k) for k in data if k not in _BRIEF_KEYS)
    if unknown:
        errors.append(f"unknown brief keys: {', '.join(unknown)}")
    _check_paid(data, "brief", errors)

    raw_id = data.get("brief_id", DEFAULT_BRIEF_ID)
    if raw_id is not None and not isinstance(raw_id, str):
        errors.append("brief_id must be a string")
        raw_id = DEFAULT_BRIEF_ID
    brief_id = sanitize_safe_id(raw_id, DEFAULT_BRIEF_ID)
    if isinstance(raw_id, str) and raw_id != brief_id:
        warnings.append(f"brief_id {raw_id!r} sanitized to {brief_id!r}")

    route = _enum(data.get("route"), SUPPORTED_ROUTES, "route", errors, DEFAULT_ROUTE)

    fps = data.get("fps", DEFAULT_FPS)
    if not isinstance(fps, int) or isinstance(fps, bool) or not (1 <= fps <= 120):
        errors.append(f"fps must be an integer in [1, 120], got {fps!r}")
        fps = DEFAULT_FPS

    width, height = DEFAULT_RESOLUTION["width"], DEFAULT_RESOLUTION["height"]
    if "resolution" in data:
        res = data["resolution"]
        if not isinstance(res, dict) or set(res) != {"width", "height"}:
            errors.append("resolution must be an object with exactly width and height")
        else:
            ok = True
            for dim in ("width", "height"):
                v = res[dim]
                if not isinstance(v, int) or isinstance(v, bool) or v < 2 or v % 2:
                    errors.append(f"resolution.{dim} must be an even integer >= 2, got {v!r}")
                    ok = False
            if ok:
                width, height = res["width"], res["height"]

    asset_pack = DEFAULT_ASSET_PACK
    if "asset_pack" in data:
        asset_pack = _safe_relative_path(data["asset_pack"], "asset_pack", errors)

    brief_prompt = _text(data.get("prompt"), "prompt", errors)
    defaults = {
        "cadence": _enum(data.get("cadence"), _CADENCES, "cadence", errors, "on_2s"),
        "screen_direction": _enum(
            data.get("screen_direction"), _SCREEN_DIRECTIONS, "screen_direction", errors, "neutral"
        ),
        "transition": _enum(data.get("transition"), _TRANSITIONS, "transition", errors, "cut"),
    }

    if "shots" in data:
        raw_shots = data["shots"]
        if "duration_s" in data or "shot_id" in data:
            errors.append("use either shots or top-level duration_s/shot_id, not both")
        if not isinstance(raw_shots, list) or not raw_shots:
            errors.append("shots must be a non-empty list")
            raw_shots = []
    else:
        raw_shots = [
            {k: data[k] for k in ("shot_id", "duration_s", "seed") if k in data}
        ]
        default_duration = (
            KLING_MIN_DURATION_S if data.get("route") == "BlueprintRoute" else DEFAULT_SHOT_DURATION_S
        )
        raw_shots[0].setdefault("duration_s", default_duration)

    if len(raw_shots) > MAX_SHOTS:
        errors.append(f"shot_cap: brief has {len(raw_shots)} shots, maximum is {MAX_SHOTS}")

    shots: list[BriefShot] = []
    used: set[str] = set()
    total = 0.0
    for i, raw in enumerate(raw_shots):
        label = f"shots[{i}]"
        if not isinstance(raw, dict):
            errors.append(f"{label} must be an object")
            continue
        bad = sorted(str(k) for k in raw if k not in _SHOT_KEYS)
        if bad:
            errors.append(f"{label} unknown keys: {', '.join(bad)}")
        _check_paid(raw, label, errors)

        shot_route = _enum(raw.get("route"), SUPPORTED_ROUTES, f"{label}.route", errors, route)
        default_duration = (
            KLING_MIN_DURATION_S if shot_route == "BlueprintRoute" else DEFAULT_SHOT_DURATION_S
        )
        duration = raw.get("duration_s", default_duration)
        if not _is_number(duration) or float(duration) <= 0:
            errors.append(f"{label}.duration_s must be a number > 0, got {duration!r}")
            duration = default_duration
        elif float(duration) > MAX_SHOT_DURATION_S:
            errors.append(
                f"duration_cap: {label}.duration_s {float(duration)} exceeds maximum {MAX_SHOT_DURATION_S}"
            )
        total += float(duration)

        fallback = brief_id if len(raw_shots) == 1 else f"{brief_id}_shot_{i + 1:02d}"
        raw_sid = raw.get("shot_id", fallback)
        if raw_sid is not None and not isinstance(raw_sid, str):
            errors.append(f"{label}.shot_id must be a string")
            raw_sid = fallback
        sid = sanitize_safe_id(raw_sid if raw_sid is not None else fallback, fallback)
        if isinstance(raw_sid, str) and raw_sid != sid:
            warnings.append(f"{label}.shot_id {raw_sid!r} sanitized to {sid!r}")
        if sid in used:
            errors.append(f"duplicate_shot_id: {label}.shot_id {sid!r} is already used")
        used.add(sid)

        prompt = _text(raw.get("prompt"), f"{label}.prompt", errors) if "prompt" in raw else brief_prompt

        scene_id: str | None = None
        if raw.get("scene_id") is not None:
            if not isinstance(raw["scene_id"], str):
                errors.append(f"{label}.scene_id must be a string")
            else:
                scene_id = sanitize_safe_id(raw["scene_id"], f"scene_{i + 1:02d}")
                if scene_id != raw["scene_id"]:
                    warnings.append(f"{label}.scene_id {raw['scene_id']!r} sanitized to {scene_id!r}")

        seed = raw.get("seed", 0)
        if not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
            errors.append(f"{label}.seed must be an integer >= 0, got {seed!r}")
            seed = 0

        shot_pack = asset_pack
        if "asset_pack" in raw:
            shot_pack = _safe_relative_path(raw["asset_pack"], f"{label}.asset_pack", errors)

        shot_provider = raw.get("provider", data.get("provider"))
        if shot_provider is not None:
            if not isinstance(shot_provider, str) or shot_provider not in _BRIEF_PROVIDERS:
                errors.append(
                    f"{label}.provider must be one of {', '.join(sorted(_BRIEF_PROVIDERS))}, "
                    f"got {shot_provider!r}"
                )
                shot_provider = None
            elif (
                shot_route == "BlueprintRoute"
                and shot_provider == KLING_PROVIDER
                and float(duration) < KLING_MIN_DURATION_S
            ):
                errors.append(f"{label}: Kling minimum 3 s, got duration_s {float(duration)}")

        shots.append(
            BriefShot(
                shot_id=sid,
                duration_s=float(duration),
                route=shot_route,
                prompt=prompt,
                scene_id=scene_id,
                cadence=_enum(raw.get("cadence"), _CADENCES, f"{label}.cadence", errors, defaults["cadence"]),
                screen_direction=_enum(
                    raw.get("screen_direction"),
                    _SCREEN_DIRECTIONS,
                    f"{label}.screen_direction",
                    errors,
                    defaults["screen_direction"],
                ),
                transition=_enum(
                    raw.get("transition"), _TRANSITIONS, f"{label}.transition", errors, defaults["transition"]
                ),
                seed=seed,
                asset_pack=shot_pack,
                provider=shot_provider if isinstance(shot_provider, str) else None,
            )
        )

    if total > MAX_TOTAL_DURATION_S:
        errors.append(f"duration_cap: total duration {total} s exceeds maximum {MAX_TOTAL_DURATION_S} s")

    # Scene ids must form contiguous runs (SequenceContract scene_order rule).
    closed: set[str] = set()
    current: str | None = None
    for i, shot in enumerate(shots):
        if i > 0 and shot.scene_id != current and current is not None:
            closed.add(current)
        if i > 0 and shot.scene_id != current and shot.scene_id in closed:
            errors.append(f"scene_order: shots[{i}] re-enters scene_id {shot.scene_id!r}")
        current = shot.scene_id

    if errors:
        return BriefIntakeResult(False, errors, warnings, None)
    request = BriefRequest(brief_id=brief_id, fps=fps, resolution=(width, height), shots=tuple(shots))
    return BriefIntakeResult(True, [], warnings, request)


# --------------------------------------------------------------------------- #
# Compilation
# --------------------------------------------------------------------------- #
def _normalize(req: Any) -> BriefRequest:
    if isinstance(req, BriefRequest):
        # Re-validate so a hand-built BriefRequest cannot bypass caps or id rules.
        data: dict[str, Any] = {
            "brief_id": req.brief_id,
            "fps": req.fps,
            "resolution": {"width": req.resolution[0], "height": req.resolution[1]},
            "shots": [
                {k: v for k, v in s.items() if v is not None} for s in req.to_dict()["shots"]
            ],
        }
        result = validate_brief_request(data)
    elif isinstance(req, BriefIntakeResult):
        if not req.accepted or req.request is None:
            raise ValueError("brief rejected: " + "; ".join(req.errors or ["no normalized request"]))
        return _normalize(req.request)
    else:
        result = validate_brief_request(req)
    if not result.accepted or result.request is None:
        raise ValueError("brief rejected: " + "; ".join(result.errors))
    return result.request


def _shot_contract(shot: BriefShot, fps: int, resolution: tuple[int, int]) -> dict[str, Any]:
    contract = build_shot_contract(shot.shot_id, shot.route)
    contract["duration_s"] = shot.duration_s
    contract["fps"] = fps
    contract["resolution"] = {"width": resolution[0], "height": resolution[1]}
    contract["cadence"] = shot.cadence
    contract["screen_direction"] = shot.screen_direction
    contract["transition"] = shot.transition
    contract["asset_pack"] = shot.asset_pack
    contract["seed"] = shot.seed
    contract["budget"] = copy.deepcopy(_ZERO_BUDGET)
    if shot.route == "BlueprintRoute":
        if shot.prompt:
            contract["blueprint"]["prompt"] = shot.prompt
        from animepipe.skinning.ingest import default_provider_for_omitted

        provider = shot.provider or default_provider_for_omitted(
            contract.get("blueprint"),
            contract["blueprint"].get("control_mode"),
            shot.duration_s,
        )
        contract["blueprint"]["provider"] = provider
        from animepipe.skinning.fallback_ladder import PROVIDER_CONTROL_DEFAULTS
        from animepipe.skinning.ingest import validate_provider_control_mode

        current_mode = contract["blueprint"].get("control_mode")
        if provider == GROK_PROVIDER:
            contract["blueprint"]["control_mode"] = DEFAULT_GROK_CONTROL_MODE
        elif provider == KLING_PROVIDER:
            contract["blueprint"]["control_mode"] = DEFAULT_KLING_CONTROL_MODE
        elif validate_provider_control_mode(provider, current_mode) is not None:
            inferred = dict(contract)
            inferred_bp = dict(contract["blueprint"])
            inferred_bp.pop("control_mode", None)
            inferred["blueprint"] = inferred_bp
            try:
                from animepipe.skinning.registry import get_skin_provider

                contract["blueprint"]["control_mode"] = get_skin_provider(provider).resolve_control_mode(
                    inferred
                )
            except ValueError:
                default_mode = PROVIDER_CONTROL_DEFAULTS.get(provider)
                if default_mode is None:
                    raise ValueError(f"no default control_mode for provider {provider!r}")
                contract["blueprint"]["control_mode"] = default_mode
    return contract


def _gate_check(contract: dict[str, Any]) -> None:
    res = ValidationGate().validate_shot_contract(contract, check_files=False)
    if not res.passed:
        raise ValueError("compiled ShotContract failed ValidationGate: " + "; ".join(res.errors))


def compile_brief_to_shot_contract(req: Any) -> dict[str, Any]:
    """Compile a single-shot brief into a ValidationGate-valid ShotContract dict.

    Accepts a brief dict, BriefRequest or accepted BriefIntakeResult. Raises
    ValueError if the brief is invalid or describes more than one shot.
    """
    request = _normalize(req)
    if len(request.shots) != 1:
        raise ValueError(
            f"compile_brief_to_shot_contract needs exactly one shot, brief has {len(request.shots)}; "
            "use compile_brief_to_sequence"
        )
    contract = _shot_contract(request.shots[0], request.fps, request.resolution)
    _gate_check(contract)
    return contract


def compile_brief_to_sequence(req: Any) -> dict[str, Any]:
    """Compile a brief into a sequence bundle.

    Returns {"sequence_contract": <SequenceContract dict>, "shot_contracts":
    {shot_id: <ShotContract dict>}, "contract_paths": {shot_id: relative path}}.
    Every ShotContract passes ValidationGate; the SequenceContract passes schema
    validation (full semantic validation needs the ShotContract files on disk).
    """
    request = _normalize(req)
    shot_contracts: dict[str, dict[str, Any]] = {}
    contract_paths: dict[str, str] = {}
    entries: list[dict[str, Any]] = []
    for shot in request.shots:
        contract = _shot_contract(shot, request.fps, request.resolution)
        _gate_check(contract)
        shot_contracts[shot.shot_id] = contract
        path = f"{shot.shot_id}{SHOT_CONTRACT_SUFFIX}"
        contract_paths[shot.shot_id] = path
        entry: dict[str, Any] = {"shot_id": shot.shot_id, "contract_path": path}
        if shot.scene_id is not None:
            entry["scene_id"] = shot.scene_id
        entries.append(entry)
    sequence = {
        "sequence_id": request.brief_id,
        "fps": request.fps,
        "resolution": {"width": request.resolution[0], "height": request.resolution[1]},
        "shots": entries,
        "budget": copy.deepcopy(_ZERO_BUDGET),
    }
    res = validate_sequence_contract(sequence, check_files=False)
    hard = [e for e in res.errors]
    if hard:
        raise ValueError("compiled SequenceContract failed validation: " + "; ".join(hard))
    return {
        "sequence_contract": sequence,
        "shot_contracts": shot_contracts,
        "contract_paths": contract_paths,
    }
