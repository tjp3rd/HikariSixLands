"""Scaffold: schema-valid starter ShotContract, BeatSheet and AssetPack generator.

Creates a portable starter shot directory that passes ValidationGate with zero
errors out of the box, for either PuppetRoute or BlueprintRoute. All paths
written into the JSON documents are relative to the output directory, so the
generated directory can be moved or copied anywhere.

Layout written under `output_dir`:

    output_dir/
        shot_contract.json
        beat_sheet.json
        asset_pack.json            (copy of the AssetPack sheet)
        asset_pack/
            sheet.json             (AssetPack sheet referenced by the ShotContract)
            angles|expressions|props|deltas/   (empty placeholder slot folders)

Standard library plus existing animepipe modules only; no network, $0.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from animepipe.performance.registry import list_recipes, validate_recipe_id
from animepipe.provider_defaults import (
    DEFAULT_KLING_CONTROL_MODE,
    KLING_MIN_DURATION_S,
    KLING_PROVIDER,
)

SUPPORTED_ROUTES: tuple[str, ...] = ("PuppetRoute", "BlueprintRoute")

SHOT_CONTRACT_FILENAME = "shot_contract.json"
BEAT_SHEET_FILENAME = "beat_sheet.json"
ASSET_PACK_FILENAME = "asset_pack.json"
ASSET_PACK_DIRNAME = "asset_pack"
SHEET_FILENAME = "sheet.json"
SLOT_CATEGORIES: tuple[str, ...] = ("angles", "expressions", "props", "deltas")

_SHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

_DEFAULT_DURATION_S = 2.0
_DEFAULT_KLING_DURATION_S = KLING_MIN_DURATION_S
_DEFAULT_FPS = 24
_DEFAULT_SEED = 0


def _post_recipe() -> dict[str, Any]:
    """Neutral PostRecipe block shared by both routes (upscale 'none' suits image_to_video)."""
    return {
        "strip_ai_audio": True,
        "dedup_frames": False,
        "hit_stop": None,
        "impact_flash": None,
        "camera_shake": None,
        "upscale": "none",
        "grade": "elden_dark_fantasy",
        "loudnorm": False,
    }


def build_shot_contract(shot_id: str, route: str) -> dict[str, Any]:
    """Return a schema-valid starter ShotContract dict for `route` (no files written)."""
    contract: dict[str, Any] = {
        "shot_id": shot_id,
        "route": route,
        "duration_s": _DEFAULT_DURATION_S,
        "fps": _DEFAULT_FPS,
        "resolution": {"width": 1920, "height": 1080},
        "cadence": "on_2s",
        "screen_direction": "neutral",
        "transition": "cut",
        "asset_pack": ASSET_PACK_DIRNAME,
        "seed": _DEFAULT_SEED,
        "post": _post_recipe(),
        "budget": {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0},
    }
    if route == "PuppetRoute":
        contract["puppet"] = {"mode": "harmony_hold"}
    else:
        # Kling 4.0 (the default model when blueprint.model is omitted) needs duration_s >= 3.
        contract["duration_s"] = _DEFAULT_KLING_DURATION_S
        contract["blueprint"] = {
            "control_mode": DEFAULT_KLING_CONTROL_MODE,
            "execution_mode": "manual_handoff",
            "provider": KLING_PROVIDER,
            "prompt": "",
        }
    return contract


def build_beat_sheet(shot_id: str, performance_recipe: str | None = None) -> dict[str, Any]:
    """Return a schema-valid starter BeatSheet dict with one beat for `shot_id`."""
    beat: dict[str, Any] = {"beat_id": "beat_01", "shot_id": shot_id, "label": "starter beat"}
    if performance_recipe is not None:
        beat["performance_recipe"] = performance_recipe
    return {"beat_sheet_id": f"{shot_id}_beats", "beats": [beat]}


def build_asset_pack_sheet(shot_id: str) -> dict[str, Any]:
    """Return a schema-valid empty AssetPack sheet (no slot files required)."""
    sheet: dict[str, Any] = {"pack_id": f"{shot_id}_pack", "version": "v0"}
    for category in SLOT_CATEGORIES:
        sheet[category] = {}
    return sheet


def _write_json(path: Path, doc: dict[str, Any]) -> None:
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _validate_inputs(shot_id: str, route: str, performance_recipe: str | None) -> None:
    if not isinstance(shot_id, str) or not _SHOT_ID_RE.match(shot_id):
        raise ValueError(
            f"invalid shot_id {shot_id!r}: must match ^[A-Za-z0-9][A-Za-z0-9_.-]*$"
        )
    if route not in SUPPORTED_ROUTES:
        raise ValueError(f"invalid route {route!r} (allowed: {', '.join(SUPPORTED_ROUTES)})")
    if performance_recipe is not None and not validate_recipe_id(performance_recipe):
        raise ValueError(
            f"unknown performance_recipe {performance_recipe!r} "
            f"(known recipes: {', '.join(list_recipes())})"
        )


def scaffold_shot(
    shot_id: str,
    route: str,
    output_dir: str | Path,
    performance_recipe: str | None = None,
) -> dict[str, Path]:
    """Write starter ShotContract, BeatSheet and AssetPack JSONs into `output_dir`.

    `route` must be "PuppetRoute" or "BlueprintRoute"; `performance_recipe`, when
    given, must name a known recipe in animepipe.performance. Raises ValueError
    for an invalid `shot_id`, `route` or `performance_recipe`. Returns
    {"shot_contract": ..., "beat_sheet": ..., "asset_pack": ...} with the written
    file paths. Re-running with the same inputs rewrites byte-identical files.
    """
    _validate_inputs(shot_id, route, performance_recipe)
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)

    contract = build_shot_contract(shot_id, route)
    beat_sheet = build_beat_sheet(shot_id, performance_recipe)
    sheet = build_asset_pack_sheet(shot_id)

    paths = {
        "shot_contract": root / SHOT_CONTRACT_FILENAME,
        "beat_sheet": root / BEAT_SHEET_FILENAME,
        "asset_pack": root / ASSET_PACK_FILENAME,
    }
    _write_json(paths["shot_contract"], contract)
    _write_json(paths["beat_sheet"], beat_sheet)
    _write_json(paths["asset_pack"], sheet)

    pack_dir = root / ASSET_PACK_DIRNAME
    for category in SLOT_CATEGORIES:
        (pack_dir / category).mkdir(parents=True, exist_ok=True)
    _write_json(pack_dir / SHEET_FILENAME, copy.deepcopy(sheet))
    return paths


__all__ = [
    "SUPPORTED_ROUTES",
    "build_asset_pack_sheet",
    "build_beat_sheet",
    "build_shot_contract",
    "scaffold_shot",
]
