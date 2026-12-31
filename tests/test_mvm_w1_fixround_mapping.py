"""Regression tests for W1-G fix round Commit 4 (shared mapping single source, strictness, legacy drop)."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest

from animepipe.mouthset.backend_base import MouthSetRequest
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.backends.blender_headless import BlenderHeadlessBackend
from animepipe.mouthset.mapping import DEFAULT_MAPPING, MappingError, parse_mapping


def _load_script_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cc4_default_mapping_equals_shared_default_mapping_byte_for_byte():
    plugin = _load_script_module(cc4_rlpy.PLUGIN_PATH, "cc4_plugin_default_check")
    shared_bytes = json.dumps(DEFAULT_MAPPING, sort_keys=True, separators=(",", ":")).encode("utf-8")
    cc4_bytes = json.dumps(plugin.default_mapping(), sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert cc4_bytes == shared_bytes


def test_mapping_strictness_shared_and_cc4_agree():
    plugin = _load_script_module(cc4_rlpy.PLUGIN_PATH, "cc4_plugin_strict_check")

    bad_neutral = copy.deepcopy(DEFAULT_MAPPING)
    bad_neutral["shapes"]["A"]["cc4_rlpy"]["viseme"] = "neutral"
    with pytest.raises(MappingError, match="neutral"):
        parse_mapping(bad_neutral)
    with pytest.raises(plugin.CC4Error, match="neutral"):
        plugin.parse_mapping(bad_neutral, ("A",))

    bad_sliders = copy.deepcopy(DEFAULT_MAPPING)
    bad_sliders["shapes"]["A"]["cc4_rlpy"]["sliders"] = {}
    with pytest.raises(MappingError, match="slider"):
        parse_mapping(bad_sliders)
    with pytest.raises(plugin.CC4Error, match="slider"):
        plugin.parse_mapping(bad_sliders, ("A",))

    bad_cam = copy.deepcopy(DEFAULT_MAPPING)
    bad_cam["cameras"] = {"front": "   "}
    with pytest.raises(MappingError, match="camera"):
        parse_mapping(bad_cam)
    with pytest.raises(plugin.CC4Error, match="camera"):
        plugin.parse_mapping(bad_cam, ("A",))

    bad_angle = copy.deepcopy(DEFAULT_MAPPING)
    bad_angle["cameras"] = {"top_down": "cam_top"}
    with pytest.raises(MappingError, match="unknown field|angle"):
        parse_mapping(bad_angle)
    with pytest.raises(plugin.CC4Error, match="angle"):
        plugin.parse_mapping(bad_angle, ("A",))

    bad_mic = copy.deepcopy(DEFAULT_MAPPING)
    bad_mic["mic_object"] = 123
    with pytest.raises(MappingError):
        parse_mapping(bad_mic)
    with pytest.raises(plugin.CC4Error):
        plugin.parse_mapping(bad_mic, ("A",))

    only_open = copy.deepcopy(DEFAULT_MAPPING)
    only_open["shapes"] = {"open": only_open["shapes"]["open"]}
    with pytest.raises(MappingError):
        parse_mapping(only_open)
    with pytest.raises(plugin.CC4Error, match="missing shape"):
        plugin.parse_mapping(only_open, ("open",))


def test_legacy_mapping_formats_rejected():
    plugin = _load_script_module(cc4_rlpy.PLUGIN_PATH, "cc4_plugin_legacy_check")
    legacy_cc4 = {
        "schema_version": 1,
        "cc4_rlpy": {"open": {"expressions": {"Jaw_Open": 1.0}}},
    }
    with pytest.raises(plugin.CC4Error, match="legacy"):
        plugin.parse_mapping(legacy_cc4, ("open",))

    blender_script = Path(cc4_rlpy.PLUGIN_PATH).parent.parent / "blender_scripts" / "render_mouths.py"
    src = blender_script.read_text(encoding="utf-8")
    assert "legacy flat format is not supported" in src


def test_blender_accepts_default_mapping_when_mapping_file_is_none(tmp_path: Path):
    backend = BlenderHeadlessBackend()
    req = MouthSetRequest(
        job_id="job_default_map",
        character_id="placeholder_a",
        angle="front",
        shapes=("closed", "open"),
        resolution=(64, 64),
        character_ref=tmp_path / "template.blend",
        character_sha256="a" * 64,
        license_record={"cc4_edition": "standard", "items": [{"item_id": "x", "tier": "Standard"}]},
        work_dir=tmp_path / "work",
        mapping_file=None,
    )
    job_map, sha, msg = backend._load_mapping(req)
    assert job_map is not None
    assert sha is not None and len(sha) == 64
    assert msg == "mapping loaded"
