"""Performance library data and registry checks.

Checks:
1. The 5 performance data JSON files exist, carry a schema version, and carry a
   non-empty clean-room notice.
2. Face tables: FACS intensity scale, core and gaze action units, ARKit 52
   blendshapes, and VRM 1.0 expression override fields and modes.
3. Lip-sync tables: Rhubarb visemes, their puppet 3-shape mapping, and the
   ordered BML sync points.
4. Body, staging, and acting tables: Laban effort factors and basic efforts,
   Hall proxemics, cadence modes, and eye detail stages.
5. Emotion recipes cross-validate against the face, body, and cadence tables.
6. Registry lookup and validation helpers behave as specified.
7. No retired terms, bot names, internal paths, or private lore appear in the
   performance data JSON files.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_term_hashes import contains_private_term

from animepipe.performance.registry import (
    check_vrm_overrides,
    emotion_coords,
    get_recipe,
    list_recipes,
    load_acting_data,
    load_body_data,
    load_facs_data,
    load_recipes_data,
    load_visemes_data,
    validate_au_codes,
    validate_recipe_id,
    validate_sync_points,
    viseme_to_puppet,
)

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "animepipe" / "performance" / "data"

DATA_FILES = (
    "facs_and_blendshapes.json",
    "visemes_and_sync.json",
    "body_and_staging.json",
    "anime_acting_and_gaze.json",
    "emotion_recipes.json",
)

CORE_FACIAL_AUS = (
    "AU1", "AU2", "AU4", "AU5", "AU6", "AU12", "AU15", "AU25", "AU43", "AU45",
)
GAZE_AUS = ("AU61", "AU62", "AU63", "AU64")
INTENSITY_LETTERS = {"A", "B", "C", "D", "E"}
PUPPET_3_SHAPES = {"closed", "half", "open"}
SYNC_POINT_NAMES = [
    "start", "ready", "strokeStart", "stroke", "strokeEnd", "relax", "end",
]
REQUIRED_RECIPES = (
    "wonder", "awe", "serene_trust", "tender_warmth", "grief", "resolve",
    "fear", "quiet_anger",
)
MIN_RECIPES = 24

# Retired names, bot names, internal paths, and private lore that must never
# appear in the performance data tables.
# Split literals so this file itself does not trip the repository-wide
# retired-term sweep.
BANNED_STRINGS = (
    "ani" "mpipe", "shot" "manifest", "sheet" "manifest",
    "/home" "/box", "/workspace" "/bot army",
)


def _load(filename: str) -> dict:
    with (DATA_DIR / filename).open("r", encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="module")
def facs() -> dict:
    return _load("facs_and_blendshapes.json")


@pytest.fixture(scope="module")
def visemes() -> dict:
    return _load("visemes_and_sync.json")


@pytest.fixture(scope="module")
def body() -> dict:
    return _load("body_and_staging.json")


@pytest.fixture(scope="module")
def acting() -> dict:
    return _load("anime_acting_and_gaze.json")


@pytest.fixture(scope="module")
def recipes() -> dict:
    return _load("emotion_recipes.json")["recipes"]


# --------------------------------------------------------------------------- #
# 1. Data files exist and declare schema version + clean-room notice
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("filename", DATA_FILES)
def test_data_file_exists_with_schema_version_and_notice(filename: str):
    path = DATA_DIR / filename
    assert path.is_file(), f"missing performance data file: {filename}"
    data = _load(filename)
    assert isinstance(data, dict), f"{filename} must be a JSON object"
    assert "schema_version" in data, f"{filename} lacks schema_version"
    assert str(data["schema_version"]).strip(), f"{filename} has empty schema_version"
    notice = data.get("clean_room_notice")
    assert isinstance(notice, str) and notice.strip(), (
        f"{filename} lacks a non-empty clean_room_notice"
    )


# --------------------------------------------------------------------------- #
# 2. FACS / ARKit / VRM
# --------------------------------------------------------------------------- #
def test_facs_intensity_scale_has_exact_letters(facs: dict):
    assert set(facs["facs_intensity_scale"]) == INTENSITY_LETTERS


@pytest.mark.parametrize("au", CORE_FACIAL_AUS + GAZE_AUS)
def test_facs_action_units_contain_core_and_gaze_aus(facs: dict, au: str):
    assert au in facs["facs_action_units"], f"missing action unit {au}"


def test_arkit_blendshapes_are_52_unique_strings(facs: dict):
    shapes = facs["arkit_52_blendshapes"]
    assert isinstance(shapes, list)
    assert len(shapes) == 52
    assert all(isinstance(name, str) and name for name in shapes)
    assert len(set(shapes)) == 52


def test_vrm_override_fields_and_modes(facs: dict):
    vrm = facs["vrm_1_expressions"]
    assert {"overrideBlink", "overrideMouth", "overrideLookAt"} <= set(
        vrm["override_fields"]
    )
    assert {"none", "block", "blend"} <= set(vrm["override_modes"])


# --------------------------------------------------------------------------- #
# 3. Visemes and BML sync points
# --------------------------------------------------------------------------- #
def test_rhubarb_visemes_have_exact_nine_keys(visemes: dict):
    assert set(visemes["rhubarb_visemes"]) == {
        "A", "B", "C", "D", "E", "F", "G", "H", "X",
    }


def test_viseme_puppet_shapes_are_valid(visemes: dict):
    table = visemes["rhubarb_visemes"]
    for code, entry in table.items():
        assert entry["puppet_3_shape"] in PUPPET_3_SHAPES, f"viseme {code}"
    assert table["X"]["puppet_3_shape"] == "closed"
    assert table["D"]["puppet_3_shape"] == "open"


def test_bml_sync_points_are_seven_ordered_names(visemes: dict):
    points = visemes["bml_sync_points"]
    assert len(points) == 7
    assert [p["name"] for p in points] == SYNC_POINT_NAMES
    assert [p["order"] for p in points] == list(range(7))


# --------------------------------------------------------------------------- #
# 4. Body, staging, and anime acting
# --------------------------------------------------------------------------- #
def test_laban_effort_factors_exact_keys(body: dict):
    assert set(body["laban_effort_factors"]) == {"weight", "time", "space", "flow"}


def test_laban_basic_efforts_exact_keys(body: dict):
    assert set(body["laban_basic_efforts"]) == {
        "float", "punch", "glide", "slash", "dab", "wring", "flick", "press",
    }


def test_hall_proxemics_exact_keys(body: dict):
    assert set(body["hall_proxemics"]) == {
        "intimate", "personal", "social", "public",
    }


def test_cadence_modes_present(acting: dict):
    assert {"on_1s", "on_2s", "on_3s", "moving_hold"} <= set(acting["cadence_modes"])


def test_eye_detail_stages_cover_zero_to_four(acting: dict):
    stages = acting["eye_detail_stages"]
    assert len(stages) == 5
    assert sorted(entry["stage"] for entry in stages.values()) == [0, 1, 2, 3, 4]


# --------------------------------------------------------------------------- #
# 5. Emotion recipes cross-validation
# --------------------------------------------------------------------------- #
def test_recipes_include_required_set(recipes: dict):
    assert len(recipes) >= MIN_RECIPES
    missing = [name for name in REQUIRED_RECIPES if name not in recipes]
    assert not missing, f"missing required recipes: {missing}"


def test_recipe_pad_values_are_unit_floats(recipes: dict):
    for recipe_id, recipe in recipes.items():
        pad = recipe["pad"]
        assert set(pad) == {"pleasure", "arousal", "dominance"}, recipe_id
        for axis, value in pad.items():
            assert isinstance(value, float), f"{recipe_id}.{axis} is not a float"
            assert -1.0 <= value <= 1.0, f"{recipe_id}.{axis}={value} out of range"


def test_recipe_facs_aus_are_valid(recipes: dict):
    for recipe_id, recipe in recipes.items():
        entries = recipe["facs_aus"]
        assert entries, f"{recipe_id} has no facs_aus"
        codes = [entry["au"] for entry in entries]
        assert validate_au_codes(codes) == [], f"{recipe_id} has unknown AUs"
        for entry in entries:
            assert entry["intensity"] in INTENSITY_LETTERS, (
                f"{recipe_id}: bad intensity {entry['intensity']!r}"
            )


def test_recipe_laban_effort_is_known(recipes: dict, body: dict):
    known = set(body["laban_basic_efforts"])
    for recipe_id, recipe in recipes.items():
        assert recipe["laban_effort"] in known, (
            f"{recipe_id}: unknown laban_effort {recipe['laban_effort']!r}"
        )


def test_recipe_cadence_is_known(recipes: dict, acting: dict):
    known = set(acting["cadence_modes"])
    for recipe_id, recipe in recipes.items():
        assert recipe["cadence"] in known, (
            f"{recipe_id}: unknown cadence {recipe['cadence']!r}"
        )


# --------------------------------------------------------------------------- #
# 6. Registry API
# --------------------------------------------------------------------------- #
def test_list_recipes_is_sorted_and_complete():
    ids = list_recipes()
    assert isinstance(ids, list)
    assert len(ids) >= MIN_RECIPES
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


def test_validate_recipe_id():
    assert validate_recipe_id("wonder") is True
    assert validate_recipe_id("nonexistent_id") is False


def test_get_recipe_returns_dict_or_raises():
    recipe = get_recipe("wonder")
    assert isinstance(recipe, dict)
    with pytest.raises(KeyError):
        get_recipe("nonexistent_id")


def test_emotion_coords_returns_unit_triple():
    coords = emotion_coords("wonder")
    assert isinstance(coords, tuple)
    assert len(coords) == 3
    for value in coords:
        assert isinstance(value, float)
        assert -1.0 <= value <= 1.0


def test_viseme_to_puppet_mapping_and_invalid():
    assert viseme_to_puppet("x") == "closed"
    assert viseme_to_puppet("D") == "open"
    with pytest.raises(KeyError):
        viseme_to_puppet("Z")


def test_validate_au_codes_reports_unknown():
    assert validate_au_codes(["AU1", "AU999"]) == ["AU999"]
    assert validate_au_codes(["AU1", "AU12"]) == []


def test_check_vrm_overrides_blink_conflict():
    warnings = check_vrm_overrides("blink", {"overrideBlink": "none"})
    assert warnings
    assert check_vrm_overrides("blink", {"overrideBlink": "block"}) == []


def test_validate_sync_points_accepts_ordered_points_with_attack_peak():
    assert validate_sync_points({
        "start": 0.0,
        "ready": 0.2,
        "strokeStart": 0.4,
        "attackPeak": 0.6,
        "stroke": 0.7,
        "strokeEnd": 1.0,
        "relax": 1.2,
        "end": 1.5,
    }) == []


def test_validate_sync_points_rejects_out_of_order():
    assert validate_sync_points({"start": 1.0, "end": 0.5})


def test_validate_sync_points_rejects_unknown_key():
    assert validate_sync_points({"start": 0.0, "notAPoint": 0.5, "end": 1.0})


def test_validate_sync_points_rejects_negative_time():
    assert validate_sync_points({"start": -0.1, "end": 1.0})


# --------------------------------------------------------------------------- #
# 7. Clean-room hygiene on the data tables
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("filename", DATA_FILES)
def test_data_json_has_no_banned_strings(filename: str):
    lowered = (DATA_DIR / filename).read_text(encoding="utf-8").lower()
    hits = [banned for banned in BANNED_STRINGS if banned in lowered]
    if contains_private_term(lowered):
        hits.append("private term (hash match)")
    assert not hits, f"banned strings in {filename}: {hits}"


# --------------------------------------------------------------------------- #
# 8. Mutation isolation: public loaders never expose the cached tables
# --------------------------------------------------------------------------- #
PUBLIC_LOADERS = (
    load_facs_data,
    load_visemes_data,
    load_body_data,
    load_acting_data,
    load_recipes_data,
)


@pytest.mark.parametrize("loader", PUBLIC_LOADERS, ids=lambda f: f.__name__)
def test_public_loader_returns_independent_copies(loader):
    first = loader()
    second = loader()
    assert first == second
    assert first is not second


def test_mutating_get_recipe_does_not_corrupt_cache():
    original = get_recipe("wonder")["pad"]["pleasure"]
    mutated = get_recipe("wonder")
    mutated["pad"]["pleasure"] = 99
    mutated["facs_aus"].clear()
    mutated["label"] = "changed"
    again = get_recipe("wonder")
    assert again["pad"]["pleasure"] == original
    assert again["facs_aus"]
    assert again["label"] != "changed"
    assert emotion_coords("wonder")[0] == original
    assert load_recipes_data()["recipes"]["wonder"]["pad"]["pleasure"] == original


def test_mutating_load_facs_data_does_not_corrupt_cache():
    data = load_facs_data()
    assert "AU1" in data["facs_action_units"]
    del data["facs_action_units"]["AU1"]
    data["arkit_52_blendshapes"].clear()
    fresh = load_facs_data()
    assert "AU1" in fresh["facs_action_units"]
    assert len(fresh["arkit_52_blendshapes"]) == 52
    assert validate_au_codes(["AU1"]) == []


def test_mutating_other_public_loaders_does_not_corrupt_cache():
    visemes = load_visemes_data()
    visemes["rhubarb_visemes"]["X"]["puppet_3_shape"] = "open"
    assert viseme_to_puppet("X") == "closed"
    body = load_body_data()
    body["laban_basic_efforts"].clear()
    assert len(load_body_data()["laban_basic_efforts"]) == 8
    acting = load_acting_data()
    acting["cadence_modes"].clear()
    assert load_acting_data()["cadence_modes"]
    recipes = load_recipes_data()
    recipes["recipes"].clear()
    assert len(list_recipes()) >= MIN_RECIPES


# --------------------------------------------------------------------------- #
# 9. Cross-reference integrity locked for review-flagged fields
# --------------------------------------------------------------------------- #
def test_recipe_vrm_expression_is_known_preset(recipes: dict, facs: dict):
    presets = set(facs["vrm_1_expressions"]["presets"])
    for recipe_id, recipe in recipes.items():
        assert recipe["vrm_expression"] in presets, (
            f"{recipe_id}: unknown vrm_expression {recipe['vrm_expression']!r}"
        )


def test_recipe_vrm_overrides_use_known_fields_and_modes(recipes: dict, facs: dict):
    vrm = facs["vrm_1_expressions"]
    fields = set(vrm["override_fields"])
    modes = set(vrm["override_modes"])
    for recipe_id, recipe in recipes.items():
        overrides = recipe["vrm_overrides"]
        assert isinstance(overrides, dict), recipe_id
        assert set(overrides) <= fields, f"{recipe_id}: unknown override fields {sorted(set(overrides) - fields)}"
        for field, value in overrides.items():
            assert value in modes, f"{recipe_id}: {field}={value!r} is not a known override mode"


def test_recipe_gaze_pattern_is_known_oculomotor_pattern(recipes: dict, acting: dict):
    known = set(acting["oculomotor_grammar"])
    for recipe_id, recipe in recipes.items():
        assert recipe["gaze_pattern"] in known, (
            f"{recipe_id}: unknown gaze_pattern {recipe['gaze_pattern']!r}"
        )


def test_facs_arkit_equivalents_are_known_blendshapes(facs: dict):
    known = set(facs["arkit_52_blendshapes"])
    for au, entry in facs["facs_action_units"].items():
        equivalents = entry["arkit_equivalents"]
        assert isinstance(equivalents, list), au
        unknown = [name for name in equivalents if name not in known]
        assert not unknown, f"{au}: unknown arkit_equivalents {unknown}"


def test_viseme_vrm_mouth_preset_is_known_preset(visemes: dict, facs: dict):
    presets = set(facs["vrm_1_expressions"]["presets"])
    for code, entry in visemes["rhubarb_visemes"].items():
        assert entry["vrm_mouth_preset"] in presets, (
            f"viseme {code}: unknown vrm_mouth_preset {entry['vrm_mouth_preset']!r}"
        )


def test_oculomotor_facs_gaze_codes_are_known_aus(acting: dict, facs: dict):
    known = set(facs["facs_action_units"])
    for pattern, entry in acting["oculomotor_grammar"].items():
        codes = entry["facs_gaze_codes"]
        assert isinstance(codes, list), pattern
        unknown = [code for code in codes if code not in known]
        assert not unknown, f"{pattern}: unknown facs_gaze_codes {unknown}"


# --------------------------------------------------------------------------- #
# 10. Strict input types
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad", ["AU1", b"AU1", bytearray(b"AU1"), None, 5])
def test_validate_au_codes_rejects_non_iterable_or_bare_strings(bad):
    with pytest.raises(TypeError):
        validate_au_codes(bad)


def test_validate_au_codes_accepts_tuple_and_set():
    assert validate_au_codes(("AU1", "AU999")) == ["AU999"]
    assert validate_au_codes({"AU1"}) == []
