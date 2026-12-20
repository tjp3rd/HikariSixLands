"""Read-only registry and validation helpers for the performance vocabulary.

Pure standard-library module. It loads the lore-free JSON data tables in
`animepipe/performance/data/` and exposes small lookup and validation
helpers used by the performance cue composer.
"""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from collections.abc import Iterable
from typing import Any, Mapping, Sequence

DATA_DIR: Path = Path(__file__).resolve().parent / "data"

_CANONICAL_SYNC_ORDER: tuple[str, ...] = (
    "start",
    "ready",
    "strokeStart",
    "stroke",
    "strokeEnd",
    "relax",
    "end",
)
_ATTACK_PEAK: str = "attackPeak"
_BLINK_EXPRESSIONS: frozenset[str] = frozenset({"blink", "blinkLeft", "blinkRight"})
_MOUTH_EXPRESSIONS: frozenset[str] = frozenset({"aa", "ih", "ou", "ee", "oh"})
_LOOK_EXPRESSIONS: frozenset[str] = frozenset(
    {"lookUp", "lookDown", "lookLeft", "lookRight"}
)


def _load_json(filename: str) -> dict[str, Any]:
    path = DATA_DIR / filename
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"Performance data file must contain a JSON object: {filename}")
    return data


def _names(container: Any) -> set[str]:
    """Return the set of names in a mapping (its keys) or a sequence (its items)."""
    if isinstance(container, Mapping):
        return {str(key) for key in container}
    if isinstance(container, (list, tuple)):
        names: set[str] = set()
        for item in container:
            if isinstance(item, Mapping):
                for field in ("name", "code", "id", "au"):
                    if field in item:
                        names.add(str(item[field]))
                        break
            else:
                names.add(str(item))
        return names
    return set()


@lru_cache(maxsize=1)
def _load_facs_data() -> dict[str, Any]:
    """Load and cache `facs_and_blendshapes.json` (internal; callers must not mutate the result)."""
    return _load_json("facs_and_blendshapes.json")


def load_facs_data() -> dict[str, Any]:
    """Return a deep copy of `facs_and_blendshapes.json`; mutating it never affects the cache."""
    return copy.deepcopy(_load_facs_data())


@lru_cache(maxsize=1)
def _load_visemes_data() -> dict[str, Any]:
    """Load and cache `visemes_and_sync.json` (internal; callers must not mutate the result)."""
    return _load_json("visemes_and_sync.json")


def load_visemes_data() -> dict[str, Any]:
    """Return a deep copy of `visemes_and_sync.json`; mutating it never affects the cache."""
    return copy.deepcopy(_load_visemes_data())


@lru_cache(maxsize=1)
def _load_body_data() -> dict[str, Any]:
    """Load and cache `body_and_staging.json` (internal; callers must not mutate the result)."""
    return _load_json("body_and_staging.json")


def load_body_data() -> dict[str, Any]:
    """Return a deep copy of `body_and_staging.json`; mutating it never affects the cache."""
    return copy.deepcopy(_load_body_data())


@lru_cache(maxsize=1)
def _load_acting_data() -> dict[str, Any]:
    """Load and cache `anime_acting_and_gaze.json` (internal; callers must not mutate the result)."""
    return _load_json("anime_acting_and_gaze.json")


def load_acting_data() -> dict[str, Any]:
    """Return a deep copy of `anime_acting_and_gaze.json`; mutating it never affects the cache."""
    return copy.deepcopy(_load_acting_data())


@lru_cache(maxsize=1)
def _load_recipes_data() -> dict[str, Any]:
    """Load and cache `emotion_recipes.json` (internal; callers must not mutate the result)."""
    return _load_json("emotion_recipes.json")


def load_recipes_data() -> dict[str, Any]:
    """Return a deep copy of `emotion_recipes.json`; mutating it never affects the cache."""
    return copy.deepcopy(_load_recipes_data())


def list_recipes() -> list[str]:
    """Return all known performance recipe ids in sorted order."""
    return sorted(_load_recipes_data()["recipes"].keys())


def validate_recipe_id(recipe_id: str) -> bool:
    """Return True if `recipe_id` is a string naming a known recipe."""
    return isinstance(recipe_id, str) and recipe_id in _load_recipes_data()["recipes"]


def get_recipe(recipe_id: str) -> dict[str, Any]:
    """Return a deep copy of the recipe dict for `recipe_id`; raise KeyError if unknown."""
    recipes = _load_recipes_data()["recipes"]
    if not isinstance(recipe_id, str) or recipe_id not in recipes:
        raise KeyError(f"Unknown performance recipe: {recipe_id!r}")
    return copy.deepcopy(recipes[recipe_id])


def emotion_coords(recipe_id: str) -> tuple[float, float, float]:
    """Return (pleasure, arousal, dominance) coordinates for a recipe."""
    pad = get_recipe(recipe_id)["pad"]
    return (float(pad["pleasure"]), float(pad["arousal"]), float(pad["dominance"]))


def viseme_to_puppet(viseme_code: str) -> str:
    """Map a Rhubarb viseme code (A-H, X) to a puppet shape: closed, half or open."""
    visemes = _load_visemes_data()["rhubarb_visemes"]
    if not isinstance(viseme_code, str):
        raise KeyError(f"Unknown viseme code: {viseme_code!r}")
    code = viseme_code.strip().upper()
    if code not in visemes:
        raise KeyError(f"Unknown viseme code: {viseme_code!r}")
    return str(visemes[code]["puppet_3_shape"])


def validate_au_codes(au_codes: Sequence[str]) -> list[str]:
    """Return AU codes not present in the FACS registry, preserving input order.

    Raise TypeError if `au_codes` is a bare `str`/`bytes` (which would iterate
    characters) or is not an iterable of codes.
    """
    if isinstance(au_codes, (str, bytes, bytearray)) or not isinstance(au_codes, Iterable):
        raise TypeError(
            "au_codes must be an iterable of AU code strings, not "
            f"{type(au_codes).__name__}"
        )
    known = _names(_load_facs_data()["facs_action_units"])
    return [code for code in au_codes if not (isinstance(code, str) and code in known)]


def check_vrm_overrides(
    vrm_expression: str,
    vrm_overrides: Mapping[str, str],
    *,
    eyes_closed: bool = False,
) -> list[str]:
    """Return warning strings for VRM expression override conflicts."""
    warnings: list[str] = []
    vrm = _load_facs_data().get("vrm_1_expressions", {})
    fields = _names(vrm.get("override_fields", ["overrideBlink", "overrideLookAt", "overrideMouth"]))
    modes = _names(vrm.get("override_modes", ["none", "block", "blend"]))
    overrides: Mapping[str, str] = vrm_overrides if isinstance(vrm_overrides, Mapping) else {}

    for field, value in overrides.items():
        if field not in fields:
            warnings.append(
                f"Unknown VRM override field {field!r}; allowed fields: "
                f"{', '.join(sorted(fields))}."
            )
        if not (isinstance(value, str) and value in modes):
            warnings.append(
                f"Invalid VRM override value {value!r} for {field!r}; allowed values: "
                f"{', '.join(sorted(modes))}."
            )

    if (eyes_closed or vrm_expression in _BLINK_EXPRESSIONS) and overrides.get(
        "overrideBlink", "none"
    ) == "none":
        warnings.append(
            "Closed eyes or a blink expression can conflict with other eye shapes; "
            "set overrideBlink to 'block' or 'blend' to avoid eye-clipping/blink conflict."
        )
    if vrm_expression in _MOUTH_EXPRESSIONS and overrides.get("overrideMouth", "none") == "none":
        warnings.append(
            f"Mouth viseme expression {vrm_expression!r} can conflict with other mouth shapes; "
            "set overrideMouth to 'block' or 'blend'."
        )
    if vrm_expression in _LOOK_EXPRESSIONS and overrides.get("overrideLookAt", "none") == "none":
        warnings.append(
            f"Gaze expression {vrm_expression!r} can conflict with look-at targeting; "
            "set overrideLookAt to 'block' or 'blend'."
        )
    return warnings


def _sync_order() -> list[str]:
    points = _load_visemes_data().get("bml_sync_points", [])
    named: list[tuple[int, str]] = []
    if isinstance(points, list):
        for index, item in enumerate(points):
            if isinstance(item, Mapping) and isinstance(item.get("name"), str):
                order = item.get("order", index)
                named.append((order if isinstance(order, int) else index, item["name"]))
    if not named:
        return list(_CANONICAL_SYNC_ORDER)
    return [name for _, name in sorted(named, key=lambda pair: pair[0])]


def _is_bad_time(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return True
    if value != value or value in (float('inf'), float('-inf')):
        return True
    return value < 0


def validate_sync_points(sync_times: Mapping[str, float]) -> list[str]:
    """Return error strings for BML/McNeill sync-point timestamps (empty = valid)."""
    errors: list[str] = []
    if not isinstance(sync_times, Mapping):
        return ["Sync points must be a mapping of sync-point name to time in seconds."]

    order = _sync_order()
    allowed = set(order) | {_ATTACK_PEAK}

    for key in sync_times:
        if key not in allowed:
            errors.append(
                f"Unknown sync point {key!r}; allowed: {', '.join(order + [_ATTACK_PEAK])}."
            )

    valid: dict[str, float] = {}
    for key, value in sync_times.items():
        if key not in allowed:
            continue
        if _is_bad_time(value):
            errors.append(
                f"Sync point {key!r} must be a non-negative number (not a boolean); "
                f"got {value!r}."
            )
        else:
            valid[key] = float(value)

    present = [name for name in order if name in valid]
    for earlier, later in zip(present, present[1:]):
        if valid[later] < valid[earlier]:
            errors.append(
                f"Sync point {later!r} ({valid[later]}) occurs before "
                f"{earlier!r} ({valid[earlier]}); sync points must be in non-decreasing order."
            )

    if _ATTACK_PEAK in valid:
        peak = valid[_ATTACK_PEAK]
        if "strokeStart" in valid and peak < valid["strokeStart"]:
            errors.append(
                f"attackPeak ({peak}) occurs before strokeStart ({valid['strokeStart']}); "
                "attackPeak must fall between strokeStart and strokeEnd."
            )
        if "strokeEnd" in valid and peak > valid["strokeEnd"]:
            errors.append(
                f"attackPeak ({peak}) occurs after strokeEnd ({valid['strokeEnd']}); "
                "attackPeak must fall between strokeStart and strokeEnd."
            )
    return errors
