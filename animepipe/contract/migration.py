"""Idempotent forward-migrator for ShotContract and SequenceContract documents.

Older contract documents (v0, v1.0, v1.1) are brought up to the current
contract layout and its documented defaults without ever mutating the caller's
input. Every migration works on a deep copy and applies a fixed, ordered list of
small steps; running a migration on an already migrated document is a no-op, so
``migrate(migrate(x).migrated).migrated == migrate(x).migrated``.

Steps applied (only when needed):

* Legacy version labels (``contract_version``, ``schema_version``, ``version``)
  are read for version detection and removed, because both current schemas set
  ``additionalProperties: false``.
* Legacy key aliases are renamed to their current names when the current name is
  absent (for example ``duration`` -> ``duration_s``).
* A ``resolution`` given as a ``[width, height]`` pair or a ``"WxH"`` string is
  converted to ``{"width": ..., "height": ...}``; integral floats become ints;
  odd v0 sizes are rounded up to the next even value (minimum 2) for yuv420p.
* Missing documented defaults are filled: ``fps`` 24 (ShotContract only),
  ``budget`` keys ``allow_paid: false``, ``max_cost_usd: 0``, ``estimated_cost_usd: 0``
  (at every budget location), and ``blueprint.execution_mode`` ``manual_handoff``.
* The retired v0 ``post.upscale`` value ``realesrgan`` becomes ``ffmpeg_lanczos``.
* ``shots`` given as a path -> ShotContract mapping becomes an ordered list of
  shot entries; string shot entries and legacy ``path`` / ``id`` keys are
  normalised to ``{"shot_id": ..., "contract_path": ...}``.

The migrator never drops unknown keys that it cannot map, never flips an explicit
``allow_paid: true`` to false, and never invents required creative fields. The
result reports whether the migrated document passes the current schema
(ShotContract: the ValidationGate; SequenceContract: schema only, no file checks),
so callers can fail closed.

Canonical terms only: ShotContract, SequenceContract, AssetPack, PuppetRoute,
BlueprintRoute, PostRecipe, ValidationGate.
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

from jsonschema import Draft202012Validator

from animepipe.contract.sequence import validate_sequence_contract
from animepipe.contract.validation_gate import ValidationGate, load_schema

__all__ = [
    "CONTRACT_VERSIONS",
    "LATEST_CONTRACT_VERSION",
    "MigrationResult",
    "MigrationStep",
    "detect_contract_version",
    "migrate_sequence_contract",
    "migrate_shot_contract",
]

VERSION_V0 = "v0"
VERSION_V1_0 = "v1.0"
VERSION_V1_1 = "v1.1"
LATEST_CONTRACT_VERSION = "v1.2"
UNKNOWN_CONTRACT_VERSION = "unknown"
CONTRACT_VERSIONS: tuple[str, ...] = (
    VERSION_V0,
    VERSION_V1_0,
    VERSION_V1_1,
    LATEST_CONTRACT_VERSION,
)

_VERSION_ORDER = {name: i for i, name in enumerate(CONTRACT_VERSIONS)}
_VERSION_KEYS = ("contract_version", "schema_version", "version")
_VERSION_ALIASES: dict[str, str] = {
    "v0": VERSION_V0,
    "0": VERSION_V0,
    "0.0": VERSION_V0,
    "0.1": VERSION_V0,
    "0.1.0": VERSION_V0,
    "v1": VERSION_V1_0,
    "v1.0": VERSION_V1_0,
    "1": VERSION_V1_0,
    "1.0": VERSION_V1_0,
    "v1.1": VERSION_V1_1,
    "1.1": VERSION_V1_1,
    "v1.2": LATEST_CONTRACT_VERSION,
    "1.2": LATEST_CONTRACT_VERSION,
    "v1.3": LATEST_CONTRACT_VERSION,
    "1.3": LATEST_CONTRACT_VERSION,
    "latest": LATEST_CONTRACT_VERSION,
}

DEFAULT_FPS = 24
DEFAULT_EXECUTION_MODE = "manual_handoff"
BUDGET_DEFAULTS: dict[str, Any] = {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0}
RETIRED_UPSCALE = "realesrgan"
REPLACEMENT_UPSCALE = "ffmpeg_lanczos"

_SHOT_KEY_ALIASES: tuple[tuple[str, str], ...] = (
    ("id", "shot_id"),
    ("shot_name", "shot_id"),
    ("duration", "duration_s"),
    ("duration_sec", "duration_s"),
    ("duration_seconds", "duration_s"),
    ("frame_rate", "fps"),
    ("asset_pack_path", "asset_pack"),
    ("asset_pack_dir", "asset_pack"),
    ("random_seed", "seed"),
    ("post_recipe", "post"),
)
_SEQUENCE_KEY_ALIASES: tuple[tuple[str, str], ...] = (
    ("id", "sequence_id"),
    ("frame_rate", "fps"),
)
_SHOT_ENTRY_KEY_ALIASES: tuple[tuple[str, str], ...] = (
    ("id", "shot_id"),
    ("path", "contract_path"),
    ("contract", "contract_path"),
    ("shot_contract_path", "contract_path"),
)
_ROUTE_ALIASES: dict[str, str] = {
    "puppet": "PuppetRoute",
    "puppet_route": "PuppetRoute",
    "puppetroute": "PuppetRoute",
    "2d": "PuppetRoute",
    "blueprint": "BlueprintRoute",
    "blueprint_route": "BlueprintRoute",
    "blueprintroute": "BlueprintRoute",
    "3d": "BlueprintRoute",
}

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_SIZE_RE = re.compile(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$")
_LEGACY_TOP_KEYS = (
    "duration",
    "duration_sec",
    "duration_seconds",
    "frame_rate",
    "width",
    "height",
    "post_recipe",
)

_Step = tuple[str, str, str]


@dataclass(frozen=True)
class MigrationStep:
    """One applied change: the step name, the JSON-pointer-like path, and a description."""

    step: str
    path: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"step": self.step, "path": self.path, "detail": self.detail}


@dataclass
class MigrationResult:
    """Outcome of one migration.

    ``migrated`` is always a new object graph (never the caller's dict).
    ``changed`` is true when at least one step was applied.
    """

    migrated: dict[str, Any]
    source_version: str
    target_version: str = LATEST_CONTRACT_VERSION
    steps: list[MigrationStep] = field(default_factory=list)
    changed: bool = False
    valid: bool = False
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "migrated": copy.deepcopy(self.migrated),
            "source_version": self.source_version,
            "target_version": self.target_version,
            "steps": [s.to_dict() for s in self.steps],
            "changed": self.changed,
            "valid": self.valid,
            "errors": list(self.errors),
        }


# --------------------------------------------------------------------------- helpers


def _normalise_version_label(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        value = f"{value:g}" if isinstance(value, float) else str(value)
    if not isinstance(value, str):
        return None
    return _VERSION_ALIASES.get(value.strip().lower())


def _explicit_version(data: Mapping[str, Any]) -> str | None:
    for key in _VERSION_KEYS:
        if key in data:
            label = _normalise_version_label(data[key])
            if label is not None:
                return label
    return None


def _is_sequence_like(data: Mapping[str, Any]) -> bool:
    if "shots" in data or "sequence_id" in data:
        return True
    return "shot_id" not in data and "route" not in data and "duration_s" not in data


def _older(current: str, candidate: str) -> str:
    return candidate if _VERSION_ORDER[candidate] < _VERSION_ORDER[current] else current


def _integral_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _resolution_is_v0_shaped(res: Any) -> bool:
    if isinstance(res, (list, tuple, str)):
        return True
    if isinstance(res, dict):
        for dim in ("width", "height"):
            n = _integral_int(res.get(dim))
            if n is not None and (n < 2 or n % 2):
                return True
    return False


def _budget_lacks_defaults(budget: Any) -> bool:
    return not isinstance(budget, dict) or any(k not in budget for k in BUDGET_DEFAULTS)


def _detect_shot_version(data: Mapping[str, Any]) -> str:
    version = LATEST_CONTRACT_VERSION
    post = data.get("post")
    if (
        _resolution_is_v0_shaped(data.get("resolution"))
        or (isinstance(post, dict) and post.get("upscale") == RETIRED_UPSCALE)
        or any(k in data for k in _LEGACY_TOP_KEYS)
        or ("width" in data and "height" in data)
        or (isinstance(data.get("route"), str) and data["route"] in _ROUTE_ALIASES)
    ):
        version = _older(version, VERSION_V0)
    if "budget" not in data or "fps" not in data:
        version = _older(version, VERSION_V1_0)
    if _budget_lacks_defaults(data.get("budget")):
        version = _older(version, VERSION_V1_1)
    blueprint = data.get("blueprint")
    if isinstance(blueprint, dict) and "execution_mode" not in blueprint:
        version = _older(version, VERSION_V1_1)
    return version


def _detect_sequence_version(data: Mapping[str, Any]) -> str:
    version = LATEST_CONTRACT_VERSION
    shots = data.get("shots")
    if isinstance(shots, dict) or (
        isinstance(shots, list) and any(not isinstance(s, dict) for s in shots)
    ):
        version = _older(version, VERSION_V0)
    if isinstance(shots, list):
        for entry in shots:
            if isinstance(entry, dict) and (
                "contract_path" not in entry or "shot_id" not in entry
            ):
                version = _older(version, VERSION_V0)
    if _resolution_is_v0_shaped(data.get("resolution")) or any(
        k in data for k in ("frame_rate", "width", "height")
    ):
        version = _older(version, VERSION_V0)
    if "budget" not in data:
        version = _older(version, VERSION_V1_0)
    if _budget_lacks_defaults(data.get("budget")):
        version = _older(version, VERSION_V1_1)
    return version


def detect_contract_version(data: Any) -> str:
    """Return the contract version of ``data``.

    One of ``"v0"``, ``"v1.0"``, ``"v1.1"``, ``"v1.2"`` (the latest layout), or
    ``"unknown"`` when ``data`` is not a JSON object. An explicit
    ``contract_version`` / ``schema_version`` / ``version`` label wins; otherwise
    the version is inferred from legacy shapes and missing documented defaults.
    The input is never modified.
    """
    if not isinstance(data, Mapping):
        return UNKNOWN_CONTRACT_VERSION
    explicit = _explicit_version(data)
    if explicit is not None:
        return explicit
    if _is_sequence_like(data):
        return _detect_sequence_version(data)
    return _detect_shot_version(data)


# --------------------------------------------------------------------------- steps


def _remove_version_labels(doc: dict[str, Any], steps: list[_Step]) -> None:
    for key in _VERSION_KEYS:
        if key in doc:
            value = doc.pop(key)
            steps.append(("remove_version_label", f"/{key}", f"removed version label {value!r}"))


def _rename_aliases(
    obj: dict[str, Any], aliases: tuple[tuple[str, str], ...], base: str, steps: list[_Step]
) -> None:
    for old, new in aliases:
        if old in obj and new not in obj:
            obj[new] = obj.pop(old)
            steps.append(("rename_key", f"{base}/{old}", f"renamed {old!r} to {new!r}"))


def _normalise_route(doc: dict[str, Any], steps: list[_Step]) -> None:
    route = doc.get("route")
    if isinstance(route, str) and route not in ("PuppetRoute", "BlueprintRoute"):
        canonical = _ROUTE_ALIASES.get(route.strip().lower())
        if canonical is not None:
            doc["route"] = canonical
            steps.append(("normalise_route", "/route", f"{route!r} -> {canonical!r}"))


def _coerce_dimension(value: Any) -> Any:
    n = _integral_int(value)
    if n is not None:
        return n
    if isinstance(value, float) and math.isfinite(value):
        return math.ceil(value)
    return value


def _normalise_resolution(doc: dict[str, Any], base: str, steps: list[_Step]) -> None:
    if "resolution" not in doc and "width" in doc and "height" in doc:
        doc["resolution"] = {"width": doc.pop("width"), "height": doc.pop("height")}
        steps.append(
            ("normalise_resolution", f"{base}/resolution", "built resolution from width/height")
        )
    if "resolution" not in doc:
        return
    res = doc["resolution"]
    path = f"{base}/resolution"
    if isinstance(res, (list, tuple)) and len(res) == 2:
        res = {"width": res[0], "height": res[1]}
        doc["resolution"] = res
        steps.append(("normalise_resolution", path, "converted [width, height] pair to object"))
    elif isinstance(res, str):
        match = _SIZE_RE.match(res)
        if match:
            res = {"width": int(match.group(1)), "height": int(match.group(2))}
            doc["resolution"] = res
            steps.append(("normalise_resolution", path, "parsed 'WxH' string to object"))
    if not isinstance(res, dict):
        return
    for dim in ("width", "height"):
        if dim not in res:
            continue
        value = res[dim]
        coerced = _coerce_dimension(value)
        if coerced != value or type(coerced) is not type(value):
            res[dim] = coerced
            steps.append(
                ("normalise_resolution", f"{path}/{dim}", f"{value!r} -> {coerced!r}")
            )
        n = _integral_int(res[dim])
        if n is None:
            continue
        fixed = max(n, 2)
        if fixed % 2:
            fixed += 1
        if fixed != n:
            res[dim] = fixed
            steps.append(
                ("even_resolution", f"{path}/{dim}", f"{n} -> {fixed} (even, >= 2 for yuv420p)")
            )


def _fill_fps(doc: dict[str, Any], steps: list[_Step]) -> None:
    if "fps" not in doc:
        doc["fps"] = DEFAULT_FPS
        steps.append(("fill_default", "/fps", f"fps default {DEFAULT_FPS}"))


def _fill_budget(container: dict[str, Any], base: str, steps: list[_Step], *, create: bool) -> None:
    if "budget" not in container:
        if not create:
            return
        container["budget"] = {}
        steps.append(("fill_default", f"{base}/budget", "added empty budget"))
    budget = container["budget"]
    if not isinstance(budget, dict):
        return
    for key, default in BUDGET_DEFAULTS.items():
        if key not in budget:
            budget[key] = default
            steps.append(
                ("fill_default", f"{base}/budget/{key}", f"{key} default {default!r}")
            )


def _fill_execution_mode(doc: dict[str, Any], steps: list[_Step]) -> None:
    blueprint = doc.get("blueprint")
    if isinstance(blueprint, dict) and "execution_mode" not in blueprint:
        blueprint["execution_mode"] = DEFAULT_EXECUTION_MODE
        steps.append(
            (
                "fill_default",
                "/blueprint/execution_mode",
                f"execution_mode default {DEFAULT_EXECUTION_MODE!r}",
            )
        )


def _replace_retired_upscale(doc: dict[str, Any], steps: list[_Step]) -> None:
    post = doc.get("post")
    if isinstance(post, dict) and post.get("upscale") == RETIRED_UPSCALE:
        post["upscale"] = REPLACEMENT_UPSCALE
        steps.append(
            (
                "replace_retired_upscale",
                "/post/upscale",
                f"{RETIRED_UPSCALE!r} -> {REPLACEMENT_UPSCALE!r}",
            )
        )


def _derive_shot_id(contract_path: str, index: int) -> str:
    stem = PurePath(contract_path.replace("\\", "/")).name
    if stem.lower().endswith(".json"):
        stem = stem[: -len(".json")]
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", stem)
    if not _ID_RE.match(cleaned):
        cleaned = f"shot_{index + 1:02d}"
    return cleaned


def _normalise_shots(doc: dict[str, Any], steps: list[_Step]) -> None:
    shots = doc.get("shots")
    if isinstance(shots, dict):
        entries: list[Any] = []
        for key, value in shots.items():
            if isinstance(value, str):
                entries.append({"shot_id": str(key), "contract_path": value})
            elif isinstance(value, dict):
                entry = copy.deepcopy(value)
                entry.setdefault("shot_id", str(key))
                entries.append(entry)
            else:
                entries.append(value)
        doc["shots"] = entries
        shots = entries
        steps.append(("normalise_shots", "/shots", "converted shot mapping to ordered list"))
    if not isinstance(shots, list):
        return
    for index, entry in enumerate(shots):
        base = f"/shots/{index}"
        if isinstance(entry, str):
            shots[index] = {"shot_id": _derive_shot_id(entry, index), "contract_path": entry}
            steps.append(("normalise_shots", base, "converted path string to shot entry"))
            continue
        if not isinstance(entry, dict):
            continue
        _rename_aliases(entry, _SHOT_ENTRY_KEY_ALIASES, base, steps)
        if "shot_id" not in entry and isinstance(entry.get("contract_path"), str):
            entry["shot_id"] = _derive_shot_id(entry["contract_path"], index)
            steps.append(("normalise_shots", f"{base}/shot_id", "derived shot_id from path"))
        _fill_budget(entry, base, steps, create=False)


def _fill_cue_defaults(cues: Any, base: str, steps: list[_Step]) -> None:
    if not isinstance(cues, list):
        return
    for index, cue in enumerate(cues):
        if isinstance(cue, dict) and "start_offset_s" not in cue:
            cue["start_offset_s"] = 0
            steps.append(
                ("fill_default", f"{base}/{index}/start_offset_s", "start_offset_s default 0")
            )


# --------------------------------------------------------------------------- drivers


def _shot_schema_errors(doc: Any) -> list[str]:
    return list(ValidationGate().validate_shot_contract(doc).errors)


def _sequence_schema_errors(doc: Any) -> list[str]:
    validator = Draft202012Validator(load_schema("sequence_contract"))
    errors = sorted(validator.iter_errors(doc), key=lambda e: [str(p) for p in e.absolute_path])
    out = []
    for err in errors:
        loc = "/".join(str(p) for p in err.absolute_path) or "<root>"
        out.append(f"schema:sequence_contract: {loc}: {err.message}")
    if not out and isinstance(doc, dict):
        semantic = validate_sequence_contract(doc, check_files=False)
        out.extend(e for e in semantic.errors if not e.startswith("schema:"))
    return out


def _migrate(
    data: Any,
    apply_steps: Callable[[dict[str, Any], list[_Step]], None],
    validate: Callable[[Any], list[str]],
) -> MigrationResult:
    if not isinstance(data, Mapping):
        raise TypeError(f"contract must be a JSON object (dict), got {type(data).__name__}")
    source_version = detect_contract_version(data)
    doc: dict[str, Any] = copy.deepcopy(dict(data))
    raw_steps: list[_Step] = []
    apply_steps(doc, raw_steps)
    steps = [MigrationStep(step, path, detail) for step, path, detail in raw_steps]
    errors = validate(doc)
    return MigrationResult(
        migrated=doc,
        source_version=source_version,
        target_version=LATEST_CONTRACT_VERSION,
        steps=steps,
        changed=bool(steps),
        valid=not errors,
        errors=errors,
    )


def _apply_shot_steps(doc: dict[str, Any], steps: list[_Step]) -> None:
    _remove_version_labels(doc, steps)
    _rename_aliases(doc, _SHOT_KEY_ALIASES, "", steps)
    _normalise_route(doc, steps)
    _normalise_resolution(doc, "", steps)
    _fill_fps(doc, steps)
    _replace_retired_upscale(doc, steps)
    _fill_execution_mode(doc, steps)
    _fill_budget(doc, "", steps, create=True)


def _apply_sequence_steps(doc: dict[str, Any], steps: list[_Step]) -> None:
    _remove_version_labels(doc, steps)
    _rename_aliases(doc, _SEQUENCE_KEY_ALIASES, "", steps)
    _normalise_resolution(doc, "", steps)
    _normalise_shots(doc, steps)
    _fill_cue_defaults(doc.get("audio_bed_cues"), "/audio_bed_cues", steps)
    shots = doc.get("shots")
    if isinstance(shots, list):
        for index, entry in enumerate(shots):
            if isinstance(entry, dict):
                _fill_cue_defaults(
                    entry.get("audio_bed_cues"), f"/shots/{index}/audio_bed_cues", steps
                )
    _fill_budget(doc, "", steps, create=True)


def migrate_shot_contract(data: Mapping[str, Any]) -> MigrationResult:
    """Migrate a ShotContract dict to the latest layout and defaults.

    Pure: ``data`` is deep-copied and never mutated. Idempotent: migrating the
    result again applies no steps and yields an equal ``migrated`` dict.
    Raises ``TypeError`` when ``data`` is not a mapping.
    """
    return _migrate(data, _apply_shot_steps, _shot_schema_errors)


def migrate_sequence_contract(data: Mapping[str, Any]) -> MigrationResult:
    """Migrate a SequenceContract dict to the latest layout and defaults.

    Pure and idempotent like :func:`migrate_shot_contract`. Validation is
    schema-level plus file-independent semantic checks (no file system reads).
    Raises ``TypeError`` when ``data`` is not a mapping.
    """
    return _migrate(data, _apply_sequence_steps, _sequence_schema_errors)
